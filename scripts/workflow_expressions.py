"""Evaluate the GitHub Actions expression subset used by the executor."""

from __future__ import annotations

import re

EXPR_RE = re.compile(r"\$\{\{\s*(.*?)\s*\}\}")
TOKEN_RE = re.compile(
    r"""\s*(?:
        (?P<string>'(?:[^']|'')*'|"(?:[^"]|"")*")
        |(?P<operator>==|!=|&&|\|\||!|\(|\)|,)
        |(?P<identifier>[A-Za-z_][A-Za-z0-9_.-]*)
    )""",
    re.VERBOSE,
)


def _truthy(value) -> bool:
    return value not in (None, False, "", 0)


def _stringify(value) -> str:
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return ""
    return str(value)


def _lookup_needs(token: str, ctx: dict):
    job_name, separator, output = token[len("needs.") :].partition(".outputs.")
    if not separator:
        return ""
    return ctx.get("needs", {}).get(job_name, {}).get("outputs", {}).get(output, "")


def _lookup_step_output(token: str, ctx: dict):
    step_id, separator, output = token[len("steps.") :].partition(".outputs.")
    if not separator:
        return ""
    step = ctx.get("steps", {}).get(step_id, {})
    return step.get("outputs", {}).get(output, "")


def _lookup_named_context(token: str, ctx: dict):
    for prefix, context_name in (
        ("inputs.", "inputs"),
        ("env.", "env"),
        ("matrix.", "matrix"),
    ):
        if token.startswith(prefix):
            return ctx.get(context_name, {}).get(token[len(prefix) :], "")
    return ""


def _lookup_context(token: str, ctx: dict):
    if token.startswith("steps."):
        return _lookup_step_output(token, ctx)
    if token.startswith("github.event.inputs."):
        return ""
    if token.startswith("needs."):
        return _lookup_needs(token, ctx)
    return _lookup_named_context(token, ctx)


def _lookup(token: str, ctx: dict):
    literals = {"true": True, "True": True, "false": False, "False": False}
    if token in literals:
        return literals[token]
    if token in {"null", "Null"}:
        return None
    if token == "runner.os":
        return ctx.get("runner", {}).get("os", "Linux")
    if token == "runner.temp":
        return ctx.get("runner", {}).get("temp", "/tmp/runner-temp")
    if token == "github.ref":
        return "refs/heads/main"
    return _lookup_context(token, ctx)


def _format(args: list) -> str:
    if not args:
        raise ValueError("format() requires a format string")
    return str(args[0]).format(*[_stringify(value) for value in args[1:]])


def _require_two(name: str, args: list) -> None:
    if len(args) != 2:
        raise ValueError(f"{name}() requires two arguments")


def _contains(args: list) -> bool:
    _require_two("contains", args)
    return _stringify(args[1]) in _stringify(args[0])


def _starts_with(args: list) -> bool:
    _require_two("startsWith", args)
    return _stringify(args[0]).startswith(_stringify(args[1]))


def _ends_with(args: list) -> bool:
    _require_two("endsWith", args)
    return _stringify(args[0]).endswith(_stringify(args[1]))


_FUNCTIONS = {
    "always": lambda args, ctx: True,
    "success": lambda args, ctx: not ctx.get("job_failed", False),
    "failure": lambda args, ctx: bool(ctx.get("job_failed", False)),
    "cancelled": lambda args, ctx: bool(ctx.get("job_cancelled", False)),
    "format": _format,
    "contains": _contains,
    "startsWith": _starts_with,
    "endsWith": _ends_with,
}


def _call_function(name: str, args: list, _ctx: dict):
    try:
        function = _FUNCTIONS[name]
    except KeyError as exc:
        raise ValueError(f"unsupported expression function: {name}") from exc
    if name in {"always", "success", "failure", "cancelled"}:
        return function(args, _ctx)
    return function(args)


class _ExpressionParser:
    """Small parser for GitHub expressions used by this workflow."""

    def __init__(self, text: str, ctx: dict):
        self.ctx = ctx
        self.tokens = self._tokenize(text)
        self.index = 0

    @staticmethod
    def _tokenize(text: str) -> list[tuple[str, str]]:
        tokens = []
        position = 0
        while position < len(text):
            match = TOKEN_RE.match(text, position)
            if match is None:
                if text[position:].strip() == "":
                    break
                raise ValueError(f"cannot parse expression near {text[position:]!r}")
            kind = match.lastgroup
            value = match.group(kind)
            if kind == "string":
                quote = value[0]
                value = value[1:-1].replace(quote * 2, quote)
            tokens.append((kind, value))
            position = match.end()
        return tokens

    def _peek(self):
        return self.tokens[self.index] if self.index < len(self.tokens) else None

    def _advance(self):
        token = self._peek()
        if token is None:
            raise ValueError("unexpected end of expression")
        self.index += 1
        return token

    def _match(self, kind: str, value: str | None = None):
        token = self._peek()
        if token is None or token[0] != kind:
            return False
        if value is not None and token[1] != value:
            return False
        self.index += 1
        return True

    def _expect(self, kind: str, value: str | None = None):
        if not self._match(kind, value):
            token = self._peek()
            raise ValueError(f"expected {value or kind}, got {token!r}")

    def parse(self):
        value = self._or()
        if self._peek() is not None:
            raise ValueError(f"unexpected token {self._peek()!r}")
        return value

    def _or(self):
        value = self._and()
        while self._match("operator", "||"):
            right = self._and()
            value = value if _truthy(value) else right
        return value

    def _and(self):
        value = self._comparison()
        while self._match("operator", "&&"):
            right = self._comparison()
            value = right if _truthy(value) else value
        return value

    def _comparison(self):
        left = self._unary()
        token = self._peek()
        if token is None:
            return left
        if token[0] != "operator":
            return left
        if token[1] not in ("==", "!="):
            return left
        operator = self._advance()[1]
        right = self._unary()
        if operator == "==":
            return left == right
        return left != right

    def _unary(self):
        negate = False
        while self._match("operator", "!"):
            negate = not negate
        if self._match("operator", "("):
            value = self._or()
            self._expect("operator", ")")
        else:
            value = self._primary()
        return not _truthy(value) if negate else value

    def _primary(self):
        kind, value = self._advance()
        if kind == "string":
            return value
        if kind != "identifier":
            raise ValueError(f"unexpected expression token: {value!r}")
        if self._match("operator", "("):
            return _call_function(value, self._arguments(), self.ctx)
        return _lookup(value, self.ctx)

    def _arguments(self) -> list:
        args = []
        if self._match("operator", ")"):
            return args
        while True:
            args.append(self._or())
            if self._match("operator", ")"):
                return args
            self._expect("operator", ",")


def eval_expression(expression: str, ctx: dict):
    """Evaluate one GitHub expression."""
    return _ExpressionParser(expression.strip(), ctx).parse()


def eval_expr(expression: str, ctx: dict):
    """Evaluate one expression used inside a GitHub template."""
    return eval_expression(expression, ctx)


def resolve_text(value, ctx: dict):
    """Substitute GitHub expressions in a scalar value."""
    if not isinstance(value, str):
        return _stringify(value)

    def replacement(match):
        return _stringify(eval_expr(match.group(1), ctx))

    return EXPR_RE.sub(replacement, value)


def resolve_map(values, ctx: dict):
    """Resolve a mapping of scalar workflow values."""
    if not values:
        return {}
    return {key: resolve_text(value, ctx) for key, value in values.items()}


def step_condition(step, ctx: dict) -> tuple[bool, bool]:
    """Return enabled and always flags for a workflow step."""
    condition = step.get("if")
    if condition is None or condition == "":
        return True, False
    text = str(condition).strip()
    always = "always()" in text
    if text.startswith(chr(36) + "{{") and text.endswith("}}"):
        text = text[3:-2].strip()
    status = runtime_status_condition(text)
    if status is not None:
        return True, status == "failure"
    return bool(eval_expression(text, ctx)), always


def runtime_status_condition(condition: str) -> str | None:
    """Return a simple job-status condition for the step executor to defer."""
    text = condition.strip()
    if text.startswith(chr(36) + "{{") and text.endswith("}}"):
        text = text[3:-2].strip()
    if not re.search(r"\b(?:success|failure|cancelled)\s*\(", text):
        return None
    if text in {"success()", "failure()"}:
        return text[:-2]
    raise ValueError(
        "workflow executor supports success() or failure() only as a whole step condition"
    )
