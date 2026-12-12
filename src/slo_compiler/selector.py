"""Minimal PromQL series-selector parsing, and synthetic label sets that satisfy selectors.

The generated promtool tests need concrete series that match the user's selectors, so we
parse `metric{a="x", b=~"5..", c!="y"}` and search for label values that satisfy (or, for
the "good" series, avoid) each matcher.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_SEL_RE = re.compile(r"^\s*([a-zA-Z_:][a-zA-Z0-9_:]*)?\s*(\{(.*)\})?\s*$", re.S)
_MATCHER_RE = re.compile(r'\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*(=~|!~|!=|=)\s*"((?:[^"\\]|\\.)*)"\s*(,|$)')


@dataclass(frozen=True)
class Matcher:
    label: str
    op: str
    value: str

    def matches(self, actual: str | None) -> bool:
        v = actual or ""
        if self.op == "=":
            return v == self.value
        if self.op == "!=":
            return v != self.value
        hit = re.fullmatch(self.value, v) is not None
        return hit if self.op == "=~" else not hit

    def render(self) -> str:
        return f'{self.label}{self.op}"{self.value}"'


@dataclass(frozen=True)
class Selector:
    metric: str
    matchers: tuple[Matcher, ...]

    def render(self, extra: tuple[Matcher, ...] = (), metric: str | None = None) -> str:
        ms = ",".join(m.render() for m in (*self.matchers, *extra))
        return f"{metric or self.metric}{{{ms}}}" if ms else (metric or self.metric)

    def matches(self, metric: str, labels: dict[str, str]) -> bool:
        return metric == self.metric and all(m.matches(labels.get(m.label)) for m in self.matchers)


class SelectorError(ValueError):
    pass


def parse_selector(text: str) -> Selector:
    m = _SEL_RE.match(text)
    if not m or not m.group(1):
        raise SelectorError(f'not a series selector: {text!r} (expected metric{{label="v",...}})')
    body = (m.group(3) or "").strip()
    matchers: list[Matcher] = []
    pos = 0
    while pos < len(body):
        mm = _MATCHER_RE.match(body, pos)
        if not mm:
            raise SelectorError(f"cannot parse label matchers in {text!r} near {body[pos:]!r}")
        label, op, value = mm.group(1), mm.group(2), mm.group(3).replace('\\"', '"')
        if label == "__name__":
            raise SelectorError("put the metric name before the braces, not in __name__")
        if op in ("=~", "!~"):
            try:
                re.compile(value)
            except re.error as e:
                raise SelectorError(f"bad regex {value!r} in {text!r}: {e}") from e
        matchers.append(Matcher(label, op, value))
        pos = mm.end()
    return Selector(m.group(1), tuple(matchers))


_POOL = ["500", "503", "200", "204", "404", "429", "GET", "POST", "api", "synthetic", "x", "0", "1", "true", "false"]


def _candidates(matchers: list[Matcher]) -> list[str]:
    out: list[str] = []
    for m in matchers:
        if m.op == "=":
            out.append(m.value)
        elif m.op == "=~":
            # cheap expansion of simple regexes: alternatives and '.' wildcards
            for alt in re.split(r"(?<!\\)\|", m.value.strip("()^$")):
                alt = alt.replace("\\.", "\0")
                for fill in ("0", "9", "x"):
                    out.append(re.sub(r"\.[*+]?", fill, alt).replace("\0", ".").replace("\\", ""))
                out.append(re.sub(r"\[(.)[^\]]*\]", r"\1", alt).replace("\0", "."))
    return out + _POOL + [""]


def _positive_labels(must: list[Selector]) -> tuple[dict[str, str], dict[str, list[str]]]:
    by_label: dict[str, list[Matcher]] = {}
    for m in (m for s in must for m in s.matchers):
        by_label.setdefault(m.label, []).append(m)
    labels: dict[str, str] = {}
    options: dict[str, list[str]] = {}
    for label, ms in by_label.items():
        opts = [c for c in _candidates(ms) if all(m.matches(c) for m in ms)]
        if not opts:
            raise SelectorError(f"no synthetic value satisfies {[m.render() for m in ms]}")
        labels[label] = opts[0]
        options[label] = opts
    return labels, options


def _break(bad: Selector, metric: str, labels: dict[str, str], must: list[Selector], options) -> dict[str, str]:
    """Change one label so `bad` no longer matches while every `must` selector still does."""
    for bm in bad.matchers:
        pool = options.get(bm.label) or (_candidates([Matcher(bm.label, "=", bm.value)]) + _POOL)
        for c in pool:
            trial = {**labels, bm.label: c}
            if not bm.matches(c) and all(s.matches(metric, trial) for s in must):
                return trial
    raise SelectorError(f"cannot build a series that matches {[s.render() for s in must]} but not {bad.render()}")


def solve_labels(must: list[Selector], must_not: list[Selector] = (), metric: str | None = None) -> dict[str, str]:
    """Find a label set for `metric` matching every selector in `must` and none in `must_not`.

    `must_not` selectors with a different metric name are ignored. Raises SelectorError if
    the cheap search finds nothing; the user can then simplify the selector.
    """
    metric = metric or must[0].metric
    labels, options = _positive_labels(must)
    for bad in (s for s in must_not if s.metric == metric):
        if bad.matches(metric, labels):
            labels = _break(bad, metric, labels, must, options)
    return {k: v for k, v in labels.items() if v != ""}
