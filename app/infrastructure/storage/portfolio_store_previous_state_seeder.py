from __future__ import annotations

import importlib
import json
import math
import sys
import tempfile
import tomllib
from datetime import date
from pathlib import Path

from app.application.bt_run.previous_state import (
    RunnerPreviousSeedRequest,
    RunnerPreviousSeedResult,
)


class _ConfirmedSnapshotConflict(ValueError):
    """Snapshot evidence disagrees about the state on one execution date."""


class PortfolioStorePreviousStateSeeder:
    """Seeds runner state through aktien_oop's authoritative snapshot store."""

    def __init__(
        self, portfolio_store_type: type | None = None, pandas_module: object | None = None
    ):
        self._portfolio_store_type = portfolio_store_type
        self._pandas_module = pandas_module

    def seed(self, request: RunnerPreviousSeedRequest) -> RunnerPreviousSeedResult:
        try:
            portfolio_store_type, pandas_module = self._portfolio_store_api(request)
            signals: dict[str, str] = {}
            return self._seed(
                bt_positions_path=self._infer_backtest_positions_path(request),
                runner_positions_path=self._infer_runner_positions_path(request),
                runner_as_of=request.runner_as_of,
                bt_snapshots=self._load_bt_snapshots(request.decisions_dir, signals=signals),
                signals=signals,
                scratch_dir=request.backtest_save_dir,
                portfolio_store_type=portfolio_store_type,
                pandas_module=pandas_module,
            )
        except _ConfirmedSnapshotConflict as exc:
            return RunnerPreviousSeedResult(
                seeded=False,
                message=f"[ERROR] Runner previous-state seed blocked: {exc}",
                snapshot_conflict=True,
            )
        except Exception as exc:
            return RunnerPreviousSeedResult(
                seeded=False,
                message=f"[WARN] Runner previous-state seed failed: {exc}",
            )

    def _portfolio_store_api(self, request: RunnerPreviousSeedRequest) -> tuple[type, object]:
        if self._portfolio_store_type is not None and self._pandas_module is not None:
            return self._portfolio_store_type, self._pandas_module

        roots: list[Path] = []
        for cwd, config_path in (
            (request.backtest_cwd, request.backtest_config_path),
            (request.runner_cwd, request.runner_config_path),
        ):
            if cwd is not None:
                roots.append(Path(cwd))
            for parent in config_path.parents:
                if (parent / "aktien_oop" / "store.py").exists():
                    roots.append(parent)
                    break

        for root in roots:
            root_text = str(root)
            if root_text not in sys.path:
                sys.path.insert(0, root_text)

        store_module = importlib.import_module("aktien_oop.store")
        pandas_module = importlib.import_module("pandas")
        return store_module.PortfolioStore, pandas_module

    @classmethod
    def _infer_backtest_positions_path(cls, request: RunnerPreviousSeedRequest) -> Path:
        config = cls._load_toml(request.backtest_config_path)
        save_dir = cls._resolve_path(
            request.backtest_save_dir or config.get("save_dir", "aktien_oop"),
            base_cwd=request.backtest_cwd,
            config_path=request.backtest_config_path,
        )
        frequency = str(
            config.get("rebalance", {}).get("frequency", config.get("frequency", "monthly"))
        )
        top_k = int(config.get("topk", {}).get("top_k", config.get("top_k")))
        buffer_k = int(config.get("topk", {}).get("buffer_k", config.get("buffer_k")))
        return save_dir / f"bt_{frequency}_{top_k}x{buffer_k}_positions.csv"

    @classmethod
    def _infer_runner_positions_path(cls, request: RunnerPreviousSeedRequest) -> Path:
        config = cls._load_toml(request.runner_config_path)
        save_dir = cls._resolve_path(
            request.runner_save_dir or config.get("save_dir", "aktien_oop"),
            base_cwd=request.runner_cwd,
            config_path=request.runner_config_path,
        )
        return save_dir / "portfolio_positions.csv"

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

    @classmethod
    def _load_bt_snapshots(cls, decisions_dir: Path | None, *, signals: dict[str, str] | None = None) -> dict[str, dict[str, float]]:
        """Return complete snapshots while preserving missing versus explicit empty."""
        if decisions_dir is None or not decisions_dir.exists():
            return {}

        snapshots: dict[str, dict[str, float]] = {}
        confirmed_signals: dict[str, str] = {}
        for path in sorted(decisions_dir.glob("BT_*.json")):
            try:
                with path.open("r", encoding="utf-8") as file_obj:
                    payload = json.load(file_obj)
            except (OSError, ValueError, RecursionError):
                continue
            if not isinstance(payload, dict):
                continue

            as_of = payload.get("as_of")
            if not isinstance(as_of, str) or not as_of.strip():
                continue

            weights = cls._bundle_weights_value(payload)
            if weights is None:
                continue
            signal = None
            if "execution_date" in payload:
                execution_date = payload["execution_date"]
                if (payload.get("execution_status") != "validated_model_close"
                        or not isinstance(execution_date, str) or not execution_date.strip()):
                    continue
                signal = payload.get("signal_as_of")
                as_of = execution_date
            elif payload.get("execution_status") not in (None, "validated_model_close"):
                continue
            try:
                snapshot_day = date.fromisoformat(as_of.strip())
            except ValueError:
                continue
            key = snapshot_day.isoformat()
            confirmed_signal = None
            if isinstance(signal, str):
                try:
                    signal_day = date.fromisoformat(signal.strip())
                except ValueError:
                    pass
                else:
                    if signal_day < snapshot_day:
                        confirmed_signal = signal_day.isoformat()

            if key in confirmed_signals and confirmed_signal is None:
                continue
            normalized = cls._normalize_bundle_weights(weights)
            if normalized is None:
                continue
            if key in confirmed_signals:
                if (confirmed_signals[key], snapshots[key]) != (confirmed_signal, normalized):
                    raise _ConfirmedSnapshotConflict(f"Conflicting confirmed D6 snapshots for execution date {key}")
                continue
            snapshots[key] = normalized
            if confirmed_signal is not None:
                confirmed_signals[key] = confirmed_signal

        if signals is not None:
            signals.update(confirmed_signals)
        return snapshots

    @staticmethod
    def _bundle_weights_value(payload: dict) -> dict | list | None:
        for field in ("new_weights", "weights", "positions"):
            value = payload.get(field)
            if isinstance(value, (dict, list)):
                return value
        return None

    @staticmethod
    def _normalize_bundle_weights(value: dict | list) -> dict[str, float] | None:
        if isinstance(value, dict):
            items = value.items()
        else:
            if any(not isinstance(row, dict) for row in value):
                return None
            items = ((row.get("ticker"), row.get("weight")) for row in value)

        weights: dict[str, float] = {}
        for ticker, raw_weight in items:
            if not isinstance(ticker, str) or not ticker.strip() or ticker in weights:
                return None
            if isinstance(raw_weight, bool):
                return None
            try:
                weight = float(raw_weight)
            except (TypeError, ValueError, OverflowError):
                return None
            if not math.isfinite(weight) or weight < 0:
                return None
            weights[ticker] = weight
        return weights

    @classmethod
    def _seed(
        cls,
        *,
        bt_positions_path: Path,
        runner_positions_path: Path,
        runner_as_of: str,
        bt_snapshots: dict[str, dict[str, float]] | None = None,
        portfolio_store_type: type,
        pandas_module: object,
        scratch_dir: Path | None = None,
        signals: dict[str, str] | None = None,
    ) -> RunnerPreviousSeedResult:
        if not bt_snapshots and not bt_positions_path.exists():
            return RunnerPreviousSeedResult(
                seeded=False,
                message=(
                    "[INFO] Runner previous-state seed skipped: "
                    f"BT positions not found: {bt_positions_path}"
                ),
            )

        with tempfile.TemporaryDirectory(prefix="automation-agents-bt-snapshots-", dir=scratch_dir) as temp_dir:
            bt_store = portfolio_store_type(Path(temp_dir))
            bt_frame = (
                pandas_module.read_csv(bt_positions_path, comment="#")
                if bt_positions_path.exists()
                else pandas_module.DataFrame(columns=["as_of", "ticker", "weight"])
            )
            for as_of, weights in sorted((bt_snapshots or {}).items()):
                frame = cls._positions_for_snapshot(
                    bt_frame,
                    as_of=as_of,
                    weights=weights,
                    pandas_module=pandas_module,
                )
                signal = (signals or {}).get(as_of)
                if signal is not None:
                    bt_store.save_positions(frame, snapshot_as_of=as_of, signal_as_of=signal)
                else:
                    bt_store.save_positions(frame, snapshot_as_of=as_of)

            bound = runner_as_of
            if runner_as_of in (signals or {}):
                bound = (pandas_module.Timestamp(runner_as_of) + pandas_module.Timedelta(days=1)).date().isoformat()
            previous_snapshot = bt_store.load_positions_snapshot_before(bound)

        if previous_snapshot is None:
            return RunnerPreviousSeedResult(
                seeded=False,
                message=(
                    "[INFO] Runner previous-state seed skipped: "
                    f"runner_as_of={runner_as_of}, no BT snapshot before runner_as_of"
                ),
            )

        # Inspect the logical snapshot without moving any journal files on conflict.
        runner_store = portfolio_store_type(runner_positions_path.parent, recover_pending=False)
        if Path(runner_store.positions_path) != runner_positions_path:
            raise ValueError(
                "Runner PortfolioStore path mismatch: "
                f"expected {runner_positions_path}, got {runner_store.positions_path}"
            )
        signal = getattr(previous_snapshot, "signal_as_of", None)
        next_day = (previous_snapshot.as_of + pandas_module.Timedelta(days=1)).date().isoformat()
        existing = runner_store.load_positions_snapshot_before(next_day)
        previous_as_of = previous_snapshot.as_of.date().isoformat()
        row_count = len(previous_snapshot.positions)
        if existing is not None and existing.as_of == previous_snapshot.as_of:
            existing_signal = getattr(existing, "signal_as_of", None)
            origin = getattr(existing, "origin", None)
            if signal is not None or existing_signal is not None or origin is not None:
                if (signal is None or existing_signal != signal or origin not in ("RUN", "BT")
                        or not cls._same_confirmed_positions(existing.positions, previous_snapshot.positions,
                                                             previous_as_of)):
                    raise _ConfirmedSnapshotConflict(
                        f"BT seed conflicts with stored snapshot for execution date {previous_as_of}"
                    )
                return RunnerPreviousSeedResult(
                    seeded=True, previous_as_of=previous_as_of, row_count=row_count,
                    message=f"[INFO] Existing snapshot agrees with BT seed for {previous_as_of}",
                )

        # An unmarked legacy seed may still replace an unmarked legacy row.
        metadata = {"signal_as_of": signal, "origin": "BT"} if signal is not None else {}
        runner_store.save_positions(
            previous_snapshot.positions,
            snapshot_as_of=previous_snapshot.as_of,
            **metadata,
        )

        return RunnerPreviousSeedResult(
            seeded=True,
            previous_as_of=previous_as_of,
            row_count=row_count,
            message=(
                "[INFO] Runner previous-state seeded from backtest positions: "
                f"runner_as_of={runner_as_of}, prev_as_of={previous_as_of}, rows={row_count}"
            ),
        )

    @classmethod
    def _same_confirmed_positions(cls, left, right, as_of: str) -> bool:
        from aktien_oop.core_calc import WEIGHT_BUDGET_TOLERANCE, validate_trade_weights
        from aktien_oop.market_data_validation import DataQualityError

        books = []
        for positions in (left, right):
            weights = cls._normalize_bundle_weights(positions.to_dict("records"))
            if weights is None:
                return False
            try:
                valid = validate_trade_weights(weights, as_of, "snapshot", require_complete=bool(weights),
                                               normalize_symbols=True)
            except DataQualityError:
                return False
            books.append({ticker: weight for ticker, weight in valid.items() if weight > 0.0})
        first, second = books
        return first.keys() == second.keys() and all(
            math.isclose(weight, second[ticker], rel_tol=0.0, abs_tol=WEIGHT_BUDGET_TOLERANCE)
            for ticker, weight in first.items()
        )

    @staticmethod
    def _positions_for_snapshot(
        bt_frame: object,
        *,
        as_of: str,
        weights: dict[str, float],
        pandas_module: object,
    ) -> object:
        if not weights:
            return pandas_module.DataFrame(columns=["as_of", "ticker", "weight"])

        positions = bt_frame.iloc[0:0].copy()
        date_column = "execution_date" if "execution_date" in bt_frame.columns else "as_of"
        if date_column in bt_frame.columns:
            normalized_dates = pandas_module.to_datetime(
                bt_frame[date_column], errors="coerce"
            ).dt.strftime("%Y-%m-%d")
            positions = bt_frame.loc[normalized_dates == as_of].copy()

        if "ticker" in positions.columns:
            positions["ticker"] = positions["ticker"].astype(str)
            positions = positions[positions["ticker"].isin(weights)]
            positions = positions.drop_duplicates(subset=["ticker"], keep="last")

        rows_by_ticker = {
            str(row["ticker"]): row.to_dict() for _, row in positions.iterrows() if "ticker" in row
        }
        has_allocation_pct = "allocation_pct" in bt_frame.columns
        reconciled_rows = []
        for ticker, weight in sorted(weights.items()):
            row = rows_by_ticker.get(ticker, {})
            row.update({"as_of": as_of, "ticker": ticker, "weight": weight})
            if has_allocation_pct:
                row["allocation_pct"] = weight * 100.0
            reconciled_rows.append(row)

        return pandas_module.DataFrame(reconciled_rows)
