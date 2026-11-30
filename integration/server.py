#!/usr/bin/env python3
"""
HTTP-сервер: UI ↔ Module A ↔ Module B ↔ Module C ↔ (опционально) sc-server.

Запуск (из корня UI-adaptation):
  python3 integration/server.py
  # браузер: http://127.0.0.1:8765/

Переменные:
  MODULE_A_PORT=8765
  SC_WS_URL=ws://127.0.0.1:8090/ws_json
  MODULE_A_USE_SC=0          # 0 = только in-memory для модели пользователя
  MODULE_C_USE_SC=0          # 1 = Module C пишет свойства UI через ExclusiveScWriter + ScModelRuntime
  MODULE_C_ALLOW_SHARED_SESSION_MODEL  # default 1 when MODULE_C_USE_SC=1 (browser always sends session_id)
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
USE_SC = os.environ.get("MODULE_A_USE_SC", "0") not in ("0", "false", "False")
USE_SC_C = os.environ.get("MODULE_C_USE_SC", "0") not in ("0", "false", "False")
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
        hybrid = HybridStorage(config=cfg, ws_url=SC_WS)
        _sc_ok = await hybrid.connect_sc()
        storage = hybrid
        print(f"[module-a] sc connect: {_sc_ok} ({SC_WS})")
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
        detail = exc.read(2048).decode("utf-8", errors="replace")
        try:
            error_payload = json.loads(detail)
            error_value = error_payload.get("error", detail)
            if isinstance(error_value, dict):
                detail = str(error_value.get("message") or error_value)
            else:
                detail = str(error_value)
        except (json.JSONDecodeError, AttributeError):
            pass
        raise GroqTranscriptionError(exc.code, detail[:500]) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError("could not reach Groq API: " + str(exc.reason)) from exc
    transcript = result.get("text") if isinstance(result, dict) else None
    if not isinstance(transcript, str):
        raise RuntimeError("Groq returned no transcript text")
    return transcript.strip()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("[http] " + (fmt % args) + "\n")

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            self._serve_file(STATIC / "index.html", "text/html; charset=utf-8")
            return
        if path == "/app.js":
            self._serve_file(STATIC / "app.js", "application/javascript; charset=utf-8")
            return
        if path == "/style.css":
            self._serve_file(STATIC / "style.css", "text/css; charset=utf-8")
            return
        if path == "/events":
            self._serve_file(STATIC / "events.html", "text/html; charset=utf-8")
            return

        if path == "/api/health":
            _json_response(
                self,
                200,
                {
                    "ok": _ready,
                    "sc": _sc_ok,
                    "sc_c": _sc_c_ok,
                    "sc_trigger_agent": _sc_trigger_agent is not None,
                    "use_sc": USE_SC,
                    "use_sc_c": USE_SC_C,
                    "allow_shared_session_model": USE_SC_SHARED_SESSION_MODEL,
                    "packages": len(_packages),
                    "groq_transcription_available": bool(GROQ_API_KEY),
                },
            )
            return

        if path == "/api/editor/state":
            if not _ready or _module_a is None:
                _json_response(self, 503, {"ok": False, "error": "not ready"})
                return
            if not _sc_ok:
                _json_response(self, 503, {"ok": False, "error": "SC storage is not connected"})
                return
            query = parse_qs(parsed.query)
            user_id = query.get("user_id", ["student_demo_replay"])[0]
            try:
                state = _editor_accessibility_state(user_id)
                _json_response(self, 200, {
                    "ok": True,
                    "source": "sc-memory",
                    "user_id": user_id,
                    "groq_transcription_available": bool(GROQ_API_KEY),
                    "state": state,
                })
            except Exception as exc:
                _json_response(self, 502, {"ok": False, "error": str(exc)})
            return

        if path == "/api/events":
            if not _ready or _module_a is None:
                _json_response(self, 503, {"error": "not ready"})
                return
            if not _sc_ok:
                _json_response(self, 503, {"error": "SC storage is not connected"})
                return
            query = parse_qs(parsed.query)
            user_id = query.get("user_id", ["student_demo_replay"])[0]
            try:
                limit = max(1, min(int(query.get("limit", ["100"])[0]), 500))
            except ValueError:
                _json_response(self, 400, {"error": "limit must be an integer"})
                return

            sc_storage = getattr(getattr(_module_a, "_storage", None), "_sc", None)
            if sc_storage is None:
                _json_response(self, 503, {"error": "SC event reader is unavailable"})
                return

            async def read_sc_events():
                return await sc_storage.get_events(user_id, limit=limit)

            try:
                events = _run(read_sc_events())
                interface_id = query.get("interface_id", [None])[0]
                session_id = query.get("session_id", [None])[0]
                if interface_id:
                    events = [event for event in events if event.interface_id == interface_id]
                if session_id:
                    events = [event for event in events if event.session_id == session_id]
                records = []
                for event in events:
                    record = asdict(event)
                    record["event_type"] = event.event_type.value
                    # The journal shows metadata only, not source code or free text.
                    for private_field in ("old_value", "new_value", "message"):
                        record.pop(private_field, None)
                    records.append(record)
                _json_response(self, 200, {
                    "source": "sc-memory",
                    "user_id": user_id,
                    "count": len(records),
                    "events": records,
                })
            except Exception as exc:
                _json_response(self, 502, {"error": str(exc)})
            return

        if path == "/api/ui-state":
            assert _module_c is not None
            query = parse_qs(parsed.query)
            interface_id = query.get('interface_id', [None])[0]
            if not interface_id and not USE_SC_C:
                interface_id = 'python_tutor_model'
            try:
                _run(_ensure_interface(interface_id))
                current = _run(_module_c.state(interface_id, query.get('user_id', [None])[0], query.get('session_id', [None])[0]))
                if current is None:
                    raise KeyError(f"unknown interface: {interface_id}")
                _json_response(self, 200, {
                    "interface_id": interface_id,
                    "model": current[1],
                    "ui": display_state(current[1]),
                    "version": current[0],
                    "packages": _packages[-10:],
                })
            except (ValueError, KeyError) as exc:
                _json_response(self, 404, {"error": str(exc)})
            except Exception as exc:
                _json_response(self, 502, {"error": str(exc)})
            return

        if path == '/api/runtime/pending':
            query = parse_qs(parsed.query)
            # Always poll BrowserRuntime (ScModelRuntime has no pending queue of its own).
            runtime = _browser if _browser is not None else _runtime
            async def pending():
                return runtime.commands(query.get('user_id', [None])[0], query.get('session_id', [None])[0])
            _json_response(self, 200, {'commands': _run(pending())})
            return

        if path.startswith("/api/model/"):
            user_id = path.split("/api/model/", 1)[1].strip("/") or "user_demo"
            assert _module_a is not None

            async def get_m():
                m = await _module_a.get_user_model(user_id)
                if not m:
                    return None
                return {
                    "user_id": m.user_id,
                    "model_version": m.model_version,
                    "is_cold_start": m.is_cold_start,
                    "cold_start_notified": m.cold_start_notified,
                    "completeness": m.completeness,
                    "experience_level": m.characteristics.experience_level.value,
                    "counters": {
                        "total_events": m.counters.total_events,
                        "total_errors": m.counters.total_errors,
                        "help_requests": m.counters.help_requests,
                        "successful_actions": m.counters.successful_actions,
                        "manual_overrides": m.counters.manual_overrides,
                    },
                    "observation": {
                        "event_count": m.observation.event_count,
                        "recent_error_rate": m.observation.recent_error_rate,
                        "recent_help_rate": m.observation.recent_help_rate,
                    },
                    "preferences": {
                        "theme": m.preferences.theme.value if m.preferences.theme else None,
                        "show_tooltips": m.preferences.show_tooltips,
                    },
                }

            model = _run(get_m())
            _json_response(self, 200, {"model": model})
            return

        _json_response(self, 404, {"error": "not found"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == '/api/runtime/ack':
            data = _read_json(self)
            runtime = _browser if _browser is not None else _runtime
            async def ack():
                runtime.acknowledge(data.get('token'), data.get('success') is True)
            _run(ack())
            _json_response(self, 200, {'ok': True})
            return

        if path == "/api/editor/transcribe":
            if not GROQ_API_KEY:
                _json_response(self, 503, {
                    "ok": False,
                    "error": "GROQ_API_KEY is not configured in the workspace .env",
                })
                return
            try:
                data = _read_limited_json(self, MAX_GROQ_REQUEST_BYTES)
                encoded_audio = data.get("audio_base64")
                mime_type = data.get("mime_type", "audio/webm")
                if not isinstance(encoded_audio, str) or not encoded_audio:
                    raise ValueError("audio_base64 is required")
                if not isinstance(mime_type, str):
                    raise ValueError("mime_type must be a string")
                audio = base64.b64decode(encoded_audio, validate=True)
                if not audio:
                    raise ValueError("audio is empty")
                if len(audio) > MAX_GROQ_AUDIO_BYTES:
                    _json_response(self, 413, {"ok": False, "error": "audio exceeds the 20 MB limit"})
                    return
                transcript = _groq_transcribe(audio, mime_type)
                _json_response(self, 200, {
                    "ok": True,
                    "provider": "groq",
                    "model": GROQ_TRANSCRIPTION_MODEL,
                    "text": transcript,
                })
            except OverflowError as exc:
                _json_response(self, 413, {"ok": False, "error": str(exc)})
            except (ValueError, json.JSONDecodeError, UnicodeDecodeError, binascii.Error) as exc:
                _json_response(self, 400, {"ok": False, "error": str(exc)})
            except GroqTranscriptionError as exc:
                status = 429 if exc.status_code == 429 else 502
                _json_response(self, status, {
                    "ok": False,
                    "error": "Groq API error (" + str(exc.status_code) + "): " + str(exc),
                })
            except Exception as exc:
                _json_response(self, 502, {"ok": False, "error": str(exc)})
            return

        if path == "/api/editor/event":
            if not _ready or _module_a is None:
                _json_response(self, 503, {"ok": False, "error": "not ready"})
                return
            if not _sc_ok:
                _json_response(self, 503, {"ok": False, "error": "SC storage is not connected"})
                return
            try:
                data = _read_json(self)
            except (json.JSONDecodeError, UnicodeDecodeError):
                _json_response(self, 400, {"ok": False, "error": "invalid json"})
                return

            property_name = data.get("property")
            value = data.get("new_value")
            if property_name not in ("theme", "speech_enabled", "voice_target"):
                _json_response(self, 400, {"ok": False, "error": "unsupported editor preference"})
                return
            if data.get("interface_id", "ostis_ui_editor") != "ostis_ui_editor":
                _json_response(self, 400, {"ok": False, "error": "invalid interface_id"})
                return
            if property_name == "theme" and value not in ("light", "dark"):
                _json_response(self, 400, {"ok": False, "error": "theme must be light or dark"})
                return
            if property_name == "speech_enabled" and not isinstance(value, bool):
                _json_response(self, 400, {"ok": False, "error": "speech_enabled must be boolean"})
                return
            if property_name == "voice_target" and (
                not isinstance(value, str) or len(value) > 512
            ):
                _json_response(self, 400, {"ok": False, "error": "voice_target must be a string up to 512 characters"})
                return

            user_id = str(data.get("user_id") or "student_demo_replay")
            session_id = str(data.get("session_id") or "") or None
            try:
                previous = _editor_accessibility_state(user_id)
                event = InteractionEvent(
                    id="e_" + uuid.uuid4().hex[:12],
                    user_id=user_id,
                    interface_id="ostis_ui_editor",
                    timestamp=data.get("timestamp") or _now(),
                    event_type=EventType.MANUAL_OVERRIDE,
                    session_id=session_id,
                    element_id="editor_accessibility_controls",
                    action_id="editor_set_" + property_name,
                    property=property_name,
                    old_value=previous.get(property_name),
                    new_value=value,
                )

                _run(_submit_event_to_adaptation(event))
                state = _editor_accessibility_state(user_id)
                expected = None if property_name == "voice_target" and value == "" else value
                if state.get(property_name) != expected:
                    raise RuntimeError("SC did not confirm the saved preference")
                _json_response(self, 200, {
                    "ok": True,
                    "source": "sc-memory",
                    "event_id": event.id,
                    "state": state,
                })
            except Exception as exc:
                _json_response(self, 502, {"ok": False, "error": str(exc)})
            return

        if path == "/api/editor/interaction":
            if not _ready or _module_a is None:
                _json_response(self, 503, {"ok": False, "error": "not ready"})
                return
            if not _sc_ok or _sc_trigger_agent is None:
                _json_response(self, 503, {"ok": False, "error": "SC trigger agent is not connected"})
                return
            try:
                data = _read_limited_json(self, 8192)
            except (ValueError, json.JSONDecodeError, UnicodeDecodeError, OverflowError) as exc:
                _json_response(self, 400, {"ok": False, "error": str(exc)})
                return

            label = data.get("element_label")
            action_id = data.get("action_id")
            if not isinstance(label, str) or not label.strip() or len(label) > 200:
                _json_response(self, 400, {"ok": False, "error": "element_label must be 1-200 characters"})
                return
            if action_id not in ("click_control", "select_component", "select_library_type", "select_option", "toggle_library_group"):
                _json_response(self, 400, {"ok": False, "error": "unsupported action_id"})
                return
            event = InteractionEvent(
                id="e_" + uuid.uuid4().hex[:12],
                user_id=str(data.get("user_id") or "student_demo_replay"),
                interface_id="ostis_ui_editor",
                timestamp=data.get("timestamp") or _now(),
                event_type=EventType.UI_INTERACTION,
                session_id=str(data.get("session_id") or "") or None,
                element_id=data.get("element_id") if isinstance(data.get("element_id"), str) else None,
                element_label=label.strip(),
                element_type=data.get("element_type") if isinstance(data.get("element_type"), str) else None,
                region=data.get("region") if isinstance(data.get("region"), str) else None,
                action_id=action_id,
                message=data.get("announcement") if isinstance(data.get("announcement"), str) else None,
            )
            try:
                _run(_submit_event_to_adaptation(event))
                _json_response(self, 200, {
                    "ok": True,
                    "source": "sc-memory",
                    "event_id": event.id,
                    "processing_status": "processed",
                })
            except Exception as exc:
                _json_response(self, 502, {"ok": False, "error": str(exc), "event_id": event.id})
            return

        if path == "/api/event":
            if not _ready or _module_a is None:
                _json_response(self, 503, {"error": "not ready"})
                return
            try:
                data = _read_json(self)
            except json.JSONDecodeError:
                _json_response(self, 400, {"error": "invalid json"})
                return

            try:
                et = EventType(data.get("event_type", "successful_action"))
            except ValueError:
                _json_response(self, 400, {"error": "bad event_type"})
                return

            event = InteractionEvent(
                id=data.get("id") or f"e_{uuid.uuid4().hex[:8]}",
                user_id=data.get("user_id") or "user_demo",
                interface_id=data.get("interface_id") or (None if USE_SC_C else "python_tutor_model"),
                timestamp=data.get("timestamp") or _now(),
                event_type=et,
                session_id=data.get('session_id'),
                element_id=data.get("element_id"),
                element_label=data.get("element_label"),
                element_type=data.get("element_type"),
                region=data.get("region"),
                error_code=data.get("error_code"),
                message=data.get("message"),
                help_type=data.get("help_type"),
                property=data.get("property"),
                old_value=data.get("old_value"),
                new_value=data.get("new_value"),
                action_id=data.get("action_id"),
            )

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

            model = _run(handle())
            assert _module_c is not None
            _json_response(
                self,
                200,
                {
                    "ok": True,
                    "ui": display_state(_run(_module_c.state(event.interface_id, event.user_id, event.session_id))[1]),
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
