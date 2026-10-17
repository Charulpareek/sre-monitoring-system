"""Health conditions a probe response must satisfy.

Each target lists plain-text rules, for example::

    status == 200
    latency < 500
    body contains "ok"

Rules are parsed once at config load into ``Condition`` objects. Parsing uses
a fixed grammar (no ``eval``), so a config file can never execute code.
"""

from __future__ import annotations

import operator
import re
from collections.abc import Callable
from dataclasses import dataclass

_COMPARATORS: dict[str, Callable[[float, float], bool]] = {
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}

_NUMERIC = re.compile(r"^(status|latency)\s*(==|!=|<=|>=|<|>)\s*(\d+(?:\.\d+)?)$")
_BODY = re.compile(r'^body\s+(contains|not_contains)\s+"(.*)"$')


@dataclass(frozen=True)
class ProbeObservation:
    """The parts of a probe response that conditions can inspect."""

    status: int | None
    latency_ms: float
    body: str = ""


@dataclass(frozen=True)
class Condition:
    source: str
    field: str
    op: str
    value: str

    def check(self, obs: ProbeObservation) -> bool:
        if self.field == "body":
            found = self.value in obs.body
            return found if self.op == "contains" else not found
        actual = obs.status if self.field == "status" else obs.latency_ms
        if actual is None:
            return False
        return _COMPARATORS[self.op](float(actual), float(self.value))

    @property
    def needs_body(self) -> bool:
        return self.field == "body"


def parse_condition(text: str) -> Condition:
    source = text.strip()
    if m := _NUMERIC.match(source):
        field, op, value = m.groups()
        return Condition(source, field, op, value)
    if m := _BODY.match(source):
        op, value = m.groups()
        return Condition(source, "body", op, value)
    raise ValueError(
        f"invalid condition {text!r}; expected e.g. 'status == 200', 'latency < 500' or 'body contains \"ok\"'"
    )
