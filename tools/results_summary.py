#!/usr/bin/env python3
"""Per-workload power summary from a dataset index (`pai dataset index` output).

    python3 tools/results_summary.py ~/dataset-preview/index.csv --prefix g2_research_v1 --out ~/v1-results

Groups runs by name without the seed and timestamp (g2_research_v1_qa_busy_s17
and _s29 and _s41 form one workload), then reports, per workload: how many
seeds, the run length, mean and peak power, energy per hour, and how much the
seeds disagree (standard deviation of the mean power across seeds, in W and
as a percentage). Power is the sum over the DAQ channels the run measured
(one card for single-GPU runs, four for the four-GPU ones; see `channels`).
Cable power only: the PCIe slot's share is not in these numbers.

Writes summary.csv and summary.md (a table to paste into the write-up), and,
when matplotlib is installed, mean_power.png. Standard library otherwise.
"""
from __future__ import annotations

import argparse
import csv
import math
import re
from pathlib import Path

STAMP = re.compile(r"_\d{8}_\d{6}(?:_\d+)?$")
SEED = re.compile(r"_s(\d+)$")


def num(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def group_key(run_id: str, prefix: str) -> tuple[str, str | None]:
    base = STAMP.sub("", run_id)
    seed = SEED.search(base)
    if seed:
        base = base[: seed.start()]
    if prefix and base.startswith(prefix + "_"):
        base = base[len(prefix) + 1:]
    return base, seed.group(1) if seed else None


def summarise(rows: list[dict], prefix: str) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for row in rows:
        if prefix and not row["run_id"].startswith(prefix):
            continue
        key, seed = group_key(row["run_id"], prefix)
        groups.setdefault(key, []).append(dict(row, seed=seed))
    out = []
    for key, items in groups.items():
        means = [m for m in (num(r["average_power_w"]) for r in items) if m is not None]
        peaks = [p for p in (num(r["peak_power_w"]) for r in items) if p is not None]
        hours = [d / 3600 for d in (num(r["duration_s"]) for r in items) if d]
        if not means:
            continue
        avg = sum(means) / len(means)
        sd = math.sqrt(sum((m - avg) ** 2 for m in means) / (len(means) - 1)) if len(means) > 1 else None
        out.append({
            "workload": key, "category": key.split("_")[0], "runs": len(items),
            "seeds": ",".join(sorted(r["seed"] for r in items if r["seed"])) or "-",
            "channels": items[0].get("daq_gpus") or "-",
            "hours_each": round(sum(hours) / len(hours), 2) if hours else None,
            "mean_power_w": round(avg, 1), "seed_sd_w": None if sd is None else round(sd, 1),
            "seed_sd_pct": None if sd is None or not avg else round(100 * sd / avg, 1),
            "peak_power_w": round(max(peaks), 1) if peaks else None,
            "wh_per_hour": round(avg, 1),
        })
    order = ["idle", "transition", "tokens", "qa", "summary", "code", "embedding", "vision", "train",
             "forecast", "checkpoint", "four", "burstgpt", "mixed"]
    out.sort(key=lambda r: (order.index(r["category"]) if r["category"] in order else len(order), r["workload"]))
    return out


COLUMNS = ["workload", "runs", "seeds", "channels", "hours_each", "mean_power_w", "seed_sd_w", "seed_sd_pct",
           "peak_power_w"]


def write(summary: list[dict], out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    paths = [out / "summary.csv", out / "summary.md"]
    with paths[0].open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(summary[0]) if summary else COLUMNS)
        writer.writeheader()
        writer.writerows(summary)
    lines = ["| " + " | ".join(COLUMNS) + " |", "|" + "---|" * len(COLUMNS)]
    for r in summary:
        lines.append("| " + " | ".join("-" if r[c] is None else str(r[c]) for c in COLUMNS) + " |")
    paths[1].write_text("\n".join(lines) + "\n")
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return paths
    fig, ax = plt.subplots(figsize=(10, max(4, 0.28 * len(summary))))
    names = [r["workload"] for r in summary][::-1]
    means = [r["mean_power_w"] for r in summary][::-1]
    errs = [r["seed_sd_w"] or 0 for r in summary][::-1]
    ax.barh(names, means, xerr=errs, color="#4a7bb7", ecolor="#333333", capsize=2)
    ax.set_xlabel("mean cable power, W (bars: spread across seeds, 1 SD)")
    ax.tick_params(axis="y", labelsize=7)
    fig.tight_layout()
    fig.savefig(out / "mean_power.png", dpi=150)
    paths.append(out / "mean_power.png")
    return paths


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("index", type=Path, help="index.csv from `pai dataset index`")
    ap.add_argument("--prefix", default="g2_research_v1", help="only runs whose id starts with this ('' for all)")
    ap.add_argument("--out", type=Path, default=Path("v1-results"))
    args = ap.parse_args(argv)
    with args.index.open(newline="") as handle:
        rows = list(csv.DictReader(handle))
    summary = summarise(rows, args.prefix)
    for path in write(summary, args.out):
        print(f"[INFO] Wrote {path}")
    print(f"[INFO] {len(summary)} workloads from {sum(r['runs'] for r in summary)} runs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
