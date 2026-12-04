import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.agents.bt_run_agent import BtRunAgent, BtRunAgentInput, BtRunCompareInput
from app.application.bt_run.previous_state import RunnerPreviousSeedResult
from app.domain.bt_run.price_package import PricePackagePin
from app.domain.bt_run.run_context import RunProfile
from app.infrastructure.process.subprocess_runner import ProcessResult
from app.tools.process.run_backtest_tool import RunBacktestToolInput
from app.tools.process.run_runner_tool import RunRunnerToolInput
from scripts import run_bt_run_agent as cli


DATASET = "sha256:" + "a" * 64
WRONG_DATASET = "sha256:" + "b" * 64
SIGNAL = "2025-04-30"
EXECUTION_DATE = "2025-05-01"
DECISION_TIME = "2025-05-01T04:00:00+00:00"
EXECUTION_TIME = "2025-05-01T20:00:00+00:00"
HORIZON = "2025-05-02T04:00:00+00:00"


class FakeChild:
    def __init__(self, kind, folder, report, bundle, *, returncode=0):
        self.kind = kind
        self.folder = folder
        self.report = report
        self.bundle = bundle
        self.returncode = returncode
        self.inputs = []

    def execute(self, tool_input):
        self.inputs.append(tool_input)
        if self.bundle is not None:
            path = self.folder / f"{self.kind}_test.json"
            path.write_text(json.dumps(self.bundle), encoding="utf-8")
        stdout = "" if self.report is None else "[PRICE_PACKAGE] " + json.dumps(self.report)
        return SimpleNamespace(
            success=self.returncode == 0,
            process_result=ProcessResult(tool_input.command, self.returncode, stdout, "", None, 0.1),
        )


class ComparisonSpy:
    def __init__(self):
        self.calls = 0

    def execute(self, _request):
        self.calls += 1
        return SimpleNamespace(success=True, summary=SimpleNamespace(matched=True), message=None)


@pytest.fixture
def workflow(tmp_path, m1_isolation):
    directory = tmp_path / "decisions"
    directory.mkdir()
    pin = PricePackagePin(tmp_path / "frozen package", DATASET)
    evidence = {
        "mode": "offline", "status": "verified",
        "dataset_id": DATASET, "manifest_id": DATASET, "package_path": str(pin.path),
        "purpose": "strategy_research", "binding_eligible": False,
    }

    def create_bundle():
        bundle = {
            "as_of": SIGNAL, "signal_as_of": SIGNAL, "decision_time": DECISION_TIME,
            "execution_date": EXECUTION_DATE, "execution_time": EXECUTION_TIME,
            "execution_available_at": HORIZON,
            "execution_status": "validated_model_close", "new_weights": {"AAA": 1.0},
        }
        bundle["configuration_evidence"] = {"runtime": {
            **bundle, "execution_observed_through": HORIZON,
            "decision_confirmed": True, "price_package": evidence.copy(),
        }}
        return bundle

    bt = FakeChild("BT", directory, evidence.copy(), create_bundle())
    run = FakeChild("RUN", directory, dict(evidence, decision_confirmed=True,
                                          execution_status="validated_model_close"), create_bundle())
    compare = ComparisonSpy()
    agent = BtRunAgent(bt, run, compare, None, None, directory)
    request = BtRunAgentInput(
        backtest_input=RunBacktestToolInput(("python", "bt"), None),
        runner_input=RunRunnerToolInput(("python", "run"), None),
        compare_input=BtRunCompareInput(),
        price_package=pin,
    )
    yield SimpleNamespace(agent=agent, request=request, bt=bt, run=run, compare=compare, pin=pin)
    assert m1_isolation.violations == []


def test_ao_pins_both_processes_and_records_verified_manifest(workflow):
    result = workflow.agent.execute(workflow.request)

    assert result.success and result.compare.matched
    assert workflow.compare.calls == 1
    assert workflow.bt.inputs[0].command[-4:] == workflow.pin.arguments()
    assert workflow.run.inputs[0].command[-4:] == workflow.pin.arguments()
    assert workflow.run.inputs[0].as_of_override == SIGNAL
    assert workflow.run.inputs[0].execution_as_of_override == HORIZON
    manifest = cli.build_run_manifest(cli.build_run_context(RunProfile.SHORT), result)
    assert manifest["price_package"]["status"] == "verified"
    assert manifest["price_package"]["expected_dataset_id"] == DATASET
    assert manifest["price_package"]["binding_eligible"] is False
    assert {
        report["dataset_id"]
        for receipts in manifest["price_package"]["process_receipts"].values()
        for report in receipts
    } == {DATASET}


@pytest.mark.parametrize("kind", ["bt", "run"])
@pytest.mark.parametrize("change", [
    {"dataset_id": WRONG_DATASET}, {"manifest_id": WRONG_DATASET}, {"mode": "legacy"},
    {"binding_eligible": True},
])
def test_ao_rejects_mismatched_child_evidence(workflow, kind, change):
    getattr(workflow, kind).report.update(change)

    result = workflow.agent.execute(workflow.request)

    assert not result.success and not result.compare.success
    assert result.price_package["status"] == "blocked"
    assert workflow.compare.calls == 0
    if kind == "bt":
        assert workflow.run.inputs == []
    assert change.items() <= result.price_package["process_receipts"][kind.upper()][0].items()


@pytest.mark.parametrize("failure", [
    "wrong_bundle_pin", "blocked_bundle", "unconfirmed", "wrong_execution_session", "early_d6",
    "pending", "receipt_not_confirmed",
])
def test_ao_rejects_unconfirmed_or_inconsistent_execution(workflow, failure):
    runtime = workflow.run.bundle["configuration_evidence"]["runtime"]
    if failure == "wrong_bundle_pin":
        runtime["price_package"]["dataset_id"] = WRONG_DATASET
    elif failure == "blocked_bundle":
        runtime["price_package"]["status"] = "blocked"
    elif failure == "unconfirmed":
        runtime["decision_confirmed"] = False
    elif failure == "wrong_execution_session":
        changed = {
            "execution_date": "2025-05-02", "execution_time": "2025-05-02T20:00:00+00:00",
            "execution_available_at": "2025-05-03T04:00:00+00:00",
        }
        workflow.run.bundle.update(changed)
        runtime.update(changed, execution_observed_through="2025-05-03T04:00:00+00:00")
    elif failure == "early_d6":
        runtime["execution_observed_through"] = EXECUTION_TIME
    elif failure == "receipt_not_confirmed":
        workflow.run.report.update(decision_confirmed=False, execution_status="already_confirmed")
    else:
        workflow.run.report["execution_status"] = "pending"
        workflow.run.bundle = None

    result = workflow.agent.execute(workflow.request)

    assert not result.compare.success
    assert result.price_package["status"] == "blocked"
    assert workflow.compare.calls == 0


def test_ao_keeps_offline_process_failure_in_manifest(workflow):
    workflow.bt.bundle = None
    workflow.bt.report.update(status="blocked", diagnostics=[{"code": "PACKAGE_HASH_MISMATCH"}])
    workflow.bt.returncode = 1

    result = workflow.agent.execute(workflow.request)

    assert not result.success and not result.backtest.success
    assert workflow.run.inputs == []
    assert result.price_package["process_receipts"]["BT"][0]["diagnostics"] == [
        {"code": "PACKAGE_HASH_MISMATCH"},
    ]


def test_ao_rejects_reuse_of_stale_bundles(workflow):
    (workflow.bt.folder / "RUN_older.json").write_text("{}", encoding="utf-8")

    result = workflow.agent.execute(workflow.request)

    assert not result.success
    assert workflow.bt.inputs == workflow.run.inputs == []
    assert workflow.compare.calls == 0


@pytest.mark.parametrize("configured", [True, False])
def test_ao_seeds_only_the_run_specific_offline_store(workflow, configured):
    class Seeder:
        request = None

        def seed(self, request):
            self.request = request
            return RunnerPreviousSeedResult(True, "seeded")

    seeder = Seeder()
    workflow.agent._runner_previous_state_seeder = seeder
    root = workflow.bt.folder.parent
    request = replace(workflow.request, seed_runner_previous_from_backtest=True)
    if configured:
        request = replace(
            request,
            backtest_input=replace(
                request.backtest_input, command=("python", "bt", "--save-dir", str(root / "backtest")),
            ),
            runner_input=replace(
                request.runner_input, command=("python", "run", "--save-dir", str(root / "runner")),
            ),
        )

    result = workflow.agent.execute(request)

    assert result.success
    if configured:
        assert seeder.request.backtest_save_dir == root / "backtest"
        assert seeder.request.runner_save_dir == root / "runner" / ("offline-" + "a" * 64)
    else:
        assert seeder.request is None
        assert any("requires isolated" in message for message in result.warnings)


@pytest.mark.parametrize("malformed_first", [False, True])
@pytest.mark.parametrize("malformed_bundle", [
    b'{"as_of": "2025-04-01", "new_weights": {"AAA": "n/a"}}',
    b"[]",
    b"\xff",
], ids=["invalid-weight", "non-object", "invalid-utf8"])
def test_ao_blocks_runner_and_comparison_on_snapshot_conflict(workflow, malformed_first, malformed_bundle):
    import pandas as pd
    from aktien_oop.store import PortfolioStore
    from app.infrastructure.storage.portfolio_store_previous_state_seeder import PortfolioStorePreviousStateSeeder

    root = workflow.bt.folder.parent
    decisions = workflow.bt.folder
    config = root / "parity.toml"
    config.write_text("top_k = 12\nbuffer_k = 3\nsave_dir = 'state'\nas_of = '2025-04-30'\n", encoding="utf-8")
    store = PortfolioStore(root / "state")
    store.save_positions(pd.DataFrame([{"as_of": "2025-04-01", "ticker": "AAA", "weight": 1.0}]),
                         snapshot_as_of="2025-04-01")
    before = (store.positions_path.read_bytes(), store.snapshots_path.read_bytes())
    bundle = {
        "as_of": "2025-03-31", "signal_as_of": "2025-03-31", "execution_date": "2025-04-01",
        "execution_status": "validated_model_close",
    }
    (decisions / "BT_01.json").write_text(json.dumps(dict(bundle, new_weights={})), encoding="utf-8")
    (decisions / "BT_02.json").write_text(
        json.dumps(dict(bundle, new_weights={"CASH": 1.0})), encoding="utf-8")
    legacy_name = "BT_00.json" if malformed_first else "BT_03.json"
    (decisions / legacy_name).write_bytes(malformed_bundle)
    workflow.agent._runner_previous_state_seeder = PortfolioStorePreviousStateSeeder(PortfolioStore, pd)
    workflow.agent._compare_config_tool = SimpleNamespace(execute=lambda _: SimpleNamespace(differences=()))
    request = replace(
        workflow.request,
        price_package=None,
        seed_runner_previous_from_backtest=True,
        backtest_input=replace(workflow.request.backtest_input, config_path=config),
        runner_input=replace(workflow.request.runner_input, config_path=config),
    )

    result = workflow.agent.execute(request)

    assert not result.success and result.backtest.success and not result.runner.success
    assert "Conflicting confirmed D6 snapshots for execution date 2025-04-01" in result.compare.message
    assert workflow.run.inputs == [] and workflow.compare.calls == 0
    assert (store.positions_path.read_bytes(), store.snapshots_path.read_bytes()) == before


@pytest.mark.parametrize(("origin", "signal", "existing_weights", "agrees", "pending_write"), [
    ("RUN", "2025-03-31", {"AAA": 0.6, "CASH": 0.4000000000000001}, True, False),
    ("BT", "2025-03-31", {"AAA": 0.6, "CASH": 0.4}, True, False),
    ("RUN", "2025-03-31", {"CASH": 1.0}, False, False),
    ("RUN", "2025-03-31", {"CASH": 1.0}, False, True),
    ("RUN", "2025-03-31", {}, False, False),
    ("RUN", "2025-03-28", {"AAA": 0.6, "CASH": 0.4}, False, False),
    ("RUN", None, {"AAA": 0.6, "CASH": 0.4}, False, False),
    (None, None, {"AAA": 0.6, "CASH": 0.4}, False, False),
    ("synthetic_cash", "2025-03-31", {"AAA": 0.6, "CASH": 0.4}, False, False),
])
def test_ao_seed_compares_existing_snapshot_before_running(
    workflow, m1_isolation, origin, signal, existing_weights, agrees, pending_write,
):
    import pandas as pd
    from aktien_oop.store import PortfolioStore
    from app.infrastructure.storage.portfolio_store_previous_state_seeder import PortfolioStorePreviousStateSeeder

    root = workflow.bt.folder.parent
    config = root / "parity.toml"
    config.write_text("top_k = 12\nbuffer_k = 3\nsave_dir = 'state'\nas_of = '2025-04-30'\n", encoding="utf-8")
    store = PortfolioStore(root / "state")
    positions = pd.DataFrame(
        [("2025-04-01", ticker, weight) for ticker, weight in reversed(list(existing_weights.items()))],
        columns=["as_of", "ticker", "weight"],
    )
    store.save_positions(positions, snapshot_as_of="2025-04-01", signal_as_of=signal, origin=origin)
    if pending_write:
        store.positions_path.replace(store.positions_pending_path)
        store.snapshots_path.replace(store.snapshots_pending_path)
    before = {path.name: path.read_bytes() for path in store.save_dir.glob("portfolio_*")}
    bundle = {
        "as_of": "2025-03-31", "signal_as_of": "2025-03-31", "execution_date": "2025-04-01",
        "execution_status": "validated_model_close", "new_weights": {"AAA": 0.6, "CASH": 0.4},
    }
    (workflow.bt.folder / "BT_01.json").write_text(json.dumps(bundle), encoding="utf-8")
    workflow.agent._runner_previous_state_seeder = PortfolioStorePreviousStateSeeder(PortfolioStore, pd)
    workflow.agent._compare_config_tool = SimpleNamespace(execute=lambda _: SimpleNamespace(differences=()))
    request = replace(
        workflow.request,
        price_package=None,
        seed_runner_previous_from_backtest=True,
        backtest_input=replace(workflow.request.backtest_input, config_path=config),
        runner_input=replace(workflow.request.runner_input, config_path=config),
    )

    for attempt in (1, 2):
        result = workflow.agent.execute(request)
        assert result.backtest.success
        assert {path.name: path.read_bytes() for path in store.save_dir.glob("portfolio_*")} == before
        if agrees:
            assert any("Existing snapshot agrees with BT seed" in warning for warning in result.warnings)
            assert len(workflow.run.inputs) == attempt
        else:
            assert not result.success and not result.runner.success
            assert "BT seed conflicts with stored snapshot for execution date 2025-04-01" in result.compare.message
            assert workflow.run.inputs == [] and workflow.compare.calls == 0


def test_ao_cli_requires_a_complete_pin_and_research_mode(tmp_path, m1_isolation):
    package_args = ["--price-package", str(tmp_path / "package")]
    id_args = ["--dataset-id", DATASET]
    with pytest.raises(SystemExit):
        cli.parse_args(package_args)
    with pytest.raises(SystemExit):
        cli.parse_args(id_args)
    with pytest.raises(SystemExit):
        cli.parse_args(package_args + id_args + ["--runner-mode", "paper"])
    args = cli.parse_args(package_args + id_args)
    assert args.price_package_pin == PricePackagePin(Path(package_args[-1]), DATASET)
    assert cli.parse_args([]).price_package_pin is None


def test_ao_offline_outputs_are_restricted_to_the_research_checkout(tmp_path, monkeypatch, m1_isolation):
    ai_agents = tmp_path / "AiAgents"
    (ai_agents / "aktien_oop").mkdir(parents=True)
    (ai_agents / "aktien_oop" / "price_datastore.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(cli, "__file__", str(tmp_path / "automation-agents/scripts/run_bt_run_agent.py"))
    pin = PricePackagePin(tmp_path / "backup" / "package", DATASET)
    assert cli._offline_output_root(pin, None) == ai_agents / "automation_runs"
    for folder in ("artifacts/m180-yahoo-qualification", ".git", "aktien_oop"):
        with pytest.raises(ValueError):
            cli._offline_output_root(pin, ai_agents / folder)
    research_root = ai_agents / ".venv311" / "offline-check"
    assert cli._offline_output_root(pin, research_root) == research_root
    assert not research_root.exists()
