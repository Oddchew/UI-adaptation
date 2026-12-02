import unittest
import asyncio
from datetime import datetime, timedelta, timezone

from integration.sc_event_agent import ScEventTriggerAgent
from module_a import EventType, HybridStorage, InteractionEvent, ModuleA, ModuleAConfig


class FakeScStorage:
    def __init__(self):
        self.pending = []
        self.statuses = {}

    async def enqueue_trigger_event(self, event):
        self.pending.append(event)
        self.statuses[event.id] = "pending"

    async def get_pending_trigger_events(self, limit=50):
        return list(self.pending[:limit])

    async def complete_trigger_event(self, event):
        self.pending.remove(event)
        self.statuses[event.id] = "processed"

    async def fail_trigger_event(self, event, error):
        self.pending.remove(event)
        self.statuses[event.id] = "failed"


class FakeModuleA:
    def __init__(self):
        self.handled = []

    async def handle_event(self, event):
        self.handled.append(event)


class ScEventTriggerAgentTests(unittest.IsolatedAsyncioTestCase):
    async def test_poll_reconnects_after_sc_restart(self):
        class RestartedStorage(FakeScStorage):
            connected = False
            reconnects = 0

            def is_sc_ready(self):
                return self.connected

            async def connect_sc(self, retries=1):
                self.connected = True
                self.reconnects += 1
                return True

            async def get_pending_trigger_events(self, limit=50):
                if not self.connected:
                    raise RuntimeError('SC connection closed')
                return await super().get_pending_trigger_events(limit)

        storage = RestartedStorage()
        agent = ScEventTriggerAgent(storage, FakeModuleA(), poll_interval=0.01)
        await agent.start()
        try:
            await asyncio.wait_for(agent.submit(InteractionEvent(
                id='after-restart', user_id='student', interface_id='ui',
                event_type=EventType.UI_INTERACTION, timestamp='2026-11-30T12:00:00Z',
            )), timeout=1)
            self.assertEqual(storage.reconnects, 1)
            self.assertEqual(storage.statuses['after-restart'], 'processed')
        finally:
            await agent.stop()

    async def test_submitted_sc_event_is_dispatched_and_acknowledged(self):
        storage = FakeScStorage()
        module_a = FakeModuleA()
        agent = ScEventTriggerAgent(storage, module_a, poll_interval=0.01)
        event = InteractionEvent(
            id="event-1",
            user_id="student",
            interface_id="ostis_ui_editor",
            event_type=EventType.UI_INTERACTION,
            timestamp="2026-11-30T12:00:00Z",
            element_id="image-1",
            element_label="Иллюстрация",
            element_type="Изображение",
            region="Рабочая область",
            action_id="select_component",
        )
        await agent.start()
        try:
            await agent.submit(event)
            self.assertEqual(module_a.handled, [event])
            self.assertEqual(storage.statuses[event.id], "processed")
            self.assertEqual(storage.pending, [])
        finally:
            await agent.stop()

    async def test_hybrid_trigger_queue_keeps_one_copy_of_each_event(self):
        storage = HybridStorage()
        module_a = ModuleA(storage, ModuleAConfig(PERIODIC_SNAPSHOT_MS=0))
        agent = ScEventTriggerAgent(storage, module_a, poll_interval=0.01)
        event = InteractionEvent(
            id="hybrid-event-1",
            user_id="student",
            interface_id="ostis_ui_editor",
            event_type=EventType.UI_INTERACTION,
            timestamp=(datetime.now(timezone.utc) - timedelta(seconds=1))
            .isoformat()
            .replace("+00:00", "Z"),
            element_id="image-1",
            element_label="Иллюстрация",
            element_type="Изображение",
            region="Рабочая область",
            action_id="select_component",
        )

        await agent.start()
        try:
            await agent.submit(event)
            stored = await storage.get_events(event.user_id)
            self.assertEqual([item.id for item in stored], [event.id])
        finally:
            await agent.stop()
            module_a.dispose()


if __name__ == "__main__":
    unittest.main()
