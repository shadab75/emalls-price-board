"""High-level, cached view of one repository through the REST API."""

from __future__ import annotations

import base64
import io
import zipfile
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import quote

from .client import GitHubError
from .submission import RepoRef
from .workflow import Workflow, WorkflowError, load_workflow_text


def _q(value: str) -> str:
    return quote(value, safe="")


def norm_path(path: str) -> str:
    """'./.github/workflows/ci.yml' -> '.github/workflows/ci.yml' (keeps the leading dot of .github)."""
    path = (path or "").strip()
    while path.startswith("./"):
        path = path[2:]
    return path.lstrip("/").split("@")[0]


class RepoView:
    def __init__(self, client, ref: RepoRef):
        self.client = client
        self.ref = ref
        self._cache: Dict[Any, Any] = {}
        self.base = "/repos/{}/{}".format(ref.owner, ref.name)

    # -- caching -------------------------------------------------------------
    def _cached(self, key: Any, loader: Callable[[], Any]) -> Any:
        if key not in self._cache:
            self._cache[key] = loader()
        return self._cache[key]

    # -- repository ----------------------------------------------------------
    def info(self) -> Dict[str, Any]:
        return self._cached(("info",), lambda: self.client.get(self.base))

    @property
    def default_branch(self) -> str:
        return str(self.info().get("default_branch") or "main")

    @property
    def full_name(self) -> str:
        return str(self.info().get("full_name") or self.ref.full_name)

    def branches(self) -> List[Dict[str, Any]]:
        return self._cached(("branches",), lambda: self.client.paginate(self.base + "/branches"))

    def branch(self, name: str) -> Optional[Dict[str, Any]]:
        return self._cached(("branch", name), lambda: self.client.get_optional(self.base + "/branches/" + _q(name)))

    def tags(self) -> List[Dict[str, Any]]:
        return self._cached(("tags",), lambda: self.client.paginate(self.base + "/tags"))

    def tag_names(self) -> List[str]:
        return [t.get("name", "") for t in self.tags()]

    def commit(self, sha: str) -> Optional[Dict[str, Any]]:
        return self._cached(("commit", sha), lambda: self.client.get_optional(self.base + "/commits/" + _q(sha)))

    def commits(self, sha: Optional[str] = None, path: Optional[str] = None, max_pages: int = 3) -> List[Dict[str, Any]]:
        params: Dict[str, Any] = {}
        if sha:
            params["sha"] = sha
        if path:
            params["path"] = path
        return self._cached(("commits", sha, path),
                            lambda: self.client.paginate(self.base + "/commits", params, max_pages=max_pages))

    def activities(self, ref: Optional[str] = None, activity_type: Optional[str] = None,
                   max_pages: int = 3) -> List[Dict[str, Any]]:
        """Repository activity (pushes with before/after SHAs), newest first."""
        params: Dict[str, Any] = {}
        if ref:
            params["ref"] = ref
        if activity_type:
            params["activity_type"] = activity_type
        return self._cached(("activities", ref, activity_type), lambda: self.client.paginate(
            self.base + "/activity", params, max_pages=max_pages))

    def compare_files(self, base: str, head: str) -> List[str]:
        """Files changed between two commits (the diff GitHub evaluates for a push's paths filter)."""
        def load():
            data = self.client.get(self.base + "/compare/{}...{}".format(base, head)) or {}
            return [f.get("filename", "") for f in data.get("files") or []]

        return self._cached(("compare", base, head), load)

    def changed_files(self, sha: str) -> List[str]:
        data = self.commit(sha) or {}
        return [f.get("filename", "") for f in data.get("files", []) or []]

    # -- files ---------------------------------------------------------------
    def file_text(self, path: str, ref: Optional[str] = None) -> Optional[str]:
        def load() -> Optional[str]:
            params = {"ref": ref} if ref else None
            data = self.client.get_optional(self.base + "/contents/" + quote(path.lstrip("/")), params)
            if not data or not isinstance(data, dict) or data.get("type") != "file":
                return None
            content = data.get("content") or ""
            if data.get("encoding") == "base64":
                return base64.b64decode(content).decode("utf-8", errors="replace")
            return str(content)

        return self._cached(("file", path, ref), load)

    def dir_listing(self, path: str, ref: Optional[str] = None) -> List[Dict[str, Any]]:
        def load():
            params = {"ref": ref} if ref else None
            data = self.client.get_optional(self.base + "/contents/" + quote(path.strip("/")), params)
            return data if isinstance(data, list) else []

        return self._cached(("dir", path, ref), load)

    def workflow_at(self, path: str, ref: Optional[str] = None) -> Optional[Workflow]:
        text = self.file_text(path, ref)
        if text is None:
            return None
        try:
            return load_workflow_text(text, path=path)
        except WorkflowError:
            return None

    # -- actions: workflows and runs ----------------------------------------
    def workflows(self) -> List[Dict[str, Any]]:
        return self._cached(("workflows",),
                            lambda: self.client.paginate(self.base + "/actions/workflows", item_key="workflows"))

    def workflow_meta(self, path: str) -> Optional[Dict[str, Any]]:
        path = norm_path(path)
        for wf in self.workflows():
            if norm_path(str(wf.get("path", ""))) == path:
                return wf
        return None

    def runs(self, workflow_path: str, max_pages: int = 5, **filters: Any) -> List[Dict[str, Any]]:
        """Runs of a workflow file, newest first. Filters: branch, event, status, head_sha, actor."""
        file_name = workflow_path.rsplit("/", 1)[-1]
        params = {k: v for k, v in filters.items() if v is not None}
        key = ("runs", file_name, tuple(sorted(params.items())))

        def load():
            try:
                runs = self.client.paginate(
                    self.base + "/actions/workflows/" + _q(file_name) + "/runs",
                    params, item_key="workflow_runs", max_pages=max_pages,
                )
            except GitHubError as exc:
                if exc.status == 404:
                    return []
                raise
            wanted = norm_path(workflow_path)
            runs = [r for r in runs if norm_path(str(r.get("path", ""))) == wanted]
            runs.sort(key=lambda r: (r.get("created_at") or "", r.get("id") or 0), reverse=True)
            return runs

        return self._cached(key, load)

    def all_runs(self, max_pages: int = 3, **filters: Any) -> List[Dict[str, Any]]:
        params = {k: v for k, v in filters.items() if v is not None}
        key = ("all_runs", tuple(sorted(params.items())))
        return self._cached(key, lambda: self.client.paginate(
            self.base + "/actions/runs", params, item_key="workflow_runs", max_pages=max_pages))

    def run(self, run_id: int) -> Optional[Dict[str, Any]]:
        return self._cached(("run", run_id), lambda: self.client.get_optional(self.base + "/actions/runs/{}".format(run_id)))

    def jobs(self, run_id: int, include_all_attempts: bool = False) -> List[Dict[str, Any]]:
        params = {"filter": "all" if include_all_attempts else "latest"}
        return self._cached(("jobs", run_id, include_all_attempts), lambda: self.client.paginate(
            self.base + "/actions/runs/{}/jobs".format(run_id), params, item_key="jobs"))

    def job_log(self, job_id: int) -> str:
        def load():
            data = self.client.download(self.base + "/actions/jobs/{}/logs".format(job_id))
            return data.decode("utf-8", errors="replace") if isinstance(data, (bytes, bytearray)) else str(data)

        return self._cached(("job_log", job_id), load)

    def artifacts(self, run_id: int) -> List[Dict[str, Any]]:
        return self._cached(("artifacts", run_id), lambda: self.client.paginate(
            self.base + "/actions/runs/{}/artifacts".format(run_id), item_key="artifacts"))

    def artifact_files(self, artifact: Dict[str, Any]) -> Dict[str, bytes]:
        """Download an artifact and return {path: bytes}. Non-zipped artifacts come back as one file."""

        def load():
            data = self.client.download(self.base + "/actions/artifacts/{}/zip".format(artifact["id"]))
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as zf:
                    return {n: zf.read(n) for n in zf.namelist() if not n.endswith("/")}
            except zipfile.BadZipFile:
                return {str(artifact.get("name", "artifact")): data}

        return self._cached(("artifact_files", artifact.get("id")), load)

    def caches(self, key_prefix: Optional[str] = None, ref: Optional[str] = None) -> List[Dict[str, Any]]:
        params: Dict[str, Any] = {}
        if key_prefix:
            params["key"] = key_prefix
        if ref:
            params["ref"] = ref
        return self._cached(("caches", key_prefix, ref), lambda: self.client.paginate(
            self.base + "/actions/caches", params, item_key="actions_caches"))

    # -- settings ------------------------------------------------------------
    def secret_names(self) -> List[str]:
        items = self._cached(("secrets",), lambda: self.client.paginate(
            self.base + "/actions/secrets", item_key="secrets"))
        return [s.get("name", "") for s in items]

    def variables(self) -> Dict[str, str]:
        items = self._cached(("variables",), lambda: self.client.paginate(
            self.base + "/actions/variables", item_key="variables"))
        return {v.get("name", ""): v.get("value", "") for v in items}

    def environments(self) -> List[Dict[str, Any]]:
        return self._cached(("environments",), lambda: self.client.paginate(
            self.base + "/environments", item_key="environments"))

    def environment(self, name: str) -> Optional[Dict[str, Any]]:
        return self._cached(("environment", name), lambda: self.client.get_optional(
            self.base + "/environments/" + _q(name)))

    def environment_secret_names(self, name: str) -> List[str]:
        items = self._cached(("env_secrets", name), lambda: self.client.paginate(
            self.base + "/environments/" + _q(name) + "/secrets", item_key="secrets"))
        return [s.get("name", "") for s in items]

    def environment_variables(self, name: str) -> Dict[str, str]:
        items = self._cached(("env_vars", name), lambda: self.client.paginate(
            self.base + "/environments/" + _q(name) + "/variables", item_key="variables"))
        return {v.get("name", ""): v.get("value", "") for v in items}

    def deployments(self, environment: Optional[str] = None) -> List[Dict[str, Any]]:
        params = {"environment": environment} if environment else None
        return self._cached(("deployments", environment), lambda: self.client.paginate(
            self.base + "/deployments", params))

    # -- releases ------------------------------------------------------------
    def releases(self) -> List[Dict[str, Any]]:
        return self._cached(("releases",), lambda: self.client.paginate(self.base + "/releases"))

    def release_by_tag(self, tag: str) -> Optional[Dict[str, Any]]:
        return self._cached(("release", tag), lambda: self.client.get_optional(
            self.base + "/releases/tags/" + _q(tag)))

    def attestations(self, subject_digest: str) -> List[Dict[str, Any]]:
        def load():
            data = self.client.get_optional(self.base + "/attestations/" + _q(subject_digest))
            if not data:
                return []
            return list(data.get("attestations", []))

        return self._cached(("attestations", subject_digest), load)

    # -- pull requests and issues -------------------------------------------
    def pulls(self, state: str = "all") -> List[Dict[str, Any]]:
        return self._cached(("pulls", state), lambda: self.client.paginate(
            self.base + "/pulls", {"state": state}, max_pages=3))

    def pull(self, number: int) -> Optional[Dict[str, Any]]:
        return self._cached(("pull", number), lambda: self.client.get_optional(
            self.base + "/pulls/{}".format(number)))

    def pull_reviews(self, number: int) -> List[Dict[str, Any]]:
        return self._cached(("reviews", number), lambda: self.client.paginate(
            self.base + "/pulls/{}/reviews".format(number)))

    def pull_files(self, number: int) -> List[Dict[str, Any]]:
        return self._cached(("pull_files", number), lambda: self.client.paginate(
            self.base + "/pulls/{}/files".format(number)))

    def issues(self, state: str = "all") -> List[Dict[str, Any]]:
        return self._cached(("issues", state), lambda: self.client.paginate(
            self.base + "/issues", {"state": state}, max_pages=3))

    def issue(self, number: int) -> Optional[Dict[str, Any]]:
        return self._cached(("issue", number), lambda: self.client.get_optional(
            self.base + "/issues/{}".format(number)))

    def issue_comments(self, number: int) -> List[Dict[str, Any]]:
        return self._cached(("comments", number), lambda: self.client.paginate(
            self.base + "/issues/{}/comments".format(number)))

    def comment_reactions(self, comment_id: int) -> List[Dict[str, Any]]:
        return self._cached(("reactions", comment_id), lambda: self.client.paginate(
            self.base + "/issues/comments/{}/reactions".format(comment_id)))

    def issue_events(self, number: int) -> List[Dict[str, Any]]:
        return self._cached(("issue_events", number), lambda: self.client.paginate(
            self.base + "/issues/{}/events".format(number)))

    def labels(self) -> List[Dict[str, Any]]:
        return self._cached(("labels",), lambda: self.client.paginate(self.base + "/labels"))

    def rulesets(self) -> List[Dict[str, Any]]:
        return self._cached(("rulesets",), lambda: self.client.paginate(self.base + "/rulesets"))
