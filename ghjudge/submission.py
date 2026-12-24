"""Find and parse the learner's ``submission.txt``.

Format (blank lines and lines starting with ``#`` are ignored)::

    https://github.com/<owner>/<repo>            <- first repository
    github_pat_XXXXXXXXXXXXXXXXXXXXXXXXXXXX      <- fine-grained token
    https://github.com/<owner>/<other-repo>      <- optional extra repositories

A repository line may point at a branch with ``/tree/<branch>`` (or
``owner/repo@branch``). The token may appear on any line; the conventional
place is the second line. Error messages are Persian because the learner
reads them on Quera.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import List, Optional
from urllib.parse import unquote

SUBMISSION_FILE = "submission.txt"

_OWNER = r"(?P<owner>[A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))"
_NAME = r"(?P<name>[A-Za-z0-9._-]+?)"

_REPO_PATTERNS = [
    re.compile(
        r"^(?:https?://)?(?:www\.)?github\.com/" + _OWNER + "/" + _NAME
        + r"(?:\.git)?(?:/tree/(?P<branch>[^\s?#]+?))?/?(?:[?#].*)?$",
        re.IGNORECASE,
    ),
    re.compile(r"^git@github\.com:" + _OWNER + "/" + _NAME + r"(?:\.git)?$", re.IGNORECASE),
    re.compile(r"^" + _OWNER + "/" + _NAME + r"(?:@(?P<branch>\S+))?$"),
]

_TOKEN_RE = re.compile(r"^(github_pat_[A-Za-z0-9_]{20,}|gh[pousr]_[A-Za-z0-9]{20,})$")
_LABEL_RE = re.compile(r"^[A-Za-z_؀-ۿ ]{1,20}\s*[:=]\s*(?P<value>\S.*)$")


class SubmissionError(Exception):
    """Raised when the submission cannot be used. The message is learner-facing (Persian)."""


@dataclass(frozen=True)
class RepoRef:
    owner: str
    name: str
    branch: Optional[str] = None

    @property
    def full_name(self) -> str:
        return "{}/{}".format(self.owner, self.name)

    @property
    def html_url(self) -> str:
        return "https://github.com/{}".format(self.full_name)


@dataclass
class Submission:
    repos: List[RepoRef]
    token: str
    path: str = ""
    raw_lines: List[str] = field(default_factory=list)
    replay: Optional[str] = None  # SHA-256 of a recorded cassette shipped with the judge (reference runs only)

    @property
    def repo(self) -> RepoRef:
        return self.repos[0]


def _strip_label(line: str) -> str:
    """Accept ``token: xxx`` / ``repo = yyy`` style lines as a convenience."""
    if line.lower().startswith(("http://", "https://", "git@")):
        return line
    m = _LABEL_RE.match(line)
    return m.group("value").strip() if m else line


def parse_repo(text: str) -> Optional[RepoRef]:
    candidate = text.strip().strip("<>\"'")
    for pattern in _REPO_PATTERNS:
        m = pattern.match(candidate)
        if not m:
            continue
        owner = m.group("owner")
        name = m.group("name")
        if name.lower().endswith(".git"):
            name = name[:-4]
        branch = m.groupdict().get("branch")
        if branch:
            branch = unquote(branch).strip("/") or None
        if owner.lower() in ("orgs", "settings", "users", "marketplace"):
            return None
        return RepoRef(owner=owner, name=name, branch=branch)
    return None


def parse_submission(text: str, path: str = "") -> Submission:
    text = text.replace("﻿", "").replace("\r\n", "\n").replace("\r", "\n")
    lines = []
    for raw in text.split("\n"):
        line = raw.strip().strip("‌‏‎")
        if not line or line.startswith("#"):
            continue
        lines.append(line)
    if not lines:
        raise SubmissionError(
            "فایل submission.txt خالی است. در خط اول نشانی مخزن GitHub و در خط دوم توکن fine-grained را بنویسید."
        )

    token = None
    replay = None
    repos: List[RepoRef] = []
    unknown: List[str] = []
    for line in lines:
        if line.lower().startswith("replay:"):
            replay = line.split(":", 1)[1].strip()
            continue
        value = _strip_label(line)
        if _TOKEN_RE.match(value):
            if token is None:
                token = value
            continue
        repo = parse_repo(value)
        if repo is not None:
            repos.append(repo)
            continue
        unknown.append(line)

    if not repos:
        raise SubmissionError(
            "نشانی مخزن در submission.txt پیدا نشد. خط اول باید شبیه https://github.com/<owner>/<repo> باشد."
        )
    if token is None and replay:
        token = ""
    if token is None:
        hint = ""
        if any(u.startswith(("ghp", "gho", "github_pat")) for u in unknown):
            hint = " توکنی که نوشته‌اید کامل نیست؛ آن را دوباره از GitHub کپی کنید."
        raise SubmissionError(
            "توکن GitHub در submission.txt پیدا نشد. خط دوم باید یک توکن fine-grained باشد که با github_pat_ شروع می‌شود."
            + hint
        )
    return Submission(repos=repos, token=token, path=path, raw_lines=lines, replay=replay)


def find_submission_file(start: str = ".", max_depth: int = 3) -> str:
    """Return the path of submission.txt, searching a few folders deep for nested uploads."""
    explicit = os.environ.get("GHJUDGE_SUBMISSION")
    if explicit:
        if os.path.isfile(explicit):
            return explicit
        raise SubmissionError("فایل ارسالی پیدا نشد: {}".format(explicit))

    direct = os.path.join(start, SUBMISSION_FILE)
    if os.path.isfile(direct):
        return direct

    start_depth = os.path.abspath(start).count(os.sep)
    candidates = []
    for root, dirs, files in os.walk(start):
        depth = os.path.abspath(root).count(os.sep) - start_depth
        if depth >= max_depth:
            dirs[:] = []
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("__pycache__", "ghjudge", "node_modules")]
        for f in files:
            if f.lower() == SUBMISSION_FILE:
                candidates.append(os.path.join(root, f))
    if candidates:
        candidates.sort(key=lambda p: p.count(os.sep))
        return candidates[0]
    raise SubmissionError(
        "فایل submission.txt در ارسال شما نیست. فقط همین یک فایل را آپلود کنید."
    )


def load_submission(start: str = ".") -> Submission:
    path = find_submission_file(start)
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
            text = fh.read()
    except OSError as exc:
        raise SubmissionError("خواندن submission.txt ممکن نشد: {}".format(exc))
    return parse_submission(text, path=path)
