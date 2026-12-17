"""tools/burn_report.py on a synthetic staircase: alignment, wiring check, slot estimate."""
import datetime as dt
import gzip
import importlib.util
import json
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location("burn_report", Path(__file__).resolve().parents[1] / "tools" / "burn_report.py")
report = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(report)

T0 = dt.datetime(2026, 12, 15, 2, 0, 0, tzinfo=dt.timezone.utc)
IDLE = {"GPU1": 20.0, "GPU2": 18.0, "GPU3": 22.0, "GPU4": 19.0}
# nvidia-smi index -> DAQ channel; deliberately not in order, as on a real rig
WIRING = {0: "GPU2", 1: "GPU1", 2: "GPU3", 3: "GPU4"}
SLOT = {0: 30.0, 1: 40.0, 2: 35.0, 3: 45.0}


def make_run(tmp_path, daq_lead=7.0):
    """lead-in 60 s, then each card alone for 60 s with 30 s gaps; the DAQ starts daq_lead s before burn."""
    run = tmp_path / "g2_burn_staircase_fp16_20261215_020000"
    (run / "workload").mkdir(parents=True)
    (run / "nvml").mkdir()
    plan = [("idle", 60, [])]
    for d in range(4):
        plan += [("load", 60, [d]), ("idle", 30, [])]
    phases, t = [], 0.0
    lines = [json.dumps({"devices": {}, "started": T0.isoformat()})]
    for i, (kind, secs, devs) in enumerate(plan):
        start, end = T0 + dt.timedelta(seconds=t), T0 + dt.timedelta(seconds=t + secs)
        lines.append(json.dumps({"kind": kind, "seconds": secs, "devices": devs, "duty": 1.0 if devs else 0.0,
                                 "power_limit_w": None, "phase": i, "planned_s": secs, "start": start.isoformat()}))
        lines.append(json.dumps({"phase": i, "kind": kind, "end": end.isoformat(), "actual_s": secs}))
        phases.append((t, t + secs, devs))
        t += secs
    (run / "workload" / "burn_phases.jsonl").write_text("\n".join(lines) + "\n")

    def loaded(at):
        return next((devs for a, b, devs in phases if a <= at < b), [])

    rows = ["time_s," + ",".join(f"gpu{i}_voltage_v,gpu{i}_current_a,gpu{i}_power_w" for i in range(1, 5)) + ",total_power_w"]
    hz = 20
    for n in range(int((t + daq_lead + 5) * hz)):
        ts = n / hz
        devs = loaded(ts - daq_lead)
        power = {c: IDLE[c] + (230.0 if any(WIRING[d] == c for d in devs) else 0.0) for c in IDLE}
        cells = []
        for c in ("GPU1", "GPU2", "GPU3", "GPU4"):
            cells += ["12.1", f"{power[c] / 12.1:.4f}", f"{power[c]:.3f}"]
        rows.append(f"{ts:.4f}," + ",".join(cells) + f",{sum(power.values()):.3f}")
    (run / "nidaq_Dev1_20261215_020000000_to_021000000.csv.gz").write_bytes(gzip.compress("\n".join(rows).encode()))

    nv = ["timestamp, index, uuid, name, power.draw [W], utilization.gpu [%]"]
    for s in range(int(t * 10)):
        at = s / 10
        stamp = (T0 + dt.timedelta(seconds=at)).strftime("%Y/%m/%d %H:%M:%S.%f")[:-3]
        devs = loaded(at)
        for d in range(4):
            cable = IDLE[WIRING[d]] + (230.0 if d in devs else 0.0)
            nv.append(f"{stamp}, {d}, GPU-{d}, NVIDIA TITAN RTX, {cable + SLOT[d]:.2f} W, 0 %")
    (run / "nvml" / "nvml.csv").write_text("\n".join(nv) + "\n")
    gpu_map = tmp_path / "gpu-map.json"
    gpu_map.write_text(json.dumps({"verified": True, "gpus": {str(d): {"daq_label": c} for d, c in WIRING.items()}}))
    return run, gpu_map


def test_staircase_wiring_and_slot_estimates(tmp_path, capsys):
    run, gpu_map = make_run(tmp_path)
    result = report.analyse(run, gpu_map)
    assert abs(result["alignment_s"] - 67) <= 1           # 60 s lead-in + 7 s DAQ head start
    checks = {c["device"]: c for c in result["single_card_checks"]}
    assert set(checks) == {0, 1, 2, 3}
    for d, c in checks.items():
        assert c["channel"] == WIRING[d] and c["wiring"] == "ok"
        assert abs(c["rise_w"] - 230) < 2 and c["largest_other_change_w"] < 2
        assert abs(c["slot_estimate_load_w"] - SLOT[d]) < 2 and abs(c["slot_estimate_idle_w"] - SLOT[d]) < 2
    report.print_report(result)
    out = capsys.readouterr().out
    assert "MISMATCH" not in out and "slot@load" in out


def test_wrong_gpu_map_is_flagged(tmp_path):
    run, gpu_map = make_run(tmp_path)
    data = json.loads(gpu_map.read_text())
    data["gpus"]["0"]["daq_label"], data["gpus"]["1"]["daq_label"] = "GPU1", "GPU2"   # swapped
    gpu_map.write_text(json.dumps(data))
    checks = {c["device"]: c for c in report.analyse(run, gpu_map)["single_card_checks"]}
    assert checks[0]["wiring"] == "MISMATCH" and checks[1]["wiring"] == "MISMATCH"
    assert checks[2]["wiring"] == "ok"
