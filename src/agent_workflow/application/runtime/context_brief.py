"""Layer: Application
Responsibility: Define immutable pre-dispatch worker context brief DTOs and compiler port.
Dependencies: Python standard library dataclasses, json, typing and Path annotations.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol


@dataclass(frozen=True)
class SymbolSignature:
    kind: Literal["class", "function", "method"]
    name: str
    signature: str
    line: int

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "name": self.name,
            "signature": self.signature,
            "line": self.line,
        }


@dataclass(frozen=True)
class FileBrief:
    path: str
    exists: bool
    symbols: tuple[SymbolSignature, ...] = ()
    direct_callers: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "exists": self.exists,
            "symbols": [symbol.to_dict() for symbol in self.symbols],
            "direct_callers": list(self.direct_callers),
        }


@dataclass(frozen=True)
class WorkerBrief:
    task_id: str
    title: str
    repository: str
    branch: str
    base_sha: str
    review_round: int
    acceptance_criteria: tuple[str, ...]
    definition_of_done: tuple[str, ...]
    allowed_write_paths: tuple[str, ...]
    protected_paths: tuple[str, ...]
    context_files: tuple[FileBrief, ...]
    mapped_test_paths: tuple[str, ...]
    unresolved_findings: tuple[dict[str, object], ...]
    truncated: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "task_id": self.task_id,
            "title": self.title,
            "repository": self.repository,
            "branch": self.branch,
            "base_sha": self.base_sha,
            "review_round": self.review_round,
            "acceptance_criteria": list(self.acceptance_criteria),
            "definition_of_done": list(self.definition_of_done),
            "allowed_write_paths": list(self.allowed_write_paths),
            "protected_paths": list(self.protected_paths),
            "context_files": [item.to_dict() for item in self.context_files],
            "mapped_test_paths": list(self.mapped_test_paths),
            "unresolved_findings": [dict(item) for item in self.unresolved_findings],
            "truncated": self.truncated,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True)


class IWorkerContextCompiler(Protocol):
    def compile_and_stage(
        self,
        source_root: Path,
        stage_dir: Path,
        assignment: Mapping[str, object],
        write_paths: Sequence[str],
    ) -> tuple[Path, WorkerBrief]: ...
