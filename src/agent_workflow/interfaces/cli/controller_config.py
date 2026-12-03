"""Layer: Interfaces/CLI
Responsibility: Read the canonical YAML Controller document for the selected mode.
Dependencies: AppConfig and filesystem paths; no resource construction.
"""

from pathlib import Path
from typing import Literal

from agent_workflow.app_config import AppConfig, ResolvedControllerSettings


def read_controller_config(
    path: Path, *, mode: Literal["ci", "dispatch"]
) -> ResolvedControllerSettings:
    if path.suffix.lower() not in {".yaml", ".yml"}:
        raise ValueError("Controller configuration requires YAML")
    return AppConfig.from_yaml(
        path.resolve(strict=True).read_text(encoding="utf-8-sig"), mode=mode
    ).resolve_controller(mode=mode)
