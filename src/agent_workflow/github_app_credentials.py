"""Layer: Infrastructure
Responsibility: Validate Worker App identity shape and local credential path only.
Dependencies: Standard library and canonical runtime admission error; no adapters.
"""

import re
from pathlib import Path

from agent_workflow.application.exceptions import RuntimeAdmissionError


def validate_worker_app_credentials(
    app_id: int, installation_id: int, pem: Path, app_slug: str, bot_id: int
) -> Path:
    """Return the strict resolved PEM path without reading contents or authenticating."""
    if any(
        type(value) is not int or value <= 0
        for value in (app_id, installation_id, bot_id)
    ):
        raise RuntimeAdmissionError(
            "positive integer App, installation and bot IDs required"
        )
    if (
        not isinstance(app_slug, str)
        or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", app_slug)
        or len(app_slug) > 100
    ):
        raise RuntimeAdmissionError("valid App slug required")
    pem = pem.resolve(strict=True)
    if (
        any("agent_workflow" in part.lower() for part in pem.parts)
        or pem.suffix != ".pem"
        or pem.parent.name != ".secret"
        or not pem.is_file()
    ):
        raise RuntimeAdmissionError("PEM must be a file in .secret")
    return pem
