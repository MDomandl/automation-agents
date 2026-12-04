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


def seed_cash_start(root, dataset_id):
    import pandas as pd
    from aktien_oop.store import PortfolioStore

    store = PortfolioStore(root / "RUN" / dataset_id.replace("sha256:", "offline-"))
    store.save_positions(pd.DataFrame([{"as_of": "2025-03-03", "ticker": "CASH", "weight": 1.0}]),
                         snapshot_as_of="2025-03-03")
    return store


def test_real_entry_points_share_synthetic_signal_regime_and_execution(apps, make_package, m1_isolation,
                                                               monkeypatch, capsys):
    package, pin = make_package()
    seed_cash_start(m1_isolation.root, pin)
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
    store = seed_cash_start(root, pin)
    before = (store.positions_path.read_bytes(), store.snapshots_path.read_bytes())
    receipt, error = invoke(apps[1], "RUN", monkeypatch, capsys, root, package, pin, execute=None)
    assert error is None
    assert receipt["execution_status"] == "pending" and receipt["decision_confirmed"] is False
    assert not any(item["use"] == "execution" for item in receipt["windows"])
    pending, = (root / "RUN" / pin.replace("sha256:", "offline-")).glob("RUN_timing_pending_*.json")
    assert json.loads(pending.read_text(encoding="utf-8"))["dataset_id"] == pin
    assert (store.positions_path.read_bytes(), store.snapshots_path.read_bytes()) == before
    assert not (root / "RUN-decisions").exists()
    receipt, error = invoke(apps[1], "RUN", monkeypatch, capsys, root, package, pin)
    assert error is None
    assert receipt["execution_status"] == "validated_model_close"
    assert receipt["decision_confirmed"] is True
    assert store.load_latest_positions_snapshot().origin == "RUN"
    assert not pending.exists()
    assert not m1_isolation.caches


@pytest.mark.parametrize("known_start", [False, True])
def test_missing_execution_price_cannot_consume_pending_state(apps, make_package, m1_isolation,
                                                            monkeypatch, capsys, known_start):
    package, pin = make_package(gap=("AAA", "2025-05-01"))
    root = m1_isolation.root
    state = root / "RUN" / pin.replace("sha256:", "offline-")
    if known_start:
        seed_cash_start(root, pin)
    persisted_before = {path.name: path.read_bytes() for path in state.glob("portfolio_*.csv")}
    receipt, error = invoke(apps[1], "RUN", monkeypatch, capsys, root, package, pin, execute=None)
    assert error is None and receipt["execution_status"] == "pending"
    pending, = state.glob("RUN_timing_pending_*.json" if known_start else "RUN_target_timing_pending_*.json")
    before = pending.read_bytes()
    receipt, error = invoke(apps[1], "RUN", monkeypatch, capsys, root, package, pin)
    assert receipt["status"] == "blocked" and receipt["decision_confirmed"] is False
    assert [item["code"] for item in error.diagnostics] == ["PACKAGE_MISSING_PRICE"]
    assert pending.read_bytes() == before
    assert {path.name: path.read_bytes() for path in state.glob("portfolio_*.csv")} == persisted_before
    assert not m1_isolation.caches


def test_unknown_start_remains_unconfirmed_on_pending_and_repeated_execution(
    apps, make_package, m1_isolation, monkeypatch, capsys,
):
    package, pin = make_package()
    root = m1_isolation.root
    receipt, error = invoke(apps[1], "RUN", monkeypatch, capsys, root, package, pin, execute=None)
    assert error is None and receipt["execution_status"] == "pending"
    assert receipt["decision_confirmed"] is False
    assert not any(item["use"] == "execution" for item in receipt["windows"])
    state = root / "RUN" / pin.replace("sha256:", "offline-")
    pending, = state.glob("RUN_target_timing_pending_*.json")
    assert not list(state.glob("RUN_timing_pending_*.json"))
    before = pending.read_bytes()
    proposal = json.loads(before)
    assert proposal["target_weights"] and proposal["decision_confirmed"] is False
    assert proposal["previous_state_known"] is False

    for _ in range(2):
        receipt, error = invoke(apps[1], "RUN", monkeypatch, capsys, root, package, pin)
        assert receipt["status"] == "blocked" and receipt["decision_confirmed"] is False
        assert [item["code"] for item in error.diagnostics] == ["UNKNOWN_PREVIOUS_STATE"]
        assert pending.read_bytes() == before
        assert not list(state.glob("portfolio_*.csv"))
        assert not list((root / "RUN-decisions").glob("RUN_*.json"))

    # Older pinned runs stored this proposal under the regular pending name.
    proposal.pop("previous_state_known")
    (state / "RUN_timing_pending_2025-04-30.json").write_text(json.dumps(proposal), encoding="utf-8")
    store = seed_cash_start(root, pin)
    receipt, error = invoke(apps[1], "RUN", monkeypatch, capsys, root, package, pin)
    assert error is None and receipt["decision_confirmed"] is True
    assert store.load_latest_positions_snapshot().origin == "RUN"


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
    seed_cash_start(m1_isolation.root, AP2A_ID)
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


def test_real_ap2a_ao_chain_blocks_unknown_start(apps, m1_isolation, monkeypatch):
    from aktien_oop.market_data_validation import DataQualityError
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
                try:
                    app.main()
                except DataQualityError as error:
                    print(error, file=sys.stderr)
                    returncode = 1
                else:
                    returncode = 0
            return ProcessResult(tuple(command), returncode, out.getvalue(), err.getvalue(), str(cwd), 0.0)

    monkeypatch.setattr(bt_run_container, "SubprocessRunner", InProcessRunner)
    monkeypatch.setattr(ao, "_offline_output_root", lambda pin, override: root / "ao")
    monkeypatch.setattr(sys, "argv", [
        "AO", "--price-package", str(package), "--dataset-id", AP2A_ID,
        "--start", "2025-06-25", "--end", "2025-07-01",
    ])
    with pytest.raises(SystemExit) as stopped:
        ao.main()
    assert stopped.value.code == 1
    manifest_path, = (root / "ao").glob("*/run_manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    evidence = manifest["price_package"]
    assert evidence["expected_dataset_id"] == AP2A_ID
    assert manifest["backtest"]["success"] is True
    assert manifest["success"] is manifest["runner"]["success"] is manifest["compare"]["success"] is False
    assert manifest["runner"]["returncode"] == 1
    bt, = evidence["process_receipts"]["BT"]
    run, = evidence["process_receipts"]["RUN"]
    assert bt["dataset_id"] == run["dataset_id"] == AP2A_ID
    assert run["status"] == "blocked" and run["decision_confirmed"] is False
    assert [item["code"] for item in run["diagnostics"]] == ["UNKNOWN_PREVIOUS_STATE"]
    assert bt["execution_available_at"] == run["execution_available_at"] == "2025-07-02T04:00:00+00:00"
    for use in ("regime", "signal"):
        assert [x for x in bt["windows"] if x["use"] == use] == [
            x for x in run["windows"] if x["use"] == use
        ]
    assert not list(manifest_path.parent.rglob("portfolio_*.csv"))
    assert not list(Path(manifest["decisions_dir"]).glob("RUN_*.json"))
    assert not m1_isolation.caches

@pytest.mark.parametrize("profile_name", ["conservative_v1", "balanced_v1", "offensive_v1"])
def test_m190_ap2a_sequence(profile_name, apps, m1_isolation, monkeypatch):
    """Use independent BT and RUN state with the same explicit model cash start."""
    import pandas as pd
    import tomllib
    from aktien_oop.store import PortfolioStore

    source = os.environ.get("AKTIEN_OOP_AP2A_PACKAGE")
    if not source:
        pytest.skip("M1.90 is not demonstrated without the frozen AP2a package")
    root = m1_isolation.root
    package = root / "package"
    copytree(Path(source), package)
    profile = tomllib.loads((Path(__file__).parents[3] / "configs" / "profiles" /
                             f"{profile_name}.toml").read_text(encoding="utf-8"))
    config = root / "parity.toml"
    cash = str(profile["include_cash"]).lower()
    gate = str(profile["require_above_sma"]).lower()
    config.write_text(f"""
top_k = {profile["top_k"]}
buffer_k = 3
adjusted = true
include_cash = {cash}
cost_bps = 0
slippage_bps = 0
cash_yield_annual = 0
max_turnover_cap = {profile["max_turnover_cap"]}
min_history_days = 260
dump_decision_bundles = true
dump_selection = true
dump_weights = true
[core]
period = "800d"
[windows]
score_days = 200
vol_days = 63
[rebalance]
frequency = "monthly"
[limits]
use_sector_limits = true
max_per_sector = {profile["max_per_sector"]}
max_active_names = 9
gap_filter = 0.12
friction_eps = 0.0015
weight_round_step = 0.01
[regime]
include_cash = {cash}
require_above_sma = {gate}
regime_below_action = "{profile["regime_below_action"]}"
regime_sma_days = {profile["regime_sma_days"]}
""", encoding="utf-8")
    bt_app, run_app = apps
    pin = ["--config", str(config), "--price-package", str(package), "--dataset-id", AP2A_ID]
    bt_output = root / "bt"
    run_output = root / "run"
    monkeypatch.setattr(sys, "argv", ["BT", *pin, "--save-dir", str(bt_output),
                                     "--decisions-dir", str(root / "bt-decisions"),
                                     "--start", "2023-08-25", "--end", "2023-12-02T05:00:00Z"])
    bt_app.main(start_in_cash=True)
    store = PortfolioStore(run_output / AP2A_ID.replace("sha256:", "offline-"))
    store.save_positions(pd.DataFrame([{"as_of": "2023-08-01", "ticker": "CASH", "weight": 1.0}]),
                         snapshot_as_of="2023-08-01", signal_as_of="2023-07-31", origin="synthetic_cash")
    bt_bundles = {}
    for path in (root / "bt-decisions").glob("BT_*.json"):
        bundle = json.loads(path.read_text(encoding="utf-8"))
        bt_bundles[bundle["signal_as_of"]] = bundle
    events = [
        ("2023-08-31", "2023-09-01", "2023-09-02T04:00:00Z", "PROCEED"),
        ("2023-09-29", "2023-10-02", "2023-10-03T04:00:00Z", "PROCEED"),
        ("2023-10-31", "2023-11-01", "2023-11-02T04:00:00Z",
         profile["regime_below_action"] if profile["require_above_sma"] else "PROCEED"),
        ("2023-11-30", "2023-12-01", "2023-12-02T05:00:00Z", "PROCEED"),
    ]
    assert set(bt_bundles) == {event[0] for event in events}
    report = []
    positions_path, = bt_output.glob("*_positions.csv")
    bt_positions = pd.read_csv(positions_path, comment="#")
    previous = {"CASH": 1.0}
    bt_window_count = 0
    previous_dates = {"execution_date": "2023-08-01", "signal_as_of": "2023-07-31", "origin": "synthetic_cash"}
    for signal, execution, cutoff, action in events:
        if signal == events[0][0]:
            initial_positions = store.positions_path.read_bytes()
            initial_index = store.snapshots_path.read_bytes()
            monkeypatch.setattr(sys, "argv", ["RUN", *pin, "--save-dir", str(run_output),
                                             "--decisions-dir", str(root / "run-decisions"),
                                             "--as-of", signal, "--execution-as-of", "2023-09-02T03:59:59Z"])
            run_app.main()
            receipt = json.loads((run_output / "RUN_price_package.json").read_text(encoding="utf-8"))
            assert receipt["execution_status"] == "pending" and receipt["decision_confirmed"] is False
            assert not any(row["use"] == "execution" for row in receipt["windows"])
            assert store.positions_path.read_bytes() == initial_positions
            assert store.snapshots_path.read_bytes() == initial_index
        monkeypatch.setattr(sys, "argv", ["RUN", *pin, "--save-dir", str(run_output),
                                         "--decisions-dir", str(root / "run-decisions"),
                                         "--as-of", signal, "--execution-as-of", cutoff])
        run_app.main()
        path, = (root / "run-decisions").glob(f"RUN_*_{signal}.json")
        run = json.loads(path.read_text(encoding="utf-8"))
        bt = bt_bundles[signal]
        for bundle in (bt, run):
            assert bundle["signal_as_of"] == signal
            assert bundle["execution_date"] == execution
            assert bundle["execution_status"] == "validated_model_close"
            assert bundle["old_weights"] == pytest.approx(previous, rel=0, abs=1e-12)
        left, right = (bundle["configuration_evidence"]["runtime"] for bundle in (bt, run))
        assert right["previous_snapshot"] == previous_dates
        bt_previous = {"origin": "synthetic_cash"} if signal == events[0][0] else dict(previous_dates, origin="BT")
        assert left["previous_snapshot"] == bt_previous
        for key in ("decision_time", "execution_time", "execution_available_at"):
            assert bt[key] == run[key]
        assert left["decision"] == right["decision"]
        assert left["decision"]["action"] == action
        assert left["decision_confirmed"] is right["decision_confirmed"] is True
        keys = (
            "min_history_days", "adjusted", "score_days", "vol_days", "gap_filter", "use_sector_limits",
            "max_per_sector", "top_k", "buffer_k", "max_active_names", "include_cash",
            "weight_round_step", "friction_eps", "friction_eps_pct", "max_turnover_cap",
            "cost_bps", "slippage_bps", "gate_enabled", "gate_ticker", "gate_adjusted",
            "gate_period", "gate_sma_days", "universe_tickers", "sector_mapping", "cash_yield_annual",
            "min_price", "min_volume", "sma_days", "use_under_sma",
        )
        assert left['period'].lower() == right['period'].lower()
        assert left['frequency'] == right['rebalance_frequency'] == 'monthly'
        assert {k: left[k] for k in keys} == {k: right[k] for k in keys}
        assert left["cost_bps"] == left["slippage_bps"] == 0
        for runtime in (left, right):
            assert runtime["price_package"]["dataset_id"] == AP2A_ID
        bt_windows = left["price_package"]["windows"]
        decision_uses = {"signal", "signal_held", "regime", "execution"}
        window_pairs = (bt_windows[bt_window_count:], right["price_package"]["windows"])
        bt_window_count = len(bt_windows)
        for runtime, bundle, windows in zip((left, right), (bt, run), window_pairs, strict=True):
            for row in windows:
                if row["use"] in decision_uses:
                    expected_cutoff = runtime["execution_observed_through"] if row["use"] == "execution" else bundle["decision_time"]
                    assert row["observed_at"] == expected_cutoff
                else:
                    assert bundle is bt
                    if row["use"] == "benchmark":
                        assert signal == events[0][0]
                        assert row["query_end"] == events[-1][1]
                        assert row["observed_at"] == left["execution_observed_through"]
                    else:
                        assert row["use"] == "valuation"
                        assert row["query_end"] == execution
                        assert row["observed_at"] == bt["execution_available_at"]
        normalized = [
            [{k: v for k, v in row.items() if k != "observed_at"}
             for row in rows if row["use"] in decision_uses]
            for rows in window_pairs
        ]
        expected_uses = ["signal" if action == "PROCEED" else "signal_held", "execution"]
        if profile["require_above_sma"]:
            expected_uses.insert(0, "regime")
        assert [row["use"] for row in normalized[0]] == expected_uses
        assert normalized[0] == normalized[1]
        for row in normalized[0]:
            assert row["query_end"] == (execution if row["use"] == "execution" else signal)
        if action == "PROCEED":
            for stem in ("scores", "selection", "weights"):
                bt_dump = bt_output / "dumps" / f"{stem}_BT_{signal}.csv"
                run_dump = run_output / "dumps" / f"{stem}_RUN_{signal}.csv"
                pd.testing.assert_frame_equal(pd.read_csv(bt_dump), pd.read_csv(run_dump),
                                              check_exact=False, rtol=0, atol=1e-12)
            for bt_weights, run_weights in zip(left['friction_weights'], right['friction_weights'], strict=True):
                assert run_weights == pytest.approx(bt_weights, rel=0, abs=1e-12)
            assert left["friction_weights"] is not None
        else:
            assert left["core_invoked"] is right["core_invoked"] is False
        if action == "HOLD":
            assert bt["new_weights"] == previous
        if action == "SELL":
            assert bt["new_weights"] == {"CASH": 1.0}
        previous = bt["new_weights"]
        positions = bt_positions[bt_positions["execution_date"] == execution]
        assert positions.set_index("ticker")["weight"].to_dict() == pytest.approx(previous, rel=0, abs=1e-12)
        assert run["new_weights"] == pytest.approx(previous, rel=0, abs=1e-12)
        for key in ("turnover_raw", "turnover_eff", "turnover_d4", "cost_d4_estimate"):
            assert run[key] == pytest.approx(bt[key], rel=0, abs=1e-12)
        snapshot = store.load_positions_snapshot_before(pd.Timestamp(execution) + pd.Timedelta(days=1))
        assert snapshot.as_of == pd.Timestamp(execution)
        assert snapshot.signal_as_of == pd.Timestamp(signal)
        assert dict(zip(snapshot.positions["ticker"], snapshot.positions["weight"], strict=True)) == pytest.approx(
            previous, rel=0, abs=1e-12)
        assert snapshot.origin == "RUN"
        if signal == events[0][0]:
            confirmed_positions = store.positions_path.read_bytes()
            confirmed_index = store.snapshots_path.read_bytes()
            run_app.main()
            replay = json.loads((run_output / "RUN_price_package.json").read_text(encoding="utf-8"))
            assert replay["execution_status"] == "already_confirmed" and not replay["decision_confirmed"]
            assert list((root / "run-decisions").glob(f"RUN_*_{signal}.json")) == [path]
            assert store.positions_path.read_bytes() == confirmed_positions
            assert store.snapshots_path.read_bytes() == confirmed_index
        previous_dates = {"signal_as_of": signal, "execution_date": execution, "origin": "RUN"}
        report.append({"expected_action": action, "BT": bt, "RUN": run})
        (root / "m190-evidence.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    if profile_name == "conservative_v1":
        from app.application.bt_run.previous_state import RunnerPreviousSeedRequest
        from app.infrastructure.storage.portfolio_store_previous_state_seeder import PortfolioStorePreviousStateSeeder

        signal, execution, cutoff, _ = events[1]
        seed_output = root / "ao-seeded"
        seeded_state = seed_output / AP2A_ID.replace("sha256:", "offline-")
        seed_result = PortfolioStorePreviousStateSeeder(PortfolioStore, pd).seed(
            RunnerPreviousSeedRequest(
                backtest_config_path=config, runner_config_path=config, backtest_cwd=root, runner_cwd=root,
                runner_as_of=signal, decisions_dir=root / "bt-decisions",
                backtest_save_dir=bt_output, runner_save_dir=seeded_state,
            )
        )
        assert seed_result.seeded, seed_result.message
        assert seed_result.previous_as_of == events[0][1]
        monkeypatch.setattr(sys, "argv", ["RUN", *pin, "--save-dir", str(seed_output),
                                         "--decisions-dir", str(root / "ao-seeded-decisions"),
                                         "--as-of", signal, "--execution-as-of", cutoff])
        run_app.main()
        seeded_path, = (root / "ao-seeded-decisions").glob(f"RUN_*_{signal}.json")
        seeded_bundle = json.loads(seeded_path.read_text(encoding="utf-8"))
        assert seeded_bundle["execution_date"] == execution
        assert seeded_bundle["configuration_evidence"]["runtime"]["previous_snapshot"] == {
            "execution_date": events[0][1], "signal_as_of": events[0][0], "origin": "BT",
        }
        assert seeded_bundle["old_weights"] == pytest.approx(bt_bundles[signal]["old_weights"], rel=0, abs=1e-12)
        assert seeded_bundle["new_weights"] == pytest.approx(bt_bundles[signal]["new_weights"], rel=0, abs=1e-12)
    assert not m1_isolation.caches

def test_m190_qualified_brk_b_replay(apps, m1_isolation, monkeypatch):
    from datetime import timedelta
    from aktien_oop.core_calc import DataQualityError
    from aktien_oop.portfolio_accounting import ModelCosts, PortfolioState, RebalancePlan
    from aktien_oop.rebalance import daily_bar_available_at
    from aktien_oop.runner import Runner
    from aktien_oop.qualified_closes import QualifiedAccountingObservation, QualifiedAccountingReplay

    source = os.environ.get("AKTIEN_OOP_BRK_B_FIXTURE")
    if not source:
        pytest.skip("M1.90 accounting is not demonstrated without the approved BRK-B fixture")
    root = m1_isolation.root / "brk-b"
    copytree(Path(source), root)
    manifest = root / "manifest.json"
    assert sha256(manifest.read_bytes()).hexdigest() == "7fa2a6b06c3317273f751fb3d25ebd7543084949ea2c57ed0d771e2362193349"
    expected_file = root / "ergebnis.json"
    assert sha256(expected_file.read_bytes()).hexdigest() == "bfd314e5c759ca7c8b7c0bb803022aa7f094bdf4915b568eaa7b1f4399758875"
    reference = json.loads(expected_file.read_text(encoding="utf-8-sig"))
    first, monday, tuesday, wednesday, thursday, friday = [date(2025, 2, day) for day in (7, 10, 11, 12, 13, 14)]
    initial = PortfolioState(first, "USD", 10_000, {})
    free = ModelCosts(0, 0)
    schedule = (
        (RebalancePlan(first, "PROCEED", {"BRK-B": 0.65, "CASH": 0.35}), free),
        (RebalancePlan(monday, "HOLD"), free),
        (RebalancePlan(thursday, "SELL"), ModelCosts(10, 5)),
    )
    bt_app, run_app = apps
    ai = Path(os.environ["AI_AGENTS_ROOT"]) / "aktien_oop"
    universe_dir = m1_isolation.root / "aktien_oop" / "universes"
    universe_dir.mkdir(parents=True)
    (universe_dir / "sp500_tickers.txt").write_text("BRK-B\n", encoding="utf-8")
    (universe_dir / "sp500_meta.csv").write_text("ticker,sector\nBRK-B,Financials\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["BT", "--config", str(ai / "backtest_config.toml"),
                                     "--save-dir", str(root / "backtest")])
    bt_config = bt_app._build_cfg_from_config_and_cli(bt_app.parse_args())
    tester = bt_app.Backtester(bt_config)
    dataset, bt = tester.run(
        qualified_accounting=QualifiedAccountingReplay(manifest, initial, friday, schedule, free))
    monkeypatch.setattr(sys, "argv", ["RUN", "--config", str(ai / "configs/runner_config.toml"),
                                     "--save-dir", str(root / "runner")])
    runner = Runner(run_app.Config.from_cli())
    plans = {plan.event_id[1]: (plan, costs) for plan, costs in schedule}
    assert dataset == f"sha256:{reference['manifest_sha256']}"
    state = initial
    rows = []
    for day in (first, monday, tuesday, wednesday, thursday, friday):
        plan, costs = plans.get(day, (None, free))
        cutoff = daily_bar_available_at(day)
        if plan is not None:
            invalid = QualifiedAccountingObservation(manifest, state, day, cutoff.replace(tzinfo=None), costs, plan)
            with pytest.raises(DataQualityError) as malformed:
                runner.run(qualified_accounting=invalid)
            assert malformed.value.diagnostics[0]["code"] == "INVALID_MODEL_OBSERVATION_TIME"
            pending = QualifiedAccountingObservation(manifest, state, day, cutoff - timedelta(seconds=1),
                                                     costs, plan)
            assert runner.run(qualified_accounting=pending) is None
        observation = QualifiedAccountingObservation(manifest, state, day, cutoff, costs, plan)
        run_id, state, mark, booking = runner.run(qualified_accounting=observation)
        assert run_id == dataset
        assert (state, mark, booking) == bt[day]
        assert mark.nav == pytest.approx(reference["nav_usd_by_session"][str(day)], rel=0, abs=1e-10)
        if day in (monday, tuesday):
            assert state.quantities["BRK-B"] == pytest.approx(reference["quantity_after_buy"])
            assert state.cash == reference["cash_after_buy_usd"]
            assert booking.fees == booking.slippage == 0
        if day == tuesday:
            assert not booking.quantity_changes and booking.turnover == 0
        if day == friday:
            assert state.quantities == {}
            assert state.cash == mark.nav
            assert booking.fees == pytest.approx(reference["sell_fee_usd"], rel=0, abs=1e-10)
            assert booking.slippage == pytest.approx(reference["sell_slippage_usd"], rel=0, abs=1e-10)
        rows.append({"session": str(day), "shares": dict(state.quantities), "cash": mark.cash,
                     "nav": mark.nav, "fees": booking.fees if booking else 0,
                     "slippage": booking.slippage if booking else 0})
    (root / "m190-accounting-evidence.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")


def test_m190_runner_loads_explicit_nonzero_costs(apps, make_package, m1_isolation, monkeypatch, capsys):
    import pandas as pd
    from aktien_oop.store import PortfolioStore

    root = m1_isolation.root
    package, dataset_id = make_package()
    config = root / "costs.toml"
    config.write_text("cost_bps = 10\nslippage_bps = 5\n[limits]\nslippage_bps = 7\n", encoding="utf-8")
    store = PortfolioStore(root / "RUN" / dataset_id.replace("sha256:", "offline-"))
    store.save_positions(pd.DataFrame([{"as_of": "2025-03-03", "ticker": "CASH", "weight": 1.0}]),
                         snapshot_as_of="2025-03-03", signal_as_of="2025-02-28")
    receipt, error = invoke(apps[1], "RUN", monkeypatch, capsys, root, package, dataset_id,
                            extra=("--config", str(config)))
    assert error is None, repr(error)
    assert receipt["execution_status"] == "validated_model_close"
    path, = (root / "RUN-decisions").glob("RUN_*.json")
    bundle = json.loads(path.read_text(encoding="utf-8"))
    runtime = bundle["configuration_evidence"]["runtime"]
    assert (runtime["cost_bps"], runtime["slippage_bps"]) == (10, 5)
    assert bundle["turnover_d4"] == pytest.approx(1.0, rel=0, abs=1e-12)
    assert bundle["cost_d4_estimate"] == pytest.approx(0.0015, rel=0, abs=1e-12)
    assert bundle["cost_booked"] is None


@pytest.mark.parametrize("legacy_first", [False, True])
def test_seeder_preserves_previous_signal_at_same_day_execution(
    apps, make_package, m1_isolation, monkeypatch, capsys, legacy_first,
):
    import pandas as pd
    from aktien_oop.store import PortfolioStore
    from app.infrastructure.storage.portfolio_store_previous_state_seeder import PortfolioStorePreviousStateSeeder

    root = m1_isolation.root
    decisions = root / "decisions"
    decisions.mkdir()
    bundle = {
        "as_of": "2023-08-31", "signal_as_of": "2023-08-31", "execution_date": "2023-09-01",
        "execution_status": "validated_model_close", "new_weights": {"CASH": 1.0},
    }
    (decisions / "BT_01.json").write_text(json.dumps(bundle), encoding="utf-8")
    (decisions / "BT_02.json").write_text(
        json.dumps(dict(bundle, execution_status="pending", new_weights={"AAA": 1.0})), encoding="utf-8")
    legacy_name = "BT_00.json" if legacy_first else "BT_03.json"
    (decisions / legacy_name).write_text(
        json.dumps({"as_of": "2023-09-01", "new_weights": {}}), encoding="utf-8")
    seeder = PortfolioStorePreviousStateSeeder
    signals = {}
    snapshots = seeder._load_bt_snapshots(decisions, signals=signals)
    assert snapshots == {"2023-09-01": {"CASH": 1.0}}
    assert signals == {"2023-09-01": "2023-08-31"}
    package, dataset_id = make_package(start=date(2021, 6, 1))
    store = PortfolioStore(root / "RUN" / dataset_id.replace("sha256:", "offline-"))
    result = seeder._seed(
        bt_positions_path=root / "absent.csv", runner_positions_path=store.positions_path,
        runner_as_of="2023-09-01", bt_snapshots=snapshots, signals=signals,
        portfolio_store_type=PortfolioStore, pandas_module=pd, scratch_dir=root,
    )
    assert result.seeded
    snapshot = store.load_positions_snapshot_before("2023-09-02")
    assert snapshot.as_of == pd.Timestamp("2023-09-01")
    assert snapshot.signal_as_of == pd.Timestamp("2023-08-31")
    assert snapshot.origin == "BT"
    assert snapshot.positions.set_index("ticker")["weight"].to_dict() == {"CASH": 1.0}

    receipt, error = invoke(apps[1], "RUN", monkeypatch, capsys, root, package, dataset_id,
                            day="2023-09-01", execute="2023-09-06T04:00:00Z", extra=("--force",))
    assert error is None, repr(error)
    assert receipt["execution_status"] == "validated_model_close"
    path, = (root / "RUN-decisions").glob("RUN_*.json")
    run = json.loads(path.read_text(encoding="utf-8"))
    assert run["old_weights"] == {"CASH": 1.0}
    assert run["configuration_evidence"]["runtime"]["previous_snapshot"] == {
        "execution_date": "2023-09-01", "signal_as_of": "2023-08-31", "origin": "BT",
    }
