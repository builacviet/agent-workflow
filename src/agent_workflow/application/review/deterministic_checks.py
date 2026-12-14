"""Layer: Application
Responsibility: Define deterministic review scope evidence.
Dependencies: Standard library dataclasses.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class DeterministicChecks:
    """Zero-token deterministic checks computed in Python for exact HEAD."""

    changed_files: tuple[str, ...]
    scope_violations: tuple[str, ...]
    protected_paths_touched: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "changed_files": list(self.changed_files),
            "scope_violations": list(self.scope_violations),
            "protected_paths_touched": list(self.protected_paths_touched),
        }
