"""Contract pins for the MCP instructions string and orientation prompts.

Originally the v2.6.4 navigator integration tests. The navigator
(`rka_load_tools`, `rka_list_tools`, `rka_help`) was removed in Core 3.1
(ADR 0019); what remains pins the text a client reads at `initialize` and
the fallback orientation prompts:

- They describe the five-tool startup surface and never direct clients to
  the removed navigator, `RKA_LEGACY_TOOLS`, or `rka_set_project`.
- Their typed examples validate against the live discriminated unions.
"""

from __future__ import annotations

import pytest
from pydantic import TypeAdapter

from rka.mcp.operation_args import ExecuteArgsUnion, QueryArgsUnion

from rka.mcp.server import (
    RKA_INSTRUCTIONS,
    brain_orientation,
    executor_orientation,
)


# ---------------------------------------------------------------------------
# Instructions and orientation describe the five-tool surface
# ---------------------------------------------------------------------------

_REMOVED_SURFACE = (
    "rka_load_tools",
    "rka_help",
    "rka_list_tools",
    "RKA_LEGACY_TOOLS",
    "rka_export",
    "rka_generate_claude_md",
    "rka_set_project",
)


@pytest.mark.parametrize(
    "text",
    [RKA_INSTRUCTIONS, brain_orientation(), executor_orientation()],
    ids=["instructions", "brain_orientation", "executor_orientation"],
)
def test_agent_text_does_not_point_at_the_removed_navigator(text):
    """The navigator and the legacy switch were removed in 3.1 (ADR 0019).
    Text that still sends a client to them would strand it on a tool that
    does not exist."""
    for name in _REMOVED_SURFACE:
        assert name not in text, f"{name} was removed in Core 3.1"


def test_rka_instructions_names_the_five_startup_tools():
    for name in ("rka_query", "rka_execute", "rka_describe", "rka_list_skills", "rka_read_skill"):
        assert f"`{name}" in RKA_INSTRUCTIONS
    assert "5 startup tools" in RKA_INSTRUCTIONS


def test_rka_instructions_does_not_direct_clients_to_call_set_project_at_session_start():
    """`rka_set_project` is a deprecated no-op since v2.6 — the session
    start protocol must NOT direct clients to call it. The replacement
    is per-call `project_id` kwargs; we assert the legacy directive
    "call `rka_set_project(id)` first" is gone.
    """
    text = RKA_INSTRUCTIONS
    # The pre-v2.6 instructions had a Multi-Project section that said
    # "call `rka_list_projects()` and `rka_set_project(id)` first" —
    # both as a session-start directive. v2.6+ replaces this with the
    # Project Scoping section. Pin BOTH the literal old phrase AND any
    # surviving "call rka_set_project ... first" pattern is gone.
    lowered = text.lower()
    assert "rka_set_project(id) first" not in text
    # Defensive: any phrase that prescribes calling rka_set_project as
    # a first / session-start / initialization step would defeat the
    # v2.6 contract. The current instructions only mention
    # `rka_set_project` to mark it deprecated.
    forbidden_phrases = [
        "rka_set_project first",
        "rka_set_project at session start",
        "rka_set_project on session start",
        "call rka_set_project to set",
    ]
    for phrase in forbidden_phrases:
        assert phrase.lower() not in lowered, (
            f"RKA_INSTRUCTIONS still directs clients to call "
            f"rka_set_project at session start ({phrase!r}); this is "
            f"the deprecated v2.5 contract"
        )


def test_orientation_prompts_use_current_typed_provenance_and_checkpoint_shapes():
    """Fallback prompts must not teach legacy names inside typed dispatch."""
    instruction_text = RKA_INSTRUCTIONS
    brain_text = brain_orientation()
    executor_text = executor_orientation()

    for text in (instruction_text, brain_text, executor_text):
        assert '"operation": "trace_provenance"' not in text

    assert '"operation": "provenance"' in instruction_text
    assert '"filters": {"status": "open"}' in instruction_text
    assert '"filters": {"status": "open"}' in brain_text


def test_executor_orientation_examples_match_current_typed_contracts():
    """The fallback must not strand clients on stale field or operation names."""
    text = executor_orientation()

    for stale in (
        "68 read ops",
        "84 write/lifecycle ops",
        '"operation": "get"',
        '"operation": "add_literature"',
        '"findings": "..."',
        '"title": "...", "description": "..."',
        '"operation": "submit_report", ..., "related_decisions"',
    ):
        assert stale not in text

    expected_fragments = (
        '"operation": "update_mission_status", "project_id": "prj_...", "mission_id": "mis_..."',
        '"operation": "entity", "project_id": "prj_...", "id": "dec_..."',
        '"provenance": {"related_mission": "mis_..."}',
        '"mission_id": "mis_...", "type": "clarification"',
        '"findings": ["..."]',
        '"operation": "record_literature", "project_id": "prj_..."',
    )
    for fragment in expected_fragments:
        assert fragment in text

    # Pin the examples to the same discriminated unions the live tools expose.
    query_adapter = TypeAdapter(QueryArgsUnion)
    execute_adapter = TypeAdapter(ExecuteArgsUnion)
    query_adapter.validate_python(
        {
            "operation": "entity",
            "project_id": "prj_test",
            "id": "dec_test",
        }
    )
    execute_adapter.validate_python(
        {
            "operation": "update_mission_status",
            "project_id": "prj_test",
            "mission_id": "mis_test",
            "status": "active",
        }
    )
    execute_adapter.validate_python(
        {
            "operation": "record_note",
            "project_id": "prj_test",
            "content": "finding",
            "type": "note",
            "source": "executor",
            "provenance": {"related_mission": "mis_test"},
        }
    )
    execute_adapter.validate_python(
        {
            "operation": "submit_checkpoint",
            "project_id": "prj_test",
            "mission_id": "mis_test",
            "type": "clarification",
            "description": "Need input.",
            "blocking": True,
        }
    )
    execute_adapter.validate_python(
        {
            "operation": "submit_report",
            "project_id": "prj_test",
            "mission_id": "mis_test",
            "summary": "done",
            "findings": ["finding"],
        }
    )
    execute_adapter.validate_python(
        {
            "operation": "record_literature",
            "project_id": "prj_test",
            "title": "Paper",
        }
    )


def test_list_projects_is_unscoped():
    """Project discovery must work before any project is pinned: the typed
    ``list_projects`` read validates without ``project_id``."""
    args = TypeAdapter(QueryArgsUnion).validate_python({"operation": "list_projects"})
    assert getattr(args, "project_id", None) is None
