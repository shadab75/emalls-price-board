"""Record GitHub API traffic during a live judge run, and replay it later without network access.

Why: Quera validates a judge by running it on the problem's ``solution.zip``, which has no access to a real
repository. During the live end-to-end test (``_tools/judgekit/live.py``) the judge's requests and GitHub's answers
are recorded into a cassette that ships inside ``judge.zip`` (``test/cassettes/<sha256>.json.gz``). The reference
``submission.txt`` in ``solution.zip`` names the cassette by its SHA-256 on a ``replay:`` line; the judge then
answers every request from the cassette and scores the recorded reference run.

A learner cannot use this: the cassette and its hash live only in the judge (which learners never see), the hash
is unguessable, and a ``replay:`` line that names no cassette of this judge is rejected.

Recording: set ``GHJUDGE_RECORD=/path/cassette.json.gz`` for a live run.
"""

from __future__ import annotations

import atexit
import base64
import gzip
import hashlib
import json
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from .client import API_ROOT, GitHubClient, Response

CASSETTE_DIRS = (os.path.join("test", "cassettes"), "cassettes")
KEEP_HEADERS = ("content-type", "link")


def request_key(method: str, url: str, params: Optional[Dict[str, Any]]) -> str:
    path = url[len(API_ROOT):] if url.startswith(API_ROOT) else url
    query = urlencode(sorted((str(k), str(v)) for k, v in (params or {}).items()))
    return "{} {}{}".format(method.upper(), path, "?" + query if query else "")


class Recorder:
    """Collects request/response pairs and writes them as a gzip JSON cassette when the process exits."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.entries: Dict[str, Dict[str, Any]] = {}
        if os.path.exists(path):  # several judge modules (main and sample tests) may share one cassette
            try:
                with open(path, "rb") as fh:
                    for entry in json.loads(gzip.decompress(fh.read()))["entries"]:
                        self.entries[entry["k"]] = entry
            except (OSError, ValueError, KeyError):
                self.entries = {}
        atexit.register(self.save)

    def add(self, method: str, url: str, params: Optional[Dict[str, Any]], resp: Response) -> None:
        body: Dict[str, str]
        try:
            body = {"t": resp.content.decode("utf-8")}
        except UnicodeDecodeError:
            body = {"b": base64.b64encode(resp.content).decode("ascii")}
        entry = {"k": request_key(method, url, params), "s": resp.status,
                 "h": {k: v for k, v in resp.headers.items() if k in KEEP_HEADERS}}
        entry.update(body)
        self.entries[entry["k"]] = entry

    def save(self) -> None:
        data = {"version": 1, "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "entries": sorted(self.entries.values(), key=lambda e: e["k"])}
        raw = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
        with open(self.path, "wb") as fh:
            fh.write(gzip.compress(raw, mtime=0))


_RECORDER: Optional[Recorder] = None


def recorder() -> Optional[Recorder]:
    global _RECORDER
    path = os.environ.get("GHJUDGE_RECORD")
    if not path:
        return None
    if _RECORDER is None or _RECORDER.path != path:
        _RECORDER = Recorder(path)
    return _RECORDER


class ReplayClient(GitHubClient):
    """Same public API as GitHubClient; every answer comes from a cassette."""

    def __init__(self, entries: List[Dict[str, Any]]) -> None:  # noqa: D107 - no network session on purpose
        self.entries = {e["k"]: e for e in entries}
        self.calls = 0
        self.misses: List[str] = []

    def request(self, method: str, path: str, params: Optional[Dict[str, Any]] = None,
                accept: Optional[str] = None) -> Response:
        self.calls += 1
        url = path if path.startswith("http") else API_ROOT + path
        key = request_key(method, url, params)
        entry = self.entries.get(key)
        if entry is None:
            self.misses.append(key)
            print("ghjudge replay: request not in the cassette: " + key, file=sys.stderr)
            return Response(404, b'{"message": "Not Found"}', {"content-type": "application/json"}, url)
        content = entry["t"].encode("utf-8") if "t" in entry else base64.b64decode(entry["b"])
        return Response(entry["s"], content, dict(entry.get("h", {})), url)


def find_cassette(spec: str, root: str) -> Tuple[Optional[str], str]:
    """Return (path, error). ``spec`` is the cassette's SHA-256, optionally prefixed with ``sha256:``."""
    digest = spec.strip().lower()
    if digest.startswith("sha256:"):
        digest = digest[len("sha256:"):]
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        return None, "خط replay در submission.txt معتبر نیست."
    for folder in CASSETTE_DIRS:
        path = os.path.join(root, folder, digest + ".json.gz")
        if os.path.isfile(path):
            with open(path, "rb") as fh:
                actual = hashlib.sha256(fh.read()).hexdigest()
            if actual == digest:
                return path, ""
            return None, "فایل ضبط‌شدهٔ این داور آسیب دیده است."
    return None, "خط replay در submission.txt به هیچ اجرای ضبط‌شده‌ای از این تمرین اشاره نمی‌کند."


def load_replay_client(spec: str, root: str) -> ReplayClient:
    from .client import GitHubError

    path, error = find_cassette(spec, root)
    if path is None:
        raise GitHubError(401, error)
    with open(path, "rb") as fh:
        data = json.loads(gzip.decompress(fh.read()))
    return ReplayClient(data["entries"])
