"""Pinned research data contract for the BT/RUN process boundary."""

import json
import re
from dataclasses import dataclass
from pathlib import Path


_RECEIPT_PREFIX = "[PRICE_PACKAGE] "
_DATASET_ID = re.compile(r"sha256:[0-9a-f]{64}")


@dataclass(frozen=True, slots=True)
class PricePackagePin:
    path: Path
    dataset_id: str

    def __post_init__(self) -> None:
        if (
            not self.path.is_absolute() or ".." in self.path.parts
            or str(self.path).replace("\\", "/").startswith("//")
        ):
            raise ValueError("--price-package requires an absolute local path without parent traversal")
        if not _DATASET_ID.fullmatch(self.dataset_id):
            raise ValueError("--dataset-id requires sha256: and 64 lowercase hex characters")

    def arguments(self) -> tuple[str, ...]:
        return ("--price-package", str(self.path), "--dataset-id", self.dataset_id)

    def matches(self, evidence: object) -> bool:
        if not isinstance(evidence, dict):
            return False
        path = evidence.get("package_path")
        return (
            evidence.get("mode") == "offline"
            and evidence.get("status") == "verified"
            and evidence.get("dataset_id") == evidence.get("manifest_id") == self.dataset_id
            and isinstance(path, str)
            and Path(path) == self.path
            and evidence.get("purpose") == "strategy_research"
            and evidence.get("binding_eligible") is False
        )


def process_price_package(stdout: str) -> dict | None:
    lines = [line.removeprefix(_RECEIPT_PREFIX) for line in stdout.splitlines()
             if line.startswith(_RECEIPT_PREFIX)]
    if len(lines) != 1:
        return None
    try:
        payload = json.loads(lines[0])
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def has_confirmed_package(bundle: dict, pin: PricePackagePin) -> bool:
    evidence = bundle.get("configuration_evidence")
    runtime = evidence.get("runtime") if isinstance(evidence, dict) else None
    return (
        isinstance(runtime, dict)
        and runtime.get("decision_confirmed") is True
        and bundle.get("execution_status") == "validated_model_close"
        and pin.matches(runtime.get("price_package"))
    )
