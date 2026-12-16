import csv
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "collect-metrics.py"


def load_collect_metrics():
    spec = importlib.util.spec_from_file_location("collect_metrics", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def _fake_series(value: str):
    return [{"metric": {}, "values": [[1700000000, value], [1700000005, value]]}]


def test_main_exports_valid_range_data(tmp_path, monkeypatch):
    mod = load_collect_metrics()
    values_by_query = {
        mod.QUERIES["replicas_desired"]: "2",
        mod.QUERIES["replicas_available"]: "2",
        mod.QUERIES["cpu_cores"]: "0.25",
        mod.QUERIES["memory_bytes"]: "104857600",
        mod.QUERIES["queue_length"]: "3",
        mod.QUERIES["in_flight"]: "2",
        mod.QUERIES["app_rps"]: "12.5",
    }

    def fake_fetch_range(base, query, start, end, step, timeout):
        return _fake_series(values_by_query[query])

    monkeypatch.setattr(mod, "fetch_range", fake_fetch_range)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "collect-metrics.py",
            "--start",
            "1700000000",
            "--end",
            "1700000010",
            "--step",
            "5",
            "--output",
            str(tmp_path),
        ],
    )

    rc = mod.main()

    assert rc == 0
    csv_path = tmp_path / "prometheus_timeseries.csv"
    coverage_path = tmp_path / "prometheus_coverage.json"
    assert csv_path.exists()
    assert coverage_path.exists()

    with csv_path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 2
    assert rows[0]["timestamp"] == "1700000000.0"
    assert rows[0]["replicas_available"] == "2.0"
    assert rows[0]["cpu_cores"] == "0.25"
    assert rows[0]["app_rps"] == "12.5"

    coverage_doc = json.loads(coverage_path.read_text(encoding="utf-8"))
    assert coverage_doc["step_seconds"] == 5
    for metric in mod.QUERIES:
        assert coverage_doc["coverage"][metric]["available"] is True
        assert coverage_doc["coverage"][metric]["series"] == 1


def test_main_default_mode_warns_and_returns_zero_when_cpu_and_memory_missing(
    tmp_path, monkeypatch, capsys
):
    mod = load_collect_metrics()
    missing_queries = {mod.QUERIES["cpu_cores"], mod.QUERIES["memory_bytes"]}

    def fake_fetch_range(base, query, start, end, step, timeout):
        if query in missing_queries:
            return []
        return _fake_series("1")

    monkeypatch.setattr(mod, "fetch_range", fake_fetch_range)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "collect-metrics.py",
            "--start",
            "1700000000",
            "--end",
            "1700000010",
            "--output",
            str(tmp_path),
        ],
    )

    rc = mod.main()
    captured = capsys.readouterr()

    assert rc == 0
    assert "WARN" in captured.err


@pytest.mark.parametrize(
    "missing_metrics",
    [
        ("cpu_cores", "memory_bytes"),
        ("replicas_available", "cpu_cores", "memory_bytes"),
    ],
)
def test_main_strict_mode_returns_3_when_required_metrics_missing(
    tmp_path, monkeypatch, capsys, missing_metrics
):
    mod = load_collect_metrics()
    missing_queries = {mod.QUERIES[m] for m in missing_metrics}

    def fake_fetch_range(base, query, start, end, step, timeout):
        if query in missing_queries:
            return []
        return _fake_series("1")

    monkeypatch.setattr(mod, "fetch_range", fake_fetch_range)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "collect-metrics.py",
            "--start",
            "1700000000",
            "--end",
            "1700000010",
            "--output",
            str(tmp_path),
            "--strict",
        ],
    )

    rc = mod.main()
    captured = capsys.readouterr()

    assert rc == 3
    assert "ERROR" in captured.err
    for metric in missing_metrics:
        assert metric in captured.err


def test_main_strict_mode_returns_zero_when_required_metrics_available(
    tmp_path, monkeypatch
):
    mod = load_collect_metrics()

    def fake_fetch_range(base, query, start, end, step, timeout):
        if query == mod.QUERIES["app_rps"]:
            return []
        return _fake_series("1")

    monkeypatch.setattr(mod, "fetch_range", fake_fetch_range)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "collect-metrics.py",
            "--start",
            "1700000000",
            "--end",
            "1700000010",
            "--output",
            str(tmp_path),
            "--strict",
        ],
    )

    assert mod.main() == 0


def test_main_returns_2_when_all_metrics_empty(tmp_path, monkeypatch, capsys):
    mod = load_collect_metrics()
    monkeypatch.setattr(mod, "fetch_range", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "collect-metrics.py",
            "--start",
            "1700000000",
            "--end",
            "1700000010",
            "--output",
            str(tmp_path),
        ],
    )

    rc = mod.main()
    captured = capsys.readouterr()

    assert rc == 2
    assert "ERROR" in captured.err
