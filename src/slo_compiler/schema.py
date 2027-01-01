"""OpenSLO-style SLO schema (a small, strict subset of OpenSLO v1)."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .selector import parse_selector

NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
DURATION_RE = re.compile(r"^(\d+)([mhdw])$")
_UNIT_MINUTES = {"m": 1, "h": 60, "d": 1440, "w": 10080}


def duration_minutes(value: str) -> int:
    m = DURATION_RE.match(value)
    if not m:
        raise ValueError(f"bad duration {value!r}: use <n>m, <n>h, <n>d or <n>w")
    return int(m.group(1)) * _UNIT_MINUTES[m.group(2)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Metadata(Strict):
    name: str
    display_name: str | None = Field(default=None, alias="displayName")
    labels: dict[str, str] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not NAME_RE.match(v):
            raise ValueError("name must be lowercase letters, digits and dashes (max 63)")
        return v


class TimeWindow(Strict):
    duration: str = "30d"
    is_rolling: bool = Field(default=True, alias="isRolling")

    @field_validator("duration")
    @classmethod
    def _duration(cls, v: str) -> str:
        if duration_minutes(v) < 1440:
            raise ValueError("SLO time window must be at least 1d")
        return v

    @field_validator("is_rolling")
    @classmethod
    def _rolling(cls, v: bool) -> bool:
        if not v:
            raise ValueError("only rolling windows are supported in v1")
        return v


class Objective(Strict):
    display_name: str | None = Field(default=None, alias="displayName")
    target: float

    @field_validator("target")
    @classmethod
    def _target(cls, v: float) -> float:
        if not 0.95 <= v < 1:
            raise ValueError(
                "target must be in [0.95, 1), e.g. 0.999"
                " (below 95% a 14.4x burn means over 100% errors, so the page could never fire)"
            )
        return v


class RatioMetric(Strict):
    """Counter-based ratio SLI. Give `bad` or `good`, plus `total` (PromQL series selectors)."""

    good: str | None = None
    bad: str | None = None
    total: str

    @model_validator(mode="after")
    def _one_of(self) -> RatioMetric:
        if (self.good is None) == (self.bad is None):
            raise ValueError("ratioMetric needs exactly one of `good` or `bad`")
        for s in (self.good, self.bad, self.total):
            if s is not None:
                parse_selector(s)
        return self


class LatencyMetric(Strict):
    """Histogram SLI: a request is good when it finished within `threshold` seconds."""

    histogram: str
    selector: str = ""
    threshold: float

    @field_validator("histogram")
    @classmethod
    def _hist(cls, v: str) -> str:
        if not re.match(r"^[a-zA-Z_:][a-zA-Z0-9_:]*$", v) or v.endswith(("_bucket", "_count", "_sum")):
            raise ValueError("histogram is the base metric name, without _bucket/_count/_sum")
        return v

    @field_validator("selector")
    @classmethod
    def _sel(cls, v: str) -> str:
        parse_selector("x" + v if v else "x")
        return v

    @field_validator("threshold")
    @classmethod
    def _thr(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("threshold must be > 0 seconds")
        return v


class Indicator(Strict):
    ratio_metric: RatioMetric | None = Field(default=None, alias="ratioMetric")
    latency_metric: LatencyMetric | None = Field(default=None, alias="latencyMetric")

    @model_validator(mode="after")
    def _one_of(self) -> Indicator:
        if (self.ratio_metric is None) == (self.latency_metric is None):
            raise ValueError("indicator needs exactly one of ratioMetric or latencyMetric")
        return self


class FastPage(Strict):
    """An extra page pair: a shorter window at a higher burn rate, guarded by a minimum event count.

    The defaults come from the detection-time and false-page tables in docs/fast-page-tier.md.
    """

    long_window: str = Field(default="15m", alias="longWindow")
    short_window: str = Field(default="5m", alias="shortWindow")
    burn_rate: float = Field(default=20, alias="burnRate")
    min_bad_events: int = Field(default=10, ge=1, alias="minBadEvents")

    @model_validator(mode="after")
    def _useful(self) -> FastPage:
        long_m, short_m = duration_minutes(self.long_window), duration_minutes(self.short_window)
        if short_m >= long_m:
            raise ValueError("fastPage.shortWindow must be shorter than fastPage.longWindow")
        if self.burn_rate <= 14.4:
            raise ValueError("fastPage.burnRate must be above 14.4, the burn rate of the 1h/5m pair")
        # The 1h/5m pair fires after 14.4 x 60 burn-minutes. A tier that needs more than half of that
        # is not worth a third pair (and past all of it, the 1h/5m pair always fires first).
        if self.burn_rate * long_m > 14.4 * 60 / 2:
            raise ValueError(
                "fastPage must fire on at most half the budget the 1h/5m pair spends:"
                " burnRate x longWindow (minutes) must be at most 432"
            )
        return self


class AlertPolicy(Strict):
    page_for: str = Field(default="2m", alias="pageFor")
    ticket_for: str = Field(default="15m", alias="ticketFor")
    # keep_firing_for on the page (Prometheus 2.42+): short dips under the threshold don't clear it.
    page_keep_firing_for: str | None = Field(default=None, alias="pageKeepFiringFor")
    runbook_url: str | None = Field(default=None, alias="runbookUrl")
    fast_page: FastPage | None = Field(default=None, alias="fastPage")

    @field_validator("ticket_for")
    @classmethod
    def _ticket_for(cls, v: str) -> str:
        if not re.fullmatch(r"0|(\d+(ms|[smhdwy]))+", v):
            raise ValueError(f"bad duration {v!r}: use a Prometheus duration such as 15m")
        return v

    @field_validator("page_keep_firing_for")
    @classmethod
    def _hold(cls, v: str | None) -> str | None:
        if v is not None and not 1 <= duration_minutes(v) <= 60:
            raise ValueError("pageKeepFiringFor must be between 1m and 1h: the page stays on that much longer")
        return v

    @model_validator(mode="after")
    def _page_for_fits(self) -> AlertPolicy:
        fast = self.fast_page
        if fast and duration_minutes(self.page_for) > duration_minutes(fast.short_window) - 2:
            raise ValueError(
                "with fastPage, pageFor must be at least 2m shorter than fastPage.shortWindow:"
                " the short window forgets a burst before a longer `for` has passed"
            )
        return self


class Spec(Strict):
    service: str
    description: str = ""
    budgeting_method: Literal["Occurrences"] = Field(default="Occurrences", alias="budgetingMethod")
    time_window: list[TimeWindow] = Field(default_factory=lambda: [TimeWindow()], alias="timeWindow")
    objectives: list[Objective]
    indicator: Indicator
    alerting: AlertPolicy = Field(default_factory=AlertPolicy)

    @field_validator("time_window")
    @classmethod
    def _one_window(cls, v: list[TimeWindow]) -> list[TimeWindow]:
        if len(v) != 1:
            raise ValueError("exactly one timeWindow is supported")
        return v

    @field_validator("objectives")
    @classmethod
    def _one_objective(cls, v: list[Objective]) -> list[Objective]:
        if len(v) != 1:
            raise ValueError("exactly one objective per SLO is supported; write one SLO per target")
        return v

    @model_validator(mode="after")
    def _fast_page_can_fire(self) -> Spec:
        fast, target = self.alerting.fast_page, self.objectives[0].target
        if fast and round(fast.burn_rate * (1 - target), 10) >= 1:
            raise ValueError(
                f"fastPage can never fire: {fast.burn_rate:g}x burn on this target means 100% errors or more"
            )
        return self


class SLO(Strict):
    api_version: Literal["openslo/v1"] = Field(alias="apiVersion")
    kind: Literal["SLO"]
    metadata: Metadata
    spec: Spec

    @property
    def name(self) -> str:
        return self.metadata.name

    @property
    def target(self) -> float:
        return self.spec.objectives[0].target

    @property
    def budget(self) -> float:
        return round(1 - self.target, 10)

    @property
    def window(self) -> str:
        return self.spec.time_window[0].duration
