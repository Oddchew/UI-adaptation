#!/usr/bin/env python3
"""
Демо слоя ActionLogLayer / ScEventWriter.

Без sc-server: проверка маппинга EventType → concept_* и сборки payload.
С sc-server (ws://127.0.0.1:8090/ws_json): реальная запись в SC.

Запуск:
  python3 tests/demo_action_log.py
  python3 tests/demo_action_log.py --sc
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from module_a import (
    ActionLogLayer,
    EventType,
    InteractionEvent,
    ModuleA,
    HybridStorage,
    ModuleAConfig,
)
from module_a.storage.sc_event_writer import EVENT_TYPE_TO_CONCEPT


def _evt(etype: EventType, **kw) -> InteractionEvent:
    return InteractionEvent(
        id=kw.pop("id", f"e_{uuid.uuid4().hex[:8]}"),
        user_id=kw.pop("user_id", "user_action_log"),
        interface_id=kw.pop("interface_id", "ui_python_tutor"),
        timestamp=kw.pop(
            "timestamp", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        ),
        event_type=etype,
        session_id=kw.pop("session_id", "sess_demo"),
        **kw,
    )


def test_mapping() -> None:
    print("=== маппинг EventType → concept_* ===")
    for et, concept in EVENT_TYPE_TO_CONCEPT.items():
        print(f"  {et.value:22s} → {concept}")
    assert EVENT_TYPE_TO_CONCEPT[EventType.ERROR] == "concept_error_event"
    assert EVENT_TYPE_TO_CONCEPT[EventType.HELP_REQUEST] == "concept_help_request_event"
    print("ok\n")


async def demo_offline() -> None:
    print("=== offline: ModuleA + InMemory (события идут в A) ===")
    cfg = ModuleAConfig(COLD_START_THRESHOLD=3)
    a = ModuleA(config=cfg)
    for i in range(3):
        await a.handle_event(
            _evt(EventType.ERROR, id=f"err_{i}", element_id="btn_submit", error_code="validation")
        )
    model = await a.get_user_model("user_action_log")
    assert model is not None
    print(f"  total_events={model.counters.total_events} errors={model.counters.total_errors}")
    print("ok\n")


async def demo_sc() -> None:
    print("=== SC: ActionLogLayer → sc-server ===")
    layer = ActionLogLayer(
        ws_url="ws://127.0.0.1:8090/ws_json",
        write_json=True,
        write_semantic=True,
        soft_fail=False,
    )
    ok = await layer.connect()
    if not ok:
        print("  sc-server недоступен — пропуск live-записи")
        return
    print("  connected")

    events = [
        _evt(EventType.ERROR, id="sc_err_1", element_id="email", error_code="required"),
        _evt(EventType.HELP_REQUEST, id="sc_help_1", element_id="hints_panel", help_type="tooltip"),
        _evt(EventType.SUCCESSFUL_ACTION, id="sc_ok_1", element_id="btn_submit", action_id="submit"),
        _evt(
            EventType.MANUAL_OVERRIDE,
            id="sc_man_1",
            element_id="theme_toggle",
            property="theme",
            old_value="light",
            new_value="dark",
        ),
    ]
    n = await layer.log_batch(events)
    print(f"  logged={n}/{len(events)}")

    back = await layer.get_user_actions("user_action_log", limit=20)
    print(f"  read_back={len(back)}")
    for e in back[-4:]:
        print(f"    - {e.id} {e.event_type.value} el={e.element_id}")

    print("\n=== SC: HybridStorage + ModuleA ===")
    cfg = ModuleAConfig(COLD_START_THRESHOLD=10)
    hybrid = HybridStorage(config=cfg, ws_url="ws://127.0.0.1:8090/ws_json")
    sc_ok = await hybrid.connect_sc()
    print(f"  hybrid sc ready: {sc_ok}")
    if sc_ok:
        a = ModuleA(hybrid, cfg)
        await a.handle_event(
            _evt(EventType.FOCUS, id="sc_focus_1", element_id="code_editor")
        )
        model = await a.get_user_model("user_action_log")
        print(f"  model events={model.counters.total_events if model else None}")

    await layer.disconnect()
    print("ok\n")


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sc", action="store_true", help="писать в sc-server")
    args = parser.parse_args()

    test_mapping()
    await demo_offline()
    if args.sc:
        await demo_sc()
    else:
        print("(для live SC: python3 tests/demo_action_log.py --sc)")


if __name__ == "__main__":
    asyncio.run(main())
