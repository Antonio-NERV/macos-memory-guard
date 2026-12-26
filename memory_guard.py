"""Offline advice for checkpointable work. No process or system access."""

import argparse
import csv
from collections import deque
from dataclasses import asdict, dataclass
import json
import sys
from typing import Optional


@dataclass(frozen=True)
class Sample:
    t_ms: int
    pressure: str
    headroom_mib: Optional[int]
    swapout_mib: Optional[int]
    work_mib: Optional[int]


@dataclass(frozen=True)
class Advice:
    t_ms: int
    action: str
    reason: str


def _uint(value):
    return type(value) is int and value >= 0


class Guard:
    """One timeline per instance. Treat the previous advice as followed."""

    def __init__(self, total_mib: int, budget_mib: Optional[int] = None):
        if not _uint(total_mib) or total_mib < 24:
            raise ValueError("total_mib must be an integer of at least 24")
        if budget_mib is not None and (not _uint(budget_mib) or not budget_mib):
            raise ValueError("budget_mib must be a positive integer")
        self.total = total_mib
        self.budget = budget_mib
        self.floor = (total_mib + 23) // 24
        self.start = (total_mib + 15) // 16
        self._time = None
        self._prior = None
        self._writes = deque()
        self._running = False
        self._started = False
        self._stable = None
        self._critical = None

    def _hold(self, reason, checkpoint=False):
        self._running = False
        self._stable = None
        if not self._started:
            action = "wait"
        else:
            action = "checkpoint" if checkpoint else "hold"
        return Advice(self._time, action, reason)

    def _reset(self):
        self._prior = self._stable = self._critical = None
        self._writes.clear()

    def step(self, s: Sample) -> Advice:
        if not _uint(s.t_ms) or (self._time is not None and s.t_ms <= self._time):
            raise ValueError("t_ms must be nonnegative and strictly increasing")
        gap = self._time is not None and s.t_ms - self._time > 1000
        self._time = s.t_ms
        if (s.pressure not in ("normal", "warning", "critical")
                or not all(_uint(v) for v in
                           (s.headroom_mib, s.swapout_mib, s.work_mib))
                or s.headroom_mib > self.total):
            self._reset()
            return self._hold("unknown")

        old = self._prior
        reset = old is not None and s.swapout_mib < old.swapout_mib
        if gap or reset:
            self._reset()
            old = None
        self._prior = s
        self._writes.append((s.t_ms, s.swapout_mib))
        while s.t_ms - self._writes[0][0] > 1000:
            self._writes.popleft()
        recent = s.swapout_mib - self._writes[0][1]

        if s.pressure != "critical":
            self._critical = None
        elif self._critical is None:
            self._critical = s.t_ms
        if self.budget is not None and s.work_mib >= self.budget:
            return self._hold("budget", checkpoint=True)
        if s.pressure == "critical":
            sustained = s.t_ms - self._critical >= 1000 and 2 * s.work_mib >= self.floor
            return self._hold("critical", checkpoint=sustained)
        if s.pressure == "warning":
            return self._hold("warning")
        if gap or reset:
            return self._hold("gap" if gap else "counter_reset")
        if s.headroom_mib < self.floor:
            return self._hold("low_headroom")
        if recent >= 128 and s.headroom_mib < 2 * self.start:
            return self._hold("swap_burst")

        if old is not None and self._running:
            # The same allocation can change both signals. Never sum them.
            drop = max(0, old.headroom_mib - s.headroom_mib, s.work_mib - old.work_mib)
            dt = max(25, s.t_ms - old.t_ms)
            if drop * 200 > (s.headroom_mib - self.floor) * dt:
                return self._hold("projected_drop")

        if not self._started:
            if s.headroom_mib < self.start:
                return self._hold("startup_margin")
            self._started = self._running = True
            return Advice(s.t_ms, "proceed", "admit")

        if not self._running:
            if self._stable is None:
                self._stable = s.t_ms
            delay = 1000 if s.headroom_mib >= self.start else 5000
            if s.t_ms - self._stable < delay:
                return self._hold_during_recovery()
            self._running = True
            self._stable = None
            return Advice(s.t_ms, "resume", "stable")
        return Advice(s.t_ms, "proceed", "normal")

    def _hold_during_recovery(self):
        return Advice(self._time, "hold", "recovering")


def read_samples(stream):
    """Require an exact schema. Never echo input fields or lines in errors."""
    rows = csv.reader(stream, strict=True)
    if next(rows, None) != list(Sample.__annotations__):
        raise ValueError("unexpected CSV header")
    found = False
    for row in rows:
        found = True
        if len(row) != 5:
            raise ValueError("unexpected column count")
        if not row[0].isascii() or not row[0].isdigit() or len(row[0]) > 18:
            raise ValueError("invalid timestamp")

        def optional(field):
            if field.isascii() and field.isdigit() and len(field) <= 18:
                return int(field)
            return None

        yield Sample(int(row[0]), row[1], *(optional(v) for v in row[2:]))
    if not found:
        raise ValueError("empty series")


def demo():
    """Handcrafted inputs in MiB. No telemetry is collected."""
    yield Sample(0, "normal", 4200, 700, 500)
    yield Sample(100, "normal", 2800, 700, 1900)
    yield Sample(200, "normal", 2800, 701, 1900)
    yield Sample(1200, "normal", 2800, 701, 1900)
    yield Sample(1300, "warning", 2600, 701, 1900)
    yield Sample(1500, "critical", 900, 710, 1900)
    yield Sample(2500, "critical", 900, 710, 1900)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stdin", action="store_true", help="read CSV instead of synthetic inputs")
    parser.add_argument("--total-mib", type=int, help="required for CSV, demo default 24576")
    parser.add_argument("--budget-mib", type=int, help="optional advisory threshold")
    args = parser.parse_args(argv)
    if args.stdin and args.total_mib is None:
        parser.error("--stdin requires --total-mib")
    try:
        guard = Guard(24576 if args.total_mib is None else args.total_mib, args.budget_mib)
        for sample in read_samples(sys.stdin) if args.stdin else demo():
            print(json.dumps(asdict(guard.step(sample)), separators=(",", ":")))
    except (ValueError, csv.Error, OSError):
        parser.error("invalid options or series; discard partial output")


if __name__ == "__main__":
    main()
