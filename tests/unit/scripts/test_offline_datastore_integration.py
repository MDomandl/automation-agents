"""BT/RUN CLI and V1 contracts under the existing M1.20 isolation guard."""

import csv
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
import gzip
from hashlib import sha256
import importlib
from io import StringIO
import json
import math
import os
from pathlib import Path
from shutil import copytree
import sys

import pytest


AP2A_ID = "sha256:e05daa9e3b4cb43f630945434632de0dd3e2f1a2d3d1108245c543039af7e14e"


@pytest.fixture
def apps(m1_isolation):
    return importlib.import_module("aktien_oop.backtest"), importlib.import_module("aktien_oop.main")


@pytest.fixture
def make_package(m1_isolation):
    from aktien_oop.market_data_validation import trading_calendar
    from aktien_oop.price_datastore import compute_dataset_id
    import pandas as pd

    def build(*, gap=None, omit=None, benchmark_calendar="XETR", start=date(2022, 1, 3)):
        directory = m1_isolation.root / "package"
        directory.mkdir()
        end = date(2025, 5, 5)
        manifest = {
            "schema_version": 1, "purpose": "strategy_research", "binding_eligible": False,
            "price_history_provenance": "provider_point_in_time_unverified",
            "universe_provenance": "universe_point_in_time_unverified",
            "source": "synthetic AP2b test", "library": {"name": "fixture", "version": "1"},
            "request": {"start": str(start), "end_exclusive": "2025-05-06"},
            "retrieved_at": "2025-05-07T00:00:00+00:00", "series": {},
        }
        files = {
            "universe.json": b'{"as_of":"2025-05-05","tickers":["AAA","BBB"]}',
            "sectors.csv": b"ticker,sector\nAAA,Technology\nBBB,Financials\n",
        }
        roles = {
            "strategy_close": (("AAA", "BBB"), "XNYS", "adjusted_close"),
            "regime_close": (("^GSPC",), "XNYS", "provider_close"),
            "benchmark_close": (("SPY",), "XNYS", "adjusted_close"),
            "benchmark2_close": (("SXR8.DE",), benchmark_calendar, "adjusted_close"),
        }
        for role, (tickers, venue, basis) in roles.items():
            if role == omit:
                continue
            sessions = trading_calendar(venue, start, end, role).sessions_in_range(pd.Timestamp(start), pd.Timestamp(end))
            manifest["series"][role] = {"tickers": tickers, "calendar": venue, "price_basis": basis,
                                        "start": str(sessions[0].date()), "end": str(sessions[-1].date())}
            text = StringIO()
            writer = csv.writer(text, lineterminator="\n")
            writer.writerow(("date", *tickers))
            for idx, session in enumerate(sessions):
                row = [str(session.date())]
                for i, ticker in enumerate(tickers):
                    price = 100 + idx * (0.25 + 0.1 * i) + math.sin(idx / 8 + i)
                    row.append("" if gap == (ticker, str(session.date())) else price)
                writer.writerow(row)
            files[f"prices-{role}.csv.gz"] = gzip.compress(text.getvalue().encode(), mtime=0)
        manifest["sha256"] = {name: sha256(data).hexdigest() for name, data in files.items()}
        manifest["dataset_id"] = compute_dataset_id(manifest)
        for name, data in files.items():
            (directory / name).write_bytes(data)
        (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return directory, manifest["dataset_id"]

    return build


def invoke(app, kind, monkeypatch, capsys, root, package, dataset_id, *, day="2025-04-30",
           execute="2025-05-02T04:00:00Z", pin=True, extra=()):
    ai = Path(os.environ["AI_AGENTS_ROOT"]) / "aktien_oop"
    config = ai / ("backtest_config.toml" if kind == "BT" else "configs/runner_config.toml")
    args = [kind, "--config", str(config), "--save-dir", str(root / kind),
            "--decisions-dir", str(root / f"{kind}-decisions")]
    if kind == "BT":
        args += ["--start", day[:7] + "-25", "--end", execute,
                 "--benchmark", "SXR8.DE", "--benchmark2", "SPY"]
    else:
        args += ["--as-of", day, "--period", "800d"]
        if execute:
            args += ["--execution-as-of", execute]
    if pin:
        args += ["--price-package", str(package), "--dataset-id", dataset_id]
    monkeypatch.setattr(sys, "argv", args + list(extra))
    try:
        app.main()
    except Exception as error:
        result = error
    else:
        result = None
    output = capsys.readouterr().out
    lines = [line.partition(" ")[2] for line in output.splitlines() if line.startswith("[PRICE_PACKAGE] ")]
    assert len(lines) == int(pin)
    return (json.loads(lines[0]) if pin else None), result


def check_same_data(bt, run, dataset_id):
    for evidence in (bt, run):
        assert evidence["dataset_id"] == evidence["manifest_id"] == dataset_id
        assert evidence["status"] == "verified"
        assert evidence["purpose"] == "strategy_research" and evidence["binding_eligible"] is False
        assert evidence["execution_status"] == "validated_model_close"
        assert evidence["execution_available_at"] == "2025-05-02T04:00:00+00:00"
        assert evidence["decision_confirmed"] is True
    for purpose in ("regime", "signal", "execution"):
        bt_window, = [item for item in bt["windows"] if item["use"] == purpose]
        run_window, = [item for item in run["windows"] if item["use"] == purpose]
        assert bt_window == run_window
    assert bt["universe"] == run["universe"]
    assert bt["sectors"] == run["sectors"]


def test_real_entry_points_share_synthetic_signal_regime_and_execution(apps, make_package, m1_isolation,
                                                               monkeypatch, capsys):
    package, pin = make_package()
    evidence = []
    for app, kind in zip(apps, ("BT", "RUN"), strict=True):
        receipt, error = invoke(app, kind, monkeypatch, capsys, m1_isolation.root, package, pin)
        assert error is None, repr(error)
        evidence.append(receipt)
        bundle, = (m1_isolation.root / f"{kind}-decisions").glob("*.json")
        bundled = json.loads(bundle.read_text(encoding="utf-8"))
        assert bundled["execution_available_at"] == "2025-05-02T04:00:00+00:00"
        bundle_package = bundled["configuration_evidence"]["runtime"]["price_package"]
        assert bundle_package["dataset_id"] == pin
        assert bundle_package["events"][-1]["execution_status"] == "validated_model_close"
    bt, run = evidence
    check_same_data(bt, run, pin)
    xetra, us = [window for window in bt["windows"] if window["use"] == "benchmark"]
    assert (xetra["calendar"], us["calendar"]) == ("XETR", "XNYS")
    assert (xetra["sessions"], us["sessions"]) == (1, 2)  # 1 May is XETR-only holiday.
    assert not m1_isolation.caches


def test_pending_has_no_execution_price_then_confirms_at_d6(apps, make_package, m1_isolation,
                                                         monkeypatch, capsys):
    package, pin = make_package()
    root = m1_isolation.root
    receipt, error = invoke(apps[1], "RUN", monkeypatch, capsys, root, package, pin, execute=None)
    assert error is None
    assert receipt["execution_status"] == "pending" and receipt["decision_confirmed"] is False
    assert not any(item["use"] == "execution" for item in receipt["windows"])
    pending, = (root / "RUN" / pin.replace("sha256:", "offline-")).glob("RUN_timing_pending_*.json")
    assert json.loads(pending.read_text(encoding="utf-8"))["dataset_id"] == pin
    assert not (root / "RUN-decisions").exists()
    receipt, error = invoke(apps[1], "RUN", monkeypatch, capsys, root, package, pin)
    assert error is None
    assert receipt["execution_status"] == "validated_model_close"
    assert not pending.exists()
    assert not m1_isolation.caches


def test_missing_execution_price_cannot_consume_pending_state(apps, make_package, m1_isolation,
                                                            monkeypatch, capsys):
    package, pin = make_package(gap=("AAA", "2025-05-01"))
    root = m1_isolation.root
    receipt, error = invoke(apps[1], "RUN", monkeypatch, capsys, root, package, pin, execute=None)
    assert error is None and receipt["execution_status"] == "pending"
    state = root / "RUN" / pin.replace("sha256:", "offline-")
    pending, = state.glob("RUN_timing_pending_*.json")
    before = pending.read_bytes()
    receipt, error = invoke(apps[1], "RUN", monkeypatch, capsys, root, package, pin)
    assert receipt["status"] == "blocked" and receipt["decision_confirmed"] is False
    assert [item["code"] for item in error.diagnostics] == ["PACKAGE_MISSING_PRICE"]
    assert pending.read_bytes() == before
    assert not list(state.glob("portfolio_*.csv"))
    assert not m1_isolation.caches


def test_bt_valuation_and_enabled_legacy_diagnostic_use_the_package(apps, make_package, m1_isolation,
                                                                   monkeypatch, capsys):
    package, pin = make_package()
    root = m1_isolation.root
    receipt, error = invoke(apps[0], "BT", monkeypatch, capsys, root, package, pin,
                            execute="2025-05-06T04:00:00Z", extra=["--legacy-exposure-diagnostics"])
    assert error is None, repr(error)
    assert receipt["status"] == "verified"
    valuation, = [item for item in receipt["windows"] if item["use"] == "valuation"]
    assert valuation["used_start"] == "2025-05-01" and valuation["used_end"] == "2025-05-05"
    diagnostic, = [item for item in receipt["windows"] if item["use"] == "legacy_diagnostic"]
    assert diagnostic["role"] == "benchmark2_close" and diagnostic["calendar"] == "XETR"
    legacy_file, = (root / "BT").glob("*_legacy_exposure_diagnostic.json")
    assert json.loads(legacy_file.read_text(encoding="utf-8"))["status"] == "available"
    assert not m1_isolation.caches


@pytest.mark.parametrize(("scenario", "expected"), [
    ("id", "PACKAGE_DATASET_ID_MISMATCH"),
    ("hash", "PACKAGE_HASH_MISMATCH"),
    ("ticker", "PACKAGE_BENCHMARK_ROLE_UNRESOLVED"),
    ("calendar", "PACKAGE_BENCHMARK_CALENDAR_MISMATCH"),
    ("regime", "PACKAGE_UNKNOWN_ROLE"),
    ("strategy_gap", "PACKAGE_MISSING_PRICE"),
    ("xetra_gap", "PACKAGE_MISSING_PRICE"),
    ("warm_up", "PACKAGE_WINDOW_OUTSIDE_COVERAGE"),
])
def test_offline_failures_never_reach_a_cache_or_confirm(apps, make_package, m1_isolation, monkeypatch, capsys,
                                                        scenario, expected):
    gap = {"strategy_gap": ("AAA", "2025-04-30"), "xetra_gap": ("SXR8.DE", "2025-04-30")}.get(scenario)
    package, pin = make_package(gap=gap, omit="regime_close" if scenario == "regime" else None,
                                benchmark_calendar="XNYS" if scenario == "calendar" else "XETR",
                                start=date(2024, 1, 2) if scenario == "warm_up" else date(2022, 1, 3))
    extra = []
    if scenario == "id":
        pin = "sha256:" + "0" * 64
    if scenario == "hash":
        (package / "sectors.csv").write_bytes(b"tampered")
    if scenario == "ticker":
        extra = ["--benchmark", "ABSENT"]
    for index, kind in ((0, "BT"), (1, "RUN")):
        if kind == "RUN" and scenario in {"ticker", "calendar", "xetra_gap"}:
            continue
        receipt, error = invoke(apps[index], kind, monkeypatch, capsys, m1_isolation.root, package, pin,
                                extra=extra if kind == "BT" else ())
        assert receipt["status"] == "blocked" and receipt["decision_confirmed"] is False
        assert error is not None, receipt
        assert [item["code"] for item in error.diagnostics] == [expected]
        assert not (m1_isolation.root / f"{kind}-decisions").exists()
    assert not m1_isolation.caches


def test_real_ap2a_reference(apps, m1_isolation, monkeypatch, capsys):
    source = os.environ.get("AKTIEN_OOP_AP2A_PACKAGE")
    if not source:
        pytest.skip("Set AKTIEN_OOP_AP2A_PACKAGE to the verified local AP2a working copy")
    package = m1_isolation.root / "package"
    copytree(Path(source), package)
    receipts = []
    for app, kind in zip(apps, ("BT", "RUN"), strict=True):
        receipt, error = invoke(app, kind, monkeypatch, capsys, m1_isolation.root, package, AP2A_ID,
                                day="2025-06-30", execute="2025-07-02T04:00:00Z")
        assert error is None, repr(error)
        assert receipt["status"] == "verified" and receipt["decision_confirmed"] is True
        receipts.append(receipt)
    bt, run = receipts
    for purpose in ("regime", "signal", "execution"):
        left, = [item for item in bt["windows"] if item["use"] == purpose]
        right, = [item for item in run["windows"] if item["use"] == purpose]
        if purpose == "execution" and left["tickers"] != right["tickers"]:
            # Selection parity belongs to M1.90. The pinned evidence still binds the same close.
            assert (left["role"], left["used_start"], left["used_end"]) == (
                right["role"], right["used_start"], right["used_end"])
        else:
            assert left == right
    assert bt["dataset_id"] == run["dataset_id"] == AP2A_ID
    assert not m1_isolation.caches


def test_real_ap2a_ao_chain(apps, m1_isolation, monkeypatch, capsys):
    from app.bootstrap import bt_run_container
    from app.infrastructure.process.subprocess_runner import ProcessResult
    from scripts import run_bt_run_agent as ao

    source = os.environ.get("AKTIEN_OOP_AP2A_PACKAGE")
    if not source:
        pytest.skip("Set AKTIEN_OOP_AP2A_PACKAGE to the verified local AP2a working copy")
    root = m1_isolation.root
    package = root / "package"
    copytree(Path(source), package)

    class InProcessRunner:
        """Exercise actual child entry points without escaping the M1.20 process guard."""

        def run(self, command, *, cwd=None, timeout_seconds=None):
            app = dict(zip(("aktien_oop.backtest", "aktien_oop.main"), apps, strict=True))[command[2]]
            out, err = StringIO(), StringIO()
            with monkeypatch.context() as child, redirect_stdout(out), redirect_stderr(err):
                child.setattr(sys, "argv", list(command[2:]))
                app.main()
            return ProcessResult(tuple(command), 0, out.getvalue(), err.getvalue(), str(cwd), 0.0)

    monkeypatch.setattr(bt_run_container, "SubprocessRunner", InProcessRunner)
    monkeypatch.setattr(ao, "_offline_output_root", lambda pin, override: root / "ao")
    monkeypatch.setattr(sys, "argv", [
        "AO", "--price-package", str(package), "--dataset-id", AP2A_ID,
        "--start", "2025-06-25", "--end", "2025-07-01",
    ])
    ao.main()
    manifest_path, = (root / "ao").glob("*/run_manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    evidence = manifest["price_package"]
    assert evidence["status"] == "verified" and evidence["expected_dataset_id"] == AP2A_ID
    bt, = evidence["process_receipts"]["BT"]
    run, = evidence["process_receipts"]["RUN"]
    assert bt["dataset_id"] == run["dataset_id"] == AP2A_ID
    assert bt["execution_available_at"] == run["execution_available_at"] == "2025-07-02T04:00:00+00:00"
    for use in ("regime", "signal"):
        assert [x for x in bt["windows"] if x["use"] == use] == [
            x for x in run["windows"] if x["use"] == use
        ]
    assert not m1_isolation.caches
