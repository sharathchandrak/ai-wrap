from __future__ import annotations

import pytest
from pydantic import ValidationError

from aiorch.state.schema import ProjectIdentity, SessionState, Stack


def test_state_roundtrip() -> None:
    state = SessionState(
        project=ProjectIdentity(name="demo", stack=Stack.PYTHON),
        current_objective="Ship Phase 1",
        next_action="Write tests",
    )
    restored = SessionState.model_validate_json(state.model_dump_json())
    assert restored.project.name == "demo"
    assert restored.project.stack == Stack.PYTHON
    assert restored.current_objective == "Ship Phase 1"
    assert restored.next_action == "Write tests"
    assert restored.version == 1
    assert restored.active_provider == "local"
    assert restored.completed_steps == []
    assert restored.guardrails == []


def test_project_is_required() -> None:
    with pytest.raises(ValidationError):
        SessionState.model_validate_json('{"current_objective": "x"}')


def test_stack_values() -> None:
    assert {s.value for s in Stack} == {"ts-next", "python", "mixed", "generic"}
