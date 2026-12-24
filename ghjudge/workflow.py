"""Load and inspect GitHub Actions workflow / action YAML files.

GitHub parses workflows with YAML 1.2 rules, so ``on``, ``off``, ``yes`` and
``no`` stay strings. PyYAML follows YAML 1.1 and would turn the ``on:`` key
into ``True``; the loader below restores the GitHub behaviour.
"""

from __future__ import annotations

import itertools
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

import yaml


class GitHubYamlLoader(yaml.SafeLoader):
    """SafeLoader with YAML 1.2 booleans (only true/false)."""


GitHubYamlLoader.yaml_implicit_resolvers = {
    key: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:bool"]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
GitHubYamlLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"),
)


class WorkflowError(Exception):
    pass


def load_yaml_text(text: str) -> Any:
    try:
        return yaml.load(text, Loader=GitHubYamlLoader)
    except yaml.YAMLError as exc:
        raise WorkflowError(str(exc))


def load_workflow_text(text: str, path: str = "") -> "Workflow":
    data = load_yaml_text(text)
    if not isinstance(data, dict):
        raise WorkflowError("workflow root is not a mapping")
    return Workflow(data, text=text, path=path)


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


ACTION_REF_RE = re.compile(r"^(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?P<subpath>/[^@]*)?@(?P<ref>.+)$")
FULL_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


class ActionRef:
    """A parsed ``uses:`` value."""

    def __init__(self, raw: str):
        self.raw = raw.strip()
        self.kind = "remote"
        self.repo = ""
        self.subpath = ""
        self.ref = ""
        if self.raw.startswith(("./", "$/")):
            # "$/" is the self-repository form (GitHub, July 2026): the same repository at the running commit.
            self.kind = "local"
            self.repo = self.raw
        elif self.raw.startswith("docker://"):
            self.kind = "docker"
            self.repo = self.raw[len("docker://"):]
        else:
            m = ACTION_REF_RE.match(self.raw)
            if m:
                self.repo = m.group("repo").lower()
                self.subpath = (m.group("subpath") or "").strip("/")
                self.ref = m.group("ref")
            else:
                self.kind = "unknown"
                self.repo = self.raw.lower()

    @property
    def name(self) -> str:
        """owner/repo[/subpath] in lower case."""
        return self.repo + ("/" + self.subpath.lower() if self.subpath else "")

    @property
    def pinned_to_sha(self) -> bool:
        return bool(FULL_SHA_RE.match(self.ref))

    def major_version(self) -> Optional[int]:
        m = re.match(r"^v?(\d+)", self.ref)
        return int(m.group(1)) if m else None

    def __repr__(self) -> str:
        return "ActionRef({!r})".format(self.raw)


class Workflow:
    """Read-only helpers over a parsed workflow mapping."""

    def __init__(self, data: Dict[str, Any], text: str = "", path: str = ""):
        self.data = data
        self.text = text
        self.path = path

    # -- top level -----------------------------------------------------------
    @property
    def name(self) -> Optional[str]:
        return self.data.get("name")

    @property
    def run_name(self) -> Optional[str]:
        return self.data.get("run-name")

    @property
    def on(self) -> Dict[str, Dict[str, Any]]:
        raw = self.data.get("on")
        if raw is None and True in self.data:  # defensive: a YAML 1.1 parse
            raw = self.data.get(True)
        result: Dict[str, Dict[str, Any]] = {}
        if isinstance(raw, str):
            result[raw] = {}
        elif isinstance(raw, list):
            for event in raw:
                result[str(event)] = {}
        elif isinstance(raw, dict):
            for event, cfg in raw.items():
                result[str(event)] = cfg if isinstance(cfg, dict) else ({} if cfg is None else {"_value": cfg})
        return result

    def triggers(self) -> List[str]:
        return list(self.on.keys())

    def trigger(self, event: str) -> Optional[Dict[str, Any]]:
        return self.on.get(event)

    def filter_list(self, event: str, key: str) -> Optional[List[str]]:
        cfg = self.trigger(event)
        if cfg is None or key not in cfg:
            return None
        return [str(v) for v in _as_list(cfg.get(key))]

    def activity_types(self, event: str) -> Optional[List[str]]:
        cfg = self.trigger(event)
        if cfg is None or "types" not in cfg:
            return None
        return [str(v) for v in _as_list(cfg.get("types"))]

    def schedules(self) -> List[str]:
        cfg = self.on.get("schedule")
        crons: List[str] = []
        if cfg is None:
            return crons
        entries = cfg.get("_value") if "_value" in cfg else cfg
        for entry in _as_list(entries):
            if isinstance(entry, dict) and entry.get("cron"):
                crons.append(str(entry["cron"]))
        return crons

    def schedule_entries(self) -> List[Tuple[str, Optional[str]]]:
        """(cron, timezone) pairs of on.schedule; timezone is None for UTC."""
        cfg = self.on.get("schedule")
        result: List[Tuple[str, Optional[str]]] = []
        if cfg is None:
            return result
        entries = cfg.get("_value") if "_value" in cfg else cfg
        for entry in _as_list(entries):
            if isinstance(entry, dict) and entry.get("cron"):
                tz = entry.get("timezone")
                result.append((str(entry["cron"]), None if tz is None else str(tz)))
        return result

    def dispatch_inputs(self, event: str = "workflow_dispatch") -> Dict[str, Dict[str, Any]]:
        cfg = self.trigger(event) or {}
        inputs = cfg.get("inputs") or {}
        return {str(k): (v or {}) for k, v in inputs.items()} if isinstance(inputs, dict) else {}

    @property
    def env(self) -> Dict[str, Any]:
        return self.data.get("env") or {}

    @property
    def defaults(self) -> Dict[str, Any]:
        return self.data.get("defaults") or {}

    @property
    def concurrency(self) -> Any:
        return self.data.get("concurrency")

    @property
    def permissions(self) -> Any:
        return self.data.get("permissions", None)

    def has_key(self, key: str) -> bool:
        return key in self.data

    # -- jobs ----------------------------------------------------------------
    @property
    def jobs(self) -> Dict[str, Dict[str, Any]]:
        jobs = self.data.get("jobs") or {}
        return {str(k): (v or {}) for k, v in jobs.items()} if isinstance(jobs, dict) else {}

    def job(self, job_id: str) -> Optional[Dict[str, Any]]:
        return self.jobs.get(job_id)

    def job_ids(self) -> List[str]:
        return list(self.jobs.keys())

    def needs(self, job_id: str) -> List[str]:
        job = self.job(job_id) or {}
        return [str(n) for n in _as_list(job.get("needs"))]

    def all_dependencies(self, job_id: str) -> List[str]:
        seen: List[str] = []
        stack = list(self.needs(job_id))
        while stack:
            n = stack.pop()
            if n in seen:
                continue
            seen.append(n)
            stack.extend(self.needs(n))
        return seen

    def job_if(self, job_id: str) -> Optional[str]:
        job = self.job(job_id) or {}
        value = job.get("if")
        return None if value is None else str(value)

    def job_permissions(self, job_id: str) -> Any:
        job = self.job(job_id) or {}
        return job.get("permissions", None)

    def effective_permissions(self, job_id: str) -> Any:
        """Job permissions if declared, else the workflow-level permissions (None = repository default)."""
        job = self.job(job_id) or {}
        if "permissions" in job:
            return job.get("permissions")
        return self.permissions

    def steps(self, job_id: str) -> List[Dict[str, Any]]:
        job = self.job(job_id) or {}
        return [s for s in _as_list(job.get("steps")) if isinstance(s, dict)]

    def all_steps(self) -> Iterable[Tuple[str, int, Dict[str, Any]]]:
        for job_id in self.job_ids():
            for index, step in enumerate(self.steps(job_id)):
                yield job_id, index, step

    def step_by_id(self, job_id: str, step_id: str) -> Optional[Dict[str, Any]]:
        for step in self.steps(job_id):
            if str(step.get("id", "")) == step_id:
                return step
        return None

    def action_refs(self, job_id: Optional[str] = None) -> List[ActionRef]:
        refs: List[ActionRef] = []
        job_ids = [job_id] if job_id else self.job_ids()
        for jid in job_ids:
            for step in self.steps(jid):
                if step.get("uses"):
                    refs.append(ActionRef(str(step["uses"])))
        return refs

    def reusable_workflow_calls(self) -> Dict[str, str]:
        result = {}
        for job_id, job in self.jobs.items():
            if job.get("uses"):
                result[job_id] = str(job["uses"])
        return result

    def uses_action(self, action: str, job_id: Optional[str] = None) -> bool:
        action = action.lower()
        return any(ref.name == action or ref.repo == action for ref in self.action_refs(job_id))

    def steps_using(self, action: str, job_id: Optional[str] = None) -> List[Tuple[str, Dict[str, Any]]]:
        action = action.lower()
        found = []
        job_ids = [job_id] if job_id else self.job_ids()
        for jid in job_ids:
            for step in self.steps(jid):
                uses = step.get("uses")
                if not uses:
                    continue
                ref = ActionRef(str(uses))
                if ref.name == action or ref.repo == action:
                    found.append((jid, step))
        return found

    def run_scripts(self, job_id: Optional[str] = None) -> str:
        parts = []
        job_ids = [job_id] if job_id else self.job_ids()
        for jid in job_ids:
            for step in self.steps(jid):
                if step.get("run") is not None:
                    parts.append(str(step["run"]))
        return "\n".join(parts)

    def runs_on(self, job_id: str) -> Any:
        job = self.job(job_id) or {}
        return job.get("runs-on")

    def strategy(self, job_id: str) -> Dict[str, Any]:
        job = self.job(job_id) or {}
        return job.get("strategy") or {}

    def matrix(self, job_id: str) -> Any:
        return self.strategy(job_id).get("matrix")

    def expand_matrix(self, job_id: str) -> Optional[List[Dict[str, Any]]]:
        """Static expansion of strategy.matrix (None when values come from expressions)."""
        return expand_matrix(self.matrix(job_id))


def _is_expression(value: Any) -> bool:
    return isinstance(value, str) and "${{" in value


def expand_matrix(matrix: Any) -> Optional[List[Dict[str, Any]]]:
    if matrix is None:
        return []
    if _is_expression(matrix) or not isinstance(matrix, dict):
        return None
    base_keys = [k for k in matrix.keys() if k not in ("include", "exclude")]
    values = []
    for key in base_keys:
        vals = matrix[key]
        if _is_expression(vals):
            return None
        values.append(_as_list(vals))
    if base_keys:
        combos = [dict(zip(base_keys, prod)) for prod in itertools.product(*values)]
    else:
        combos = []

    excludes = matrix.get("exclude")
    if _is_expression(excludes):
        return None
    for exc in _as_list(excludes):
        if not isinstance(exc, dict):
            continue
        combos = [c for c in combos if not all(_loose_equal(c.get(k), v) for k, v in exc.items())]

    includes = matrix.get("include")
    if _is_expression(includes):
        return None
    # GitHub merges an include entry into every ORIGINAL combination whose original values it does not
    # overwrite (values added by earlier includes may be overwritten); otherwise it becomes a new
    # combination. Combinations created by includes never receive later include entries.
    original = [dict(c) for c in combos]
    n_original = len(combos)
    for inc in _as_list(includes):
        if not isinstance(inc, dict):
            continue
        added = False
        for idx in range(n_original):
            base = original[idx]
            if all(k not in base or _loose_equal(base[k], v) for k, v in inc.items()):
                combos[idx].update(inc)
                added = True
        if not added:
            combos.append(dict(inc))
    return combos


def _loose_equal(a: Any, b: Any) -> bool:
    if a == b:
        return True
    return str(a).lower() == str(b).lower()


def matrix_label(job_name: str) -> Optional[str]:
    """'test (3.12, sqlite)' -> '3.12, sqlite'."""
    m = re.match(r"^.*\((?P<vals>[^()]*)\)\s*$", job_name)
    return m.group("vals") if m else None


def job_base_name(job_name: str) -> str:
    """'test (3.12, sqlite)' -> 'test'; 'build / compile' stays as is."""
    m = re.match(r"^(?P<base>.*?)\s*\([^()]*\)\s*$", job_name)
    return m.group("base") if m else job_name
