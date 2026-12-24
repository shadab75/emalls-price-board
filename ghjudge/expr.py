"""A faithful-enough evaluator for GitHub Actions expressions.

Supports literals, context access (``a.b``, ``a['b']``, ``a.*.b``), the
operators ``! < <= > >= == != && ||`` with GitHub's loose, case-insensitive
comparison rules, and the functions contains, startsWith, endsWith, format,
join, toJSON, fromJSON, hashFiles, case, success, failure, always, cancelled.

Used by judges to evaluate ``if:``, ``concurrency.group`` and ``run-name``
against simulated contexts, the way GitHub would.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Callable, Dict, List, Optional, Tuple


class ExpressionError(Exception):
    pass


# ---------------------------------------------------------------------------
# tokenizer
# ---------------------------------------------------------------------------
_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<string>'(?:[^']|'')*')
  | (?P<number>-?(?:0x[0-9a-fA-F]+|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?))
  | (?P<op>==|!=|<=|>=|&&|\|\||[!<>()\[\].,*])
  | (?P<ident>[A-Za-z_][A-Za-z0-9_-]*)
    """,
    re.VERBOSE,
)


def _tokenize(text: str) -> List[Tuple[str, str]]:
    tokens: List[Tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise ExpressionError("unexpected character at {}: {!r}".format(pos, text[pos:pos + 10]))
        kind = m.lastgroup or ""
        value = m.group(kind)
        pos = m.end()
        if kind == "ws":
            continue
        if kind == "number" and value.startswith("-") and tokens and tokens[-1][0] in ("number", "string", "ident") :
            raise ExpressionError("unexpected '-'")
        tokens.append((kind, value))
    tokens.append(("eof", ""))
    return tokens


# ---------------------------------------------------------------------------
# value helpers (GitHub semantics)
# ---------------------------------------------------------------------------
class _Filtered(list):
    """Result of an object filter (``.*``): further property access maps over items."""


def truthy(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return not (value == 0 or (isinstance(value, float) and math.isnan(value)))
    if isinstance(value, str):
        return value != ""
    return True


def to_number(value: Any) -> float:
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        s = value.strip()
        if s == "":
            return 0.0
        try:
            if re.fullmatch(r"-?0x[0-9a-fA-F]+", s):
                return float(int(s, 16))
            if re.fullmatch(r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", s):
                return float(s)
        except ValueError:
            pass
        return float("nan")
    return float("nan")


def to_string(value: Any) -> str:
    if value is None:
        return ""
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        if value == int(value) and abs(value) < 1e21:
            return str(int(value))
        return repr(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, (list, dict)):
        return "Array" if isinstance(value, list) else "Object"
    return str(value)


def _same_type(a: Any, b: Any) -> bool:
    def kind(x):
        if x is None:
            return "null"
        if isinstance(x, bool):
            return "bool"
        if isinstance(x, (int, float)):
            return "number"
        if isinstance(x, str):
            return "string"
        if isinstance(x, list):
            return "array"
        return "object"

    return kind(a) == kind(b)


def loose_equals(a: Any, b: Any) -> bool:
    if _same_type(a, b):
        if isinstance(a, str):
            return a.lower() == b.lower()
        if isinstance(a, (list, dict)):
            return a is b
        if isinstance(a, float) or isinstance(b, float):
            return to_number(a) == to_number(b)
        return a == b
    na, nb = to_number(a), to_number(b)
    if math.isnan(na) or math.isnan(nb):
        return False
    return na == nb


def _compare(a: Any, b: Any) -> Optional[int]:
    if isinstance(a, str) and isinstance(b, str):
        la, lb = a.lower(), b.lower()
        return (la > lb) - (la < lb)
    na, nb = to_number(a), to_number(b)
    if math.isnan(na) or math.isnan(nb):
        return None
    return (na > nb) - (na < nb)


def _deref(obj: Any, key: Any) -> Any:
    if isinstance(obj, _Filtered):
        out = _Filtered()
        for item in obj:
            v = _deref(item, key)
            if isinstance(v, _Filtered):
                out.extend(v)
            elif v is not None:
                out.append(v)
        return out
    if isinstance(obj, dict):
        if isinstance(key, str):
            for k, v in obj.items():
                if str(k).lower() == key.lower():
                    return v
            return None
        return None
    if isinstance(obj, list):
        if isinstance(key, (int, float)) and not isinstance(key, bool):
            idx = int(key)
            return obj[idx] if 0 <= idx < len(obj) else None
        return None
    return None


def _filter_all(obj: Any) -> _Filtered:
    if isinstance(obj, _Filtered):
        out = _Filtered()
        for item in obj:
            out.extend(_filter_all(item))
        return out
    if isinstance(obj, list):
        return _Filtered(obj)
    if isinstance(obj, dict):
        return _Filtered(obj.values())
    return _Filtered()


# ---------------------------------------------------------------------------
# functions
# ---------------------------------------------------------------------------
def _fn_contains(search: Any, item: Any) -> bool:
    if isinstance(search, list):
        return any(loose_equals(x, item) for x in search)
    return to_string(item).lower() in to_string(search).lower()


def _fn_format(fmt: Any, *args: Any) -> str:
    s = to_string(fmt)
    out = []
    i = 0
    while i < len(s):
        c = s[i]
        if c == "{":
            if i + 1 < len(s) and s[i + 1] == "{":
                out.append("{")
                i += 2
                continue
            j = s.find("}", i)
            if j < 0:
                raise ExpressionError("invalid format string")
            idx = s[i + 1:j]
            if not idx.isdigit() or int(idx) >= len(args):
                raise ExpressionError("invalid format index")
            out.append(to_string(args[int(idx)]))
            i = j + 1
            continue
        if c == "}":
            if i + 1 < len(s) and s[i + 1] == "}":
                out.append("}")
                i += 2
                continue
            raise ExpressionError("invalid format string")
        out.append(c)
        i += 1
    return "".join(out)


def _fn_join(value: Any, sep: Any = ",") -> str:
    if isinstance(value, list):
        return to_string(sep).join(to_string(v) for v in value)
    return to_string(value)


def _fn_tojson(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False)


def _fn_fromjson(value: Any) -> Any:
    try:
        return json.loads(to_string(value))
    except ValueError:
        raise ExpressionError("fromJSON: invalid JSON")


def _fn_case(*args: Any) -> Any:
    if len(args) < 3 or len(args) % 2 == 0:
        raise ExpressionError("case() needs predicate/value pairs and a default")
    for i in range(0, len(args) - 1, 2):
        if truthy(args[i]):
            return args[i + 1]
    return args[-1]


# ---------------------------------------------------------------------------
# parser / evaluator
# ---------------------------------------------------------------------------
class _Parser:
    def __init__(self, text: str, context: Dict[str, Any], hooks: Dict[str, Callable[..., Any]]):
        self.tokens = _tokenize(text)
        self.pos = 0
        self.context = {str(k).lower(): v for k, v in context.items()}
        self.hooks = hooks

    def peek(self) -> Tuple[str, str]:
        return self.tokens[self.pos]

    def take(self, value: Optional[str] = None) -> Tuple[str, str]:
        tok = self.tokens[self.pos]
        if value is not None and tok[1] != value:
            raise ExpressionError("expected {!r}, got {!r}".format(value, tok[1]))
        self.pos += 1
        return tok

    def parse(self) -> Any:
        value = self.parse_or()
        if self.peek()[0] != "eof":
            raise ExpressionError("unexpected token {!r}".format(self.peek()[1]))
        return value

    def parse_or(self) -> Any:
        left = self.parse_and()
        while self.peek() == ("op", "||"):
            self.take()
            right = self.parse_and()
            left = left if truthy(left) else right
        return left

    def parse_and(self) -> Any:
        left = self.parse_eq()
        while self.peek() == ("op", "&&"):
            self.take()
            right = self.parse_eq()
            left = right if truthy(left) else left
        return left

    def parse_eq(self) -> Any:
        left = self.parse_cmp()
        while self.peek()[0] == "op" and self.peek()[1] in ("==", "!="):
            op = self.take()[1]
            right = self.parse_cmp()
            eq = loose_equals(left, right)
            left = eq if op == "==" else not eq
        return left

    def parse_cmp(self) -> Any:
        left = self.parse_unary()
        while self.peek()[0] == "op" and self.peek()[1] in ("<", "<=", ">", ">="):
            op = self.take()[1]
            right = self.parse_unary()
            c = _compare(left, right)
            if c is None:
                left = False
            elif op == "<":
                left = c < 0
            elif op == "<=":
                left = c <= 0
            elif op == ">":
                left = c > 0
            else:
                left = c >= 0
        return left

    def parse_unary(self) -> Any:
        if self.peek() == ("op", "!"):
            self.take()
            return not truthy(self.parse_unary())
        return self.parse_postfix()

    def parse_postfix(self) -> Any:
        value = self.parse_primary()
        while True:
            tok = self.peek()
            if tok == ("op", "."):
                self.take()
                nxt = self.take()
                if nxt == ("op", "*"):
                    value = _filter_all(value)
                elif nxt[0] == "ident":
                    value = _deref(value, nxt[1])
                else:
                    raise ExpressionError("bad property access")
            elif tok == ("op", "["):
                self.take()
                if self.peek() == ("op", "*"):
                    self.take()
                    self.take("]")
                    value = _filter_all(value)
                    continue
                key = self.parse_or()
                self.take("]")
                if isinstance(key, str):
                    value = _deref(value, key)
                else:
                    value = _deref(value, to_number(key))
            else:
                break
        return value

    def parse_args(self) -> List[Any]:
        args: List[Any] = []
        self.take("(")
        if self.peek() == ("op", ")"):
            self.take()
            return args
        while True:
            args.append(self.parse_or())
            if self.peek() == ("op", ","):
                self.take()
                continue
            self.take(")")
            return args

    def parse_primary(self) -> Any:
        kind, value = self.take()
        if kind == "string":
            return value[1:-1].replace("''", "'")
        if kind == "number":
            n = to_number(value)
            return int(n) if n == int(n) and "." not in value and "e" not in value.lower() else n
        if kind == "op" and value == "(":
            v = self.parse_or()
            self.take(")")
            return v
        if kind == "ident":
            low = value.lower()
            if low == "true":
                return True
            if low == "false":
                return False
            if low == "null":
                return None
            if self.peek() == ("op", "("):
                args = self.parse_args()
                return self.call(low, args)
            return self.context.get(low)
        raise ExpressionError("unexpected token {!r}".format(value))

    def call(self, name: str, args: List[Any]) -> Any:
        status = str(self.context.get("__status__", "success"))
        if name == "success":
            return status == "success"
        if name == "failure":
            return status == "failure"
        if name == "cancelled":
            return status == "cancelled"
        if name == "always":
            return True
        if name == "contains":
            return _fn_contains(*args)
        if name == "startswith":
            return to_string(args[0]).lower().startswith(to_string(args[1]).lower())
        if name == "endswith":
            return to_string(args[0]).lower().endswith(to_string(args[1]).lower())
        if name == "format":
            return _fn_format(*args)
        if name == "join":
            return _fn_join(*args)
        if name == "tojson":
            return _fn_tojson(args[0] if args else None)
        if name == "fromjson":
            return _fn_fromjson(args[0] if args else "")
        if name == "case":
            return _fn_case(*args)
        if name == "hashfiles":
            hook = self.hooks.get("hashfiles")
            return hook(*args) if hook else "0" * 64
        raise ExpressionError("unknown function {}".format(name))


def evaluate(expression: str, context: Dict[str, Any], hooks: Optional[Dict[str, Callable[..., Any]]] = None) -> Any:
    """Evaluate a bare expression (without ${{ }})."""
    expr = expression.strip()
    if expr.startswith("${{") and expr.endswith("}}") and expr.count("${{") == 1:
        expr = expr[3:-2].strip()
    value = _Parser(expr, context, hooks or {}).parse()
    return list(value) if isinstance(value, _Filtered) else value


def evaluate_if(condition: Any, context: Dict[str, Any], hooks: Optional[Dict[str, Callable[..., Any]]] = None) -> bool:
    """Evaluate an ``if:`` value. Without a status function GitHub wraps it in success() && (...)."""
    if condition is None:
        return str(context.get("__status__", "success")) == "success"
    if isinstance(condition, bool):
        return condition and str(context.get("__status__", "success")) == "success"
    text = str(condition).strip()
    if text.startswith("${{") and text.endswith("}}") and text.count("${{") == 1:
        text = text[3:-2].strip()
    if not re.search(r"\b(success|failure|always|cancelled)\s*\(", text, re.IGNORECASE):
        text = "success() && ({})".format(text)
    return truthy(evaluate(text, context, hooks))


_TEMPLATE_RE = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)


def render(template: Any, context: Dict[str, Any], hooks: Optional[Dict[str, Callable[..., Any]]] = None) -> str:
    """Interpolate every ${{ ... }} inside a string the way GitHub does."""
    if template is None:
        return ""
    text = str(template)

    def repl(m: "re.Match[str]") -> str:
        return to_string(evaluate(m.group(1), context, hooks))

    return _TEMPLATE_RE.sub(repl, text)


def expressions_in(text: Any) -> List[str]:
    return [m.group(1).strip() for m in _TEMPLATE_RE.finditer(str(text or ""))]
