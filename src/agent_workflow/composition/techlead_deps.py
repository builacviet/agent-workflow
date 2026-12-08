"""Layer: Composition
Responsibility: Assemble dedicated Tech Lead outbound adapters.
Dependencies: Application ports, configuration and Infrastructure adapters.
"""

from agent_workflow.app_config import TechLeadGitHubConfig, TechLeadNotionConfig
from agent_workflow.application.techlead.ports import (
    ICommanderDispatch,
    IDispatchLedger,
    ITaskGuard,
    ITechLeadBacklog,
    ITechLeadGitHub,
    ITechLeadNotion,
)
from agent_workflow.application.techlead.types import GitHubRepository
from agent_workflow.infrastructure.techlead.commander_dispatch import (
    InProcessDispatchLedger,
    InProcessTaskGuard,
    UnactivatedCommanderDispatch,
)
from agent_workflow.infrastructure.techlead.github import TechLeadGitHub
from agent_workflow.infrastructure.techlead.notion import TechLeadNotion
from agent_workflow.infrastructure.techlead.notion_backlog import TechLeadNotionBacklog


def create_techlead_github(
    config: TechLeadGitHubConfig, repository: GitHubRepository
) -> ITechLeadGitHub:
    return TechLeadGitHub(config, repository)


def create_techlead_notion(config: TechLeadNotionConfig) -> ITechLeadNotion:
    return TechLeadNotion(config)


def create_techlead_backlog(config: TechLeadNotionConfig) -> ITechLeadBacklog:
    return TechLeadNotionBacklog(config)


def create_commander_dispatch() -> ICommanderDispatch:
    return UnactivatedCommanderDispatch()


def create_dispatch_ledger() -> IDispatchLedger:
    return InProcessDispatchLedger()


def create_task_guard() -> ITaskGuard:
    return InProcessTaskGuard()
