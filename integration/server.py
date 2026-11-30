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


async def _submit_event_to_adaptation(event: InteractionEvent) -> None:
    if _sc_trigger_agent is not None:
        await _sc_trigger_agent.submit(event)
        return
    if _module_a is None:
        raise RuntimeError("Module A is not ready")
    await _module_a.handle_event(event)


def _start_async_loop() -> None:
    global _loop

    def runner():
        global _loop
        _loop = asyncio.new_event_loop()
        asyncio.set_event_loop(_loop)
        _loop.run_until_complete(_bootstrap())
        _loop.run_forever()

    t = threading.Thread(target=runner, name="module-a-loop", daemon=True)
    t.start()
    # wait ready
    for _ in range(100):
        if _ready:
            break
        time.sleep(0.05)


async def _ensure_interface(interface_id: str) -> None:
    """Lazily import an interface snapshot from SC into Module C's version store."""
    if not isinstance(interface_id, str) or not interface_id.strip():
        raise ValueError("interface_id_required")
    if _repository is None:
        raise RuntimeError("repository_not_ready")
    current = await _repository.current(interface_id)
    if current:
        model = current[1]
    else:
        adapter = getattr(_runtime, "model_adapter", None) if USE_SC_C else None
        if adapter is None:
            raise KeyError(f"unknown interface: {interface_id}")
        model = await adapter.read_model(interface_id)
        _repository.register(interface_id, model)
    # Every component from the SC model receives the catalog's safe property
    # allow-list. Component IDs are scoped by interface at command validation.
    allowed = dict(_module_c.policy.allowed)
    for component in model["components"]:
        allowed[component["id"]] = set(ADAPTABLE_PROPERTIES)
    _module_c.policy = AdaptationPolicy(allowed)


def _json_response(handler: BaseHTTPRequestHandler, code: int, payload: Any) -> None:
    body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
    handler.send_header("Access-Control-Allow-Headers", "Content-Type")
    handler.end_headers()
    handler.wfile.write(body)


def _read_json(handler: BaseHTTPRequestHandler) -> dict:
    length = int(handler.headers.get("Content-Length") or 0)
    raw = handler.rfile.read(length) if length else b"{}"
    if not raw:
        return {}
    return json.loads(raw.decode("utf-8"))


def _editor_accessibility_state(user_id: str) -> dict[str, Any]:
    if _module_a is None:
        raise RuntimeError("Module A is not ready")
    storage = getattr(getattr(_module_a, "_storage", None), "_sc", None)
    if storage is None or not _sc_ok:
        raise RuntimeError("SC storage is not connected")

    async def read_state():
        model = await storage.get_user_model(user_id)
        events = await storage.get_events(user_id, limit=500)
        return model, events

    model, events = _run(read_state())
    theme: Any = "light"
    if model and model.preferences.theme:
        preference = model.preferences.theme
        theme = getattr(preference, "value", preference)
        if theme not in ("light", "dark"):
            theme = "light"

    latest: dict[str, InteractionEvent] = {}
    for event in events:
        if (
            event.interface_id == "ostis_ui_editor"
            and event.event_type == EventType.MANUAL_OVERRIDE
            and event.property in ("speech_enabled", "voice_target")
        ):
            latest[event.property] = event

    speech_event = latest.get("speech_enabled")
    target_event = latest.get("voice_target")
    speech_enabled = bool(speech_event.new_value) if speech_event else False
    voice_target = target_event.new_value if target_event else None
    if not isinstance(voice_target, str) or not voice_target:
        voice_target = None
    return {
        "theme": theme,
        "speech_enabled": speech_enabled,
        "voice_target": voice_target,
    }


class GroqTranscriptionError(RuntimeError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def _read_limited_json(handler: BaseHTTPRequestHandler, limit: int) -> dict[str, Any]:
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except ValueError as exc:
        raise ValueError("invalid Content-Length") from exc
    if length <= 0:
        raise ValueError("empty request body")
    if length > limit:
        handler.close_connection = True
        raise OverflowError("request body exceeds the size limit")
    raw = handler.rfile.read(length)
    if len(raw) != length:
        raise ValueError("incomplete request body")
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("request body must be a JSON object")
    return data


def _groq_transcribe(audio: bytes, mime_type: str) -> str:
    mime = mime_type.split(";", 1)[0].strip().lower()
    extension_by_mime = {
        "audio/webm": "webm",
        "audio/ogg": "ogg",
        "audio/mp4": "m4a",
        "audio/wav": "wav",
        "audio/x-wav": "wav",
        "audio/mpeg": "mp3",
    }
    extension = extension_by_mime.get(mime)
    if not extension:
        raise ValueError("unsupported audio type")

    boundary = "----ostis-groq-" + uuid.uuid4().hex
    chunks: list[bytes] = []
    fields = {
        "model": GROQ_TRANSCRIPTION_MODEL,
        "language": "ru",
        "response_format": "json",
        "temperature": "0",
    }
    for name, value in fields.items():
        chunks.extend([
            ("--" + boundary + "\r\n").encode("ascii"),
            ('Content-Disposition: form-data; name="' + name + '"\r\n\r\n').encode("ascii"),
            value.encode("utf-8"),
            b"\r\n",
        ])
    chunks.extend([
        ("--" + boundary + "\r\n").encode("ascii"),
        ('Content-Disposition: form-data; name="file"; filename="voice-command.' + extension + '"\r\n').encode("ascii"),
        ("Content-Type: " + mime + "\r\n\r\n").encode("ascii"),
        audio,
        b"\r\n",
        ("--" + boundary + "--\r\n").encode("ascii"),
    ])
    request = urllib.request.Request(
        GROQ_TRANSCRIPTION_URL,
        data=b"".join(chunks),
        headers={
            "Authorization": "Bearer " + GROQ_API_KEY,
            "Content-Type": "multipart/form-data; boundary=" + boundary,
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise GroqTranscriptionError(exc.code, body) from exc
    except urllib.error.URLError as exc:
        raise GroqTranscriptionError(502, str(exc)) from exc
    text = result.get("text") if isinstance(result, dict) else None
    if not isinstance(text, str):
        raise GroqTranscriptionError(502, "unexpected transcription response")
    return text.strip()


class Handler(BaseHTTPRequestHandler):
    server_version = "ModuleA/1.0"

    def log_message(self, fmt, *args):
        print("[http]", self.address_string(), fmt % args, flush=True)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            self._serve_file(STATIC / "index.html", "text/html; charset=utf-8")
            return
        if path == "/events.html":
            self._serve_file(STATIC / "events.html", "text/html; charset=utf-8")
            return
        if path == "/app.js":
            self._serve_file(STATIC / "app.js", "application/javascript; charset=utf-8")
            return
        if path == "/style.css":
            self._serve_file(STATIC / "style.css", "text/css; charset=utf-8")
            return

        if path == "/api/health":
            _json_response(
                self,
                200,
                {
                    "ok": _ready,
                    "sc": _sc_ok,
                    "sc_c": _sc_c_ok,
                    "use_sc": USE_SC,
                    "use_sc_c": USE_SC_C,
                },
            )
            return

        if path == "/api/events":
            qs = parse_qs(parsed.query)
            user_id = (qs.get("user_id") or ["anonymous"])[0]
            limit = int((qs.get("limit") or ["50"])[0])

            async def load():
                if _module_a is None:
                    return []
                return await _module_a.get_events(user_id, limit=limit)

            events = _run(load())
            _json_response(
                self,
                200,
                {
                    "events": [
                        {
                            "event_id": e.event_id,
                            "user_id": e.user_id,
                            "session_id": e.session_id,
                            "interface_id": e.interface_id,
                            "component_id": e.component_id,
                            "event_type": e.event_type.value if hasattr(e.event_type, "value") else e.event_type,
                            "timestamp": e.timestamp,
                            "property": e.property,
                            "old_value": e.old_value,
                            "new_value": e.new_value,
                            "action_id": e.action_id,
                        }
                        for e in events
                    ]
                },
            )
            return

        if path == "/api/model":
            qs = parse_qs(parsed.query)
            user_id = (qs.get("user_id") or ["anonymous"])[0]

            async def load_model():
                if _module_a is None:
                    return None
                return await _module_a.get_user_model(user_id)

            model = _run(load_model())
            if model is None:
                _json_response(self, 404, {"error": "no model"})
                return
            _json_response(self, 200, asdict(model))
            return

        if path == "/api/runtime/commands":
            qs = parse_qs(parsed.query)
            user_id = (qs.get("user_id") or ["anonymous"])[0]
            session_id = (qs.get("session_id") or [""])[0]
            if _browser is None:
                _json_response(self, 503, {"error": "not ready"})
                return
            _json_response(self, 200, {"commands": _browser.commands(user_id, session_id)})
            return

        if path == "/api/packages":
            _json_response(self, 200, {"packages": _packages[-20:]})
            return

        if path.startswith("/api/editor/accessibility"):
            qs = parse_qs(parsed.query)
            user_id = (qs.get("user_id") or ["anonymous"])[0]
            try:
                state = _editor_accessibility_state(user_id)
            except Exception as exc:
                _json_response(self, 503, {"error": str(exc)})
                return
            _json_response(self, 200, state)
            return

        _json_response(self, 404, {"error": "not found"})

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/runtime/ack":
            data = _read_json(self)
            token = data.get("token")
            success = bool(data.get("success", True))
            if _browser is None:
                _json_response(self, 503, {"error": "not ready"})
                return
            _browser.acknowledge(token, success)
            _json_response(self, 200, {"ok": True})
            return

        if path == "/api/voice/transcribe":
            if not GROQ_API_KEY:
                _json_response(self, 503, {"error": "GROQ_API_KEY not configured"})
                return
            try:
                data = _read_limited_json(self, MAX_GROQ_REQUEST_BYTES)
            except OverflowError:
                _json_response(self, 413, {"error": "payload too large"})
                return
            except Exception as exc:
                _json_response(self, 400, {"error": str(exc)})
                return
            audio_b64 = data.get("audio_base64") or data.get("audio")
            mime_type = data.get("mime_type") or "audio/webm"
            if not isinstance(audio_b64, str) or not audio_b64:
                _json_response(self, 400, {"error": "audio_base64 required"})
                return
            try:
                audio = base64.b64decode(audio_b64, validate=True)
            except (binascii.Error, ValueError):
                _json_response(self, 400, {"error": "invalid base64 audio"})
                return
            if len(audio) > MAX_GROQ_AUDIO_BYTES:
                _json_response(self, 413, {"error": "audio too large"})
                return
            try:
                text = _groq_transcribe(audio, mime_type)
            except GroqTranscriptionError as exc:
                _json_response(self, exc.status_code, {"error": str(exc)})
                return
            except Exception as exc:
                _json_response(self, 502, {"error": str(exc)})
                return
            _json_response(self, 200, {"text": text})
            return

        if path in ("/api/event", "/api/editor/interaction"):
            data = _read_json(self)
            try:
                et = data.get("event_type") or data.get("type") or "click"
                if isinstance(et, str):
                    try:
                        event_type = EventType(et)
                    except ValueError:
                        event_type = EventType.CLICK
                else:
                    event_type = EventType.CLICK
                event = InteractionEvent(
                    event_id=data.get("event_id") or uuid.uuid4().hex,
                    user_id=data.get("user_id") or "anonymous",
                    session_id=data.get("session_id") or "default",
                    interface_id=data.get("interface_id") or "",
                    component_id=data.get("component_id"),
                    event_type=event_type,
                    timestamp=data.get("timestamp") or _now(),
                    property=data.get("property"),
                    old_value=data.get("old_value"),
                    new_value=data.get("new_value"),
                    action_id=data.get("action_id"),
                )
            except Exception as exc:
                _json_response(self, 400, {"error": f"invalid event: {exc}"})
                return

            if not event.interface_id:
                _json_response(self, 400, {"error": "interface_id_required"})
                return
            try:
                _run(_ensure_interface(event.interface_id))
            except (ValueError, KeyError) as exc:
                _json_response(self, 404, {"error": str(exc)})
                return
            except Exception as exc:
                _json_response(self, 502, {"error": str(exc)})
                return

            async def handle():
                await _submit_event_to_adaptation(event)
                m = await _module_a.get_user_model(event.user_id)
                return m

            try:
                model = _run(handle())
            except Exception as exc:
                _json_response(self, 500, {"error": str(exc)})
                return
            assert _module_c is not None
            try:
                ui_state = display_state(
                    _run(_module_c.state(event.interface_id, event.user_id, event.session_id))[1]
                )
            except Exception:
                ui_state = {}
            _json_response(
                self,
                200,
                {
                    "ok": True,
                    "ui": ui_state,
                    "packages": _packages[-5:],
                    "model": {
                        "version": model.model_version if model else None,
                        "events": model.counters.total_events if model else 0,
                        "error_rate": model.observation.recent_error_rate if model else 0,
                        "is_cold_start": model.is_cold_start if model else True,
                        "completeness": model.completeness if model else 0,
                    },
                },
            )
            return

        _json_response(self, 404, {"error": "not found"})

    def _serve_file(self, path: Path, content_type: str) -> None:
        if not path.is_file():
            _json_response(self, 404, {"error": "not found"})
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main() -> None:
    _start_async_loop()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    display_host = "127.0.0.1" if HOST in ("0.0.0.0", "::") else HOST
    print(f"[http] http://{display_host}:{PORT}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[http] stop")


if __name__ == "__main__":
    main()
