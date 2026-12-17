"""Layer: Application
Responsibility: Define canonical prompt headers, instruction templates, and safe instruction loading.
Dependencies: Python standard library and canonical application exceptions.
"""

from __future__ import annotations

from pathlib import Path

from agent_workflow.application.exceptions import InvalidApplicationRequestError

CODE_PROMPT_HEADER = (
    "Running in an isolated worker container without .git: follow only the JSON task "
    "payload (ignore manual DEVELOPMENT stop rules in AGENTS.md), edit only "
    "allowed_write_paths; tests, commit, and Draft PR are handled separately by the Controller."
)

REVIEW_PROMPT_HEADER = (
    "Review staged evidence bundle at {bundle_path} and emit JSON verdict."
)

ROLE_INSTRUCTIONS_TEMPLATE = "[Role Instructions]\n{content}"
PHASE_INSTRUCTIONS_TEMPLATE = "[Phase Instructions]\n{content}"
DEFAULT_MAX_INSTRUCTION_BYTES = 32_768


def _validate_relative_instruction_path(rel_path: str) -> tuple[str, ...]:
    if not isinstance(rel_path, str) or not rel_path or rel_path != rel_path.strip():
        raise InvalidApplicationRequestError(
            "instruction path must be a non-blank string"
        )
    if rel_path.startswith("/") or rel_path.startswith("-"):
        raise InvalidApplicationRequestError("instruction path must be relative")
    if any(ch in rel_path for ch in "\\:*?[") or any(
        ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in rel_path
    ):
        raise InvalidApplicationRequestError(
            "instruction path contains invalid characters"
        )
    parts = rel_path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise InvalidApplicationRequestError(
            "instruction path must not traverse parents"
        )
    return tuple(parts)


def load_safe_instruction_file(
    repo_root: Path,
    rel_path: str,
    *,
    max_bytes: int = DEFAULT_MAX_INSTRUCTION_BYTES,
) -> str:
    """Safely read a bounded UTF-8 instruction file inside repo_root without following symlinks."""
    if (
        not isinstance(repo_root, Path)
        or repo_root.is_symlink()
        or not repo_root.is_dir()
    ):
        raise InvalidApplicationRequestError(
            "instruction repo_root must be a non-symlink directory"
        )
    if type(max_bytes) is not int or max_bytes <= 0:
        raise InvalidApplicationRequestError("max_bytes must be a positive integer")

    parts = _validate_relative_instruction_path(rel_path)
    try:
        root_real = repo_root.resolve(strict=True)
    except OSError as exc:
        raise InvalidApplicationRequestError(
            f"unresolvable instruction root: {exc}"
        ) from None

    current = repo_root
    for part in parts[:-1]:
        current = current / part
        if current.is_symlink() or not current.is_dir():
            raise InvalidApplicationRequestError(
                f"invalid or symlinked directory in instruction path: {rel_path}"
            )
        try:
            if not current.resolve(strict=True).is_relative_to(root_real):
                raise InvalidApplicationRequestError(
                    f"instruction path escapes repo_root: {rel_path}"
                )
        except OSError as exc:
            raise InvalidApplicationRequestError(
                f"unresolvable instruction directory: {exc}"
            ) from None

    target = current / parts[-1]
    if target.is_symlink() or not target.is_file():
        raise InvalidApplicationRequestError(
            f"instruction file missing or symlinked: {rel_path}"
        )
    try:
        target_real = target.resolve(strict=True)
    except OSError as exc:
        raise InvalidApplicationRequestError(
            f"unresolvable instruction file: {exc}"
        ) from None
    if not target_real.is_relative_to(root_real):
        raise InvalidApplicationRequestError(
            f"instruction file escapes repo_root: {rel_path}"
        )

    try:
        if target.stat().st_size > max_bytes:
            raise InvalidApplicationRequestError(
                f"instruction file exceeds {max_bytes} byte limit: {rel_path}"
            )
        raw = target.read_bytes()
    except InvalidApplicationRequestError:
        raise
    except OSError as exc:
        raise InvalidApplicationRequestError(
            f"failed to read instruction file {rel_path}: {exc}"
        ) from None

    if len(raw) > max_bytes:
        raise InvalidApplicationRequestError(
            f"instruction file exceeds {max_bytes} byte limit: {rel_path}"
        )
    try:
        content = raw.decode("utf-8").replace("\r\n", "\n").strip()
    except UnicodeDecodeError:
        raise InvalidApplicationRequestError(
            f"instruction file is not valid UTF-8: {rel_path}"
        ) from None
    if not content:
        raise InvalidApplicationRequestError(
            f"instruction file must not be empty: {rel_path}"
        )
    return content


def load_and_format_instructions(
    repo_root: Path,
    *,
    role_path: str | None = None,
    phase_path: str | None = None,
    max_bytes: int = DEFAULT_MAX_INSTRUCTION_BYTES,
) -> str:
    """Load and format optional role and phase instruction sections."""
    sections: list[str] = []
    if role_path is not None:
        role_content = load_safe_instruction_file(
            repo_root, role_path, max_bytes=max_bytes
        )
        sections.append(ROLE_INSTRUCTIONS_TEMPLATE.format(content=role_content))
    if phase_path is not None:
        phase_content = load_safe_instruction_file(
            repo_root, phase_path, max_bytes=max_bytes
        )
        sections.append(PHASE_INSTRUCTIONS_TEMPLATE.format(content=phase_content))
    return "\n\n".join(sections)
