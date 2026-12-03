from __future__ import annotations

import hashlib
import json
import tomllib
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from app.application.bt_run.previous_state import (
    RunnerPreviousSeedRequest,
    RunnerPreviousSeedResult,
    RunnerPreviousStateSeeder,
)
from app.domain.bt_run.config_compare import ConfigDifference, ConfigDiffSeverity
from app.domain.bt_run.price_package import PricePackagePin, has_confirmed_package, process_price_package
from app.domain.bt_run.run_context import CompareMode
from app.domain.bt_run.run_result import CompareResult, RunResult, StepResult
from app.tools.compare.compare_all_runs_tool import CompareAllRunsTool, CompareAllRunsToolInput
from app.tools.compare.compare_config_tool import CompareConfigTool, CompareConfigToolInput
from app.tools.compare.compare_latest_runs_tool import (
    CompareLatestRunsTool,
    CompareLatestRunsToolInput,
)
from app.tools.process.run_backtest_tool import (
    RunBacktestTool,
    RunBacktestToolInput,
)
from app.tools.process.run_runner_tool import RunRunnerTool, RunRunnerToolInput, runner_option


@dataclass(frozen=True, slots=True)
class BtRunCompareInput:
    bps_tolerance: float = 5.0
    ignore_cash: bool = True


@dataclass(frozen=True, slots=True)
class BtRunAgentInput:
    backtest_input: RunBacktestToolInput
    runner_input: RunRunnerToolInput
    compare_input: BtRunCompareInput
    compare_mode: CompareMode = CompareMode.LATEST
    seed_runner_previous_from_backtest: bool = False
    compare_point_count: int = 1
    require_bt_bundles_for_compare: bool = False
    explicit_time_window_start: str | None = None
    explicit_time_window_end: str | None = None
    explicit_warmup_start: str | None = None
    explicit_phase_name: str | None = None
    price_package: PricePackagePin | None = None


@dataclass(frozen=True, slots=True)
class AsOfResolution:
    backtest_as_of: str | None
    runner_as_of: str | None
    runner_as_of_override: str | None

    @property
    def runner_auto_aligned(self) -> bool:
        return self.runner_as_of_override is not None

    @property
    def effective_runner_as_of(self) -> str | None:
        return self.runner_as_of_override or self.runner_as_of or self.backtest_as_of


@dataclass(frozen=True, slots=True)
class UniverseFingerprint:
    name: str
    file: str
    count: int
    digest: str


class BtRunAgent:
    """
    Orchestriert einen vollständigen BT/RUN-Durchlauf:
    1. Backtest starten
    2. Runner starten
    3. Latest-Runs vergleichen
    """

    def __init__(
        self,
        run_backtest_tool: RunBacktestTool,
        run_runner_tool: RunRunnerTool,
        compare_latest_runs_tool: CompareLatestRunsTool,
        compare_all_runs_tool: CompareAllRunsTool,
        compare_config_tool: CompareConfigTool,
        decisions_dir: str | Path | None = None,
        runner_previous_state_seeder: RunnerPreviousStateSeeder | None = None,
    ):
        self._run_backtest_tool = run_backtest_tool
        self._run_runner_tool = run_runner_tool
        self._compare_latest_runs_tool = compare_latest_runs_tool
        self._compare_all_runs_tool = compare_all_runs_tool
        self._compare_config_tool = compare_config_tool
        self._decisions_dir = Path(decisions_dir) if decisions_dir is not None else None
        self._runner_previous_state_seeder = runner_previous_state_seeder

    def execute(self, agent_input: BtRunAgentInput) -> RunResult:
        pin = agent_input.price_package
        receipts: dict[str, list[dict]] = {"BT": [], "RUN": []}
        if any(
            runner_option(command, flag) is not None
            for command in (agent_input.backtest_input.command, agent_input.runner_input.command)
            for flag in ("--price-package", "--dataset-id")
        ):
            result = self._rejected_package_setup("Supply one price package pin through BtRunAgentInput")
        elif pin is None:
            return self._execute(agent_input, receipts)
        elif self._decisions_dir is None or not self._decisions_dir.is_dir():
            result = self._rejected_package_setup("Offline comparison requires a run-specific decisions directory")
        elif self._bundle_versions("BT") or self._bundle_versions("RUN"):
            result = self._rejected_package_setup("Offline comparison requires fresh BT and RUN decision bundles")
        else:
            agent_input = replace(
                agent_input,
                backtest_input=replace(
                    agent_input.backtest_input,
                    command=agent_input.backtest_input.command + pin.arguments(),
                ),
                runner_input=replace(
                    agent_input.runner_input,
                    command=agent_input.runner_input.command + pin.arguments(),
                ),
            )
            result = self._execute(agent_input, receipts)
        if pin is None:
            return result
        return replace(result, price_package={
            "mode": "offline",
            "package_path": str(pin.path),
            "expected_dataset_id": pin.dataset_id,
            "purpose": "strategy_research",
            "binding_eligible": False,
            "status": "verified" if result.compare.success else "blocked",
            "process_receipts": receipts,
        })

    @classmethod
    def _rejected_package_setup(cls, message: str) -> RunResult:
        return cls._failed_run_result(
            backtest=StepResult(success=False, message="Backtest not executed"),
            runner=StepResult(success=False, message="Runner not executed"),
            compare_message=message,
            warnings=(f"[ERROR] {message}",),
        )

    def _execute(self, agent_input: BtRunAgentInput, receipts: dict[str, list[dict]]) -> RunResult:
        pin = agent_input.price_package
        as_of_resolution = self._resolve_effective_as_of(agent_input)
        config_result, warnings = self._collect_config_warnings(agent_input, as_of_resolution)

        bt_before = self._bundle_versions("BT")
        backtest_result = self._run_backtest_tool.execute(agent_input.backtest_input)

        bt_package_error = self._check_package_receipt(pin, receipts, "BT", backtest_result)
        if not backtest_result.success or bt_package_error:
            message = bt_package_error or "Backtest failed"
            return self._failed_run_result(
                backtest=self._step_result(
                    backtest_result.process_result,
                    success=False,
                    message=message,
                ),
                runner=StepResult(
                    success=False,
                    message="Runner not executed",
                ),
                compare_message=(
                    f"Compare not executed because {message}" if bt_package_error
                    else "Compare not executed because backtest failed"
                ),
                warnings=warnings,
            )

        bt_bundles = self._load_bt_bundles_from_current_run()
        current_bt_paths = {
            path for path, version in self._bundle_versions("BT").items()
            if bt_before.get(path) != version
        }
        current_bt_bundles = self._load_bt_bundles_from_current_run(paths=current_bt_paths)
        if pin is not None:
            bt_bundle_error = self._check_package_bundles(pin, "BT", current_bt_paths)
            if bt_bundle_error:
                return self._failed_run_result(
                    backtest=self._step_result(backtest_result.process_result, success=False, message=bt_bundle_error),
                    runner=StepResult(success=False, message="Runner not executed"),
                    compare_message=bt_bundle_error,
                    warnings=warnings,
                )
            bt_bundles = current_bt_bundles
        if agent_input.require_bt_bundles_for_compare or pin is not None:
            if not self._phase_bt_as_ofs(agent_input, bt_bundles):
                message = self._missing_bt_bundles_message(agent_input)
                return self._failed_run_result(
                    backtest=self._step_result(backtest_result.process_result, success=True),
                    runner=StepResult(
                        success=False,
                        message=message,
                    ),
                    compare_message=f"Compare not executed because {message}",
                    warnings=warnings + (f"[ERROR] {message}",),
                )

        runner_as_of_points = self._resolve_runner_as_of_points(agent_input, as_of_resolution, bt_bundles)
        if not runner_as_of_points:
            return self._failed_run_result(
                backtest=self._step_result(backtest_result.process_result, success=True),
                runner=StepResult(success=False, message="Runner not executed"),
                compare_message="Compare not executed because no runner as_of could be resolved",
                warnings=warnings,
            )

        warnings = warnings + (
            f"[INFO] Runner compare points: count={len(runner_as_of_points)}, "
            f"as_of={','.join(point or 'config' for point in runner_as_of_points)}",
        )

        runner_process_results = []
        configured_horizon = self._has_configured_execution_horizon(agent_input.runner_input)
        for runner_as_of in runner_as_of_points:
            point_resolution = replace(as_of_resolution, runner_as_of_override=runner_as_of)
            signal = point_resolution.effective_runner_as_of
            bt_bundle = current_bt_bundles.get(signal, {})
            execution_as_of = self._execution_horizon(bt_bundle)
            if pin is not None and (not execution_as_of or signal not in self._phase_bt_as_ofs(agent_input, current_bt_bundles)):
                message = f"No confirmed offline BT decision for RUN signal {signal}"
                return self._failed_run_result(
                    backtest=self._step_result(backtest_result.process_result, success=True),
                    runner=StepResult(success=False, message="Runner not executed"),
                    compare_message=message,
                    warnings=warnings,
                )
            expected_signal = signal if signal in bt_bundles else None
            execution_date = bt_bundle.get("execution_date") if execution_as_of else None
            if agent_input.seed_runner_previous_from_backtest:
                seed_result = self._seed_runner_previous_from_backtest(
                    agent_input, point_resolution
                )
                warnings = warnings + (seed_result.message,)
                if seed_result.snapshot_conflict:
                    return self._failed_run_result(
                        backtest=self._step_result(backtest_result.process_result, success=True),
                        runner=StepResult(success=False, message="Runner blocked by conflicting BT snapshots"),
                        compare_message=seed_result.message,
                        warnings=warnings,
                    )

            before = self._bundle_versions("RUN")
            runner_result = self._run_runner_tool.execute(
                replace(
                    agent_input.runner_input,
                    as_of_override=runner_as_of,
                    execution_as_of_override=(
                        agent_input.runner_input.execution_as_of_override
                        or (execution_as_of if not configured_horizon else None)
                    ),
                )
            )
            current_paths = tuple(
                path for path, version in self._bundle_versions("RUN").items()
                if before.get(path) != version
            )
            runner_process_results.append(runner_result.process_result)

            runner_package_error = self._check_package_receipt(pin, receipts, "RUN", runner_result)
            if pin is not None and runner_result.success and runner_package_error is None:
                runner_package_error = self._check_package_bundles(pin, "RUN", current_paths, bt_bundle)
            if not runner_result.success or runner_package_error:
                message = runner_package_error or f"Runner failed for as_of={runner_as_of or 'config'}"
                failure = self._failed_run_result(
                    backtest=self._step_result(backtest_result.process_result, success=True),
                    runner=self._step_result(
                        runner_result.process_result,
                        success=False,
                        message=message,
                    ),
                    compare_message=(
                        f"Compare not executed because {message}" if runner_package_error
                        else "Compare not executed because runner failed"
                    ),
                    warnings=warnings,
                )
                return replace(
                    failure, runner_signal_as_of=expected_signal, runner_execution_date=execution_date,
                    runner_decision_paths=current_paths,
                )

        if execution_date is not None and not current_paths:
            compare_result = CompareResult(
                success=False, message="No new RUN decision bundle for the selected signal",
            )
        else:
            try:
                compare_result = self._execute_compare(agent_input)
            except (AttributeError, KeyError, OSError, TypeError, ValueError, OverflowError) as exc:
                compare_result = CompareResult(
                    success=False, message=f"Compare failed while reading decision bundles ({type(exc).__name__})",
                )
        runner_step = self._combined_runner_step_result(runner_process_results)

        return RunResult(
            success=compare_result.success,
            backtest=self._step_result(backtest_result.process_result, success=True),
            runner=runner_step,
            compare=compare_result,
            warnings=warnings,
            runner_signal_as_of=expected_signal,
            runner_execution_date=execution_date,
            runner_decision_paths=current_paths,
        )

    @staticmethod
    def _check_package_receipt(pin, receipts, kind, result) -> str | None:
        if pin is None:
            return None
        report = process_price_package(result.process_result.stdout)
        if report is not None:
            receipts[kind].append(report)
        if not result.success:
            return f"{kind} offline process failed"
        if not pin.matches(report):
            return f"{kind} did not verify the pinned offline price package"
        if kind == "RUN" and report.get("execution_status") == "pending":
            return "RUN execution remains pending at the D6 observation cutoff"
        if kind == "RUN" and (report.get("decision_confirmed") is not True
                              or report.get("execution_status") != "validated_model_close"):
            return "RUN did not confirm an execution with the pinned offline price package"
        return None

    @classmethod
    def _check_package_bundles(cls, pin, kind, paths, bt_bundle=None) -> str | None:
        if not paths or (kind == "RUN" and not bt_bundle):
            return f"{kind} produced no confirmed offline decision bundle for the comparison"
        timing_keys = ("as_of", "signal_as_of", "decision_time", "execution_date",
                       "execution_time", "execution_available_at")
        for path in sorted(paths):
            try:
                bundle = json.loads(path.read_text(encoding="utf-8"))
                if (
                    not has_confirmed_package(bundle, pin)
                    or not cls._offline_d6_ready(bundle)
                    or (
                        bt_bundle is not None
                        and any(bundle[key] != bt_bundle[key] for key in timing_keys)
                    )
                ):
                    return f"{kind} decision bundle does not confirm the pinned offline prices: {path.name}"
            except (OSError, ValueError, AttributeError, KeyError):
                return f"{kind} decision bundle is unreadable: {path.name}"
        return None

    @classmethod
    def _offline_d6_ready(cls, bundle: dict) -> bool:
        horizon = cls._execution_horizon(bundle)
        if horizon is None:
            return False
        try:
            local = ZoneInfo("America/New_York")
            signal = date.fromisoformat(bundle["signal_as_of"])
            execution = date.fromisoformat(bundle["execution_date"])
            signal_ready = datetime.combine(signal + timedelta(days=1), time.min, tzinfo=local)
            execution_ready = datetime.combine(execution + timedelta(days=1), time.min, tzinfo=local)
            runtime = bundle["configuration_evidence"]["runtime"]
            return (
                datetime.fromisoformat(bundle["decision_time"]) == signal_ready
                and datetime.fromisoformat(bundle["execution_time"]).astimezone(local).date() == execution
                and runtime["execution_available_at"] == bundle["execution_available_at"]
                and datetime.fromisoformat(bundle["execution_available_at"]) == execution_ready
                and datetime.fromisoformat(horizon) >= execution_ready
            )
        except (ValueError, KeyError, TypeError, OverflowError):
            return False

    def _collect_config_warnings(
        self,
        agent_input: BtRunAgentInput,
        as_of_resolution: AsOfResolution,
    ) -> tuple[object | None, tuple[str, ...]]:
        warnings: list[str] = []
        config_result = None

        if (
            agent_input.backtest_input.config_path is not None
            and agent_input.runner_input.config_path is not None
        ):
            universe_message = (
                self._compare_configured_universes(agent_input)
                if agent_input.price_package is None else None
            )
            if universe_message is not None:
                warnings.append(universe_message)

            config_result = self._compare_config_tool.execute(
                CompareConfigToolInput(
                    bt_config_path=agent_input.backtest_input.config_path,
                    runner_config_path=agent_input.runner_input.config_path,
                )
            )

            differences = self._filter_reported_config_differences(
                config_result.differences,
                as_of_resolution,
            )

            if any(diff.severity == ConfigDiffSeverity.CRITICAL for diff in differences):
                warnings.append(
                    f"[WARN] Config drift detected: {self._build_config_drift_message(differences)}"
                )
                warnings.extend(self._format_config_difference(diff) for diff in differences)

        if as_of_resolution.runner_auto_aligned and not agent_input.require_bt_bundles_for_compare:
            warnings.append(
                f"[INFO] Runner as_of auto-aligned to backtest as_of: "
                f"{as_of_resolution.runner_as_of_override}"
            )

        return config_result, tuple(warnings)

    def _resolve_effective_as_of(self, agent_input: BtRunAgentInput) -> AsOfResolution:
        backtest_as_of = self._load_config_as_of(agent_input.backtest_input.config_path)
        runner_as_of = self._load_config_as_of(agent_input.runner_input.config_path)
        runner_as_of_override = None

        if runner_as_of is None and backtest_as_of is not None:
            runner_as_of_override = backtest_as_of

        return AsOfResolution(
            backtest_as_of=backtest_as_of,
            runner_as_of=runner_as_of,
            runner_as_of_override=runner_as_of_override,
        )

    def _resolve_runner_as_of_points(
        self,
        agent_input: BtRunAgentInput,
        as_of_resolution: AsOfResolution,
        bt_bundles: dict[str, dict] | None = None,
    ) -> tuple[str | None, ...]:
        explicit_signal = runner_option(agent_input.runner_input.command, "--as-of")
        if explicit_signal is not None:
            return (explicit_signal,)

        count = max(int(agent_input.compare_point_count or 1), 1)
        if bt_bundles is None:
            bt_bundles = self._load_bt_bundles_from_current_run()
        bt_as_ofs = self._phase_bt_as_ofs(agent_input, bt_bundles)

        if bt_as_ofs:
            return tuple(bt_as_ofs[-count:])

        if as_of_resolution.runner_as_of_override is not None:
            return (as_of_resolution.runner_as_of_override,)
        if as_of_resolution.runner_as_of is not None:
            return (None,)
        if as_of_resolution.backtest_as_of is not None:
            return (as_of_resolution.backtest_as_of,)
        return (None,)

    @staticmethod
    def _phase_bt_as_ofs(agent_input: BtRunAgentInput, bundles: dict[str, dict]) -> list[str]:
        start, end = agent_input.explicit_time_window_start, agent_input.explicit_time_window_end
        return [
            as_of for as_of in sorted(bundles)
            if (start is None or as_of >= start) and (end is None or as_of <= end)
        ]

    def _load_bt_bundles_from_current_run(self, *, paths: set[Path] | None = None) -> dict[str, dict]:
        if self._decisions_dir is None:
            return {}

        bundles = {}
        if paths is None:
            paths = set(self._decisions_dir.glob("BT_*.json"))
        for path in sorted(paths):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                as_of = payload["as_of"]
                if date.fromisoformat(as_of).isoformat() == as_of:
                    bundles[as_of] = payload
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return bundles

    @classmethod
    def _has_configured_execution_horizon(cls, runner_input: RunRunnerToolInput) -> bool:
        path = runner_input.config_path
        if path is None or not path.is_file():
            return False
        payload = cls._load_toml(path)
        return bool(payload.get("core", {}).get("execution_as_of") or payload.get("execution_as_of"))

    @staticmethod
    def _execution_horizon(bundle: dict) -> str | None:
        if bundle.get("execution_status") != "validated_model_close":
            return None
        evidence = bundle.get("configuration_evidence")
        runtime = evidence.get("runtime") if isinstance(evidence, dict) else None
        if not isinstance(runtime, dict) or runtime.get("decision_confirmed") is not True:
            return None
        try:
            signal = bundle["signal_as_of"]
            execution_date = bundle["execution_date"]
            decision = datetime.fromisoformat(bundle["decision_time"])
            close = datetime.fromisoformat(bundle["execution_time"])
            observed = datetime.fromisoformat(runtime["execution_observed_through"])
            if (
                signal == bundle["as_of"] == runtime["signal_as_of"]
                and date.fromisoformat(execution_date) > date.fromisoformat(signal)
                and execution_date == runtime["execution_date"]
                and bundle["decision_time"] == runtime["decision_time"]
                and bundle["execution_time"] == runtime["execution_time"]
                and all(value.utcoffset() is not None for value in (decision, close, observed))
                and decision < close <= observed
            ):
                return runtime["execution_observed_through"]
        except (ValueError, KeyError, TypeError):
            pass
        return None

    def _bundle_versions(self, kind: str) -> dict[Path, tuple[int, int, int]]:
        if self._decisions_dir is None:
            return {}
        versions = {}
        for path in self._decisions_dir.glob(f"{kind}_*.json"):
            try:
                stat = path.stat()
                versions[path] = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
            except FileNotFoundError:
                continue
        return versions

    @staticmethod
    def _missing_bt_bundles_message(agent_input: BtRunAgentInput) -> str:
        start = agent_input.explicit_time_window_start or "open"
        end = agent_input.explicit_time_window_end or "open"
        phase = f" ({agent_input.explicit_phase_name})" if agent_input.explicit_phase_name else ""
        if agent_input.explicit_warmup_start is not None:
            return (
                f"No BT decision bundles produced for explicit phase window {start}..{end}"
                f"{phase} after warmup_start={agent_input.explicit_warmup_start}; "
                "runner skipped."
            )
        return (
            f"No BT decision bundles produced for explicit time window {start}..{end}"
            f"{phase}; runner skipped to avoid stale/config as_of fallback."
        )

    @classmethod
    def _compare_configured_universes(cls, agent_input: BtRunAgentInput) -> str | None:
        if (
            not agent_input.backtest_input.config_path.exists()
            or not agent_input.runner_input.config_path.exists()
        ):
            return None

        try:
            bt_config = cls._load_toml(agent_input.backtest_input.config_path)
            runner_config = cls._load_toml(agent_input.runner_input.config_path)
            if (
                cls._config_universe_file(bt_config) is None
                or cls._config_universe_file(runner_config) is None
            ):
                return None

            bt_universe = cls._load_universe_fingerprint(agent_input.backtest_input)
            runner_universe = cls._load_universe_fingerprint(agent_input.runner_input)
        except Exception as exc:
            return f"[WARN] Universe check failed: {exc}"

        if bt_universe == runner_universe:
            return (
                "[INFO] Universe match: "
                f"count={bt_universe.count}, hash={bt_universe.digest}, "
                f"name={bt_universe.name}, file={bt_universe.file}"
            )

        return (
            "[WARN] Universe drift detected: "
            f"BT count={bt_universe.count}, hash={bt_universe.digest}, "
            f"name={bt_universe.name}, file={bt_universe.file}; "
            f"RUN count={runner_universe.count}, hash={runner_universe.digest}, "
            f"name={runner_universe.name}, file={runner_universe.file}"
        )

    @classmethod
    def _load_universe_fingerprint(
        cls,
        tool_input: RunBacktestToolInput | RunRunnerToolInput,
    ) -> UniverseFingerprint:
        config = cls._load_toml(tool_input.config_path)
        tickers_file = cls._config_universe_file(config)
        if tickers_file is None:
            raise ValueError("Config enthält keine universe.tickers_file/tickers_file")
        tickers_path = cls._resolve_path(
            tickers_file,
            base_cwd=tool_input.cwd,
            config_path=tool_input.config_path,
        )
        tickers = cls.load_tickers(str(tickers_path))
        digest = hashlib.sha1(",".join(sorted(tickers)).encode("utf-8")).hexdigest()
        return UniverseFingerprint(
            name=str((config.get("universe") or {}).get("name", "")),
            file=str(tickers_path),
            count=len(tickers),
            digest=digest,
        )

    @staticmethod
    def load_tickers(path: str) -> list[str]:
        tickers: list[str] = []
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            ticker = line.strip()
            if ticker and not ticker.startswith("#"):
                tickers.append(ticker)
        return tickers

    @staticmethod
    def _config_universe_file(config: dict) -> object | None:
        universe = config.get("universe")
        if isinstance(universe, dict) and universe.get("tickers_file") is not None:
            return universe["tickers_file"]
        return config.get("tickers_file")

    def _seed_runner_previous_from_backtest(
        self,
        agent_input: BtRunAgentInput,
        as_of_resolution: AsOfResolution,
    ) -> RunnerPreviousSeedResult:
        runner_as_of = as_of_resolution.effective_runner_as_of
        if runner_as_of is None:
            return RunnerPreviousSeedResult(
                seeded=False,
                message="[INFO] Runner previous-state seed skipped: no effective runner as_of",
            )

        if self._runner_previous_state_seeder is None:
            return RunnerPreviousSeedResult(
                seeded=False,
                message="[WARN] Runner previous-state seed failed: no seeder configured",
            )

        bt_save_dir = runner_save_dir = None
        if pin := agent_input.price_package:
            bt_save_dir = Path(runner_option(agent_input.backtest_input.command, "--save-dir") or ".")
            runner_save_dir = Path(runner_option(agent_input.runner_input.command, "--save-dir") or ".")
            run_root = self._decisions_dir.parent
            if (
                not (bt_save_dir.is_absolute() and runner_save_dir.is_absolute())
                or bt_save_dir.parent != run_root or runner_save_dir.parent != run_root
                or len({bt_save_dir, runner_save_dir, self._decisions_dir}) != 3
            ):
                return RunnerPreviousSeedResult(
                    seeded=False,
                    message="[WARN] Offline previous-state seed requires isolated BT and RUN save directories",
                )
            runner_save_dir /= f"offline-{pin.dataset_id.removeprefix('sha256:')}"

        return self._runner_previous_state_seeder.seed(
            RunnerPreviousSeedRequest(
                backtest_config_path=agent_input.backtest_input.config_path,
                backtest_cwd=agent_input.backtest_input.cwd,
                runner_config_path=agent_input.runner_input.config_path,
                runner_cwd=agent_input.runner_input.cwd,
                runner_as_of=runner_as_of,
                decisions_dir=self._decisions_dir,
                backtest_save_dir=bt_save_dir,
                runner_save_dir=runner_save_dir,
            )
        )

    @staticmethod
    def _load_toml(config_path: Path) -> dict:
        with config_path.open("rb") as file_obj:
            return tomllib.load(file_obj)

    @staticmethod
    def _resolve_path(value: object, *, base_cwd: str | Path | None, config_path: Path) -> Path:
        path = Path(str(value))
        if path.is_absolute():
            return path
        if base_cwd is not None:
            return Path(base_cwd) / path
        return config_path.parent / path

    @staticmethod
    def _load_config_as_of(config_path: Path | None) -> str | None:
        if config_path is None or not config_path.exists():
            return None

        with config_path.open("rb") as file_obj:
            payload = tomllib.load(file_obj)

        as_of = payload.get("as_of")
        if not isinstance(as_of, str):
            return None

        normalized = as_of.strip()
        return normalized or None

    @staticmethod
    def _filter_reported_config_differences(
        differences: tuple[ConfigDifference, ...],
        as_of_resolution: AsOfResolution,
    ) -> tuple[ConfigDifference, ...]:
        if not as_of_resolution.runner_auto_aligned:
            return differences

        return tuple(
            diff
            for diff in differences
            if not (
                diff.key == "as_of"
                and diff.bt_value == as_of_resolution.backtest_as_of
                and diff.run_value is None
            )
        )

    @staticmethod
    def _build_config_drift_message(differences: tuple[ConfigDifference, ...]) -> str:
        critical_count = sum(
            1 for diff in differences if diff.severity == ConfigDiffSeverity.CRITICAL
        )
        warning_count = sum(
            1 for diff in differences if diff.severity == ConfigDiffSeverity.WARNING
        )
        info_count = sum(1 for diff in differences if diff.severity == ConfigDiffSeverity.INFO)
        return (
            f"{len(differences)} differences found "
            f"({critical_count} critical, {warning_count} warning, {info_count} info)"
        )

    @staticmethod
    def _format_config_difference(diff: ConfigDifference) -> str:
        return (
            f"- [{diff.severity.value.upper()}] {diff.key}: "
            f"BT={diff.bt_value!r} | RUN={diff.run_value!r}"
        )

    def _execute_compare(self, agent_input: BtRunAgentInput) -> CompareResult:
        if agent_input.compare_mode == CompareMode.LATEST:
            response = self._compare_latest_runs_tool.execute(
                CompareLatestRunsToolInput(
                    bps_tolerance=agent_input.compare_input.bps_tolerance,
                    ignore_cash=agent_input.compare_input.ignore_cash,
                )
            )
            return CompareResult(
                success=response.success,
                matched=response.summary.matched if response.summary else None,
                message=response.message,
            )

        response = self._compare_all_runs_tool.execute(
            CompareAllRunsToolInput(
                bps_tolerance=agent_input.compare_input.bps_tolerance,
                ignore_cash=agent_input.compare_input.ignore_cash,
            )
        )
        return CompareResult(
            success=response.success,
            matched=response.success
            and response.matched_count > 0
            and response.mismatched_count == 0,
            message=response.message
            or f"{response.matched_count} matched, {response.mismatched_count} mismatched",
        )

    @staticmethod
    def _combined_runner_step_result(process_results) -> StepResult:
        if not process_results:
            return StepResult(success=False, message="Runner not executed")

        last = process_results[-1]
        stdout = "\n".join(result.stdout for result in process_results if result.stdout)
        stderr = "\n".join(result.stderr for result in process_results if result.stderr)
        return StepResult(
            success=True,
            command=last.command,
            cwd=last.cwd,
            returncode=last.returncode,
            duration_seconds=sum(
                float(result.duration_seconds or 0.0) for result in process_results
            ),
            timed_out=any(result.timed_out for result in process_results),
            stdout=stdout,
            stderr=stderr,
            message=f"Runner executed {len(process_results)} compare point(s)",
        )

    @staticmethod
    def _step_result(process_result, *, success: bool, message: str | None = None) -> StepResult:
        return StepResult(
            success=success,
            command=process_result.command,
            cwd=process_result.cwd,
            returncode=process_result.returncode,
            duration_seconds=process_result.duration_seconds,
            timed_out=process_result.timed_out,
            stdout=process_result.stdout,
            stderr=process_result.stderr,
            message=message,
        )

    @staticmethod
    def _failed_run_result(
        *,
        backtest: StepResult,
        runner: StepResult,
        compare_message: str,
        warnings: tuple[str, ...],
    ) -> RunResult:
        return RunResult(
            success=False,
            backtest=backtest,
            runner=runner,
            compare=CompareResult(
                success=False,
                matched=None,
                message=compare_message,
            ),
            warnings=warnings,
        )
