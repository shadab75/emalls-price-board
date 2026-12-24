"""Sample checks shipped with every exercise (``test/test_sample.py``).

They only confirm the basics, so a learner can run them locally before
uploading: ``pip install -r requirements.txt`` then
``python -m unittest test.test_sample -v``.
"""

from __future__ import annotations

from typing import Sequence

from .testcase import GitHubActionsJudge


class SampleChecks(GitHubActionsJudge):
    #: Workflow files the exercise asks for.
    workflows: Sequence[str] = ()

    def test_submission_file_has_repository_and_token(self):
        self.assertIsNotNone(self.submission)
        self.assertTrue(self.submission.token.startswith(("github_pat_", "ghp_")))

    def test_token_can_read_repository_metadata(self):
        info = self.guard(lambda: self.repo.info())
        self.assertTrue(info.get("full_name"))

    def test_required_workflow_files_exist_on_target_branch(self):
        for path in self.workflows:
            self.require_file(path)

    def test_required_workflows_have_at_least_one_completed_run(self):
        for path in self.workflows:
            runs = self.runs(path, current_only=False)
            self.check(bool(runs), "هنوز هیچ اجرای کامل‌شده‌ای از {} روی GitHub نیست.".format(path))
