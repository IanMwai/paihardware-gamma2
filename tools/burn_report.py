#!/usr/bin/env python3
"""Per-phase DAQ vs NVML report for a burn run (staircase, levels, step).

    .venv/bin/python tools/burn_report.py /srv/pai/output/g2_burn_staircase_fp16_<stamp>
    .venv/bin/python tools/burn_report.py RUN --gpu-map /srv/pai/research/gpu-map.json --json report.json

For every phase in the run's workload/burn_phases.jsonl it prints the mean
power of each DAQ channel and each NVML GPU, with 10 s trimmed from both
ends of the phase so the averages are steady-state. Then, for a staircase:

* wiring check: the DAQ channel that rose when each card was loaded alone,
  against the GPU map, and the largest change on any other channel
  (crosstalk, or a second card warming up);
* PCIe-slot estimate per card: NVML minus the DAQ channel, at idle and under
  load. NVML reports the whole board; the shunts only see the 12 V cables,
  so the difference is roughly the power drawn through the slot (plus the
  NVML sensor's own error).

Alignment: burn logs phase times in UTC; the DAQ counts seconds from the
start of acquisition. The first load edge in the DAQ (any channel rising
50 W above its lead-in level) is matched to the first load phase in the log.
NVML timestamps are the GPU host's clock (UTC on gamma2). Reads the data at
1 s resolution; that is plenty for phases of 60 s or more.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gpu_power_monitor.utils import chunk_paths, open_chunk  # noqa: E402

TRIM_S = 10.0
EDGE_W = 50.0


def utc(text: str) -> dt.datetime:
    stamp = dt.datetime.fromisoformat(text)
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=dt.timezone.utc)


def read_phases(run: Path) -> list[dict]:
    starts, ends = {}, {}
    for line in (run / "workload" / "burn_phases.jsonl").read_text().splitlines():
        rec = json.loads(line)
        if "phase" in rec and "start" in rec:
            starts[rec["phase"]] = rec
        elif "phase" in rec and "end" in rec:
            ends[rec["phase"]] = rec
    phases = []
    for i in sorted(starts):
        rec = starts[i]
        if i not in ends:
            continue  # interrupted run: the last phase never finished
        phases.append({"phase": i, "kind": rec["kind"], "devices": rec.get("devices", []),
                       "duty": rec.get("duty"), "power_limit_w": rec.get("power_limit_w"),
                       "start": utc(rec["start"]), "end": utc(ends[i]["end"])})
    if not phases:
        raise SystemExit(f"{run}: no completed phases in workload/burn_phases.jsonl")
    return phases


def daq_seconds(run: Path) -> tuple[list[str], dict[int, list[float]]]:
    """1 s means of every gpuN_power_w column, keyed by whole seconds of DAQ time."""
    sums: dict[int, list[float]] = {}
    counts: dict[int, int] = {}
    labels: list[str] = []
    for path in chunk_paths(run):
        with open_chunk(path) as handle:
            reader = csv.reader(handle)
            header = next(reader)
            cols = [i for i, name in enumerate(header) if name.endswith("_power_w") and name != "total_power_w"]
            if not labels:
                labels = [header[i][: -len("_power_w")].upper() for i in cols]
            t_col = header.index("time_s")
            for row in reader:
                try:
                    second = int(float(row[t_col]))
                    values = [float(row[i]) for i in cols]
                except (ValueError, IndexError):
                    continue
                acc = sums.setdefault(second, [0.0] * len(cols))
                for k, v in enumerate(values):
                    acc[k] += v
                counts[second] = counts.get(second, 0) + 1
    return labels, {s: [v / counts[s] for v in acc] for s, acc in sums.items()}


def nvml_rows(run: Path) -> list[tuple[dt.datetime, int, float]]:
    path = run / "nvml" / "nvml.csv"
    if not path.exists():
        return []
    out = []
    with path.open(newline="") as handle:
        reader = csv.reader(handle, skipinitialspace=True)
        header = next(reader)
        t, i, p = header.index("timestamp"), header.index("index"), header.index("power.draw [W]")
        for row in reader:
            try:
                stamp = dt.datetime.strptime(row[t].strip(), "%Y/%m/%d %H:%M:%S.%f").replace(tzinfo=dt.timezone.utc)
                out.append((stamp, int(row[i]), float(row[p].split()[0])))  # 'nounits' or '123.4 W'
            except (ValueError, IndexError):
                continue
    return out


def mean(values):
    values = list(values)
    return sum(values) / len(values) if values else None


def analyse(run: Path, gpu_map: Path | None) -> dict:
    phases = read_phases(run)
    labels, daq = daq_seconds(run)
    if not daq:
        raise SystemExit(f"{run}: no DAQ data")
    seconds = sorted(daq)
    first_load = next((p for p in phases if p["kind"] == "load"), None)
    if first_load is None:
        raise SystemExit("no load phase to align on")
    # Lead-in level: the first 20 s of the DAQ record.
    base = [mean(daq[s][k] for s in seconds[:20]) for k in range(len(labels))]
    edge = next((s for s in seconds if any(daq[s][k] > base[k] + EDGE_W for k in range(len(labels)))), None)
    if edge is None:
        raise SystemExit("no load edge found in the DAQ data")
    offset = edge - first_load["start"].timestamp()   # daq_second = utc_epoch + offset
    nvml = nvml_rows(run)
    gpus = sorted({i for _, i, _ in nvml})
    for p in phases:
        lo, hi = p["start"].timestamp() + TRIM_S, p["end"].timestamp() - TRIM_S
        if hi <= lo:
            lo, hi = p["start"].timestamp(), p["end"].timestamp()
        window = [s for s in seconds if lo + offset <= s < hi + offset]
        p["daq_w"] = {labels[k]: mean(daq[s][k] for s in window) for k in range(len(labels))}
        p["nvml_w"] = {i: mean(w for stamp, j, w in nvml if j == i and lo <= stamp.timestamp() < hi) for i in gpus}
    report = {"run": run.name, "channels": labels, "nvml_gpus": gpus, "alignment_s": round(edge, 1), "phases": phases}

    mapping = {}
    if gpu_map and gpu_map.exists():
        mapping = {int(k): v.get("daq_label") for k, v in json.loads(gpu_map.read_text()).get("gpus", {}).items()}
    idle = [p for p in phases if p["kind"] == "idle"]
    checks = []
    for p in phases:
        if p["kind"] != "load" or len(p["devices"]) != 1:
            continue
        device = p["devices"][0]
        before = max((q for q in idle if q["end"] <= p["start"]), key=lambda q: q["end"], default=None)
        if before is None:
            continue
        rise = {c: (p["daq_w"][c] or 0) - (before["daq_w"][c] or 0) for c in labels}
        channel = max(rise, key=rise.get)
        others = max((abs(v) for c, v in rise.items() if c != channel), default=0.0)
        expected = mapping.get(device)
        nv_load, nv_idle = p["nvml_w"].get(device), before["nvml_w"].get(device)
        checks.append({
            "device": device, "channel": channel, "expected": expected,
            "wiring": "ok" if expected in (None, channel) else "MISMATCH",
            "rise_w": round(rise[channel], 1), "largest_other_change_w": round(others, 1),
            "daq_load_w": p["daq_w"][channel], "nvml_load_w": nv_load,
            "slot_estimate_load_w": None if nv_load is None else nv_load - p["daq_w"][channel],
            "daq_idle_w": before["daq_w"][channel], "nvml_idle_w": nv_idle,
            "slot_estimate_idle_w": None if nv_idle is None else nv_idle - before["daq_w"][channel],
        })
    report["single_card_checks"] = checks
    return report


def fmt(value, width=7):
    return f"{value:{width}.1f}" if isinstance(value, (int, float)) else " " * (width - 1) + "-"


def print_report(report: dict) -> None:
    labels, gpus = report["channels"], report["nvml_gpus"]
    print(f"{report['run']}  (first load edge at DAQ t = {report['alignment_s']} s)\n")
    head = f"{'#':>2} {'phase':<26}" + "".join(f"{c:>8}" for c in labels) + "  |" + "".join(f"{'nvml' + str(i):>8}" for i in gpus)
    print(head)
    print("-" * len(head))
    for p in report["phases"]:
        what = p["kind"]
        if p["kind"] == "load":
            what += " " + ",".join(map(str, p["devices"]))
            if p.get("duty") not in (None, 1, 1.0):
                what += f" duty {p['duty']:g}"
            if p.get("power_limit_w"):
                what += f" cap {p['power_limit_w']:g}W"
        print(f"{p['phase']:>2} {what:<26}" + "".join(f" {fmt(p['daq_w'][c])}" for c in labels)
              + "  |" + "".join(f" {fmt(p['nvml_w'].get(i))}" for i in gpus))
    checks = report.get("single_card_checks") or []
    if checks:
        print("\nOne card at a time (W; slot estimate = NVML board power - DAQ cable power):")
        print(f"{'GPU':>4} {'channel':>8} {'map':>6} {'wiring':>8} {'rise':>7} {'other':>7}"
              f" {'slot@idle':>10} {'slot@load':>10}")
        for c in checks:
            print(f"{c['device']:>4} {c['channel']:>8} {c['expected'] or '-':>6} {c['wiring']:>8} {fmt(c['rise_w'])}"
                  f" {fmt(c['largest_other_change_w'])} {fmt(c['slot_estimate_idle_w'], 10)} {fmt(c['slot_estimate_load_w'], 10)}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run", type=Path)
    ap.add_argument("--gpu-map", type=Path, default=Path("/srv/pai/research/gpu-map.json"))
    ap.add_argument("--json", type=Path, help="also write the report as JSON")
    args = ap.parse_args(argv)
    report = analyse(args.run, args.gpu_map)
    print_report(report)
    if args.json:
        def default(o):
            return o.isoformat() if isinstance(o, dt.datetime) else str(o)
        args.json.write_text(json.dumps(report, indent=2, default=default))
        print(f"\n[INFO] Wrote {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
