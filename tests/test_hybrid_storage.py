import unittest
from datetime import datetime, timezone

from module_a.storage.hybrid import HybridStorage
from module_a.types import EventType, InteractionEvent, UserModel


class FakeScStorage:
    def __init__(self):
        self.model = None
        self.events = []
        self.fail_writes = False

    async def get_user_model(self, user_id):
        return self.model

    async def save_user_model(self, model):
        if self.fail_writes:
            raise RuntimeError("SC write failed")
        self.model = model

    async def append_event(self, event):
        if self.fail_writes:
            raise RuntimeError("SC write failed")
        self.events.append(event)

    async def get_events(self, user_id, **kwargs):
        return [event for event in self.events if event.user_id == user_id]

    async def save_adaptation_result(self, result):
        if self.fail_writes:
            raise RuntimeError("SC write failed")

    async def get_adaptation_history(self, user_id, limit=50):
        return []


def event(event_id, timestamp):
    return InteractionEvent(
        id=event_id,
        user_id="user-1",
        interface_id="interface-1",
        session_id="session-1",
        event_type=EventType.BLOCK_OPEN,
        timestamp=timestamp,
        element_id="component-1",
    )


class HybridStorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.storage = HybridStorage()
        self.sc = FakeScStorage()
        self.storage._sc = self.sc
        self.storage._sc_ready = True

    async def test_sc_user_model_is_preferred_over_stale_memory_cache(self):
        await self.storage._memory.save_user_model(
            UserModel(user_id="user-1", model_version=2)
        )
        self.sc.model = UserModel(user_id="user-1", model_version=9)

        model = await self.storage.get_user_model("user-1")

        self.assertEqual(model.model_version, 9)
        cached = await self.storage._memory.get_user_model("user-1")
        self.assertEqual(cached.model_version, 9)

    async def test_events_merge_sc_history_with_nonempty_memory_cache(self):
        old = event("old-event", "2026-11-01T10:00:00Z")
        recent = event("recent-event", "2026-12-01T10:00:00Z")
        duplicate = event("recent-event", "2026-12-01T10:00:00Z")
        self.sc.events = [old, duplicate]
        await self.storage._memory.append_event(recent)

        events = await self.storage.get_events("user-1")

        self.assertEqual([item.id for item in events], ["old-event", "recent-event"])

    async def test_failed_sc_write_does_not_update_memory_cache(self):
        self.sc.fail_writes = True
        model = UserModel(user_id="user-1", model_version=3)

        with self.assertRaisesRegex(RuntimeError, "SC write failed"):
            await self.storage.save_user_model(model)

        self.assertIsNone(await self.storage._memory.get_user_model("user-1"))


if __name__ == "__main__":
    unittest.main()
