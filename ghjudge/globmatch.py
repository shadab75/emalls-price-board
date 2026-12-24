"""GitHub Actions filter patterns (branches, tags, paths) and trigger evaluation.

Implements the documented cheat sheet:
``*`` (no ``/``), ``**`` (anything), ``?``/``+`` (quantifiers on the previous
character), ``[...]`` classes, leading ``!`` negation, ``\\`` escapes, and the
ordered include/exclude evaluation used by ``branches``/``tags``/``paths``.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Dict, Iterable, List, Optional, Sequence


@lru_cache(maxsize=512)
def pattern_to_regex(pattern: str) -> "re.Pattern[str]":
    out: List[str] = []
    i = 0
    n = len(pattern)
    last_atom_index = -1
    while i < n:
        c = pattern[i]
        if c == "\\" and i + 1 < n:
            out.append(re.escape(pattern[i + 1]))
            last_atom_index = len(out) - 1
            i += 2
            continue
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                if i + 2 < n and pattern[i + 2] == "/":
                    # "**/" also matches zero directories: '**/README.md' matches 'README.md'.
                    out.append("(?:.*/)?")
                    i += 3
                else:
                    out.append(".*")
                    i += 2
            else:
                out.append("[^/]*")
                i += 1
            last_atom_index = -1
            continue
        if c in "?+":
            if last_atom_index >= 0:
                out.append(c)
                last_atom_index = -1
            else:
                out.append(re.escape(c))
                last_atom_index = len(out) - 1
            i += 1
            continue
        if c == "[":
            j = pattern.find("]", i + 1)
            if j > i + 1:
                body = pattern[i + 1:j]
                out.append("[" + re.sub(r"([\\^\]])", r"\\\1", body) + "]")
                last_atom_index = len(out) - 1
                i = j + 1
                continue
        out.append(re.escape(c))
        last_atom_index = len(out) - 1
        i += 1
    return re.compile("^" + "".join(out) + "$")


def matches(pattern: str, value: str) -> bool:
    return bool(pattern_to_regex(pattern).match(value))


def evaluate_include(patterns: Sequence[str], value: str) -> bool:
    """Ordered evaluation for an include list that may contain ``!negated`` patterns."""
    result = False
    for p in patterns:
        p = str(p)
        if p.startswith("!"):
            if matches(p[1:], value):
                result = False
        elif matches(p, value):
            result = True
    return result


def evaluate_ignore(patterns: Sequence[str], value: str) -> bool:
    """True when ``value`` is ignored by an ``*-ignore`` list."""
    return evaluate_include(patterns, value)


def ref_filter_allows(cfg: Dict, ref_kind: str, ref_name: str) -> bool:
    """Apply branches/tags filters of a push-like trigger to a ref.

    ref_kind is 'branch' or 'tag'.
    """
    has_branch_filter = "branches" in cfg or "branches-ignore" in cfg
    has_tag_filter = "tags" in cfg or "tags-ignore" in cfg
    if ref_kind == "branch":
        if "branches" in cfg:
            return evaluate_include(_as_list(cfg.get("branches")), ref_name)
        if "branches-ignore" in cfg:
            return not evaluate_ignore(_as_list(cfg.get("branches-ignore")), ref_name)
        return not has_tag_filter
    if ref_kind == "tag":
        if "tags" in cfg:
            return evaluate_include(_as_list(cfg.get("tags")), ref_name)
        if "tags-ignore" in cfg:
            return not evaluate_ignore(_as_list(cfg.get("tags-ignore")), ref_name)
        return not has_branch_filter
    return False


def paths_filter_allows(cfg: Dict, changed_files: Iterable[str]) -> bool:
    files = list(changed_files)
    if "paths" in cfg:
        pats = _as_list(cfg.get("paths"))
        return any(evaluate_include(pats, f) for f in files)
    if "paths-ignore" in cfg:
        pats = _as_list(cfg.get("paths-ignore"))
        if not files:
            return True
        return not all(evaluate_ignore(pats, f) for f in files)
    return True


def push_triggers(on: Dict[str, Dict], ref: str, changed_files: Optional[Iterable[str]] = None) -> bool:
    """Would a push of ``ref`` (refs/heads/x or refs/tags/y) with these changed files start the workflow?"""
    if "push" not in on:
        return False
    cfg = on.get("push") or {}
    if ref.startswith("refs/tags/"):
        return ref_filter_allows(cfg, "tag", ref[len("refs/tags/"):])
    name = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
    if not ref_filter_allows(cfg, "branch", name):
        return False
    if changed_files is None:
        return True
    return paths_filter_allows(cfg, changed_files)


def pull_request_triggers(on: Dict[str, Dict], base_branch: str, changed_files: Optional[Iterable[str]] = None,
                          action: str = "opened", event: str = "pull_request") -> bool:
    if event not in on:
        return False
    cfg = on.get(event) or {}
    types = cfg.get("types")
    allowed_types = _as_list(types) if types is not None else ["opened", "synchronize", "reopened"]
    if action not in [str(t) for t in allowed_types]:
        return False
    if "branches" in cfg:
        if not evaluate_include(_as_list(cfg.get("branches")), base_branch):
            return False
    elif "branches-ignore" in cfg:
        if evaluate_ignore(_as_list(cfg.get("branches-ignore")), base_branch):
            return False
    if changed_files is None:
        return True
    return paths_filter_allows(cfg, changed_files)


def _as_list(value) -> List[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v) for v in value]
    return [str(value)]
