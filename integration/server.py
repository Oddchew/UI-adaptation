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
  MODULE_B_USE_SC=1          # 1 = загрузить/засеять правила адаптации из SC (каталог module_b_rules:catalog)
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
USE_SC_B = os.environ.get("MODULE_B_USE_SC", "1" if USE_SC else "0") not in (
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
GROQ__TRANSCRIPTION_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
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
_browser = None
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
        try:
            if not await future:
                raise RuntimeError('browser rejected update')
        finally:
            self.pending.pop(token, None)

    def commands(self, user_id, session_id):
        return [
            {'token': token, 'interface_id': item[0], 'model': item[1]}
            for token, item in self.pending.items()
            if item[3] == user_id and item[4] == session_id
        ]

    def acknowledge(self, token, success):
        item = self.pending.get(token)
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
        hybrid = HybridStorage(
            config=cfg,
            co_url=SC_WS,
            soft_fail=not SC_REQUIRE,
        )
