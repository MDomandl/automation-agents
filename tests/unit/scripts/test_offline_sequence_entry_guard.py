"""M2.18j.2: the M2.18i sequence price pool is refused by the real BT/RUN CLI entry points."""

import importlib

import pytest

from tests.unit.scripts.test_offline_datastore_integration import (  # noqa: F401
    apps, invoke, make_package,
)


def seed_cash_start(root, dataset_id):
    """Known all-cash previous state for the offline RUN store; kept local to this file."""
    import pandas as pd
    from aktien_oop.store import PortfolioStore

    store = PortfolioStore(root / "RUN" / dataset_id.replace("sha256:", "offline-"))
    store.save_positions(pd.DataFrame([{"as_of": "2025-03-03", "ticker": "CASH", "weight": 1.0}]),
                         snapshot_as_of="2025-03-03")
    return store


@pytest.mark.parametrize("index, kind", [(0, "BT"), (1, "RUN")])
def test_sequence_package_never_reaches_bt_or_run(apps, make_package, m1_isolation, monkeypatch, capsys,
                                                 index, kind):
    package, pin = make_package()
    # Identify this otherwise valid V1 package as the pinned M2.18i sequence package.
    monkeypatch.setattr(importlib.import_module("aktien_oop.historical_research"), "SEQUENCE_ID", pin)
    receipt, error = invoke(apps[index], kind, monkeypatch, capsys, m1_isolation.root, package, pin)
    assert receipt["status"] == "blocked" and receipt["decision_confirmed"] is False
    assert error is not None, receipt
    assert [item["code"] for item in error.diagnostics] == ["PACKAGE_SEQUENCE_STAGE_B_ONLY"]
    assert not receipt["windows"] and "universe" not in receipt
    assert not (m1_isolation.root / f"{kind}-decisions").exists()
    assert not (m1_isolation.root / kind).exists()
    assert not m1_isolation.caches


@pytest.mark.parametrize("index, kind", [(0, "BT"), (1, "RUN")])
def test_ordinary_package_still_runs_offline(apps, make_package, m1_isolation, monkeypatch, capsys, index, kind):
    package, pin = make_package()
    if kind == "RUN":
        seed_cash_start(m1_isolation.root, pin)
    receipt, error = invoke(apps[index], kind, monkeypatch, capsys, m1_isolation.root, package, pin)
    assert error is None and receipt["status"] == "verified", receipt
    assert receipt["dataset_id"] == pin and receipt["universe"] == ["AAA", "BBB"]
