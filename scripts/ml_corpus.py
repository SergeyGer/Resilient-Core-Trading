#!/usr/bin/env python3
"""Generate the labelled Sentinel corpus with separate training, calibration and holdout seeds.

Scenarios follow the binding specification: positive episodes cover sudden utilization
acceleration, repeated small distinct orders and split-order behaviour; normal episodes cover a
legitimate volume burst, two partial fills, a reconnect with replay and periodic busy intervals.
Sibling fills of the same parent order are legitimate and must not be split into separate client
instructions. The corpus manifest records seeds, scenario mix, episode counts and normal
session-hours; the raw corpus is regenerated deterministically and never committed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
from pathlib import Path

SESSION = "mlfx"
BUYER = "B"
PRICE_TICKS = 11000
LIMIT_CENTS = 8_000_000
EPOCH_BASE_MS = 1_700_000_000_000
SINGLE_FILL_NOTIONAL = PRICE_TICKS * 30  # average small fill in USD cents


def notional(lots: int) -> int:
    return PRICE_TICKS * lots


class EpisodeBuilder:
    def __init__(self, episode_id: str, kind: str, scenario: str, seed: int, start_ts_ms: int,
                 duration_ms: int, onset_ratio: float | None = None,
                 detection_window_ms: int = 90_000) -> None:
        self.episode_id = episode_id
        self.kind = kind
        self.scenario = scenario
        self.seed = seed
        self.start_ts_ms = start_ts_ms
        self.duration_ms = duration_ms
        self.onset_ts_ms = int(start_ts_ms + duration_ms * onset_ratio) if onset_ratio else 0
        self.detection_window_ms = detection_window_ms
        self.events: list[dict] = []
        self.rng = random.Random(seed)
        self._counter = 0
        self._open_orders: list[str] = []
        self._order_counter = 0

    def _next_execution(self) -> str:
        self._counter += 1
        return f"{self.episode_id}/x{self._counter}"

    def _new_order(self) -> str:
        self._order_counter += 1
        order = f"{self.episode_id}/o{self._order_counter}"
        self._open_orders.append(order)
        return order

    def _order(self, sibling_ratio: float) -> str:
        if self._open_orders and self.rng.random() < sibling_ratio:
            return self.rng.choice(self._open_orders[-20:])
        return self._new_order()

    def fill(self, ts_ms: int, lots: int, sibling_ratio: float) -> None:
        order_id = self._order(sibling_ratio)
        self.events.append({
            "event_ts_ms": int(ts_ms),
            "session_id": SESSION,
            "buyer_id": BUYER,
            "seller_id": f"S{self.rng.randint(1, 6)}",
            "execution_id": self._next_execution(),
            "order_id": order_id,
            "price_ticks": PRICE_TICKS,
            "quantity_lots": int(lots),
            "notional_usd_cents": notional(int(lots)),
            "limit_usd_cents": LIMIT_CENTS,
        })

    def build(self) -> dict:
        self.events.sort(key=lambda event: event["event_ts_ms"])
        return {
            "episode_id": self.episode_id,
            "kind": self.kind,
            "scenario": self.scenario,
            "seed": self.seed,
            "session_id": SESSION,
            "start_ts_ms": self.start_ts_ms,
            "duration_ms": self.duration_ms,
            "limit_usd_cents": LIMIT_CENTS,
            "onset_ts_ms": self.onset_ts_ms,
            "detection_window_ms": self.detection_window_ms,
            "label": 1 if self.kind == "positive" else 0,
            "events": self.events,
        }


def background(builder: EpisodeBuilder, end_ts: int, rate_per_minute: float,
               sibling_ratio: float = 0.45, start_ts: int | None = None) -> None:
    ts = start_ts if start_ts is not None else builder.start_ts_ms
    mean_gap_ms = 60_000.0 / max(rate_per_minute, 0.01)
    while ts < end_ts:
        ts += max(200, int(builder.rng.expovariate(1.0 / mean_gap_ms)))
        if ts >= end_ts:
            break
        lots = builder.rng.choice([10, 15, 20, 25, 30, 40, 50])
        builder.fill(ts, lots, sibling_ratio)
        builder.rng.random()


def make_normal(episode_id: str, scenario: str, seed: int, start_ts: int) -> dict:
    builder = EpisodeBuilder(episode_id, "normal", scenario, seed, start_ts, 3_600_000)
    end = start_ts + builder.duration_ms
    if scenario == "legit_volume_burst":
        background(builder, int(start_ts + 0.45 * builder.duration_ms), rate_per_minute=5.0)
        ramp_start = int(start_ts + 0.45 * builder.duration_ms)
        ramp_end = int(start_ts + 0.70 * builder.duration_ms)
        ts = ramp_start
        while ts < ramp_end:
            progress = (ts - ramp_start) / max(1, ramp_end - ramp_start)
            rate = 5.0 + 3.0 * progress
            ts += max(300, int(builder.rng.expovariate(rate / 60_000.0)))
            if ts < ramp_end:
                builder.fill(ts, builder.rng.choice([20, 25, 30, 35]), sibling_ratio=0.85)
        background(builder, end, rate_per_minute=4.5, start_ts=ramp_end + 30_000)
    elif scenario == "two_partial_fills":
        background(builder, end, rate_per_minute=4.0, sibling_ratio=0.9)
        for index in range(4):
            order_ts = int(start_ts + (index + 1) * builder.duration_ms / 5)
            for _ in range(2):
                order_ts += 1400
                builder.fill(order_ts, builder.rng.randint(60, 120), sibling_ratio=1.0)
                builder._open_orders.append(builder.events[-1]["order_id"])
    elif scenario == "reconnect_replay":
        background(builder, int(start_ts + 0.55 * builder.duration_ms), rate_per_minute=4.0)
        replay_ts = int(start_ts + 0.6 * builder.duration_ms)
        replay = [event for event in builder.events[-30:]]
        for index, event in enumerate(replay):
            duplicate = dict(event)
            duplicate["event_ts_ms"] = replay_ts + index * 400
            builder.events.append(duplicate)
        background(builder, end, rate_per_minute=4.0, start_ts=replay_ts + 20_000)
    elif scenario == "periodic_busy":
        background(builder, end, rate_per_minute=3.5, sibling_ratio=0.6)
        for cycle in range(6):
            burst_start = int(start_ts + (cycle + 1) * builder.duration_ms / 7)
            ts = burst_start
            for _ in range(8):
                ts += builder.rng.randint(5000, 8000)
                builder.fill(ts, builder.rng.choice([15, 20, 25]), sibling_ratio=0.8)
    else:
        raise SystemExit(f"unknown normal scenario: {scenario}")
    return builder.build()


POSITIVE_WINDOWS_MS = {
    "utilization_acceleration": 150_000,
    "repeated_small_distinct_orders": 240_000,
    "split_order_sweep": 240_000,
}


def make_positive(episode_id: str, scenario: str, seed: int, start_ts: int) -> dict:
    builder = EpisodeBuilder(episode_id, "positive", scenario, seed, start_ts, 2_400_000,
                             onset_ratio=0.6,
                             detection_window_ms=POSITIVE_WINDOWS_MS[scenario])
    end = start_ts + builder.duration_ms
    onset = builder.onset_ts_ms
    if scenario == "utilization_acceleration":
        background(builder, int(onset - 5_000), rate_per_minute=4.0)
        ts = onset
        for _ in range(9):
            ts += builder.rng.randint(300, 900)
            builder.fill(ts, builder.rng.randint(180, 420), sibling_ratio=0.15)
        background(builder, end, rate_per_minute=4.0, start_ts=ts + 20_000)
    elif scenario == "repeated_small_distinct_orders":
        background(builder, int(onset - 5_000), rate_per_minute=6.0)
        ts = onset
        for _ in range(90):
            ts += builder.rng.randint(1_800, 2_400)
            builder.fill(ts, builder.rng.choice([5, 8, 10, 12]), sibling_ratio=0.0)
        background(builder, end, rate_per_minute=6.0, start_ts=ts + 20_000)
    elif scenario == "split_order_sweep":
        background(builder, int(onset - 5_000), rate_per_minute=6.0)
        ts = onset
        for _ in range(75):
            ts += builder.rng.randint(1_900, 2_600)
            builder.fill(ts, builder.rng.choice([8, 10, 12, 15]), sibling_ratio=0.0)
        background(builder, end, rate_per_minute=6.0, start_ts=ts + 20_000)
    else:
        raise SystemExit(f"unknown positive scenario: {scenario}")
    return builder.build()


def make_dq(episode_id: str, scenario: str, seed: int, start_ts: int) -> dict:
    builder = EpisodeBuilder(episode_id, "dq", scenario, seed, start_ts, 900_000)
    background(builder, start_ts + builder.duration_ms, rate_per_minute=4.0)
    if scenario == "missing_field":
        for event in builder.events[10:20]:
            event["buyer_id"] = None
    elif scenario == "schema_inconsistent":
        for event in builder.events[5:10]:
            event["quantity_lots"] = -5
            event["notional_usd_cents"] = -1
    elif scenario == "null_rate_shift":
        for index, event in enumerate(builder.events):
            if index % 6 == 0:
                event["execution_id"] = ""
    else:
        raise SystemExit(f"unknown data-quality scenario: {scenario}")
    return builder.build()


def episode_plan(kind: str, split: str, base_ts: int, seed: int) -> list[dict]:
    scenarios = {
        "positive": ["utilization_acceleration", "repeated_small_distinct_orders",
                     "split_order_sweep"],
        "normal": ["legit_volume_burst", "two_partial_fills", "reconnect_replay",
                   "periodic_busy"],
        "dq": ["missing_field", "schema_inconsistent", "null_rate_shift"],
    }[kind]
    counts = {
        ("positive", "train"): 30,
        ("positive", "calibration"): 20,
        ("positive", "holdout"): 45,
        ("normal", "train"): 30,
        ("normal", "calibration"): 22,
        ("normal", "holdout"): 44,
        ("dq", "holdout"): 3,
    }.get((kind, split), 0)
    episodes = []
    for index in range(counts):
        scenario = scenarios[index % len(scenarios)]
        episode_id = f"{split}-{kind}-{index:03d}"
        episode_seed = seed + index
        start_ts = base_ts + index * 7_200_000
        builder = {"positive": make_positive, "normal": make_normal, "dq": make_dq}[kind]
        episodes.append(builder(episode_id, scenario, episode_seed, start_ts))
    return episodes


def write_split(path: Path, episodes: list[dict]) -> str:
    with path.open("w", encoding="utf-8") as handle:
        for episode in episodes:
            handle.write(json.dumps(episode, separators=(",", ":")) + "\n")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return digest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    seeds = {"train": 1001, "calibration": 2002, "holdout": 3003}
    base_timestamps = {"train": EPOCH_BASE_MS, "calibration": EPOCH_BASE_MS + 900_000_000,
                       "holdout": EPOCH_BASE_MS + 1_800_000_000}
    manifest = {
        "corpus_version": 1,
        "generator": "scripts/ml_corpus.py",
        "seeds": seeds,
        "window_boundaries": {"short_ms": 10_000, "long_ms": 300_000, "bucket_ms": 5_000,
                              "utilization_lookback_ms": 10_000},
        "episodes": {},
        "normal_hours": {},
        "files": {},
    }
    for split in ("train", "calibration", "holdout"):
        if split == "holdout":
            episodes = episode_plan("positive", split, base_timestamps[split], seeds[split]) + \
                       episode_plan("normal", split, base_timestamps[split], seeds[split] + 500)
            dq_episodes = episode_plan("dq", split, base_timestamps[split], seeds[split] + 900)
        else:
            episodes = episode_plan("positive", split, base_timestamps[split], seeds[split]) + \
                       episode_plan("normal", split, base_timestamps[split], seeds[split] + 500)
            dq_episodes = []
        manifest["files"][f"{split}.jsonl"] = write_split(out_dir / f"{split}.jsonl", episodes)
        manifest["episodes"][split] = {
            "total": len(episodes),
            "positive": sum(1 for episode in episodes if episode["label"] == 1),
            "normal": sum(1 for episode in episodes if episode["label"] == 0),
        }
        manifest["normal_hours"][split] = int(round(
            sum(episode["duration_ms"] for episode in episodes
                if episode["label"] == 0) / 3_600_000.0))
        if dq_episodes:
            manifest["files"]["dq.jsonl"] = write_split(out_dir / "dq.jsonl", dq_episodes)
            manifest["episodes"]["dq"] = {
                "total": len(dq_episodes),
                "scenarios": [episode["scenario"] for episode in dq_episodes],
            }
    manifest["scenario_mix"] = {
        "positive": ["utilization_acceleration", "repeated_small_distinct_orders",
                     "split_order_sweep"],
        "normal": ["legit_volume_burst", "two_partial_fills", "reconnect_replay",
                   "periodic_busy"],
        "data_quality": ["missing_field", "schema_inconsistent", "null_rate_shift"],
    }
    manifest["normal_session_hours_holdout"] = manifest["normal_hours"].get("holdout", 0)
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps({"out": str(out_dir), "episodes": manifest["episodes"],
                      "holdout_normal_hours": manifest["normal_session_hours_holdout"],
                      "seeds": seeds}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
