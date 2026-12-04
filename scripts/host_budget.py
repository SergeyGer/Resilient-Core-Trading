#!/usr/bin/env python3
"""Memory-budget planner and capability probe for a 64 GiB certification laptop.

The declared host profile is a 64 GiB laptop (native Linux or WSL2) with an NVMe-backed filesystem.
This script renders the planned partition, validates that the running environment fits it, measures
the local fsync latency tail (the decisive property for the durable-reply latency gate) and prints
the exact certification command. It is read-only except for a temporary 8 KiB probe file.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUDGET_PATH = ROOT / "deploy" / "laptop" / "memory-budget.json"
GIB = 1024 ** 3
PROBE_BYTES = 8 * 1024


def gib(value: int) -> float:
    return round(value / GIB, 1)


def read_meminfo() -> dict:
    if not Path("/proc/meminfo").exists():
        return _windows_meminfo()
    info = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, rest = line.split(":", 1)
        info[key] = int(rest.split()[0]) * 1024
    return info


def _windows_meminfo() -> dict:
    """Total and available memory on Windows through ctypes (no external dependency)."""
    import ctypes

    class MemoryStatus(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("memory_load", ctypes.c_ulong),
                    ("total_phys", ctypes.c_ulonglong), ("avail_phys", ctypes.c_ulonglong),
                    ("total_page_file", ctypes.c_ulonglong), ("avail_page_file", ctypes.c_ulonglong),
                    ("total_virtual", ctypes.c_ulonglong), ("avail_virtual", ctypes.c_ulonglong),
                    ("avail_extended_virtual", ctypes.c_ulonglong)]

    status = MemoryStatus()
    status.length = ctypes.sizeof(MemoryStatus)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return {"MemTotal": int(status.total_phys), "MemAvailable": int(status.avail_phys),
            "MemFree": int(status.avail_phys)}


def fsync_probe(directory: Path, samples: int = 40) -> dict:
    latencies = []
    path = directory / ".fsync-probe"
    try:
        for _ in range(samples):
            with open(path, "wb") as handle:
                handle.write(b"x" * PROBE_BYTES)
                handle.flush()
                started = time.perf_counter()
                os.fsync(handle.fileno())
                latencies.append((time.perf_counter() - started) * 1000.0)
        with open(path, "wb") as handle:
            handle.write(b"x" * PROBE_BYTES)
            handle.flush()
            # fdatasync is Unix-only; Windows uses fsync for the same durability point.
            getattr(os, "fdatasync", os.fsync)(handle.fileno())
    finally:
        path.unlink(missing_ok=True)
    ordered = sorted(latencies)
    return {
        "samples": len(ordered),
        "p50_ms": round(statistics.median(ordered), 3),
        "p95_ms": round(ordered[int(len(ordered) * 0.95) - 1], 3),
        "p99_ms": round(ordered[int(len(ordered) * 0.99) - 1], 3),
        "max_ms": round(ordered[-1], 3),
    }


def filesystem_record() -> dict:
    mounted = shutil.disk_usage(ROOT)
    return {
        "root": str(ROOT),
        "total_gib": gib(mounted.total),
        "free_gib": gib(mounted.free),
    }


def load_budget() -> dict:
    return json.loads(BUDGET_PATH.read_text())


def render_budget(budget: dict, meminfo: dict) -> None:
    total = meminfo["MemTotal"]
    print(f"host: {os.environ.get('HOST_LABEL', 'certification-host-class')} | "
          f"kernel {platform.release()} | CPU {os.cpu_count()} | "
          f"RAM {gib(total)} GiB | free {gib(meminfo['MemAvailable'])} GiB available")
    print(f"\nplanned partition for a 64 GiB certification laptop "
          f"({budget['profile']}):")
    planned = 0
    print(f"  {'component':40s} {'GiB':>6s}")
    for item in budget["components"]:
        planned += item["gib"]
        print(f"  {item['name']:40s} {item['gib']:6.1f}")
    print(f"  {'TOTAL PLANNED':40s} {planned:6.1f}")
    print(f"  {'reserve for the OS and unexpected work':40s} "
          f"{budget['reserve_gib']:6.1f}")
    print(f"  {'GRAND TOTAL':40s} {planned + budget['reserve_gib']:6.1f}")
    if total > 0:
        print(f"\nthis machine has {gib(total)} GiB: "
              f"{'fits the 64 GiB profile' if total >= 60 * GIB else 'DOES NOT fit the 64 GiB profile'}")


def render_capability(budget: dict, fsync: dict, meminfo: dict, filesystem: dict) -> dict:
    target = budget["fsync_target"]
    feasible = fsync["p99_ms"] <= target["p99_ms"]
    result = {
        "schema_version": 1,
        "profile": budget["profile"],
        "host": {
            "node": os.environ.get("HOST_LABEL", "certification-host-class"),
            "kernel": platform.release(),
            "cpu_count": os.cpu_count(), "memory_gib": gib(meminfo["MemTotal"]),
            "available_gib": gib(meminfo["MemAvailable"]), "filesystem": filesystem,
            "java": subprocess.run(["java", "-version"], capture_output=True,
                                   text=True).stderr.splitlines()[0],
        },
        "fsync": fsync,
        "fsync_target": target,
        "durable_latency_feasible": feasible,
        "conclusion": ("the NVMe fsync tail supports the durable-reply latency budget; "
                       "run the full certification with `make certify-laptop`"
                       if feasible else
                       "the fsync tail is too large for the 10 ms durable-reply budget; "
                       "record the measured limit and keep this host for capacity evidence"),
    }
    print("\nfsync probe (the decisive durable-reply property):")
    print(f"  p50 {fsync['p50_ms']} ms | p95 {fsync['p95_ms']} ms | "
          f"p99 {fsync['p99_ms']} ms | max {fsync['max_ms']} ms")
    print(f"  target for the 10 ms durable-reply gate: fsync p99 <= {target['p99_ms']} ms "
          f"-> {'FEASIBLE' if feasible else 'NOT FEASIBLE'}")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="print the machine-readable report")
    parser.add_argument("--check", action="store_true",
                        help="exit non-zero when the running environment cannot fit the profile")
    parser.add_argument("--out", default=None, help="write the report to this path")
    args = parser.parse_args()
    budget = load_budget()
    meminfo = read_meminfo()
    fsync = fsync_probe(ROOT / "runs" if (ROOT / "runs").exists() else ROOT)
    filesystem = filesystem_record()
    if not args.json:
        render_budget(budget, meminfo)
        report = render_capability(budget, fsync, meminfo, filesystem)
        print(f"\ncertification command: {budget['certification_command']}")
        print("evidence to attach: runs/certify-<run-id>/ (manifest.json + raw/*.json) "
              "and the JSON report from this script")
    else:
        report = render_capability(budget, fsync, meminfo, filesystem)
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2) + "\n")
    if args.check:
        fits = meminfo["MemTotal"] >= 60 * GIB
        return 0 if fits else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
