"""ghjudge: judge GitHub Actions exercises by inspecting runs that already happened.

The Quera judge never executes a learner's pipeline. The learner runs it on
GitHub Actions, then uploads ``submission.txt`` (repository address on the
first line, a read-only fine-grained token on the second). The tests use the
GitHub REST API to read the workflow file, the runs, their jobs, steps, logs
and artifacts, and decide whether the exercise requirements were met.

Everything here is compatible with Python 3.9 and depends only on
``requests`` and ``PyYAML``.
"""

from .submission import RepoRef, Submission, SubmissionError, find_submission_file, parse_submission
from .client import GitHubClient, GitHubError, make_client
from .repo import RepoView
from .workflow import Workflow, load_workflow_text
from . import logs, globmatch, expr, cron

__all__ = [
    "RepoRef",
    "Submission",
    "SubmissionError",
    "find_submission_file",
    "parse_submission",
    "GitHubClient",
    "GitHubError",
    "make_client",
    "RepoView",
    "Workflow",
    "load_workflow_text",
    "logs",
    "globmatch",
    "expr",
    "cron",
]

__version__ = "1.0.0"
