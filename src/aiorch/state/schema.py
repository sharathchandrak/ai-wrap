"""Pydantic schema for ``.ai-context/SESSION_STATE.json``.

Field ownership (ADR-001 D1: human edits win):

* Human-owned: objective, next_action, completed_steps, active_working_set,
  known_issues, guardrails. ``handoff update`` only changes these via explicit
  flags or interactive confirmation.
* Auto-owned: branch, head_sha, recent_commits, working_tree_changes,
  updated_at. Refreshed from git on every update.

The seven handoff sections required by the unified spec map to:
project, guardrails, current_objective, completed_steps, active_working_set,
known_issues, next_action.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class Stack(StrEnum):
    TS_NEXT = "ts-next"
    PYTHON = "python"
    MIXED = "mixed"
    GENERIC = "generic"


class ProjectIdentity(BaseModel):
    name: str
    stack: Stack = Stack.MIXED


class Commit(BaseModel):
    sha: str  # short hash
    subject: str
    date: str  # YYYY-MM-DD


class FileChange(BaseModel):
    status: str  # porcelain XY code, e.g. "M ", "??", "A "
    path: str


class CompletedStep(BaseModel):
    description: str
    commit: str | None = None


class WorkingSetEntry(BaseModel):
    path: str
    purpose: str = ""


class SessionState(BaseModel):
    version: int = 1
    project: ProjectIdentity

    # Human-owned handoff content.
    current_objective: str = ""
    guardrails: list[str] = Field(default_factory=list)
    completed_steps: list[CompletedStep] = Field(default_factory=list)
    active_working_set: list[WorkingSetEntry] = Field(default_factory=list)
    known_issues: list[str] = Field(default_factory=list)
    next_action: str = ""

    # Auto-owned session metadata.
    active_provider: str = "local"  # Phase 3 sets cloud provider names on failover
    ai_brief: str = ""  # latest AI-generated diff brief (handoff generate), auto-owned
    branch: str = ""
    head_sha: str | None = None
    recent_commits: list[Commit] = Field(default_factory=list)
    working_tree_changes: list[FileChange] = Field(default_factory=list)
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    def touch(self) -> None:
        self.updated_at = datetime.now(UTC)
