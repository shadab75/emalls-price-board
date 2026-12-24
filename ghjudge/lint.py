"""Run actionlint (installed through the actionlint-py wheel) on workflow text."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from typing import List, Optional, Sequence, Tuple

# Labels newer than the bundled actionlint knows about, plus anything an exercise adds.
EXTRA_LABELS = ["ubuntu-26.04", "ubuntu-26.04-arm", "ubuntu-slim"]

# Valid GitHub Actions syntax that actionlint 1.7.12 (the newest release, October 2026) still rejects.
KNOWN_FALSE_POSITIVES = [
    r'unexpected key "queue" for "concurrency" section',  # concurrency queue: max (GitHub, May 2026)
    # Self-repository `uses: $/...` (GitHub, July 2026); actionlint support is still an open pull request.
    r'reusable workflow call "\$/[^"]*" at "uses" is not following the format',
    r'specifying action "\$/[^"]*" in invalid format because ref is missing',
]


def find_actionlint() -> Optional[str]:
    exe = shutil.which("actionlint")
    if exe:
        return exe
    candidate = os.path.join(os.path.dirname(sys.executable), "actionlint")
    return candidate if os.path.exists(candidate) else None


def run_actionlint(text: str, filename: str = "workflow.yml", extra_labels: Sequence[str] = (),
                   ignore: Sequence[str] = ()) -> Tuple[bool, List[str]]:
    """Return (available, problems). ``ignore`` holds regexes of messages to drop."""
    exe = find_actionlint()
    if not exe:
        return False, []
    tmp = tempfile.mkdtemp(prefix="actionlint-")
    try:
        wf_dir = os.path.join(tmp, ".github", "workflows")
        os.makedirs(wf_dir)
        path = os.path.join(wf_dir, os.path.basename(filename) or "workflow.yml")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        cfg = os.path.join(tmp, ".github", "actionlint.yaml")
        labels = list(EXTRA_LABELS) + list(extra_labels)
        with open(cfg, "w", encoding="utf-8") as fh:
            fh.write("self-hosted-runner:\n  labels:\n" + "".join("    - {}\n".format(l) for l in labels))
        env = dict(os.environ)
        env["PATH"] = env.get("PATH", "")  # shellcheck/pyflakes are intentionally not required
        proc = subprocess.run([exe, "-no-color", "-config-file", cfg, "-format", "{{range $err := .}}{{$err.Line}}:{{$err.Column}}: {{$err.Message}} [{{$err.Kind}}]\n{{end}}", path],
                              cwd=tmp, capture_output=True, text=True, timeout=60, env=env)
        problems = [l.strip() for l in proc.stdout.splitlines() if l.strip()]
        problems = [p for p in problems if not any(re.search(rx, p) for rx in list(ignore) + KNOWN_FALSE_POSITIVES)]
        problems = [p for p in problems if "[shellcheck]" not in p and "[pyflakes]" not in p]
        return True, problems
    except (OSError, subprocess.SubprocessError):
        return False, []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
