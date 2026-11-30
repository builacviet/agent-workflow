"""Layer: Application
Responsibility: Define safe Tech Lead integration errors.
Dependencies: Standard library and Tech Lead application contracts.
"""


class TechLeadError(RuntimeError):
    """Fixed messages safe to surface through MCP."""
