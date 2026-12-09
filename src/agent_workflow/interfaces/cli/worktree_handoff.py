"""Layer: Interfaces/CLI
Responsibility: Provide a thin CLI entrypoint for worktree preparation, cleanup, and PR handoff body building.
Dependencies: Python standard library argparse/json/pathlib/sys, Application worktree_handoff DTOs,
and Composition worktree_handoff wiring.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from agent_workflow.application.runtime.worktree_handoff import (
    IWorktreeManager,
    PrHandoffRequest,
    WorktreeRequest,
    build_pr_handoff_body,
)
from agent_workflow.composition.worktree_handoff_deps import (
    collect_handoff_metadata,
    create_worktree_manager,
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m agent_workflow.interfaces.cli.worktree_handoff",
        description=(
            "Prepare/cleanup isolated Git task worktrees and build deterministic PR handoff bodies "
            "(read/prepare/build only; never pushes, opens PRs, or merges)."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    prep = subparsers.add_parser(
        "prepare",
        help="Prepare or cleanly reuse an isolated Git worktree at base_sha.",
    )
    prep.add_argument("--repo-root", required=True, help="Main Git repository root.")
    prep.add_argument(
        "--worktrees-root",
        required=True,
        help="Dedicated root directory for worktrees.",
    )
    prep.add_argument(
        "--task-id", required=True, help="Task identifier (e.g. SH-03-3)."
    )
    prep.add_argument("--branch", required=True, help="Task branch name.")
    prep.add_argument(
        "--base-sha", required=True, help="Base commit SHA (7..40 hex chars)."
    )
    prep.add_argument("--slug", default=None, help="Optional worktree directory slug.")
    prep.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print structured JSON result.",
    )

    clean = subparsers.add_parser(
        "cleanup",
        help="Remove a clean isolated Git worktree and prune stale registrations.",
    )
    clean.add_argument("--repo-root", required=True, help="Main Git repository root.")
    clean.add_argument(
        "--worktree-path", required=True, help="Worktree directory to remove."
    )
    clean.add_argument(
        "--remove-branch",
        action="store_true",
        help="Delete local branch with git branch -d after removing the worktree (never main).",
    )
    clean.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print structured JSON result.",
    )

    build_pr = subparsers.add_parser(
        "build-pr",
        help="Build a deterministic PR title and bounded Markdown handoff body.",
    )
    build_pr.add_argument(
        "--root",
        default=".",
        help="Worktree root directory (default: current directory).",
    )
    build_pr.add_argument(
        "--task-id", required=True, help="Task identifier (e.g. SH-03-3)."
    )
    build_pr.add_argument("--title", required=True, help="Concise task/PR title.")
    build_pr.add_argument(
        "--base-sha", required=True, help="Base commit SHA (7..40 hex chars)."
    )
    build_pr.add_argument(
        "--ac",
        nargs="+",
        action="extend",
        default=None,
        help="Acceptance criteria items to render as a checklist.",
    )
    build_pr.add_argument(
        "--verify-json",
        default=None,
        help="Path to verify_fast --json output file or inline JSON payload.",
    )
    build_pr.add_argument(
        "--max-body-chars",
        type=int,
        default=6000,
        help="Maximum PR body character length (default: 6000).",
    )
    build_pr.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print structured JSON result.",
    )

    return parser


def _load_verify_payload(raw_value: str) -> tuple[bool | None, str, tuple[str, ...]]:
    stripped = raw_value.strip()
    if stripped.startswith("{"):
        data = json.loads(stripped)
    else:
        payload_path = Path(stripped)
        if not payload_path.exists() or not payload_path.is_file():
            raise ValueError(f"verify-json file not found: {raw_value}")
        data = json.loads(payload_path.read_text(encoding="utf-8"))

    if not isinstance(data, dict):
        raise ValueError("verify-json payload must be a JSON object")

    raw_passed = data.get("passed")
    if raw_passed is not None and type(raw_passed) is not bool:
        raise ValueError("verify-json 'passed' must be a boolean or null")

    raw_summary = data.get("compact_output", "")
    if not isinstance(raw_summary, str):
        raise ValueError("verify-json 'compact_output' must be a string")

    raw_tests = data.get("tests_run", [])
    if not isinstance(raw_tests, list) or not all(
        isinstance(item, str) and item.strip() for item in raw_tests
    ):
        raise ValueError("verify-json 'tests_run' must be a list of non-empty strings")

    return raw_passed, raw_summary, tuple(raw_tests)


def main(
    argv: Sequence[str] | None = None,
    *,
    manager: IWorktreeManager | None = None,
    metadata_collector: Callable[
        [Path, str], dict[str, object]
    ] = collect_handoff_metadata,
) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    active_manager = manager if manager is not None else create_worktree_manager()

    try:
        if args.command == "prepare":
            request = WorktreeRequest(
                repo_root=Path(args.repo_root),
                worktrees_root=Path(args.worktrees_root),
                task_id=args.task_id,
                branch=args.branch,
                base_sha=args.base_sha,
                slug=args.slug,
            )
            lease = active_manager.prepare(request)
            if args.as_json:
                print(lease.to_json())
            else:
                state = "created" if lease.created else "reused"
                print(
                    f"{state}: {lease.worktree_path} (branch={lease.branch}, base_sha={lease.base_sha})"
                )
            return 0

        if args.command == "cleanup":
            target_path = Path(args.worktree_path)
            removed = active_manager.cleanup(
                Path(args.repo_root),
                target_path,
                remove_branch=bool(args.remove_branch),
            )
            if args.as_json:
                print(
                    json.dumps(
                        {
                            "removed": removed,
                            "worktree_path": str(target_path),
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                )
            else:
                state = "removed" if removed else "not-found"
                print(f"{state}: {target_path}")
            return 0

        if args.command == "build-pr":
            metadata = metadata_collector(Path(args.root), args.base_sha)
            head_sha = metadata.get("head_sha")
            branch = metadata.get("branch")
            changed_files_raw = metadata.get("changed_files", ())
            diff_stat = metadata.get("diff_stat", "")
            if not isinstance(head_sha, str) or not isinstance(branch, str):
                raise RuntimeError(
                    "metadata collector returned invalid head_sha or branch"
                )
            if isinstance(changed_files_raw, list):
                changed_files = tuple(changed_files_raw)
            elif isinstance(changed_files_raw, tuple):
                changed_files = changed_files_raw
            else:
                raise RuntimeError("metadata collector returned invalid changed_files")
            if not isinstance(diff_stat, str):
                raise RuntimeError("metadata collector returned invalid diff_stat")

            verify_passed: bool | None = None
            verify_summary = ""
            tests_run: tuple[str, ...] = ()
            if args.verify_json is not None:
                verify_passed, verify_summary, tests_run = _load_verify_payload(
                    args.verify_json
                )

            pr_request = PrHandoffRequest(
                task_id=args.task_id,
                title=args.title,
                branch=branch,
                base_sha=args.base_sha,
                head_sha=head_sha,
                changed_files=changed_files,
                diff_stat=diff_stat,
                acceptance_criteria=tuple(args.ac or ()),
                verify_passed=verify_passed,
                verify_summary=verify_summary,
                tests_run=tests_run,
                max_body_chars=args.max_body_chars,
            )
            draft = build_pr_handoff_body(pr_request)
            if args.as_json:
                print(draft.to_json())
            else:
                print(f"# {draft.title}\n\n{draft.body}")
            return 0

        raise ValueError(f"unsupported command: {args.command}")
    except (ValueError, RuntimeError, OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
