#!/usr/bin/env python3
"""
HTTP-сервер: UI ↔ Module A ↔ Module B ↔ Module C ↔ (опционально) sc-server.

Запуск (из корня UI-adaptation):
  python3 integration/server.py
  # браузер: http://127.0.0.1:8765/

Переменные:
  MODULE_A_PORT=8765
  SC_WS_URL=ws://127.0.0.1:8090/ws_json
  MODULE_A_USE_SC=1          # 1 = события и модель пользователя в SC (БД OSTIS); 0 = in-memory
  MODULE_C_USE_SC=1          # 1 = Module C пишет свойства UI через ExclusiveScWriter + ScModelRuntime
  MODULE_C_ALLOW_SHARED_SESSION_MODEL  # default 1 when MODULE_C_USE_SC=1 (browser always sends session_id)
  SC_CONNECT_RETRIES=12      # попытки подключения к sc-server при старте
  SC_REQUIRE=1               # 1 = падать при недоступности SC, если MODULE_A_USE_SC=1
  ADAPTATION_RULES=path/to/ui.adaptation.json   # правила из редактора; иначе rules_default.json / DEFAULT_RULES
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _load_env_file(path: Path) -> None:
    """Load simple KEY=VALUE settings without overriding the shell environment."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        value = value.strip()
        if not name or not name.replace("_", "").isalnum():
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        os.environ.setdefault(name, value)


ENV_FILE = Path(os.environ.get("UI_ADAPTATION_ENV_FILE", ROOT.parent / ".env")).expanduser()
if not ENV_FILE.is_absolute():
    ENV_FILE = (ROOT / ENV_FILE).resolve()
_load_env_file(ENV_FILE)

from module_a import (  # noqa: E402
    AdaptationResult,
    EventType,
    HybridStorage,
    InMemoryStorage,
    InteractionEvent,
    ModuleA,
    ModuleAConfig,
)
from module_b import ModuleB  # noqa: E402 — реальный модуль B, не заглушка
from module_c import ModuleC, SQLiteRepository, default_model, display_state
from module_c.model import AdaptationPolicy
from module_c.catalog import ADAPTABLE_PROPERTIES
from integration.sc_event_agent import ScEventTriggerAgent

STATIC = Path(__file__).resolve().parent / "static"
PORT = int(os.environ.get("MODULE_A_PORT", "8765"))
HOST = os.environ.get("MODULE_A_HOST", "127.0.0.1")
SC_WS = os.environ.get("SC_WS_URL", "ws://127.0.0.1:8090/ws_json")
USE_SC = os.environ.get("MODULE_A_USE_SC", "1") not in ("0", "false", "False")
USE_SC_C = os.environ.get("MODULE_C_USE_SC", "1") not in ("0", "false", "False")
SC_CONNECT_RETRIES = int(os.environ.get("SC_CONNECT_RETRIES", "12"))
SC_REQUIRE = os.environ.get("SC_REQUIRE", "1" if USE_SC else "0") not in (
    "0",
    "false",
    "False",
)
# Default shared SC model when MODULE_C_USE_SC=1: browser always sends session_id,
# and without this flag ScModelRuntime rejects activate (adaptation appears "broken").
_shared_default = "1" if USE_SC_C else "0"
USE_SC_SHARED_SESSION_MODEL = os.environ.get(
    "MODULE_C_ALLOW_SHARED_SESSION_MODEL", _shared_default
) not in ("0", "false", "False")
RULES_PATH = os.environ.get("ADAPTATION_RULES", "").strip()
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
GROQ_TRANSCRIPTION_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_TRANSCRIPTION_MODEL = "whisper-large-v3-turbo"
MAX_GROQ_AUDIO_BYTES = 20 * 1024 * 1024
MAX_GROQ_REQUEST_BYTES = 28 * 1024 * 1024

# --- runtime state ---
_loop: Optional[asyncio.AbstractEventLoop] = None
_module_a: Optional[ModuleA] = None
_module_b: Optional[ModuleB] = None
_module_c: Optional[ModuleC] = None
_repository = None
_runtime = None
_browser = None  # always the pending/ack endpoint (BrowserRuntime)
_packages: list[dict[str, Any]] = []
_ready = False
_sc_ok = False
_sc_c_ok = False
_sc_trigger_agent: Optional[ScEventTriggerAgent] = None


class BrowserRuntime:
    def __init__(self):
        self.pending = {}

    async def activate(self, interface_id, model, *, user_id=None, session_id=None):
        token = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[token] = (interface_id, model, future, user_id, session_id)
        if os.environ.get("UI_RUNTIME_DEBUG") == "1":
            print(
                "[debug][RUNTIME] activate",
                "token=", token,
                "interface=", interface_id,
                "user=", user_id,
                "session=", session_id,
                flush=True,
            )
        try:
            if not await future:
                raise RuntimeError('browser rejected update')
        finally:
            self.pending.pop(token, None)

    def commands(self, user_id, session_id):
        result = [
            {'token': token, 'interface_id': item[0], 'model': item[1]}
            for token, item in self.pending.items()
            if item[3] == user_id and item[4] == session_id
        ]
        if self.pending and os.environ.get("UI_RUNTIME_DEBUG") == "1":
            print(
                "[debug][RUNTIME] poll",
                "user=", user_id,
                "session=", session_id,
                "pending=", len(self.pending),
                "matched=", len(result),
                flush=True,
            )
        return result

    def acknowledge(self, token, success):
        item = self.pending.get(token)
        if os.environ.get("UI_RUNTIME_DEBUG") == "1":
            print(
                "[debug][RUNTIME] ack",
                "token=", token,
                "success=", success,
                "found=", item is not None,
                flush=True,
            )
        if item and not item[2].done():
            item[2].set_result(success)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _run(coro):
    assert _loop is not None
    fut = asyncio.run_coroutine_threadsafe(coro, _loop)
    return fut.result(timeout=30)


async def _bootstrap() -> None:
    global _module_a, _module_b, _module_c, _ready, _sc_ok, _sc_c_ok, _runtime, _browser, _repository, _sc_trigger_agent

    cfg = ModuleAConfig(
        COLD_START_THRESHOLD=2,
        ERROR_RATE_THRESHOLD=0.25,
        HELP_THRESHOLD=3,
        PERIODIC_SNAPSHOT_MS=10 * 60 * 1000,
    )

    storage: Any
    if USE_SC:
        # В Docker SC обязателен: без soft_fail события не теряются молча.
        hybrid = HybridStorage(
            config=cfg,
            ws_url=SC_WS,
            soft_fail=not SC_REQUIRE,
        )
        _sc_ok = await hybrid.connect_sc(
            retries=max(1, SC_CONNECT_RETRIES),
            delay_s=1.0,
        )
        storage = hybrid
        print(f"[module-a] sc connect: {_sc_ok} ({SC_WS})")
        if not _sc_ok and SC_REQUIRE:
            raise RuntimeError(
                f"SC required but not available at {SC_WS}. "
                "Check knowledge-base container and MODULE_A_USE_SC/SC_WS_URL."
            )
    else:
        storage = InMemoryStorage(cfg)
        _sc_ok = False
        print("[module-a] in-memory only")

    _module_a = ModuleA(storage, cfg)
    # Rules: ADAPTATION_RULES path, else rules_default.json / built-in DEFAULT_RULES.
    # Empty rules when MODULE_C_USE_SC=1 previously disabled all adaptation — fixed.
    rules_src = RULES_PATH if RULES_PATH else None
    if rules_src:
        print(f"[module-b] rules file: {rules_src}")
    else:
        default_json = ROOT / "module_b" / "rules_default.json"
        if default_json.is_file():
            rules_src = str(default_json)
            print(f"[module-b] rules file: {rules_src}")
        else:
            print("[module-b] built-in DEFAULT_RULES")
    _module_b = ModuleB(rules=rules_src)  # None → DEFAULT_RULES
    _repository = SQLiteRepository(os.environ.get('MODULE_C_DB', str(ROOT / 'module_c.sqlite3')))
    # The SC-backed path discovers each interface by interface_id on demand.
    # The Python tutor seed is retained only for the standalone legacy demo.
    if not USE_SC_C and not await _repository.current('python_tutor_model'):
        _repository.register('python_tutor_model', default_model())
    browser = BrowserRuntime()
    _browser = browser
    _runtime = browser
    sc_writer = None
    if USE_SC_C:
        try:
            from module_c.sc_model import ScUiModelAdapter, ScModelRuntime
            from module_c.sc_writer import ExclusiveScWriter
            adapter = ScUiModelAdapter(SC_WS, exclusive_writer=True)
            await adapter.connect()
            _sc_c_ok = True
            sc_writer = ExclusiveScWriter(adapter)
            # SC is source of truth for property values; browser confirms screen.
            _runtime = ScModelRuntime(
                adapter,
                browser,
                writer=sc_writer,
                allow_shared_session_model=USE_SC_SHARED_SESSION_MODEL,
            )
            print(
                f"[module-c] SC writer enabled ({SC_WS}), "
                f"shared_session_model={USE_SC_SHARED_SESSION_MODEL}"
            )
        except Exception as exc:
            _sc_c_ok = False
            print(f"[module-c] MODULE_C_USE_SC failed, falling back to browser only: {exc}")
            sc_writer = None
            _runtime = browser
    else:
        print("[module-c] browser/SQLite only (MODULE_C_USE_SC=0)")
    # When ScModelRuntime is used, do not dual-write via ModuleC.sc_writer.
    _module_c = ModuleC(
        _repository,
        _runtime,
        timeout=float(os.environ.get("MODULE_C_TIMEOUT", "5.0" if USE_SC_C else "2.0")),
        sc_writer=None if USE_SC_C and sc_writer is not None else sc_writer,
    )
    _module_b.set_version_provider(_module_c.active_version)

    async def on_cmd(cmd):
        return await _module_c.apply(cmd)

    _module_b.set_command_handler(on_cmd)

    async def on_app(result: AdaptationResult):
        await _module_a.handle_application_result(result)

    _module_c.set_application_handler(on_app)

    async def retry_outcomes():
        while True:
            await _module_c.retry_notifications()
            await asyncio.sleep(5)

    asyncio.create_task(retry_outcomes())

    async def on_pkg(pkg):
        _packages.append(
            {
                "trigger": pkg.trigger.value,
                "model_version": pkg.model_version,
                "user_id": pkg.user_id,
                "timestamp": pkg.timestamp,
            }
        )
        if len(_packages) > 50:
            del _packages[:-50]
        await _module_b.handle_package(pkg)

    _module_a.set_package_handler(on_pkg)
    if USE_SC and _sc_ok:
        sc_storage = getattr(getattr(_module_a, "_storage", None), "_sc", None)
        if sc_storage is not None:
            _sc_trigger_agent = ScEventTriggerAgent(sc_storage, _module_a)
            await _sc_trigger_agent.start()
            print("[sc-agent] polling SC event trigger queue")
    _ready = True
    print("[module-a] ready")
