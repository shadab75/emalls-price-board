"""Base TestCase for every GitHub Actions exercise judge.

A judge subclasses ``GitHubActionsJudge`` and writes small, independent tests.
All network access happens through cached helpers, so 25 tests cost roughly
the same API calls as one. Every failure message is Persian and tells the
learner what to look at, without giving the solution away.
"""

from __future__ import annotations

import os
import re
import unittest
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .client import GitHubError, make_client
from .repo import RepoView, norm_path
from .submission import RepoRef, Submission, SubmissionError, load_submission
from .workflow import Workflow, WorkflowError, job_base_name, load_workflow_text, load_yaml_text
from . import logs as logtools

PERMISSION_HINTS = {
    "actions": "Actions",
    "contents": "Contents",
    "environments": "Environments",
    "secrets": "Secrets",
    "variables": "Variables",
    "deployments": "Deployments",
    "attestations": "Attestations",
    "pulls": "Pull requests",
    "issues": "Issues",
    "rulesets": "Administration",
}


def access_error_message(exc: GitHubError, repo: Optional[RepoRef] = None, area: str = "") -> str:
    name = repo.full_name if repo else "مخزن"
    if exc.status == 401:
        return ("توکن داخل submission.txt نامعتبر است یا منقضی شده است. یک توکن fine-grained تازه بسازید "
                "و دوباره ارسال کنید.")
    if exc.status in (403, 429) and exc.rate_limited:
        return "سقف درخواست‌های GitHub برای این توکن پر شده است. چند دقیقهٔ دیگر دوباره ارسال کنید."
    if exc.status == 403:
        perm = PERMISSION_HINTS.get(area, area or "موردنیاز")
        return ("توکن به بخش «{}» مخزن {} دسترسی ندارد. در تنظیمات توکن، دسترسی Read-only به {} "
                "را فعال کنید.").format(perm, name, perm)
    if exc.status == 404:
        return ("مخزن {} پیدا نشد یا توکن به آن دسترسی ندارد. نشانی مخزن و بخش Repository access توکن را "
                "بررسی کنید.").format(name)
    if exc.status == 0:
        return "ارتباط با GitHub برقرار نشد. چند دقیقهٔ دیگر دوباره ارسال کنید. ({})".format(exc.message[:120])
    return "پاسخ غیرمنتظره از GitHub ({}): {}".format(exc.status, exc.message[:160])


def _area_of(path: str) -> str:
    for marker, area in (("/actions/secrets", "secrets"), ("/actions/variables", "variables"),
                         ("/environments", "environments"), ("/actions/", "actions"),
                         ("/deployments", "deployments"), ("/attestations", "attestations"),
                         ("/pulls", "pulls"), ("/issues", "issues"), ("/rulesets", "rulesets")):
        if marker in path:
            return area
    return "contents"


def _normalized(text: Optional[str]) -> Optional[str]:
    if text is None:
        return None
    return "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").split("\n")).strip()


class GitHubActionsJudge(unittest.TestCase):
    """Subclass and set ``root_file = __file__`` in the judge's test module."""

    root_file: str = ""
    #: Workflow files whose *current* version must have produced the runs we judge.
    tracked_workflows: Sequence[str] = ()

    submission: Optional[Submission] = None
    setup_error: Optional[str] = None
    repos: List[RepoView] = []
    repo: Optional[RepoView] = None

    # -- lifecycle -----------------------------------------------------------
    @classmethod
    def root_dir(cls) -> str:
        if cls.root_file:
            return os.path.dirname(os.path.dirname(os.path.abspath(cls.root_file)))
        return os.getcwd()

    @classmethod
    def setUpClass(cls) -> None:
        cls.setup_error = None
        cls._memo: Dict[Any, Any] = {}
        try:
            cls.submission = load_submission(cls.root_dir())
        except SubmissionError as exc:
            cls.setup_error = str(exc)
            return
        try:
            client = make_client(cls.submission.token, cls.submission.replay, cls.root_dir())
            cls.repos = [RepoView(client, ref) for ref in cls.submission.repos]
            cls.repo = cls.repos[0]
            for view in cls.repos:
                view.info()
        except GitHubError as exc:
            failing = None
            for view in cls.repos:
                if ("info",) not in view._cache:
                    failing = view.ref
                    break
            cls.setup_error = access_error_message(exc, failing or cls.submission.repo)
        except Exception as exc:  # pragma: no cover - defensive
            cls.setup_error = "خطای غیرمنتظره هنگام خواندن مخزن: {}".format(exc)

    def setUp(self) -> None:
        if self.setup_error:
            self.fail(self.setup_error)
        gate = None if os.environ.get("GHJUDGE_NO_GATE") == "1" else self.memo(("core-gate",), self.core_gate)
        if gate:
            self.fail(gate)

    # -- the untouched starter scores 0 ---------------------------------------
    STARTER_MANIFEST = "starter_manifest.json"

    # Tests that check the exercise's real changes (the untouched starter fails all of them). When a judge lists
    # them, the "still works" tests (file exists, actionlint, still green, ...) only count once at least one of
    # these passes, so a cosmetic edit of the starter cannot collect points either.
    PROGRESS_TESTS: Sequence[str] = ()

    def core_gate(self) -> Optional[str]:
        """A Persian message when the submission has not started the exercise yet, else None.

        Every test fails while it returns a message. First the files the exercise is about (listed in
        ``test/starter_manifest.json``, written by ``_tools/judgekit/starter_manifest.py``) are compared with the
        starter: if none of them changed on the submitted branch, nothing the learner did can be graded. Then, if
        the judge lists ``PROGRESS_TESTS``, at least one of them must pass."""
        message = self.starter_gate()
        if message or not self.PROGRESS_TESTS:
            return message
        for name in self.PROGRESS_TESTS:
            try:
                getattr(self, name)()
                return None
            except Exception:  # an AssertionError (not yet done) or an API problem: try the next one
                continue
        return ("فایل‌های تمرین تغییر کرده‌اند، اما هنوز هیچ‌کدام از خواسته‌های اصلی تمرین انجام نشده است. "
                "بخش‌هایی مثل «فایل وجود دارد» یا «اجرا سبز است» فقط وقتی نمره می‌گیرند که دست‌کم یکی از "
                "تغییرهای اصلی را انجام داده باشید.")

    def starter_gate(self) -> Optional[str]:
        path = os.path.join(self.root_dir(), "test", self.STARTER_MANIFEST)
        if not os.path.isfile(path):
            return None  # the learner's local copy of the sample tests has no manifest
        import json

        with open(path, encoding="utf-8") as fh:
            files = json.load(fh).get("files") or {}
        if not files:
            return None
        for name, starter in files.items():
            if _normalized(self.file_text(name)) != _normalized(starter):
                return None
        listed = "، ".join(sorted(files))
        return ("هنوز هیچ‌کدام از فایل‌های اصلی این تمرین ({}) با پروژهٔ اولیه فرقی ندارد. تا وقتی کار اصلی "
                "تمرین را در شاخهٔ ارسالی انجام نداده‌اید، هیچ بخشی از آن نمره نمی‌گیرد.").format(listed)

    # -- generic guards ------------------------------------------------------
    def guard(self, fn: Callable[[], Any], area: str = "", repo: Optional[RepoView] = None) -> Any:
        """Run an API call; turn API errors into a learner-facing failure."""
        try:
            return fn()
        except GitHubError as exc:
            view = repo or self.repo
            self.fail(access_error_message(exc, view.ref if view else None, area or _area_of(exc.url)))

    def memo(self, key: Any, loader: Callable[[], Any]) -> Any:
        store = type(self)._memo
        if key not in store:
            store[key] = loader()
        return store[key]

    def repo_at(self, index: int) -> RepoView:
        if index >= len(self.repos):
            self.fail("این تمرین به {} مخزن نیاز دارد، اما submission.txt فقط {} نشانی مخزن دارد.".format(
                index + 1, len(self.repos)))
        return self.repos[index]

    # -- branches ------------------------------------------------------------
    def target_branch(self, repo: Optional[RepoView] = None) -> str:
        view = repo or self.repo
        assert view is not None
        if view.ref.branch:
            return view.ref.branch
        if view.ref is self.repo.ref and self.submission and self.submission.repo.branch:
            return self.submission.repo.branch

        def pick() -> str:
            if view.branch("main") is not None:
                return "main"
            return view.default_branch

        return self.memo(("target_branch", view.ref.full_name), lambda: self.guard(pick, "contents", view))

    def is_target(self, branch_name: Optional[str], repo: Optional[RepoView] = None) -> bool:
        return branch_name == self.target_branch(repo)

    # -- files ---------------------------------------------------------------
    def file_text(self, path: str, ref: Optional[str] = None, repo: Optional[RepoView] = None) -> Optional[str]:
        view = repo or self.repo
        ref = ref or self.target_branch(view)
        return self.guard(lambda: view.file_text(path, ref), "contents", view)

    def require_file(self, path: str, ref: Optional[str] = None, repo: Optional[RepoView] = None) -> str:
        text = self.file_text(path, ref, repo)
        if text is None:
            view = repo or self.repo
            self.fail("فایل {} در شاخهٔ {} مخزن {} پیدا نشد.".format(
                path, ref or self.target_branch(view), view.ref.full_name))
        return text

    def workflow(self, path: str, ref: Optional[str] = None, repo: Optional[RepoView] = None) -> Workflow:
        text = self.require_file(path, ref, repo)
        try:
            return load_workflow_text(text, path)
        except WorkflowError as exc:
            self.fail("فایل {} یک YAML معتبر نیست؛ آن را با actionlint بررسی کنید. خطا: {}".format(
                path, str(exc).splitlines()[0][:160]))

    def yaml_file(self, path: str, ref: Optional[str] = None, repo: Optional[RepoView] = None) -> Any:
        text = self.require_file(path, ref, repo)
        try:
            return load_yaml_text(text)
        except WorkflowError as exc:
            self.fail("فایل {} یک YAML معتبر نیست. خطا: {}".format(path, str(exc).splitlines()[0][:160]))

    # -- runs ----------------------------------------------------------------
    def _current_data(self, path: str, view: RepoView) -> Optional[Any]:
        text = self.guard(lambda: view.file_text(path, self.target_branch(view)), "contents", view)
        if text is None:
            return None
        try:
            return load_yaml_text(text)
        except WorkflowError:
            return None

    def _data_at(self, path: str, sha: str, view: RepoView) -> Optional[Any]:
        def load():
            text = self.guard(lambda: view.file_text(path, sha), "contents", view)
            if text is None:
                return None
            try:
                return load_yaml_text(text)
            except WorkflowError:
                return None

        return self.memo(("data_at", view.ref.full_name, path, sha), load)

    def runs(self, path: str, event: Optional[str] = None, branch: Optional[str] = None,
             conclusion: Optional[str] = None, current_only: bool = True, completed_only: bool = True,
             repo: Optional[RepoView] = None, related: Sequence[str] = ()) -> List[Dict[str, Any]]:
        """Runs of ``path`` (newest first). ``current_only`` keeps runs whose workflow file equals the
        version on the target branch (and the same for ``related`` files such as reusable workflows)."""
        view = repo or self.repo
        assert view is not None
        all_runs = self.guard(lambda: view.runs(path, event=event, branch=branch), "actions", view)
        result = []
        for run in all_runs:
            if completed_only and run.get("status") != "completed":
                continue
            if conclusion and run.get("conclusion") != conclusion:
                continue
            result.append(run)
        if current_only and result:
            files = [path] + list(related)
            current = {f: self.memo(("current", view.ref.full_name, f), lambda f=f: self._current_data(f, view))
                       for f in files}
            if current[path] is None:
                # No workflow on the target branch: nothing can be a run of its current version. Without this,
                # runs of the same path on other branches of a shared repository would leak in.
                return []
            else:
                kept = []
                checked = 0
                for run in result:
                    sha = run.get("head_sha")
                    if not sha:
                        continue
                    checked += 1
                    if checked > 25:
                        break
                    if all(self._data_at(f, sha, view) == current[f] for f in files):
                        kept.append(run)
                result = kept
        return result

    def require_run(self, path: str, what: str, predicate: Optional[Callable[[Dict[str, Any]], bool]] = None,
                    **filters: Any) -> Dict[str, Any]:
        """Newest run matching filters (+ predicate). ``what`` describes the needed run in Persian."""
        candidates = self.runs(path, **filters)
        if predicate:
            candidates = [r for r in candidates if predicate(r)]
        if not candidates:
            self.fail("اجرایی با این ویژگی برای {} پیدا نشد: {}. نسخهٔ فعلی workflow را روی GitHub اجرا کنید "
                      "و بعد دوباره ارسال کنید.".format(path, what))
        return candidates[0]

    def jobs(self, run: Dict[str, Any], repo: Optional[RepoView] = None) -> List[Dict[str, Any]]:
        view = repo or self.repo
        return self.guard(lambda: view.jobs(run["id"]), "actions", view)

    def find_jobs(self, run: Dict[str, Any], base_name: str, repo: Optional[RepoView] = None) -> List[Dict[str, Any]]:
        """Jobs whose display name is ``base_name`` or ``base_name (matrix values)``."""
        out = []
        for job in self.jobs(run, repo):
            name = str(job.get("name", ""))
            if name == base_name or job_base_name(name) == base_name or name.startswith(base_name + " / "):
                out.append(job)
        return out

    def find_job(self, run: Dict[str, Any], base_name: str, repo: Optional[RepoView] = None) -> Optional[Dict[str, Any]]:
        found = self.find_jobs(run, base_name, repo)
        return found[0] if found else None

    def require_job(self, run: Dict[str, Any], base_name: str, repo: Optional[RepoView] = None) -> Dict[str, Any]:
        job = self.find_job(run, base_name, repo)
        if job is None:
            names = ", ".join(str(j.get("name")) for j in self.jobs(run, repo)) or "-"
            self.fail("در اجرای {} jobی با نام {} پیدا نشد. jobهای این اجرا: {}".format(
                run.get("html_url", run.get("id")), base_name, names))
        return job

    def job_log(self, job: Dict[str, Any], repo: Optional[RepoView] = None) -> str:
        view = repo or self.repo
        if job.get("conclusion") == "skipped":
            return ""
        return self.guard(lambda: view.job_log(job["id"]), "actions", view)

    def output_lines(self, job: Dict[str, Any], repo: Optional[RepoView] = None) -> List[str]:
        return logtools.output_lines(self.job_log(job, repo))

    @staticmethod
    def step_named(job: Dict[str, Any], *prefixes: str) -> Optional[Dict[str, Any]]:
        for step in job.get("steps") or []:
            name = str(step.get("name", ""))
            for p in prefixes:
                if name == p or name.startswith(p):
                    return step
        return None

    @staticmethod
    def user_steps(job: Dict[str, Any]) -> List[Dict[str, Any]]:
        skip = ("Set up job", "Complete job")
        return [s for s in job.get("steps") or [] if s.get("name") not in skip
                and not str(s.get("name", "")).startswith(("Post ", "Pre "))]

    # -- mapping workflow jobs/steps to API jobs/steps ----------------------
    @staticmethod
    def job_display_name(wf: Workflow, job_id: str) -> Tuple[str, bool]:
        """(name, exact). Names with expressions only give a prefix."""
        job = wf.job(job_id) or {}
        name = job.get("name")
        if name is None:
            return job_id, True
        name = str(name)
        if "${{" in name:
            return name.split("${{")[0].rstrip(), False
        return name, True

    def find_api_jobs(self, run: Dict[str, Any], wf: Workflow, job_id: str,
                      repo: Optional[RepoView] = None) -> List[Dict[str, Any]]:
        name, exact = self.job_display_name(wf, job_id)
        out = []
        for job in self.jobs(run, repo):
            api_name = str(job.get("name", ""))
            base = job_base_name(api_name)
            if exact and (api_name == name or base == name or api_name.startswith(name + " / ")):
                out.append(job)
            elif not exact and name and api_name.startswith(name):
                out.append(job)
        return out

    def find_api_job(self, run: Dict[str, Any], wf: Workflow, job_id: str,
                     repo: Optional[RepoView] = None) -> Optional[Dict[str, Any]]:
        found = self.find_api_jobs(run, wf, job_id, repo)
        return found[0] if found else None

    @staticmethod
    def expected_step_name(step: Dict[str, Any]) -> Tuple[str, bool]:
        if step.get("name") is not None:
            text = str(step["name"])
            if "${{" in text:
                return text.split("${{")[0].rstrip(), False
            return text, True
        if step.get("uses"):
            return "Run " + str(step["uses"]).strip(), True
        script = str(step.get("run") or "")
        first = next((l.strip() for l in script.split("\n") if l.strip()), "")
        if "${{" in first:
            return ("Run " + first.split("${{")[0]).rstrip(), False
        return ("Run " + first)[:80], False

    def api_step_for(self, job_api: Dict[str, Any], wf_steps: List[Dict[str, Any]], index: int) -> Optional[Dict[str, Any]]:
        ignore = ("Set up job", "Complete job", "Initialize containers", "Stop containers")
        candidates = [s for s in job_api.get("steps") or []
                      if s.get("name") not in ignore and not str(s.get("name", "")).startswith(("Post ", "Pre "))]
        name, exact = self.expected_step_name(wf_steps[index])
        if exact:
            for s in candidates:
                if s.get("name") == name:
                    return s
        if name:
            for s in candidates:
                if str(s.get("name", "")).startswith(name):
                    return s
        if len(candidates) == len(wf_steps):
            return candidates[index]
        return None

    def step_log_output(self, run: Dict[str, Any], wf: Workflow, job_id: str, index: int,
                        repo: Optional[RepoView] = None) -> Optional[List[str]]:
        """Output lines of workflow step ``index`` of ``job_id`` in ``run``; None if the step did not run.

        Every executed step opens one ``Run ...`` header in the job log, in order, so the step's position
        among the executed (not skipped) API steps gives its log section.
        """
        job = self.find_api_job(run, wf, job_id, repo)
        if job is None:
            return None
        api_step = self.api_step_for(job, wf.steps(job_id), index)
        if api_step is None or api_step.get("conclusion") in (None, "skipped"):
            return None
        numbers = [s.get("number") for s in self.user_steps(job) if s.get("conclusion") != "skipped"]
        log = self.job_log(job, repo)
        sections = [s for s in logtools.split_sections(log) if s[0].startswith("Run ")]
        if api_step.get("number") in numbers:
            pos = numbers.index(api_step.get("number"))
            if pos < len(sections):
                return sections[pos][2]
        return logtools.output_lines(log)

    # -- assertions with Persian messages -----------------------------------
    def check(self, condition: bool, message: str) -> None:
        if not condition:
            self.fail(message)

    def run_label(self, run: Dict[str, Any]) -> str:
        return "اجرای #{} ({})".format(run.get("run_number", "?"), run.get("html_url", ""))


def short_sha(sha: str) -> str:
    return (sha or "")[:7]


def find_all(text: str, pattern: str, flags: int = 0) -> List[str]:
    return re.findall(pattern, text or "", flags)


def any_contains(lines: Iterable[str], needle: str) -> bool:
    return any(needle in l for l in lines)
