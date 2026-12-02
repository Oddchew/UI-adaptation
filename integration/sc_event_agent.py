"""Агент-триггер событий UI (мост SC → Module A → B → C).

Очередь ожидающих событий и граф InteractionEvent живут в sc-памяти
(см. sc/user_model_and_events.scs, sc/adaptation_rules.scs).

Роль агента в терминах OSTIS:
  - наблюдает concept_event_trigger_queue / pending events;
  - при появлении события передаёт его в Module A;
  - после обработки выставляет nrel_event_processing_status = processed|failed.

Правила адаптации формализованы в SC (concept_adaptation_rule). Перед
обработкой каждого пакета Module B перечитывает их из базы знаний; Python
пока исполняет интерпретатор условий.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from module_a import InteractionEvent, ModuleA

logger = logging.getLogger(__name__)


class ScEventTriggerAgent:
    def __init__(self, storage: Any, module_a: ModuleA, poll_interval: float = 0.2) -> None:
        self.storage = storage
        self.module_a = module_a
        self.poll_interval = poll_interval
        self._waiters: dict[tuple[str, str], asyncio.Future[None]] = {}
        self._failures: dict[tuple[str, str], int] = {}
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is None:
            recover = getattr(self.storage, "recover_processing_trigger_events", None)
            if recover is not None:
                await recover()
            self._task = asyncio.create_task(self._run(), name="sc-event-trigger-agent")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None

    async def submit(self, event: InteractionEvent, timeout: float = 20.0) -> None:
        key = (event.user_id, event.id)
        future = asyncio.get_running_loop().create_future()
        self._waiters[key] = future
        try:
            await self.storage.enqueue_trigger_event(event)
            self._wake.set()
            await asyncio.wait_for(future, timeout=timeout)
        finally:
            self._waiters.pop(key, None)

    async def _run(self) -> None:
        while True:
            try:
                pending = await self.storage.get_pending_trigger_events(limit=50)
                if not pending:
                    self._wake.clear()
                    try:
                        await asyncio.wait_for(self._wake.wait(), timeout=self.poll_interval)
                    except asyncio.TimeoutError:
                        pass
                    continue

                for event in pending:
                    key = (event.user_id, event.id)
                    try:
                        await self.module_a.handle_event(event)
                        await self.storage.complete_trigger_event(event)
                    except Exception as exc:
                        attempts = self._failures.get(key, 0) + 1
                        self._failures[key] = attempts
                        logger.exception(
                            "SC trigger agent could not process event %s (attempt %d)",
                            event.id,
                            attempts,
                        )
                        if attempts >= 3:
                            await self.storage.fail_trigger_event(event, str(exc))
                            waiter = self._waiters.get(key)
                            if waiter is not None and not waiter.done():
                                waiter.set_exception(RuntimeError(f"event processing failed: {exc}"))
                            self._failures.pop(key, None)
                        else:
                            retry = getattr(self.storage, "retry_trigger_event", None)
                            if retry is not None:
                                await retry(event)
                            await asyncio.sleep(min(0.25 * attempts, 1.0))
                        continue

                    self._failures.pop(key, None)
                    waiter = self._waiters.get(key)
                    if waiter is not None and not waiter.done():
                        waiter.set_result(None)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("SC trigger agent poll failed")
                is_sc_ready = getattr(self.storage, "is_sc_ready", None)
                connect_sc = getattr(self.storage, "connect_sc", None)
                if callable(is_sc_ready) and callable(connect_sc) and not is_sc_ready():
                    try:
                        await connect_sc(retries=1)
                    except Exception:
                        logger.exception("SC trigger agent reconnect failed")
                await asyncio.sleep(self.poll_interval)
