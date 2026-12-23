#!/usr/bin/env python3
"""Work out the numbers in fast-page-tier.md. Standard library only.

python docs/fast_page_numbers.py                      # print the tables
python docs/fast_page_numbers.py --write              # put them into fast-page-tier.md
python docs/fast_page_numbers.py --promtool PROMTOOL RULES_DIR [--drill]
                                                      # measure detection times on compiled rules
"""

from __future__ import annotations

import math
import random
import re
import statistics
import subprocess
import sys
import tempfile
from bisect import bisect_right
from pathlib import Path

BUDGET = 0.01  # 99% objective
PERIOD_MIN = 30 * 1440
PAGE_FOR = 2  # minutes
TIER = (15, 5, 20, 10)  # long and short window (minutes), burn rate, minimum bad events
CUTS = (0.10, 0.20, 1 / 3, 0.43, 1.0)
HOLDS = (0, 2, 5, 10)  # candidate pageKeepFiringFor values, minutes
RUNS = 200  # simulated faults per cell of the hold tables
EVALS_PER_MONTH = 30 * 86400 / 30  # one rule evaluation every 30 s


def fires_after(cut: float, factor: float, window_min: float) -> float | None:
    """Minutes until the long window crosses factor x budget, from a clean history (no `for`)."""
    threshold = factor * BUDGET
    return threshold * window_min / cut if cut > threshold else None


def workbook_page(cut: float) -> float | None:
    times = [t for t in (fires_after(cut, 14.4, 60), fires_after(cut, 6, 360)) if t is not None]
    return min(times) if times else None


def spent(cut: float, minutes: float) -> float:
    """Share of the 30-day budget gone after `minutes` at this cut rate."""
    return cut / BUDGET * minutes / PERIOD_MIN


def chance(rate: float, cut: float, threshold: float, window_s: float, least: int) -> float:
    """P(a window has at least `least` bad events and a bad share over `threshold`), Poisson arrivals."""
    bad_mean, good_mean = rate * cut * window_s, rate * (1 - cut) * window_s

    def pmf(k: int, mean: float) -> float:
        return math.exp(k * math.log(mean) - mean - math.lgamma(k + 1))

    total, good_cdf, good_next = 0.0, 0.0, 0
    for bad in range(1, int(bad_mean + 40 * math.sqrt(bad_mean) + 60)):
        # bad / (bad + good) > threshold  <=>  good < bad x (1 - threshold) / threshold
        most_good = math.ceil(bad * (1 - threshold) / threshold - 1e-9) - 1
        while good_next <= most_good:
            good_cdf += pmf(good_next, good_mean)
            good_next += 1
        if bad >= least:
            total += pmf(bad, bad_mean) * min(1.0, good_cdf)
    return total


def false_pages(rate: float, cut: float, least: int, factor: float = TIER[2], window_min: float = TIER[0]) -> float:
    """Upper bound on false pages a month: every evaluation counted as its own chance, `for` ignored."""
    return EVALS_PER_MONTH * chance(rate, cut, factor * BUDGET, window_min * 60, least)


def worst_rate(cut: float, least: int) -> tuple[float, float]:
    """(false pages a month, requests/s) at the traffic level where the bound is highest."""
    rates = [10 ** (x / 20) for x in range(-80, 1)]
    return max((false_pages(r, cut, least), r) for r in rates)


def simulate(rate: float, cut: float, fault_min: float, seed: str, step: int = 30) -> list[tuple[bool, float | None]]:
    """One fault with random arrivals and random cuts, after 6h of clean traffic at the same rate.

    For each of HOLDS: did the page clear while the fault was still on, and how many minutes after the
    fault did it clear for good? All three page pairs and the guard are evaluated every `step` seconds.
    """
    rng, end = random.Random(seed), fault_min * 60
    stop = end + 3600
    every: list[float] = []
    bad: list[float] = []
    t = rng.expovariate(rate)
    while t < stop:
        every.append(t)
        if t < end and rng.random() < cut:
            bad.append(t)
        t += rng.expovariate(rate)

    def held(events: list[float], now: float, minutes: float) -> int:
        return bisect_right(events, now) - bisect_right(events, now - minutes * 60)

    def over(now: float, minutes: float, factor: float) -> bool:
        total = held(every, now, minutes) + rate * max(0.0, minutes * 60 - now)  # the clean history
        return held(bad, now, minutes) > factor * BUDGET * total

    long, short, factor, least = TIER
    met = [
        (
            now,
            (over(now, short, factor) and over(now, long, factor) and held(bad, now, long) >= least)
            or (over(now, 5, 14.4) and over(now, 60, 14.4))
            or (over(now, 30, 6) and over(now, 360, 6)),
        )
        for now in range(step, int(stop), step)
    ]
    out = []
    for hold in HOLDS:
        firing, since, early, cleared = False, None, False, None
        for now, ok in met:
            if ok == firing:  # nothing is changing: firing and still met, or quiet and not met
                since = None
                continue
            since = now if since is None else since
            if now - since >= (hold if firing else PAGE_FOR) * 60:
                firing, since = not firing, None
                if not firing and now <= end:
                    early = True
                elif not firing:
                    cleared = (now - end) / 60
        out.append((early, cleared))
    return out


def small(x: float) -> str:
    if x < 1e-12:
        return "< 1e-12"
    return f"{x:.1e}" if x < 0.01 else f"{x:.2g}" if x < 100 else f"{x:.0f}"


def mins(x: float | None) -> str:
    return "never" if x is None else f"{x:.1f} min"


def table(head: list[str], rows: list[list[str]]) -> str:
    return "\n".join("| " + " | ".join(r) + " |" for r in [head, ["---"] * len(head), *rows])


def detection_table() -> str:
    rows = []
    for cut in CUTS:
        old, new = workbook_page(cut), fires_after(cut, TIER[2], TIER[0])
        now = min(t for t in (old, new) if t is not None)
        rows.append(
            [f"{cut:.0%}", mins(old + PAGE_FOR), mins(new and new + PAGE_FOR), mins(now + PAGE_FOR)]
            + [f"{spent(cut, old + PAGE_FOR):.1%}", f"{spent(cut, now + PAGE_FOR):.1%}"]
        )
    head = ["streams cut", "workbook pairs", "15m/5m tier", "page now after", "budget spent before", "budget spent now"]
    return table(head, rows)


def candidate_table() -> str:
    rows = []
    for window, factor in ((10, 20), (15, 14.4), (15, 20), (15, 28.8), (30, 14.4)):
        threshold = factor * BUDGET
        rows.append(
            [f"{window}m at {factor:g}x", f"{threshold:.1%}", mins(fires_after(1 / 3, factor, window))]
            + [mins(threshold * window), f"{factor * window / PERIOD_MIN:.2%}"]
        )
    head = ["long window, burn", "cut rate needed", "1 in 3 cut, crosses after"]
    return table([*head, "total break tolerated in the window", "budget at the threshold"], rows)


def traffic_table() -> str:
    rows = []
    for rate in (0.003, 0.01, 0.03, 0.1, 1, 10):
        row = [f"{rate:g}/s", f"{rate * TIER[0] * 60:.0f}"]
        for cut in (0.005, 0.01):
            row += [small(false_pages(rate, cut, 1)), small(false_pages(rate, cut, TIER[3]))]
        rows.append(row)
    head = ["traffic", "requests in 15m", "0.5% cut, no guard", "0.5% cut, guard 10"]
    return table([*head, "1% cut, no guard", "1% cut, guard 10"], rows)


def guard_table() -> str:
    rows = []
    for least in (1, 3, 5, 7, 8, 9, 10, 12):
        a, b = worst_rate(0.01, least), worst_rate(0.02, least)
        rows.append([str(least), small(a[0]), small(b[0]), f"{b[1]:.2g}/s"])
    head = ["minimum bad events", "1% cut (1x burn)", "2% cut (2x burn)", "worst traffic at 2%"]
    return table(head, rows)


def hold_table() -> str:
    rows = []
    for rate in (0.05, 0.1, 0.3, 1):
        for cut in (0.22, 0.25, 0.30, 0.40):
            runs = [simulate(rate, cut, 60, f"{rate}/{cut}/{i}") for i in range(RUNS)]
            early = [sum(r[h][0] for r in runs) / RUNS for h in range(len(HOLDS))]
            rows.append([f"{rate:g}/s", f"{rate * TIER[1] * 60:.0f}", f"{cut:.0%}", *(f"{e:.0%}" for e in early)])
    head = ["traffic", "requests in 5m", "streams cut", "no hold"]
    return table([*head, *(f"{h}m hold" for h in HOLDS[1:])], rows)


def recovery_table() -> str:
    rows = []
    for fault in (20, 60):
        for cut in (0.30, 0.50, 1.0):
            runs = [simulate(1, cut, fault, f"{fault}/{cut}/{i}") for i in range(RUNS // 10)]
            waits = [statistics.median(r[h][1] for r in runs if r[h][1] is not None) for h in range(len(HOLDS))]
            rows.append([f"{fault} min", f"{cut:.0%}", *(mins(w) for w in waits)])
    return table(["fault lasted", "streams cut", "no hold", *(f"{h}m hold" for h in HOLDS[1:])], rows)


def tables() -> dict[str, str]:
    return {
        "candidates": candidate_table(),
        "detection": detection_table(),
        "traffic": traffic_table(),
        "guard": guard_table(),
        "hold": hold_table(),
        "recovery": recovery_table(),
    }


def filled(text: str) -> str:
    for name, body in tables().items():
        pattern = rf"(<!-- numbers:{name} -->\n)(?:(?!<!-- /numbers).)*(<!-- /numbers -->)"
        text, n = re.subn(pattern, lambda m, b=body: f"{m[1]}\n{b}\n\n{m[2]}", text, flags=re.S)
        if n != 1:
            raise SystemExit(f"marker numbers:{name} found {n} times")
    return text


def measure(promtool: str, rules: Path, drill: bool) -> str:
    """First evaluation at which the page fires, found by asking promtool about every evaluation."""
    step, scale = (5, 20) if drill else (60, 1)  # seconds between samples; window compression
    files = sorted(rules.glob("*stream-completion.rules.yml"))
    if len(files) != 1:
        raise SystemExit(f"expected one stream-completion rule file in {rules}, found {len(files)}")
    text = files[0].read_text()
    names = ("[a-z_]*(?:breaks|errors)", "[a-z_]*requests")
    bad, total = (re.search(rf"\(sum\(rate\(({n}_total\{{[^}}]*\}})\[", text)[1] for n in names)
    warm = 6 * 3600 // scale // step
    rows = []
    for cut in CUTS:
        n = int((workbook_page(cut) + 10) * 60 / scale / step) + 6
        lines = [f"rule_files: ['{files[0].resolve()}']", f"evaluation_interval: {step}s", "tests:"]
        lines += [f"- interval: {step}s", "  input_series:"]
        lines += [f"  - series: '{total}'", f"    values: '0+{step}x{warm + n}'"]
        lines += [f"  - series: '{bad}'", f"    values: '0x{warm} {step * cut:.6f}+{step * cut:.6f}x{n - 1}'"]
        lines += ["  alert_rule_test:"]
        for k in range(1, n):
            at = (warm + k) * step
            lines += [f"  - {{eval_time: {at}s, alertname: SLOErrorBudgetBurnPage, exp_alerts: []}}"]
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "t.yml"
            f.write_text("\n".join(lines) + "\n")
            r = subprocess.run([promtool, "test", "rules", str(f)], capture_output=True, text=True)
        out = r.stdout + r.stderr
        fired = [_seconds(m) - warm * step for m in re.findall(r"time: ([0-9hms]+),", out)]
        if not fired and r.returncode:
            raise SystemExit(out[:2000])
        rows.append([f"{cut:.0%}", f"{min(fired)} s" if fired else "never", f"{min(fired) * scale / 60:.1f} min"])
    return table(["streams cut", "page fires after", "in production time"], rows)


def _seconds(text: str) -> int:
    return sum(int(n) * {"h": 3600, "m": 60, "s": 1}[u] for n, u in re.findall(r"(\d+)([hms])", text))


def main(argv: list[str]) -> None:
    if argv[:1] == ["--promtool"]:
        print(measure(argv[1], Path(argv[2]), "--drill" in argv))
    elif argv == ["--write"]:
        doc = Path(__file__).with_name("fast-page-tier.md")
        doc.write_text(filled(doc.read_text()))
    else:
        for name, body in tables().items():
            print(f"## {name}\n\n{body}\n")


if __name__ == "__main__":
    main(sys.argv[1:])
