"""Helpers for GitHub Actions job logs (the plain-text file behind /actions/jobs/{id}/logs).

Every line starts with an ISO-8601 timestamp. Each step begins with a header
group ``##[group]Run <command or action>`` that echoes the script (in ANSI
cyan), the ``with:``/``env:`` inputs and the shell, then ``##[endgroup]``.
Workflow commands show up processed: ``##[notice]``, ``##[warning]``,
``##[error]``, user groups as ``##[group]Title``. Masked values print as ``***``.
"""

from __future__ import annotations

import re
from typing import Iterable, List, Optional, Tuple

TIMESTAMP_RE = re.compile(r"^﻿?\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z ?")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def strip_line(line: str) -> str:
    return ANSI_RE.sub("", TIMESTAMP_RE.sub("", line.rstrip("\r")))


def lines(log_text: str) -> List[str]:
    return [strip_line(l) for l in log_text.split("\n")]


def _is_step_header(title: str) -> bool:
    return title.startswith("Run ") or title.startswith("Post Run ") or title.startswith("Pre Run ")


def split_sections(log_text: str) -> List[Tuple[str, List[str], List[str]]]:
    """Split a job log into steps: (header title, header lines, output lines).

    Lines before the first step header (runner setup) form a section titled ''.
    """
    sections: List[Tuple[str, List[str], List[str]]] = [("", [], [])]
    in_header = False
    for raw in log_text.split("\n"):
        line = strip_line(raw)
        if line.startswith("##[group]") and _is_step_header(line[len("##[group]"):]):
            sections.append((line[len("##[group]"):], [], []))
            in_header = True
            continue
        if in_header:
            if line.startswith("##[endgroup]"):
                in_header = False
                continue
            sections[-1][1].append(line)
            continue
        sections[-1][2].append(line)
    return sections


def output_lines(log_text: str) -> List[str]:
    """All lines produced by the steps, without the echoed scripts/inputs in step headers."""
    result: List[str] = []
    for _title, _header, out in split_sections(log_text):
        result.extend(out)
    return result


def script_lines(log_text: str) -> List[str]:
    """The echoed script/with/env lines of every step header (useful to detect hard-coded values)."""
    result: List[str] = []
    for _title, header, _out in split_sections(log_text):
        result.extend(header)
    return result


def step_output(log_text: str, title_prefix: str) -> Optional[List[str]]:
    """Output lines of the first step whose header title starts with ``title_prefix``."""
    for title, _header, out in split_sections(log_text):
        if title.startswith(title_prefix):
            return out
    return None


def commands(log_text: str, kind: str) -> List[str]:
    """Messages of processed workflow commands: kind in notice|warning|error|debug."""
    prefix = "##[{}]".format(kind)
    return [l[len(prefix):] for l in output_lines(log_text) if l.startswith(prefix)]


def user_groups(log_text: str) -> List[str]:
    return [l[len("##[group]"):] for l in output_lines(log_text) if l.startswith("##[group]")]


def contains_output(log_text: str, needle: str, case_sensitive: bool = True) -> bool:
    haystack = output_lines(log_text)
    if case_sensitive:
        return any(needle in l for l in haystack)
    needle = needle.lower()
    return any(needle in l.lower() for l in haystack)


def find_output(log_text: str, pattern: str, flags: int = 0) -> List[re.Match]:
    rx = re.compile(pattern, flags)
    found = []
    for l in output_lines(log_text):
        m = rx.search(l)
        if m:
            found.append(m)
    return found


def exit_code_errors(log_text: str) -> List[int]:
    codes = []
    for msg in commands(log_text, "error"):
        m = re.search(r"Process completed with exit code (\d+)", msg)
        if m:
            codes.append(int(m.group(1)))
    return codes


def any_line(lines_: Iterable[str], pattern: str, flags: int = 0) -> bool:
    rx = re.compile(pattern, flags)
    return any(rx.search(l) for l in lines_)
