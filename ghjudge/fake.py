"""In-memory GitHub used to validate judges offline.

Fixture worlds are written as Python (``fixtures.py`` next to the judge
sources) and mimic the real REST payloads captured from a live run (see
``reference/*.sample.json``). Set ``GHJUDGE_FAKE=/path/fixtures.py:world``
and ``make_client`` serves this world instead of api.github.com.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import re
import zipfile
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote

from .client import GitHubError

T0 = datetime(2026, 10, 4, 9, 0, 0, tzinfo=timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fake_sha(seed: str) -> str:
    return hashlib.sha1(seed.encode("utf-8")).hexdigest()


def _stable_int(seed: str, digits: int) -> int:
    return int(hashlib.md5(seed.encode("utf-8")).hexdigest(), 16) % (10 ** digits)


# ---------------------------------------------------------------------------
# log builder
# ---------------------------------------------------------------------------
class LogBuilder:
    """Produces job logs in the exact shape of GitHub's plain-text logs."""

    def __init__(self, start: Optional[datetime] = None, runner_image: str = "ubuntu-24.04"):
        self.t = start or T0
        self.out: List[str] = []
        self.runner_image = runner_image
        self._setup()

    def _ts(self) -> str:
        self.t += timedelta(milliseconds=137)
        return self.t.strftime("%Y-%m-%dT%H:%M:%S.") + "{:07d}Z".format(self.t.microsecond * 10)

    def line(self, text: str) -> "LogBuilder":
        self.out.append(self._ts() + " " + text)
        return self

    def _setup(self) -> None:
        self.line("Current runner version: '2.337.0'")
        self.line("##[group]Runner Image Provisioner")
        self.line("Hosted Compute Agent")
        self.line("##[endgroup]")
        self.line("##[group]Operating System")
        self.line("Ubuntu")
        self.line("24.04.3")
        self.line("LTS")
        self.line("##[endgroup]")
        self.line("##[group]Runner Image")
        self.line("Image: {}".format(self.runner_image))
        self.line("##[endgroup]")
        self.line("##[group]GITHUB_TOKEN Permissions")
        self.line("Contents: read")
        self.line("Metadata: read")
        self.line("##[endgroup]")
        self.line("Secret source: Actions")
        self.line("Prepare workflow directory")
        self.line("Prepare all required actions")

    def uses(self, action: str, with_: Optional[Dict[str, Any]] = None, output: Optional[List[str]] = None) -> "LogBuilder":
        self.line("##[group]Run " + action)
        if with_:
            self.line("with:")
            for k, v in with_.items():
                self.line("  {}: {}".format(k, v))
        self.line("##[endgroup]")
        for o in output or []:
            self.line(o)
        return self

    def run(self, script: str, output: Optional[List[str]] = None, env: Optional[Dict[str, Any]] = None,
            shell: str = "/usr/bin/bash -e {0}", title: Optional[str] = None) -> "LogBuilder":
        first = script.strip().split("\n")[0]
        self.line("##[group]Run " + (title or first))
        for l in script.strip().split("\n"):
            self.line("\x1b[36;1m" + l + "\x1b[0m")
        self.line("shell: " + shell)
        if env:
            self.line("env:")
            for k, v in env.items():
                self.line("  {}: {}".format(k, v))
        self.line("##[endgroup]")
        for o in output or []:
            self.line(o)
        return self

    def error(self, message: str) -> "LogBuilder":
        return self.line("##[error]" + message)

    def exit_code(self, code: int) -> "LogBuilder":
        return self.error("Process completed with exit code {}.".format(code))

    def text(self) -> str:
        return "\n".join(self.out + [self._ts() + " Cleaning up orphan processes"]) + "\n"


# ---------------------------------------------------------------------------
# world model
# ---------------------------------------------------------------------------
class FakeRepo:
    def __init__(self, world: "FakeWorld", owner: str, name: str, default_branch: str = "main", private: bool = False):
        self.world = world
        self.owner = owner
        self.name = name
        self.default_branch = default_branch
        self.private = private
        self.id = _stable_int("{}/{}".format(owner, name), 9)
        self.trees: Dict[str, Dict[str, str]] = {}
        self.commit_meta: Dict[str, Dict[str, Any]] = {}
        self.branches: Dict[str, str] = {}
        self.tags: Dict[str, str] = {}
        self.workflows: Dict[str, Dict[str, Any]] = {}
        self.runs: List[Dict[str, Any]] = []
        self.jobs: Dict[int, List[Dict[str, Any]]] = {}
        self.logs: Dict[int, str] = {}
        self.artifacts: Dict[int, List[Dict[str, Any]]] = {}
        self.artifact_blobs: Dict[int, bytes] = {}
        self.caches: List[Dict[str, Any]] = []
        self.secrets: List[str] = []
        self.variables: Dict[str, str] = {}
        self.environments: Dict[str, Dict[str, Any]] = {}
        self.env_secrets: Dict[str, List[str]] = {}
        self.env_vars: Dict[str, Dict[str, str]] = {}
        self.deployments: List[Dict[str, Any]] = []
        self.releases: List[Dict[str, Any]] = []
        self.attestations: Dict[str, List[Dict[str, Any]]] = {}
        self.pulls: List[Dict[str, Any]] = []
        self.reviews: Dict[int, List[Dict[str, Any]]] = {}
        self.pull_files: Dict[int, List[Dict[str, Any]]] = {}
        self.issues: List[Dict[str, Any]] = []
        self.comments: Dict[int, List[Dict[str, Any]]] = {}
        self.reactions: Dict[int, List[Dict[str, Any]]] = {}
        self.issue_events: Dict[int, List[Dict[str, Any]]] = {}
        self.labels: List[Dict[str, Any]] = []
        self.rulesets: List[Dict[str, Any]] = []
        self.activities: List[Dict[str, Any]] = []
        self._clock = T0
        self._run_number: Dict[str, int] = {}

    # -- time ----------------------------------------------------------------
    def tick(self, minutes: float = 1.0) -> datetime:
        self._clock += timedelta(minutes=minutes)
        return self._clock

    @property
    def full_name(self) -> str:
        return "{}/{}".format(self.owner, self.name)

    # -- git -----------------------------------------------------------------
    def commit(self, files: Dict[str, Optional[str]], message: str = "update", branch: Optional[str] = None,
               parent: Optional[str] = None, record_push: bool = True) -> str:
        """Commit ``files`` on ``branch``. Each call is also recorded as one push (see ``record_push``);
        pass record_push=False for all but the last commit of a multi-commit push and call push()."""
        branch = branch or self.default_branch
        before = self.branches.get(branch)
        if parent is None:
            parent = before
        tree = dict(self.trees.get(parent, {})) if parent else {}
        changed = []
        for path, content in files.items():
            if content is None:
                if path in tree:
                    del tree[path]
                    changed.append((path, "removed"))
            else:
                status = "modified" if path in tree else "added"
                if tree.get(path) != content:
                    changed.append((path, status))
                tree[path] = content
        when = self.tick(2)
        sha = fake_sha("{}|{}|{}|{}".format(self.full_name, parent, message, iso(when)))
        self.trees[sha] = tree
        self.commit_meta[sha] = {
            "message": message,
            "date": iso(when),
            "parents": [parent] if parent else [],
            "files": [{"filename": p, "status": s} for p, s in changed],
        }
        self.branches[branch] = sha
        if record_push:
            self.push(branch, before, sha)
        return sha

    def push(self, branch: str, before: Optional[str], after: str, kind: Optional[str] = None) -> None:
        """Record a push of ``branch`` from ``before`` to ``after`` in the repository activity list."""
        self.activities.append({
            "id": 22000000000 + len(self.activities),
            "node_id": "RA_" + str(len(self.activities)),
            "before": before or "0" * 40,
            "after": after,
            "ref": branch if branch.startswith("refs/") else "refs/heads/" + branch,
            "timestamp": iso(self._clock),
            "activity_type": kind or ("push" if before else "branch_creation"),
            "actor": {"login": "learner"},
        })

    def branch_from(self, new_branch: str, source: Optional[str] = None) -> str:
        sha = self.branches[source or self.default_branch]
        self.branches[new_branch] = sha
        self.push(new_branch, None, sha, kind="branch_creation")
        return sha

    def tag(self, name: str, sha: Optional[str] = None) -> str:
        sha = sha or self.branches[self.default_branch]
        self.tags[name] = sha
        self.push("refs/tags/" + name, None, sha, kind="branch_creation")
        return sha

    def resolve(self, ref: Optional[str]) -> Optional[str]:
        if ref is None:
            return self.branches.get(self.default_branch)
        if ref in self.branches:
            return self.branches[ref]
        if ref in self.tags:
            return self.tags[ref]
        if ref.startswith("refs/heads/") and ref[11:] in self.branches:
            return self.branches[ref[11:]]
        if ref.startswith("refs/tags/") and ref[10:] in self.tags:
            return self.tags[ref[10:]]
        if ref in self.trees:
            return ref
        for sha in self.trees:
            if sha.startswith(ref) and len(ref) >= 7:
                return sha
        return None

    # -- actions -------------------------------------------------------------
    def workflow(self, path: str, name: Optional[str] = None) -> Dict[str, Any]:
        if path not in self.workflows:
            wid = 300000000 + len(self.workflows) * 1000 + _stable_int(path, 3)
            self.workflows[path] = {
                "id": wid,
                "node_id": "W_" + str(wid),
                "name": name or path,
                "path": path,
                "state": "active",
                "created_at": iso(T0),
                "updated_at": iso(T0),
                "url": "https://api.github.com/repos/{}/actions/workflows/{}".format(self.full_name, wid),
                "html_url": "https://github.com/{}/blob/{}/{}".format(self.full_name, self.default_branch, path),
                "badge_url": "https://github.com/{}/workflows/x/badge.svg".format(self.full_name),
            }
        elif name:
            self.workflows[path]["name"] = name
        return self.workflows[path]

    def add_run(self, workflow_path: str, event: str, sha: str, conclusion: Optional[str] = "success",
                branch: Optional[str] = None, display_title: Optional[str] = None, workflow_name: Optional[str] = None,
                status: str = "completed", pull_requests: Optional[List[Dict[str, Any]]] = None,
                actor: str = "learner", triggering_actor: Optional[str] = None, duration_s: int = 60,
                run_attempt: int = 1, referenced_workflows: Optional[List[Dict[str, Any]]] = None,
                head_repository: Optional[str] = None) -> Dict[str, Any]:
        wf = self.workflow(workflow_path, workflow_name)
        started = self.tick(3)
        number = self._run_number.get(workflow_path, 0) + 1
        self._run_number[workflow_path] = number
        run_id = 37000000000 + len(self.world.all_runs()) * 7919 + 17
        meta = self.commit_meta.get(sha, {"message": "commit", "date": iso(started)})
        if branch is None:
            branch = next((b for b, s in self.branches.items() if s == sha), self.default_branch)
        title = display_title if display_title is not None else (
            wf["name"] if event in ("workflow_dispatch", "schedule") else meta["message"].split("\n")[0])
        run = {
            "id": run_id,
            "name": display_title if display_title is not None else wf["name"],
            "node_id": "WFR_" + str(run_id),
            "head_branch": branch,
            "head_sha": sha,
            "path": workflow_path,
            "display_title": title,
            "run_number": number,
            "event": event,
            "status": status,
            "conclusion": conclusion if status == "completed" else None,
            "workflow_id": wf["id"],
            "check_suite_id": run_id + 1,
            "url": "https://api.github.com/repos/{}/actions/runs/{}".format(self.full_name, run_id),
            "html_url": "https://github.com/{}/actions/runs/{}".format(self.full_name, run_id),
            "pull_requests": pull_requests or [],
            "created_at": iso(started),
            "updated_at": iso(started + timedelta(seconds=duration_s)),
            "actor": {"login": actor, "type": "Bot" if actor.endswith("[bot]") else "User"},
            "triggering_actor": {"login": triggering_actor or actor,
                                 "type": "Bot" if (triggering_actor or actor).endswith("[bot]") else "User"},
            "run_attempt": run_attempt,
            "referenced_workflows": referenced_workflows or [],
            "run_started_at": iso(started),
            "jobs_url": "https://api.github.com/repos/{}/actions/runs/{}/jobs".format(self.full_name, run_id),
            "logs_url": "https://api.github.com/repos/{}/actions/runs/{}/logs".format(self.full_name, run_id),
            "artifacts_url": "https://api.github.com/repos/{}/actions/runs/{}/artifacts".format(self.full_name, run_id),
            "workflow_url": wf["url"],
            "head_commit": {"id": sha, "tree_id": fake_sha("tree" + sha), "message": meta["message"],
                            "timestamp": meta.get("date"),
                            "author": {"name": actor, "email": actor + "@users.noreply.github.com"},
                            "committer": {"name": "GitHub", "email": "noreply@github.com"}},
            "repository": {"id": self.id, "full_name": self.full_name, "name": self.name},
            "head_repository": {"id": self.id, "full_name": head_repository or self.full_name},
        }
        self.runs.append(run)
        self.jobs[run_id] = []
        self.artifacts[run_id] = []
        return run

    def add_job(self, run: Dict[str, Any], name: str, conclusion: Optional[str] = "success",
                steps: Optional[List[Tuple[str, Optional[str]]]] = None, log: Optional[str] = None,
                labels: Optional[List[str]] = None, duration_s: int = 30, runner_name: Optional[str] = None,
                started_offset_s: int = 5) -> Dict[str, Any]:
        run_id = run["id"]
        job_id = run_id * 10 + len(self.jobs[run_id]) + 1
        started = datetime.strptime(run["run_started_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        started += timedelta(seconds=started_offset_s)
        completed = started + timedelta(seconds=duration_s)
        step_objs = []
        if conclusion != "skipped":
            all_steps = [("Set up job", "success")] + list(steps or []) + [("Complete job", "success")]
            t = started
            for i, (sname, sconc) in enumerate(all_steps, 1):
                t2 = t + timedelta(seconds=max(1, duration_s // max(1, len(all_steps))))
                step_objs.append({"name": sname, "status": "completed", "conclusion": sconc, "number": i,
                                  "started_at": iso(t), "completed_at": iso(t2)})
                t = t2
        job = {
            "id": job_id,
            "run_id": run_id,
            "workflow_name": run["name"],
            "head_branch": run["head_branch"],
            "run_url": run["url"],
            "run_attempt": run["run_attempt"],
            "node_id": "CR_" + str(job_id),
            "head_sha": run["head_sha"],
            "url": "https://api.github.com/repos/{}/actions/jobs/{}".format(self.full_name, job_id),
            "html_url": "https://github.com/{}/actions/runs/{}/job/{}".format(self.full_name, run_id, job_id),
            "status": "completed",
            "conclusion": conclusion,
            "created_at": iso(started - timedelta(seconds=2)),
            "started_at": iso(started),
            "completed_at": iso(completed if conclusion != "skipped" else started),
            "name": name,
            "steps": step_objs,
            "check_run_url": "https://api.github.com/repos/{}/check-runs/{}".format(self.full_name, job_id),
            "labels": labels or ["ubuntu-latest"],
            "runner_id": None if conclusion == "skipped" else 1000000000 + job_id % 1000,
            "runner_name": None if conclusion == "skipped" else (runner_name or "GitHub Actions {}".format(1000000000 + job_id % 1000)),
            "runner_group_id": None if conclusion == "skipped" else 0,
            "runner_group_name": None if conclusion == "skipped" else "GitHub Actions",
        }
        self.jobs[run_id].append(job)
        if log is not None:
            self.logs[job_id] = log
        return job

    def add_artifact(self, run: Dict[str, Any], name: str, files: Dict[str, bytes], expired: bool = False,
                     retention_days: int = 90, zipped: bool = True) -> Dict[str, Any]:
        art_id = 11000000000 + sum(len(v) for v in self.artifacts.values()) * 31 + len(self.world.all_runs())
        if zipped:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                for p, data in files.items():
                    zf.writestr(p, data)
            blob = buf.getvalue()
        else:
            blob = list(files.values())[0]
        created = datetime.strptime(run["updated_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        art = {
            "id": art_id,
            "node_id": "MDg6QXJ0aWZhY3Q" + str(art_id),
            "name": name,
            "size_in_bytes": len(blob),
            "url": "https://api.github.com/repos/{}/actions/artifacts/{}".format(self.full_name, art_id),
            "archive_download_url": "https://api.github.com/repos/{}/actions/artifacts/{}/zip".format(self.full_name, art_id),
            "expired": expired,
            "digest": "sha256:" + hashlib.sha256(blob).hexdigest(),
            "created_at": iso(created),
            "updated_at": iso(created),
            "expires_at": iso(created + timedelta(days=retention_days)),
            "workflow_run": {"id": run["id"], "repository_id": self.id, "head_repository_id": self.id,
                             "head_branch": run["head_branch"], "head_sha": run["head_sha"]},
        }
        self.artifacts[run["id"]].append(art)
        self.artifact_blobs[art_id] = blob
        return art

    def add_cache(self, key: str, ref: str, size: int = 52428800, version: Optional[str] = None,
                  last_accessed: Optional[datetime] = None) -> Dict[str, Any]:
        when = last_accessed or self.tick(1)
        cache = {"id": 1000 + len(self.caches), "ref": ref, "key": key,
                 "version": version or hashlib.sha256(key.encode()).hexdigest(),
                 "last_accessed_at": iso(when), "created_at": iso(when), "size_in_bytes": size}
        self.caches.append(cache)
        return cache

    def add_release(self, tag: str, name: Optional[str] = None, body: str = "", assets: Optional[Dict[str, bytes]] = None,
                    draft: bool = False, prerelease: bool = False, immutable: bool = False) -> Dict[str, Any]:
        rid = 200000 + len(self.releases)
        rel = {"id": rid, "tag_name": tag, "name": name or tag, "body": body, "draft": draft,
               "prerelease": prerelease, "immutable": immutable, "created_at": iso(self.tick(1)),
               "published_at": iso(self._clock), "author": {"login": "github-actions[bot]"},
               "html_url": "https://github.com/{}/releases/tag/{}".format(self.full_name, tag), "assets": []}
        for i, (aname, data) in enumerate((assets or {}).items()):
            rel["assets"].append({"id": rid * 100 + i, "name": aname, "size": len(data),
                                  "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
                                  "content_type": "application/octet-stream", "state": "uploaded",
                                  "browser_download_url": "https://github.com/{}/releases/download/{}/{}".format(
                                      self.full_name, tag, aname)})
        self.releases.append(rel)
        return rel


class FakeWorld:
    def __init__(self, token: str = "github_pat_FAKE_TOKEN_0123456789abcdef0123456789", owner: str = "learner",
                 permissions: Optional[Dict[str, str]] = None):
        self.token = token
        self.owner = owner
        self.repos: Dict[str, FakeRepo] = {}
        self.permissions = permissions  # None = everything readable
        self.accessible: Optional[List[str]] = None  # None = all repos in this world

    def repo(self, name: str = "exercise", owner: Optional[str] = None, default_branch: str = "main",
             private: bool = False) -> FakeRepo:
        owner = owner or self.owner
        key = "{}/{}".format(owner, name).lower()
        if key not in self.repos:
            self.repos[key] = FakeRepo(self, owner, name, default_branch, private)
        return self.repos[key]

    def all_runs(self) -> List[Dict[str, Any]]:
        out = []
        for r in self.repos.values():
            out.extend(r.runs)
        return out

    def submission_text(self, repo: Optional[FakeRepo] = None, branch: Optional[str] = None,
                        extra: Optional[List[FakeRepo]] = None) -> str:
        repo = repo or list(self.repos.values())[0]
        url = "https://github.com/{}".format(repo.full_name)
        if branch:
            url += "/tree/" + branch
        lines = [url, self.token]
        for r in extra or []:
            lines.append("https://github.com/{}".format(r.full_name))
        return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# HTTP-like facade
# ---------------------------------------------------------------------------
_PERMISSION_OF = [
    (r"/actions/secrets", "secrets"),
    (r"/actions/variables", "variables"),
    (r"/environments/[^/]+/secrets", "environments"),
    (r"/environments/[^/]+/variables", "environments"),
    (r"/environments", "environments"),
    (r"/actions/", "actions"),
    (r"/deployments", "deployments"),
    (r"/attestations", "attestations"),
    (r"/pulls", "pull_requests"),
    (r"/issues", "issues"),
    (r"/rulesets", "administration"),
    (r"^/activity", "metadata"),
    (r"/contents|/commits|/compare|/branches|/tags|/releases|/git/", "contents"),
]


class FakeGitHub:
    def __init__(self, world: FakeWorld, token: str):
        self.world = world
        self.token = token
        self.calls = 0

    # same public API as GitHubClient ----------------------------------------
    def get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        status, data = self._route(path, params or {})
        if status >= 400:
            raise GitHubError(status, data.get("message", "error") if isinstance(data, dict) else "error", path)
        return data

    def get_optional(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        status, data = self._route(path, params or {})
        if status == 404:
            return None
        if status >= 400:
            raise GitHubError(status, data.get("message", "error") if isinstance(data, dict) else "error", path)
        return data

    def download(self, path: str) -> bytes:
        status, data = self._route(path, {})
        if status >= 400:
            raise GitHubError(status, data.get("message", "error") if isinstance(data, dict) else "error", path)
        if isinstance(data, bytes):
            return data
        if isinstance(data, str):
            return data.encode("utf-8")
        return json.dumps(data).encode("utf-8")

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

    # routing -----------------------------------------------------------------
    def _route(self, path: str, params: Dict[str, Any]) -> Tuple[int, Any]:
        self.calls += 1
        if path.startswith("https://api.github.com"):
            path = path[len("https://api.github.com"):]
        if self.token != self.world.token:
            return 401, {"message": "Bad credentials"}
        m = re.match(r"^/repos/([^/]+)/([^/]+)(/.*)?$", path)
        if not m:
            return 404, {"message": "Not Found"}
        key = "{}/{}".format(m.group(1), m.group(2)).lower()
        repo = self.world.repos.get(key)
        if repo is None or (self.world.accessible is not None and key not in [a.lower() for a in self.world.accessible]):
            return 404, {"message": "Not Found"}
        rest = m.group(3) or ""
        perms = self.world.permissions
        if perms is not None and rest:
            for pattern, perm in _PERMISSION_OF:
                if re.search(pattern, rest):
                    if perms.get(perm) not in ("read", "write"):
                        return 403, {"message": "Resource not accessible by personal access token"}
                    break
        return self._route_repo(repo, rest, params)

    def _page(self, items: List[Any], params: Dict[str, Any]) -> List[Any]:
        per_page = int(params.get("per_page", 30))
        page = int(params.get("page", 1))
        return items[(page - 1) * per_page: page * per_page]

    def _route_repo(self, repo: FakeRepo, rest: str, params: Dict[str, Any]) -> Tuple[int, Any]:
        if rest in ("", "/"):
            return 200, {"id": repo.id, "name": repo.name, "full_name": repo.full_name, "private": repo.private,
                         "default_branch": repo.default_branch, "owner": {"login": repo.owner},
                         "html_url": "https://github.com/" + repo.full_name,
                         "visibility": "private" if repo.private else "public"}

        if rest == "/branches":
            items = [{"name": b, "commit": {"sha": s}, "protected": False} for b, s in sorted(repo.branches.items())]
            return 200, self._page(items, params)
        m = re.match(r"^/branches/(.+)$", rest)
        if m:
            name = unquote(m.group(1))
            if name not in repo.branches:
                return 404, {"message": "Branch not found"}
            sha = repo.branches[name]
            return 200, {"name": name, "commit": {"sha": sha, "commit": {"message": repo.commit_meta[sha]["message"]}},
                         "protected": False}
        if rest == "/tags":
            items = [{"name": t, "commit": {"sha": s}} for t, s in sorted(repo.tags.items(), reverse=True)]
            return 200, self._page(items, params)

        if rest == "/activity":
            items = list(reversed(repo.activities))
            ref = params.get("ref")
            if ref:
                full = ref if str(ref).startswith("refs/") else "refs/heads/" + str(ref)
                items = [a for a in items if a["ref"] == full]
            if params.get("activity_type"):
                items = [a for a in items if a["activity_type"] == params["activity_type"]]
            return 200, self._page(items, params)
        m = re.match(r"^/compare/(.+)\.\.\.(.+)$", rest)
        if m:
            base, head = repo.resolve(unquote(m.group(1))), repo.resolve(unquote(m.group(2)))
            if base is None or head is None:
                return 404, {"message": "Not Found"}
            old_tree, new_tree = repo.trees.get(base, {}), repo.trees.get(head, {})
            files = []
            for path in sorted(set(old_tree) | set(new_tree)):
                if path not in new_tree:
                    files.append({"filename": path, "status": "removed"})
                elif path not in old_tree:
                    files.append({"filename": path, "status": "added"})
                elif old_tree[path] != new_tree[path]:
                    files.append({"filename": path, "status": "modified"})
            return 200, {"status": "ahead", "files": files, "base_commit": {"sha": base},
                         "merge_base_commit": {"sha": base}, "commits": []}

        if rest == "/commits":
            sha = repo.resolve(params.get("sha"))
            if sha is None:
                return 404, {"message": "No commit found"}
            chain = []
            cur: Optional[str] = sha
            while cur:
                meta = repo.commit_meta[cur]
                if not params.get("path") or any(f["filename"] == params["path"] for f in meta["files"]):
                    chain.append({"sha": cur, "commit": {"message": meta["message"], "author": {"date": meta["date"]},
                                                         "committer": {"date": meta["date"]}},
                                  "parents": [{"sha": p} for p in meta["parents"]]})
                cur = meta["parents"][0] if meta["parents"] else None
            return 200, self._page(chain, params)
        m = re.match(r"^/commits/([^/]+)$", rest)
        if m:
            sha = repo.resolve(unquote(m.group(1)))
            if sha is None:
                return 404, {"message": "No commit found"}
            meta = repo.commit_meta[sha]
            return 200, {"sha": sha, "commit": {"message": meta["message"], "author": {"date": meta["date"]}},
                         "parents": [{"sha": p} for p in meta["parents"]], "files": meta["files"]}

        m = re.match(r"^/contents/(.*)$", rest)
        if m:
            path = unquote(m.group(1)).strip("/")
            sha = repo.resolve(params.get("ref"))
            if sha is None:
                return 404, {"message": "No commit found for the ref"}
            tree = repo.trees.get(sha, {})
            if path in tree:
                content = tree[path].encode("utf-8")
                return 200, {"type": "file", "name": path.rsplit("/", 1)[-1], "path": path, "encoding": "base64",
                             "size": len(content), "sha": hashlib.sha1(content).hexdigest(),
                             "content": base64.b64encode(content).decode("ascii")}
            prefix = path + "/" if path else ""
            children = sorted({p[len(prefix):].split("/")[0] for p in tree if p.startswith(prefix)})
            if children:
                items = []
                for c in children:
                    full = prefix + c
                    items.append({"name": c, "path": full, "type": "file" if full in tree else "dir"})
                return 200, items
            return 404, {"message": "Not Found"}

        if rest == "/actions/workflows":
            items = list(repo.workflows.values())
            return 200, {"total_count": len(items), "workflows": self._page(items, params)}
        m = re.match(r"^/actions/workflows/([^/]+)/runs$", rest)
        if m:
            ident = unquote(m.group(1))
            wf = None
            for p, w in repo.workflows.items():
                if str(w["id"]) == ident or p.rsplit("/", 1)[-1] == ident:
                    wf = w
            if wf is None:
                return 404, {"message": "Not Found"}
            runs = [r for r in repo.runs if r["workflow_id"] == wf["id"]]
            runs = self._filter_runs(runs, params)
            return 200, {"total_count": len(runs), "workflow_runs": self._page(runs, params)}
        if rest == "/actions/runs":
            runs = self._filter_runs(list(repo.runs), params)
            return 200, {"total_count": len(runs), "workflow_runs": self._page(runs, params)}
        m = re.match(r"^/actions/runs/(\d+)$", rest)
        if m:
            run = next((r for r in repo.runs if r["id"] == int(m.group(1))), None)
            return (200, run) if run else (404, {"message": "Not Found"})
        m = re.match(r"^/actions/runs/(\d+)/jobs$", rest)
        if m:
            jobs = repo.jobs.get(int(m.group(1)))
            if jobs is None:
                return 404, {"message": "Not Found"}
            return 200, {"total_count": len(jobs), "jobs": self._page(jobs, params)}
        m = re.match(r"^/actions/runs/(\d+)/artifacts$", rest)
        if m:
            arts = repo.artifacts.get(int(m.group(1)), [])
            return 200, {"total_count": len(arts), "artifacts": self._page(arts, params)}
        m = re.match(r"^/actions/jobs/(\d+)/logs$", rest)
        if m:
            jid = int(m.group(1))
            if jid not in repo.logs:
                return 404, {"message": "Not Found"}
            return 200, repo.logs[jid]
        m = re.match(r"^/actions/artifacts/(\d+)/zip$", rest)
        if m:
            aid = int(m.group(1))
            if aid not in repo.artifact_blobs:
                return 404, {"message": "Not Found"}
            for arts in repo.artifacts.values():
                for a in arts:
                    if a["id"] == aid and a.get("expired"):
                        return 410, {"message": "Artifact has expired"}
            return 200, repo.artifact_blobs[aid]
        if rest == "/actions/caches":
            caches = [c for c in repo.caches
                      if (not params.get("key") or c["key"].startswith(params["key"]))
                      and (not params.get("ref") or c["ref"] == params["ref"])]
            return 200, {"total_count": len(caches), "actions_caches": self._page(caches, params)}
        if rest == "/actions/secrets":
            items = [{"name": n, "created_at": iso(T0), "updated_at": iso(T0)} for n in repo.secrets]
            return 200, {"total_count": len(items), "secrets": self._page(items, params)}
        if rest == "/actions/variables":
            items = [{"name": k, "value": v} for k, v in repo.variables.items()]
            return 200, {"total_count": len(items), "variables": self._page(items, params)}

        if rest == "/environments":
            items = list(repo.environments.values())
            return 200, {"total_count": len(items), "environments": self._page(items, params)}
        m = re.match(r"^/environments/([^/]+)$", rest)
        if m:
            env = repo.environments.get(unquote(m.group(1)))
            return (200, env) if env else (404, {"message": "Not Found"})
        m = re.match(r"^/environments/([^/]+)/secrets$", rest)
        if m:
            names = repo.env_secrets.get(unquote(m.group(1)), [])
            items = [{"name": n} for n in names]
            return 200, {"total_count": len(items), "secrets": self._page(items, params)}
        m = re.match(r"^/environments/([^/]+)/variables$", rest)
        if m:
            vs = repo.env_vars.get(unquote(m.group(1)), {})
            items = [{"name": k, "value": v} for k, v in vs.items()]
            return 200, {"total_count": len(items), "variables": self._page(items, params)}
        if rest == "/deployments":
            items = [d for d in repo.deployments if not params.get("environment") or d["environment"] == params["environment"]]
            return 200, self._page(items, params)

        if rest == "/releases":
            return 200, self._page(list(reversed(repo.releases)), params)
        m = re.match(r"^/releases/tags/(.+)$", rest)
        if m:
            rel = next((r for r in repo.releases if r["tag_name"] == unquote(m.group(1))), None)
            return (200, rel) if rel else (404, {"message": "Not Found"})
        m = re.match(r"^/attestations/(.+)$", rest)
        if m:
            items = repo.attestations.get(unquote(m.group(1)), [])
            return (200, {"attestations": items}) if items else (404, {"message": "Not Found"})

        if rest == "/pulls":
            state = params.get("state", "open")
            items = [p for p in repo.pulls if state == "all" or p["state"] == state]
            return 200, self._page(items, params)
        m = re.match(r"^/pulls/(\d+)$", rest)
        if m:
            pr = next((p for p in repo.pulls if p["number"] == int(m.group(1))), None)
            return (200, pr) if pr else (404, {"message": "Not Found"})
        m = re.match(r"^/pulls/(\d+)/reviews$", rest)
        if m:
            return 200, self._page(repo.reviews.get(int(m.group(1)), []), params)
        m = re.match(r"^/pulls/(\d+)/files$", rest)
        if m:
            return 200, self._page(repo.pull_files.get(int(m.group(1)), []), params)
        if rest == "/issues":
            state = params.get("state", "open")
            items = [i for i in repo.issues if state == "all" or i["state"] == state]
            return 200, self._page(items, params)
        m = re.match(r"^/issues/(\d+)$", rest)
        if m:
            it = next((i for i in repo.issues if i["number"] == int(m.group(1))), None)
            return (200, it) if it else (404, {"message": "Not Found"})
        m = re.match(r"^/issues/(\d+)/comments$", rest)
        if m:
            return 200, self._page(repo.comments.get(int(m.group(1)), []), params)
        m = re.match(r"^/issues/(\d+)/events$", rest)
        if m:
            return 200, self._page(repo.issue_events.get(int(m.group(1)), []), params)
        m = re.match(r"^/issues/comments/(\d+)/reactions$", rest)
        if m:
            return 200, self._page(repo.reactions.get(int(m.group(1)), []), params)
        if rest == "/labels":
            return 200, self._page(repo.labels, params)
        if rest == "/rulesets":
            return 200, self._page(repo.rulesets, params)
        return 404, {"message": "Not Found"}

    @staticmethod
    def _filter_runs(runs: List[Dict[str, Any]], params: Dict[str, Any]) -> List[Dict[str, Any]]:
        out = []
        for r in runs:
            if params.get("branch") and r["head_branch"] != params["branch"]:
                continue
            if params.get("event") and r["event"] != params["event"]:
                continue
            if params.get("head_sha") and r["head_sha"] != params["head_sha"]:
                continue
            st = params.get("status")
            if st and st not in (r["status"], r.get("conclusion")):
                continue
            out.append(r)
        out.sort(key=lambda r: r["created_at"], reverse=True)
        return out


def load_fake_client(spec: str, token: str) -> FakeGitHub:
    path, _, world_name = spec.rpartition(":")
    if not path:
        path, world_name = spec, "solution"
    module_spec = importlib.util.spec_from_file_location("ghjudge_fixtures", path)
    if module_spec is None or module_spec.loader is None:
        raise RuntimeError("cannot load fixtures from {}".format(path))
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)  # type: ignore[attr-defined]
    worlds = getattr(module, "WORLDS")
    world = worlds[world_name]()
    return FakeGitHub(world, token)
