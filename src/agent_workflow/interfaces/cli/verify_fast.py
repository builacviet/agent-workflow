"""Layer: Interfaces/CLI
Responsibility: Provide a thin CLI entrypoint for scoped verify_fast verification.
Dependencies: Python standard library argparse/sys/pathlib, Application isolated_test DTOs,
and Composition verify_fast wiring.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from agent_workflow.application.runtime.isolated_test import (
    IIsolatedTestRunner,
    VerificationProfile,
    VerificationRequest,
)
from agent_workflow.composition.verify_fast_deps import (
    create_verify_fast_runner,
    detect_changed_files,
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m agent_workflow.interfaces.cli.verify_fast",
        description="Run scoped isolated lint and pytest verification (never full suite).",
    )
    parser.add_argument(
        "--root",
        default=".",
        help="Repository/worktree root directory (default: current directory).",
    )
    parser.add_argument(
        "--changed",
        nargs="+",
        action="extend",
        default=None,
        help="Changed relative paths; auto-detected from git if omitted.",
    )
    parser.add_argument(
        "--tests",
        nargs="+",
        action="extend",
        default=None,
        help="Explicit concrete test files under tests/ to run.",
    )
    parser.add_argument(
        "--allowed-write-paths",
        nargs="+",
        action="extend",
        default=None,
        help="Optional allowed write path patterns for scope checking.",
    )
    parser.add_argument(
        "--no-autofix",
        action="store_true",
        help="Disable ruff --fix and ruff format before ruff check.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print structured JSON result instead of plain compact output.",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    runner: IIsolatedTestRunner | None = None,
    changed_detector: Callable[[Path], tuple[str, ...]] = detect_changed_files,
) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    source_root = Path(args.root)
    if args.changed is not None:
        changed_files = tuple(args.changed)
    elif source_root.exists() and source_root.is_dir():
        changed_files = changed_detector(source_root)
    else:
        changed_files = ()

    profile = VerificationProfile(auto_fix_lint=not args.no_autofix)
    request = VerificationRequest(
        source_root=source_root,
        changed_files=changed_files,
        allowed_write_paths=tuple(args.allowed_write_paths or ()),
        requested_tests=tuple(args.tests or ()),
        profile=profile,
    )

    active_runner = runner if runner is not None else create_verify_fast_runner()
    result = active_runner.run(request)

    if args.as_json:
        print(result.to_json())
    else:
        print(result.compact_output[: profile.max_output_chars])

    return 0 if result.passed else 1


if __name__ == "__main__":
    sys.exit(main())
