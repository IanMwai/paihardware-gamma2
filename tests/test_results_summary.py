import csv
import importlib.util
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location("results_summary", Path(__file__).resolve().parents[1] / "tools" / "results_summary.py")
rs = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(rs)


def test_groups_seeds_and_reports_spread(tmp_path):
    index = tmp_path / "index.csv"
    rows = [("g2_research_v1_qa_busy_s17_20261026_051822", 150, 230), ("g2_research_v1_qa_busy_s29_20261114_110203", 154, 240),
            ("g2_research_v1_qa_busy_s41_20261115_080831", 152, 235), ("g2_research_v1_mixed_24h_20261117_123201", 400, 900),
            ("g2_nhpp_qwen7b_sin_1h_20261019_000000", 120, 200)]
    with index.open("w", newline="") as handle:
        w = csv.writer(handle)
        w.writerow(["run_id", "average_power_w", "peak_power_w", "duration_s", "daq_gpus"])
        for run, avg, peak in rows:
            w.writerow([run, avg, peak, 1800, "GPU2"])
    summary = {r["workload"]: r for r in rs.summarise(list(csv.DictReader(index.open())), "g2_research_v1")}
    assert set(summary) == {"qa_busy", "mixed_24h"}          # other campaigns left out by the prefix
    qa = summary["qa_busy"]
    assert qa["runs"] == 3 and qa["seeds"] == "17,29,41" and qa["mean_power_w"] == 152.0
    assert qa["seed_sd_w"] == 2.0 and qa["peak_power_w"] == 240.0 and qa["hours_each"] == 0.5
    assert summary["mixed_24h"]["seed_sd_w"] is None
    paths = rs.write(list(summary.values()), tmp_path / "out")
    assert "| qa_busy | 3 | 17,29,41 |" in (tmp_path / "out" / "summary.md").read_text()
