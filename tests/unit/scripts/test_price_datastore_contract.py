"""Synthetic snapshot contracts under the M1.20 isolation guard."""

import builtins
from datetime import date, datetime, timezone
import gzip
from hashlib import sha256
import importlib
import json
import os
import sys

import pytest


START = date(2025, 2, 7)
MONDAY = date(2025, 2, 10)
END = date(2025, 2, 11)
OBSERVED = datetime(2025, 2, 12, 5, tzinfo=timezone.utc)
STRATEGY_FILE = "prices-strategy_close.csv.gz"
STRATEGY_CSV = "date,AAA,BBB\n2025-02-07,10,20\n2025-02-10,11,21\n2025-02-11,12,22\n"


@pytest.fixture
def reader(m1_isolation):
    return importlib.import_module("aktien_oop.price_datastore")


@pytest.fixture
def package(reader, tmp_path):
    directory = tmp_path / "package"
    directory.mkdir()
    coverage = {"start": START.isoformat(), "end": END.isoformat(), "calendar": "XNYS"}
    manifest = {
        "schema_version": 1,
        "purpose": "strategy_research",
        "binding_eligible": False,
        "price_history_provenance": "provider_point_in_time_unverified",
        "universe_provenance": "universe_point_in_time_unverified",
        "source": "synthetic test",
        "library": {"name": "fixture", "version": "1"},
        "request": {"start": START.isoformat(), "end_exclusive": "2025-02-12"},
        "retrieved_at": OBSERVED.isoformat(),
        "series": {
            "strategy_close": {**coverage, "tickers": ["AAA", "BBB"], "price_basis": "adjusted_close"},
            "regime_close": {**coverage, "tickers": ["^GSPC"], "price_basis": "provider_close"},
        },
    }
    contents = {
        "universe.json": b'{"as_of":"2025-02-07","tickers":["AAA","BBB"]}',
        "sectors.csv": b"ticker,sector\nAAA,Technology\nBBB,Industrials\n",
        STRATEGY_FILE: gzip.compress(STRATEGY_CSV.encode(), mtime=0),
        "prices-regime_close.csv.gz": gzip.compress(
            b"date,^GSPC\n2025-02-07,100\n2025-02-10,101\n2025-02-11,102\n", mtime=0
        ),
    }
    manifest["sha256"] = {name: sha256(data).hexdigest() for name, data in contents.items()}
    for name, data in contents.items():
        (directory / name).write_bytes(data)

    def replace(name, data):
        (directory / name).write_bytes(data)
        manifest["sha256"][name] = sha256(data).hexdigest()

    def publish():
        manifest["dataset_id"] = reader.compute_dataset_id(manifest)
        (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return manifest["dataset_id"]

    return directory, manifest, replace, publish


def assert_block(code, call):
    from aktien_oop.core_calc import DataQualityError

    with pytest.raises(DataQualityError) as failure:
        call()
    result, = failure.value.diagnostics
    assert result["code"] == code
    assert result["severity"] == "blocking"
    return result


def read(snapshot, **overrides):
    options = dict(role="strategy_close", price_basis="adjusted_close", tickers=["AAA", "BBB"],
                   start=START, end=END, observed_at=OBSERVED)
    return snapshot.read_prices(**(options | overrides))


def test_reader_import_does_not_import_legacy_alias_configuration(reader, monkeypatch):
    original_import = builtins.__import__

    def check_import(name, globals=None, locals=None, fromlist=(), level=0):
        caller = (globals or {}).get("__name__", "")
        if caller.startswith("aktien_oop._probe_"):
            assert name not in {"core_calc", "rebalance", "config", "aktien_oop.config"}
        return original_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", check_import)
    validation = importlib.import_module("aktien_oop.market_data_validation")
    for original in (reader, validation):
        alias = original.__name__.replace("aktien_oop.", "aktien_oop._probe_")
        spec = importlib.util.spec_from_file_location(alias, original.__file__)
        probe = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, alias, probe)
        spec.loader.exec_module(probe)


def test_repeated_overlapping_queries_are_offline(reader, package, m1_isolation):
    from pandas.testing import assert_frame_equal

    directory, _, _, publish = package
    expected_id = publish()
    writes = m1_isolation.writes.copy()
    snapshot = reader.load_price_package(directory, expected_dataset_id=expected_id)
    assert snapshot.dataset_id == expected_id
    assert snapshot.purpose == "strategy_research"
    assert snapshot.binding_eligible is False
    assert snapshot.universe_as_of == START
    assert snapshot.universe == ("AAA", "BBB")
    assert snapshot.sectors == {"AAA": "Technology", "BBB": "Industrials"}
    assert snapshot.price_history_provenance == "provider_point_in_time_unverified"
    assert snapshot.universe_provenance == "universe_point_in_time_unverified"

    left = read(snapshot, end=MONDAY)
    right = read(snapshot, start=MONDAY)
    assert left.dataset_id == right.dataset_id == expected_id
    assert left.role == right.role == "strategy_close"
    assert left.price_basis == "adjusted_close"
    assert list(left.prices["AAA"]) == [10.0, 11.0]
    assert_frame_equal(left.prices.iloc[-1:], right.prices.iloc[:1])
    assert_frame_equal(left.prices, read(snapshot, end=MONDAY).prices)
    left.prices.iloc[0, 0] = 900
    assert read(snapshot, end=MONDAY).prices.iloc[0, 0] == 10.0

    gate = read(snapshot, role="regime_close", price_basis="provider_close", tickers=["^GSPC"])
    assert gate.dataset_id == expected_id
    assert gate.role == "regime_close"
    assert gate.price_basis == "provider_close"
    assert gate.calendar == "XNYS"
    assert list(gate.prices["^GSPC"]) == [100.0, 101.0, 102.0]
    assert m1_isolation.writes == writes
    assert not m1_isolation.violations


def test_manifest_id_binds_metadata_and_hashes_independently_of_json_layout(reader, package):
    directory, manifest, _, publish = package
    expected_id = publish()
    original = {key: value for key, value in manifest.items() if key != "dataset_id"}
    canonical = json.dumps(original, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    assert expected_id == "sha256:" + sha256(canonical.encode("ascii")).hexdigest()
    path = directory / "manifest.json"
    path.write_text(json.dumps(dict(reversed(list(manifest.items()))), indent=2), encoding="utf-8")
    assert reader.load_price_package(directory, expected_dataset_id=expected_id).dataset_id == expected_id
    manifest["source"] = "different provenance"
    new_id = publish()
    assert new_id != expected_id
    assert_block("PACKAGE_DATASET_ID_MISMATCH", lambda: reader.load_price_package(directory, expected_dataset_id=expected_id))
    manifest["dataset_id"] = expected_id
    path.write_text(json.dumps(manifest), encoding="utf-8")
    assert_block("PACKAGE_DATASET_ID_MISMATCH", lambda: reader.load_price_package(directory, expected_dataset_id=new_id))


@pytest.mark.parametrize("name", ["manifest.json", "universe.json", "sectors.csv", STRATEGY_FILE,
                                  "prices-regime_close.csv.gz"])
def test_missing_required_files(reader, package, name):
    directory, _, _, publish = package
    expected_id = publish()
    (directory / name).unlink()
    issue = assert_block("PACKAGE_FILE_MISSING", lambda: reader.load_price_package(directory, expected_dataset_id=expected_id))
    assert issue["field"] == name


def test_changed_content_is_rejected_before_csv_parsing(reader, package):
    directory, _, _, publish = package
    expected_id = publish()
    (directory / STRATEGY_FILE).write_bytes(b"not a gzip file")
    assert_block("PACKAGE_HASH_MISMATCH", lambda: reader.load_price_package(directory, expected_dataset_id=expected_id))


def test_invalid_digests(reader, package):
    directory, manifest, _, publish = package
    manifest["sha256"][STRATEGY_FILE] = "wrong"
    expected_id = publish()
    assert_block("PACKAGE_INVALID_HASH", lambda: reader.load_price_package(directory, expected_dataset_id=expected_id))
    assert_block("PACKAGE_INVALID_DATASET_ID", lambda: reader.load_price_package(directory, expected_dataset_id="wrong"))


def test_duplicate_json_fields_are_rejected(reader, package):
    directory, manifest, _, publish = package
    expected_id = publish()
    (directory / "manifest.json").write_text('{"source":"other",' + json.dumps(manifest)[1:], encoding="utf-8")
    assert_block("PACKAGE_INVALID_JSON", lambda: reader.load_price_package(directory, expected_dataset_id=expected_id))


@pytest.mark.parametrize(("original", "modified", "code"), [
    ("date,AAA,BBB", "date,AAA,AAA", "PACKAGE_DUPLICATE_TICKER"),
    ("date,AAA,BBB", "date,BBB,AAA", "PACKAGE_TICKER_METADATA_CONFLICT"),
    ("2025-02-10,11,21", "2025-02-07,11,21", "PACKAGE_DUPLICATE_SESSION"),
    ("2025-02-10,11,21\n", "", "PACKAGE_MISSING_SESSION"),
    ("2025-02-10,11,21", "2025-02-08,11,21", "PACKAGE_UNEXPECTED_SESSION"),
    ("2025-02-07,10,20\n2025-02-10,11,21", "2025-02-10,11,21\n2025-02-07,10,20", "PACKAGE_UNSORTED_SESSIONS"),
    (",11,21", ",nan,21", "PACKAGE_NONFINITE_PRICE"),
    (",11,21", ",inf,21", "PACKAGE_NONFINITE_PRICE"),
    (",11,21", ",0,21", "PACKAGE_NONPOSITIVE_PRICE"),
    (",11,21", ",-1,21", "PACKAGE_NONPOSITIVE_PRICE"),
    (",11,21", ",True,21", "PACKAGE_NONNUMERIC_PRICE"),
])
def test_integrity_does_not_bypass_matrix_validation(reader, package, original, modified, code):
    directory, _, replace, publish = package
    replace(STRATEGY_FILE, gzip.compress(STRATEGY_CSV.replace(original, modified).encode(), mtime=0))
    expected_id = publish()
    issue = assert_block(code, lambda: reader.load_price_package(directory, expected_dataset_id=expected_id))
    assert issue["role"] == "strategy_close"


def test_research_gap_is_rejected_when_its_ticker_is_required(reader, package):
    directory, _, replace, publish = package
    replace(STRATEGY_FILE, gzip.compress(STRATEGY_CSV.replace(",11,21", ",11,").encode(), mtime=0))
    snapshot = reader.load_price_package(directory, expected_dataset_id=publish())
    assert list(read(snapshot, tickers=["AAA"]).prices["AAA"]) == [10.0, 11.0, 12.0]
    issue = assert_block("PACKAGE_MISSING_PRICE", lambda: read(snapshot))
    assert issue["ticker"] == "BBB"
    assert issue["as_of"] == MONDAY.isoformat()


@pytest.mark.parametrize(("args", "code"), [
    ({"role": "other"}, "PACKAGE_UNKNOWN_ROLE"),
    ({"tickers": ["CCC"]}, "PACKAGE_TICKER_NOT_IN_ROLE"),
    ({"tickers": ["^GSPC"]}, "PACKAGE_TICKER_NOT_IN_ROLE"),
    ({"tickers": ["AAA", "AAA"]}, "PACKAGE_DUPLICATE_TICKER"),
    ({"price_basis": "provider_close"}, "PACKAGE_PRICE_BASIS_MISMATCH"),
    ({"start": date(2025, 2, 6)}, "PACKAGE_WINDOW_OUTSIDE_COVERAGE"),
    ({"observed_at": datetime(2025, 2, 12, 5)}, "PACKAGE_INVALID_OBSERVATION_TIME"),
    ({"observed_at": datetime(2025, 2, 12, 4, 59, tzinfo=timezone.utc)}, "PACKAGE_CLOSE_NOT_YET_AVAILABLE"),
])
def test_query_requires_explicit_compatible_series_and_d6_visibility(reader, package, args, code):
    directory, _, _, publish = package
    snapshot = reader.load_price_package(directory, expected_dataset_id=publish())
    assert_block(code, lambda: read(snapshot, **args))


def test_weekend_window_does_not_invent_a_trading_session(reader, package):
    directory, _, _, publish = package
    snapshot = reader.load_price_package(directory, expected_dataset_id=publish())
    assert read(snapshot, start=date(2025, 2, 8), end=date(2025, 2, 9)).prices.empty


def test_nat_observation_time_has_a_structured_diagnosis(reader, package):
    from pandas import NaT

    directory, _, _, publish = package
    snapshot = reader.load_price_package(directory, expected_dataset_id=publish())
    assert_block("PACKAGE_INVALID_OBSERVATION_TIME", lambda: read(snapshot, observed_at=NaT))


@pytest.mark.parametrize(("field", "value", "code"), [
    ("price_basis", "provider_close", "PACKAGE_PRICE_BASIS_MISMATCH"),
    ("tickers", ["AAA", "CCC"], "PACKAGE_TICKER_METADATA_CONFLICT"),
    ("calendar", "XETR", "PACKAGE_INVALID_METADATA"),
    ("end", "2025-02-12", "PACKAGE_INVALID_METADATA"),
])
def test_manifest_series_conflicts(reader, package, field, value, code):
    directory, manifest, _, publish = package
    manifest["series"]["strategy_close"][field] = value
    expected_id = publish()
    assert_block(code, lambda: reader.load_price_package(directory, expected_dataset_id=expected_id))


def test_incomplete_sector_mapping(reader, package):
    directory, _, replace, publish = package
    replace("sectors.csv", b"ticker,sector\nAAA,Technology\n")
    expected_id = publish()
    assert_block("PACKAGE_SECTOR_CONFLICT", lambda: reader.load_price_package(directory, expected_dataset_id=expected_id))


def test_retrieval_before_d6_is_a_metadata_conflict(reader, package):
    directory, manifest, _, publish = package
    manifest["retrieved_at"] = "2025-02-12T04:59:59Z"
    expected_id = publish()
    issue = assert_block("PACKAGE_INVALID_METADATA", lambda: reader.load_price_package(directory, expected_dataset_id=expected_id))
    assert issue["field"] == "retrieved_at"


@pytest.mark.parametrize(("field", "value"), [("purpose", "qualified_model_nav"), ("binding_eligible", True)])
def test_integrity_never_authorizes_model_nav(reader, package, field, value):
    directory, manifest, _, publish = package
    manifest[field] = value
    expected_id = publish()
    assert_block("PACKAGE_NAV_NOT_AUTHORIZED", lambda: reader.load_price_package(directory, expected_dataset_id=expected_id))


def test_research_manifest_cannot_use_the_qualified_nav_reader(reader, package):
    directory, _, _, publish = package
    publish()
    qualified = importlib.import_module("aktien_oop.qualified_closes")
    assert_block("QUALIFIED_MANIFEST_NOT_APPROVED", lambda: qualified.load_qualified_model_closes(
        directory / "manifest.json", "AAA", start=START, end=END
    ))


def test_manifest_cannot_reference_files_outside_the_package(reader, package):
    directory, manifest, _, publish = package
    manifest["sha256"]["../outside.csv"] = manifest["sha256"].pop("sectors.csv")
    expected_id = publish()
    issue = assert_block("PACKAGE_INVALID_METADATA", lambda: reader.load_price_package(directory, expected_dataset_id=expected_id))
    assert issue["field"] == "sha256"


def test_linked_package_file_is_rejected(reader, package, tmp_path):
    directory, _, _, publish = package
    expected_id = publish()
    inside = directory / "sectors.csv"
    outside = tmp_path / "outside.csv"
    inside.rename(outside)
    os.link(outside, inside)
    assert_block("PACKAGE_UNSAFE_PATH", lambda: reader.load_price_package(directory, expected_dataset_id=expected_id))


def test_package_directory_cannot_be_redirected_mid_read(reader, package, tmp_path, monkeypatch):
    directory, _, _, publish = package
    expected_id = publish()
    original_read = reader._read_file
    renamed = tmp_path / "moved-package"
    attempts = []

    def try_replacing_directory(pinned, name, limit):
        if name == "manifest.json":
            attempts.append(name)
            if os.name == "nt":
                with pytest.raises(PermissionError):
                    directory.rename(renamed)
            else:
                directory.rename(renamed)
                directory.mkdir()
                (directory / name).write_text("replacement", encoding="utf-8")
        return original_read(pinned, name, limit)

    monkeypatch.setattr(reader, "_read_file", try_replacing_directory)
    snapshot = reader.load_price_package(directory, expected_dataset_id=expected_id)
    assert snapshot.dataset_id == expected_id
    assert attempts == ["manifest.json"]


@pytest.mark.parametrize("path", ["//server/share/package", r"\\?\C:\package", "relative/path"])
def test_nonlocal_or_implicit_paths_are_rejected(reader, path):
    assert_block("PACKAGE_UNSAFE_PATH", lambda: reader.load_price_package(path, expected_dataset_id="sha256:" + "0" * 64))
