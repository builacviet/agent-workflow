"""Layer: Interfaces/CLI
Responsibility: Run claim-scoped verification from the isolated Test stage.
Dependencies: Application verification contracts and Composition wiring.
"""

import json
import os
import sys
from pathlib import Path

from agent_workflow.application.runtime.isolated_test import (
    VerificationProfile,
    VerificationRequest,
)
from agent_workflow.composition.verify_fast_deps import create_verify_fast_runner


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read(65537))
        if not isinstance(payload, dict) or set(payload) != {
            "changed_files",
            "allowed_write_paths",
            "requested_tests",
        }:
            raise ValueError("invalid verification request")
        for key in payload:
            value = payload[key]
            if (
                not isinstance(value, list)
                or len(value) > 10000
                or not all(
                    isinstance(item, str) and 0 < len(item) <= 1024 for item in value
                )
            ):
                raise ValueError("invalid verification paths")
        if not payload["allowed_write_paths"]:
            raise ValueError("empty authorized scope")
        remaining = int(os.environ.get("WFC_RUNTIME_SECONDS", "120"))
        if remaining <= 0:
            raise ValueError("expired test deadline")
        request = VerificationRequest(
            source_root=Path("/workspace"),
            changed_files=tuple(payload["changed_files"]),
            allowed_write_paths=tuple(payload["allowed_write_paths"]),
            requested_tests=tuple(payload["requested_tests"]),
            profile=VerificationProfile(
                auto_fix_lint=False,
                require_scoped_tests=True,
                timeout_seconds=min(remaining, 120),
            ),
        )
        result = create_verify_fast_runner().run(request)
        print(result.to_json())
        return 0 if result.passed else 1
    except (ValueError, TypeError, OSError):
        sys.stderr.write("invalid scoped verification request\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
