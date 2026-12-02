"""Гибрид: InMemory + SC (приоритет записи/чтения через базу знаний OSTIS).

При sc_ready=True события и очередь хранятся в SC-графах; профиль пользователя
и история пока записываются в SC-link с JSON. InMemory остаётся кэшем процесса.
При sc_ready=False:
  - всё остаётся в памяти (локальная очередь триггеров для агента).
"""

from __future__ import annotations

import logging
from typing import Optional

from ..types import AdaptationResult, InteractionEvent, ModuleAConfig, UserModel
from .base import IStorage
from .memory import InMemoryStorage
from .sc_memory import ScMemoryStorage

logger = logging.getLogger(__name__)


class HybridStorage(IStorage):
    def __init__(
        self,
        config: Optional[ModuleAConfig] = None,
        ws_url: str = "ws://127.0.0.1:8090/ws_json",
        *,
        soft_fail: bool = True,
    ) -> None:
        self._memory = InMemoryStorage(config)
        # soft_fail=False: ошибки записи в SC не глотаются (режим Docker / require SC)
        self._sc = ScMemoryStorage(ws_url=ws_url, soft_fail=soft_fail)
        self._sc_ready = False
        # Локальная очередь триггеров (fallback, когда SC недоступен)
        self._local_queue: list[InteractionEvent] = []

    async def connect_sc(self, retries: int = 1, delay_s: float = 1.0) -> bool:
        import asyncio

        last_err: Optional[Exception] = None
        attempts = max(1, retries)
        for attempt in range(1, attempts + 1):
            try:
                await self._sc.connect()
                self._sc_ready = self._sc.is_connected()
                if self._sc_ready:
                    return True
                last_err = RuntimeError("is_connected() is False")
            except Exception as e:
                last_err = e
                logger.warning(
                    "HybridStorage: sc connect attempt %s/%s failed: %s",
                    attempt,
                    attempts,
                    e,
                )
            self._sc_ready = False
            if attempt < attempts:
                await asyncio.sleep(delay_s)
        if last_err is not None:
            logger.warning("HybridStorage: sc connect failed: %s", last_err)
        return False

    def is_sc_ready(self) -> bool:
        return self._sc_ready and self._sc.is_connected()

    @property
    def sc_storage(self) -> Optional[ScMemoryStorage]:
        """Публичный доступ к SC-слою (для агента / диагностики)."""
        return self._sc if self._sc_ready else None

    # ------------------------------------------------------------------ UserModel
    async def get_user_model(self, user_id: str) -> Optional[UserModel]:
        local = await self._memory.get_user_model(user_id)
        if self._sc_ready:
            remote = await self._sc.get_user_model(user_id)
            if remote is not None:
                await self._memory.save_user_model(remote)
                return remote
        return local

    async def save_user_model(self, model: UserModel) -> None:
        if self._sc_ready:
            await self._sc.save_user_model(model)
        await self._memory.save_user_model(model)

    # ------------------------------------------------------------------ events
    async def append_event(self, event: InteractionEvent) -> None:
        if self._sc_ready:
            await self._sc.append_event(event)
        await self._memory.append_event(event)

    async def get_events(self, user_id: str, **kwargs):
        local = await self._memory.get_events(user_id, **kwargs)
        if not self._sc_ready:
            return local
        remote = await self._sc.get_events(user_id, **kwargs)
        merged = {event.id: event for event in local}
        merged.update({event.id: event for event in remote})
        events = sorted(merged.values(), key=lambda event: event.timestamp)
        limit = kwargs.get("limit")
        if limit is not None:
            events = events[-limit:] if limit > 0 else []
        return events

    async def save_adaptation_result(self, result: AdaptationResult) -> None:
        if self._sc_ready:
            await self._sc.save_adaptation_result(result)
        await self._memory.save_adaptation_result(result)

    async def get_adaptation_history(self, user_id: str, limit: int = 50):
        local = await self._memory.get_adaptation_history(user_id, limit)
        if not self._sc_ready:
            return local
        remote = await self._sc.get_adaptation_history(user_id, limit)
        merged = {item.request_id: item for item in local}
        merged.update({item.request_id: item for item in remote})
        history = sorted(
            merged.values(),
            key=lambda item: item.applied_at or "",
        )
        return history[-limit:] if limit > 0 else []

    # ------------------------------------------------------------------ trigger queue (SC-first)
    async def enqueue_trigger_event(self, event: InteractionEvent) -> None:
        """Запись события в БЗ + постановка в очередь триггер-агента."""
        if self._sc_ready:
            await self._sc.enqueue_trigger_event(event)
            await self._memory.append_event(event)
            return
        await self._memory.append_event(event)
        # Fallback: локальная очередь
        if not any(e.id == event.id and e.user_id == event.user_id for e in self._local_queue):
            self._local_queue.append(event)

    async def get_pending_trigger_events(self, limit: int = 50) -> list[InteractionEvent]:
        if self._sc_ready:
            return await self._sc.get_pending_trigger_events(limit=limit)
        return list(self._local_queue[: max(1, limit)])

    async def recover_processing_trigger_events(self) -> None:
        if self._sc_ready:
            await self._sc.recover_processing_trigger_events()

    async def complete_trigger_event(self, event: InteractionEvent) -> None:
        if self._sc_ready:
            await self._sc.complete_trigger_event(event)
            return
        self._local_queue = [
            e for e in self._local_queue if not (e.id == event.id and e.user_id == event.user_id)
        ]

    async def retry_trigger_event(self, event: InteractionEvent) -> None:
        if self._sc_ready:
            await self._sc.retry_trigger_event(event)
            return
        if not any(e.id == event.id and e.user_id == event.user_id for e in self._local_queue):
            self._local_queue.append(event)

    async def fail_trigger_event(self, event: InteractionEvent, error: str) -> None:
        if self._sc_ready:
            await self._sc.fail_trigger_event(event, error)
            return
        self._local_queue = [
            e for e in self._local_queue if not (e.id == event.id and e.user_id == event.user_id)
        ]
        logger.warning(
            "HybridStorage: local trigger fail user=%s event=%s: %s",
            event.user_id,
            event.id,
            error,
        )
