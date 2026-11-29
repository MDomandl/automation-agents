"""M1.80 approved snapshot input under the M1.20 isolation guard."""

from datetime import date, datetime, timezone
from hashlib import sha256
import importlib
import json
import os
from pathlib import Path

import pytest


START = date(2025, 2, 7)
END = date(2025, 2, 14)
CLOSES = [472.74, 470.17, 472.61, 471.73, 480.49, 479.59]
DAYS = [f"2025-02-{day:02d}" for day in (7, 10, 11, 12, 13, 14)]


@pytest.fixture
def reader(m1_isolation):
    return importlib.import_module("aktien_oop.qualified_closes")


def assert_block(code, call):
    from aktien_oop.core_calc import DataQualityError

    with pytest.raises(DataQualityError) as failure:
        call()
    result, = failure.value.diagnostics
    assert result["code"] == code
    assert result["severity"] == "blocking"
    return result


@pytest.fixture
def bundle(reader, tmp_path, monkeypatch):
    manifest = {
        "schema_version": 1, "source": "Yahoo Finance via yfinance.Ticker.history and history_metadata",
        "price_history_provenance": "provider_point_in_time_unverified", "binding_eligible": False,
        "provider_revision": None, "universe": ["BRK-B", "AAPL"], "session_calendar": "XNYS",
        "base_currency": "USD", "interval_end_inclusive": END.isoformat(),
        "request_parameters": {"start": START.isoformat(), "end": "2025-02-15", "interval": "1d",
                               "actions": True, "auto_adjust": False, "back_adjust": False,
                               "repair": False},
    }
    instrument = {
        "metadata": {"symbol": "BRK-B", "currency": "USD", "exchangeName": "NYQ",
                     "fullExchangeName": "NYSE", "instrumentType": "EQUITY",
                     "exchangeTimezoneName": "America/New_York", "dataGranularity": "1d"},
        "rows": [{"timestamp": f"{day}T00:00:00-05:00", "Close": close, "Adj Close": close,
                  "Dividends": 0, "Stock Splits": 0} for day, close in zip(DAYS, CLOSES)],
    }
    evidence = {
        "symbol_at_exchange": "BRK.B", "yahoo_exchange": "NYQ",
        "listing": "Berkshire Hathaway Class B, NYSE", "events_in_window": [],
        "sources": {key: f"test:{key}" for key in ("issuer_2025_10k", "issuer_2025_q1_class_b_rollforward",
                                                   "split_register_crosscheck", "close_crosscheck")},
        "usd_close_crosscheck": dict(zip(DAYS, CLOSES)),
    }

    def create(*, approve=True):
        files = {"evidenz.json": json.dumps({"BRK-B": evidence}), "yahoo.json": json.dumps({"BRK-B": instrument}),
                 "pruefplan.md": "Synthetic plan", "qualify.py": "raise AssertionError('must not be executed')"}
        for name, data in files.items():
            (tmp_path / name).write_bytes(data.encode())
        manifest.setdefault("sha256", {name: sha256(data.encode()).hexdigest() for name, data in files.items()})
        path = tmp_path / "manifest.json"
        path.write_bytes(json.dumps(manifest).encode())
        if approve:
            # Exercise structural checks independently of the production pin.
            monkeypatch.setattr(reader, "_MANIFEST_SHA256", sha256(path.read_bytes()).hexdigest())
        return path

    return create, manifest, instrument, evidence


def test_rejects_an_unapproved_package_with_consistent_hashes(reader, bundle):
    create, _, _, _ = bundle
    path = create(approve=False)
    assert_block("QUALIFIED_MANIFEST_NOT_APPROVED", lambda: reader.load_qualified_model_closes(
        path, "BRK-B", start=START, end=END))


@pytest.mark.parametrize("path", ["//server/share/manifest.json", "//?/C:/manifest.json"])
def test_network_and_device_paths_are_rejected_before_stat(reader, monkeypatch, path):
    def no_stat(*args, **kwargs):
        pytest.fail("attempted filesystem access for a nonlocal path")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", no_stat)
        assert_block("QUALIFIED_NONLOCAL_PATH", lambda: reader.load_qualified_model_closes(
            path, "BRK-B", start=START, end=END))


def test_unapproved_input_size_is_bounded(reader, tmp_path):
    path = tmp_path / "manifest.json"
    path.write_bytes(b" " * (64 * 1024 + 1))
    assert_block("QUALIFIED_FILE_TOO_LARGE", lambda: reader.load_qualified_model_closes(
        path, "BRK-B", start=START, end=END))


@pytest.mark.parametrize("name", ["yahoo.json", "evidenz.json", "pruefplan.md", "qualify.py", "manifest.json"])
def test_tampered_files_are_rejected(reader, bundle, name):
    create, _, _, _ = bundle
    path = create()
    target = path.with_name(name)
    if name == "yahoo.json":
        target.write_bytes(target.read_bytes().replace(b'"Close": 472.74', b'"Close": 999.99'))
    else:
        target.write_bytes(target.read_bytes() + b"\n")
    code = "QUALIFIED_MANIFEST_NOT_APPROVED" if name == "manifest.json" else "QUALIFIED_FILE_HASH_MISMATCH"
    assert assert_block(code, lambda: reader.load_qualified_model_closes(path, "BRK-B", start=START, end=END))[
        "field"] == name


def test_missing_evidence_file_is_rejected(reader, bundle):
    create, _, _, _ = bundle
    path = create()
    path.with_name("evidenz.json").unlink()
    assert assert_block("QUALIFIED_FILE_UNREADABLE", lambda: reader.load_qualified_model_closes(
        path, "BRK-B", start=START, end=END))["field"] == "evidenz.json"


@pytest.mark.parametrize(("record", "field", "value", "code"), [
    ("manifest", "base_currency", "EUR", "QUALIFIED_CURRENCY_MISMATCH"),
    ("manifest", "sha256", {"../yahoo.json": "0" * 64}, "QUALIFIED_MANIFEST_CONFLICT"),
    ("request", "auto_adjust", True, "QUALIFIED_PRICE_BASIS_CONFLICT"),
    ("metadata", "currency", "EUR", "QUALIFIED_CURRENCY_MISMATCH"),
    ("metadata", "symbol", "BRK-A", "QUALIFIED_INSTRUMENT_CONFLICT"),
    ("evidence", "listing", "Berkshire Hathaway Class A, NYSE", "QUALIFIED_INSTRUMENT_CONFLICT"),
    ("evidence", "sources", {}, "QUALIFIED_EVENT_EVIDENCE_MISSING"),
    ("evidence", "events_in_window", [{"type": "split"}], "QUALIFIED_EVENT_EVIDENCE_CONFLICT"),
    ("evidence", "usd_close_crosscheck", {}, "QUALIFIED_PRICE_BASIS_CONFLICT"),
    ("row", "Close", None, "QUALIFIED_INVALID_CLOSE"),
    ("row", "Close", True, "QUALIFIED_INVALID_CLOSE"),
    ("row", "Close", 0, "QUALIFIED_INVALID_CLOSE"),
    ("row", "Close", float("inf"), "QUALIFIED_INVALID_CLOSE"),
    ("row", "Adj Close", 400, "QUALIFIED_PRICE_BASIS_CONFLICT"),
    ("row", "timestamp", "2025-02-07T00:00:00Z", "QUALIFIED_INVALID_SESSION"),
    ("row", "timestamp", "2025-02-08T00:00:00-05:00", "QUALIFIED_INVALID_SESSION"),
    ("row", "Dividends", 0.25, "QUALIFIED_EVENT_EVIDENCE_CONFLICT"),
    ("row", "Stock Splits", None, "QUALIFIED_EVENT_EVIDENCE_CONFLICT"),
])
def test_conflicting_package_is_rejected_even_with_trusted_hash(reader, bundle, record, field, value, code):
    create, manifest, instrument, evidence = bundle
    records = {"manifest": manifest, "request": manifest["request_parameters"], "metadata": instrument["metadata"],
               "row": instrument["rows"][0], "evidence": evidence}
    records[record][field] = value
    path = create()
    assert_block(code, lambda: reader.load_qualified_model_closes(path, "BRK-B", start=START, end=END))


@pytest.mark.parametrize("duplicate", [False, True])
def test_all_sessions_are_checked_even_when_requesting_a_slice(reader, bundle, duplicate):
    create, _, instrument, _ = bundle
    rows = instrument["rows"]
    if duplicate:
        rows.append(rows[-1])
    else:
        rows.pop()
    path = create()
    code = "QUALIFIED_DUPLICATE_CLOSE" if duplicate else "QUALIFIED_MISSING_CLOSE"
    assert assert_block(code, lambda: reader.load_qualified_model_closes(
        path, "BRK-B", start=START, end=START))["as_of"] == END.isoformat()


@pytest.mark.parametrize(("ticker", "start", "end", "code"), [
    ("AAPL", START, END, "QUALIFIED_EVENT_UNSUPPORTED"),
    ("BRK-A", START, END, "QUALIFIED_INSTRUMENT_NOT_APPROVED"),
    ("BRK-B", START, date(2025, 2, 18), "QUALIFIED_WINDOW_NOT_APPROVED"),
    ("BRK-B", date(2025, 2, 8), END, "QUALIFIED_INVALID_SESSION"),
])
def test_scope_of_approval(reader, bundle, ticker, start, end, code):
    create, _, _, _ = bundle
    path = create()
    assert_block(code, lambda: reader.load_qualified_model_closes(path, ticker, start=start, end=end))


def test_synthetic_slice_produces_immutable_model_closes(reader, bundle):
    create, _, _, _ = bundle
    path = create()
    start = date(2025, 2, 10)
    model = importlib.import_module("aktien_oop.portfolio_accounting")
    result = reader.load_qualified_model_closes(path, "BRK-B", start=start, end=start)
    assert result.closes == (model.ModelClose(start, "USD", {"BRK-B": 470.17}),)
    assert not result.binding_eligible


def test_original_offline_snapshot_and_core(reader, m1_isolation):
    before_writes = m1_isolation.writes.copy()
    directory = os.environ.get("M180_REFERENCE_DIR")
    if not directory:
        pytest.skip("Set M180_REFERENCE_DIR to the externally preserved M1.80 qualification files")
    path = Path(directory) / "manifest.json"
    history = reader.load_qualified_model_closes(path, "BRK-B", start=START, end=END)
    assert history.dataset_id == "sha256:7fa2a6b06c3317273f751fb3d25ebd7543084949ea2c57ed0d771e2362193349"
    assert history.price_history_provenance == "provider_point_in_time_unverified"
    assert history.price_basis == "session_close_usd_per_class_b_share"
    assert [(close.session.isoformat(), close.currency, close.prices["BRK-B"]) for close in history.closes] == [
        (day, "USD", price) for day, price in zip(DAYS, CLOSES)]
    assert_block("QUALIFIED_EVENT_UNSUPPORTED", lambda: reader.load_qualified_model_closes(
        path, "AAPL", start=START, end=END))

    model = importlib.import_module("aktien_oop.portfolio_accounting")
    state = model.PortfolioState(START, "USD", 10000, {})
    plan = model.RebalancePlan(START, "PROCEED", {"BRK-B": 0.65, "CASH": 0.35})
    costs = model.ModelCosts(0, 0)
    close = history.closes[1]
    assert model.book_rebalance(state, plan, close, datetime(2025, 2, 11, 4, 59, tzinfo=timezone.utc), costs) is None
    buy = model.book_rebalance(state, plan, close, datetime(2025, 2, 11, 5, tzinfo=timezone.utc), costs)
    assert buy.after.nav == pytest.approx(10000)
    assert buy.state.cash == pytest.approx(3500)
    assert buy.state.quantities["BRK-B"] == pytest.approx(6500 / 470.17)
    assert buy.fees == buy.slippage == 0
    assert m1_isolation.writes == before_writes
