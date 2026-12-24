"""Minimal GitHub REST client used by the judges.

* Routes traffic through the ``PROXY`` environment variable that the Quera
  judge sets when ``allowed_hosts`` is configured in ``tester_config.json``.
* Retries transient failures, follows the 302 redirects GitHub uses for logs
  and artifacts (``requests`` drops the Authorization header on cross-host
  redirects, which is exactly what the pre-signed blob URLs expect).
* ``make_client`` returns an in-memory fake when ``GHJUDGE_FAKE`` is set, so
  every judge can be validated offline against fixture worlds.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any, Dict, Iterable, List, Optional

API_ROOT = "https://api.github.com"
API_VERSION = "2022-11-28"
USER_AGENT = "quera-ghjudge/1.0"

# Hosts the judge talks to. Logs and artifacts are served from pre-signed blob
# URLs (productionresultssa0..19) and the run-log archive from results-receiver.
ALLOWED_HOSTS = (
    ["api.github.com", "github.com", "results-receiver.actions.githubusercontent.com"]
    + ["productionresultssa{}.blob.core.windows.net".format(i) for i in range(20)]
)


class GitHubError(Exception):
    def __init__(self, status: int, message: str, url: str = "", headers: Optional[Dict[str, str]] = None):
        super().__init__("{} {} ({})".format(status, message, url))
        self.status = status
        self.message = message
        self.url = url
        self.headers = headers or {}

    @property
    def rate_limited(self) -> bool:
        return self.status in (403, 429) and (
            self.headers.get("x-ratelimit-remaining") == "0" or "rate limit" in self.message.lower()
        )


class Response:
    def __init__(self, status: int, content: bytes, headers: Dict[str, str], url: str):
        self.status = status
        self.content = content
        self.headers = {k.lower(): v for k, v in headers.items()}
        self.url = url

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        if not self.content:
            return None
        return json.loads(self.text)


class GitHubClient:
    def __init__(self, token: str = "", proxy: Optional[str] = None, timeout: float = 30.0, max_retries: int = 3):
        import requests  # imported lazily so the fake client needs no network stack

        self._requests = requests
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": USER_AGENT,
            }
        )
        if token and os.environ.get("GHJUDGE_NO_AUTH_HEADER") != "1":
            self.session.headers["Authorization"] = "Bearer {}".format(token)
        proxy = os.environ.get("PROXY", "") if proxy is None else proxy
        if proxy:
            self.session.proxies = {"https": proxy, "http": proxy}
        self.timeout = timeout
        self.max_retries = max_retries
        self.calls = 0

    # -- low level -----------------------------------------------------------
    def request(self, method: str, path: str, params: Optional[Dict[str, Any]] = None,
                accept: Optional[str] = None) -> Response:
        url = path if path.startswith("http") else API_ROOT + path
        headers = {"Accept": accept} if accept else None
        delay = 1.0
        last_exc: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            self.calls += 1
            try:
                r = self.session.request(method, url, params=params, headers=headers,
                                         timeout=self.timeout, allow_redirects=True)
            except (self._requests.ConnectionError, self._requests.Timeout) as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise GitHubError(0, "network error: {}".format(exc), url)
            resp = Response(r.status_code, r.content, dict(r.headers), r.url)
            if r.status_code in (500, 502, 503, 504) and attempt < self.max_retries:
                time.sleep(delay)
                delay *= 2
                continue
            if r.status_code in (403, 429):
                retry_after = resp.headers.get("retry-after")
                if retry_after and retry_after.isdigit() and int(retry_after) <= 10 and attempt < self.max_retries:
                    time.sleep(int(retry_after) + 0.5)
                    continue
            from .replay import recorder

            rec = recorder()
            if rec is not None:
                rec.add(method, url, params, resp)
            return resp
        raise GitHubError(0, "network error: {}".format(last_exc), url)

    # -- helpers -------------------------------------------------------------
    def get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        resp = self.request("GET", path, params)
        if resp.status >= 400:
            raise GitHubError(resp.status, _error_message(resp), resp.url, resp.headers)
        return resp.json()

    def get_optional(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        resp = self.request("GET", path, params)
        if resp.status == 404:
            return None
        if resp.status >= 400:
            raise GitHubError(resp.status, _error_message(resp), resp.url, resp.headers)
        return resp.json()

    def download(self, path: str) -> bytes:
        resp = self.request("GET", path)
        if resp.status >= 400:
            raise GitHubError(resp.status, _error_message(resp), resp.url, resp.headers)
        return resp.content

    def paginate(self, path: str, params: Optional[Dict[str, Any]] = None, item_key: Optional[str] = None,
                 max_pages: int = 10, per_page: int = 100) -> List[Any]:
        params = dict(params or {})
        params.setdefault("per_page", per_page)
        items: List[Any] = []
        for page in range(1, max_pages + 1):
            params["page"] = page
            data = self.get(path, params)
            chunk = data.get(item_key, []) if (item_key and isinstance(data, dict)) else data
            if not isinstance(chunk, list):
                break
            items.extend(chunk)
            if len(chunk) < params["per_page"]:
                break
        return items


def _error_message(resp: Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict) and data.get("message"):
            return str(data["message"])
    except ValueError:
        pass
    return resp.text[:200]


def make_client(token: str, replay: Optional[str] = None, root: str = "."):
    """Return a live client; the fake one when GHJUDGE_FAKE=<fixtures.py>:<world> is set; or a client that answers
    from one of this judge's recorded cassettes when the submission has a ``replay:`` line (see replay.py)."""
    fake = os.environ.get("GHJUDGE_FAKE")
    if fake:
        from .fake import load_fake_client

        return load_fake_client(fake, token)
    if replay:
        from .replay import load_replay_client

        return load_replay_client(replay, root)
    return GitHubClient(token)


def iter_dicts(items: Iterable[Any]) -> Iterable[Dict[str, Any]]:
    for item in items:
        if isinstance(item, dict):
            yield item
