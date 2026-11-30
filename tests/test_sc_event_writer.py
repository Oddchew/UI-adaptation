"""Юнит-тесты слоя записи действий в SC (без живого sc-server)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from module_a.types import EventType, InteractionEvent
from module_a.storage.sc_event_writer import (
    EVENT_TYPE_TO_CONCEPT,
    ActionLogLayer,
    ScEventWriter,
    _to_jsonable,
)


def test_event_type_mapping_complete():
    for et in EventType:
        assert et in EVENT_TYPE_TO_CONCEPT, f"missing mapping for {et}"
        assert EVENT_TYPE_TO_CONCEPT[et].startswith("concept_")


def test_to_jsonable_event():
    ev = InteractionEvent(
        id="e1",
        user_id="u1",
        interface_id="ui1",
        event_type=EventType.ERROR,
        timestamp="2026-11-30T12:00:00Z",
        element_id="btn",
        error_code="validation",
        old_value=None,
        new_value={"x": 1},
    )
    data = _to_jsonable(ev)
    assert data["id"] == "e1"
    assert data["event_type"] == "error"
    assert data["new_value"] == {"x": 1}


def test_action_log_layer_soft_fail_without_connect():
    layer = ActionLogLayer(soft_fail=True)
    # не подключались — log не должен падать
    import asyncio

    async def _run():
        await layer.log(
            InteractionEvent(
                id="e_soft",
                user_id="u",
                interface_id="ui",
                event_type=EventType.FOCUS,
                timestamp="2026-11-30T12:00:00Z",
            )
        )

    asyncio.run(_run())


def test_sc_event_writer_markers():
    w = ScEventWriter(idtf_prefix="test_")
    assert w._marker_event("u1", "e1") == "test_event:u1:e1"
    assert w._marker_events_index("u1") == "test_events_idx:u1"


if __name__ == "__main__":
    test_event_type_mapping_complete()
    test_to_jsonable_event()
    test_action_log_layer_soft_fail_without_connect()
    test_sc_event_writer_markers()
    print("all ok")
