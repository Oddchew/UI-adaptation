#!/usr/bin/env python3
"""
HTTP-сервер адаптации UI через OSTIS SC (БЗ).

Поток (только через базу знаний при MODULE_A_USE_SC=1):
  UI action → POST /api/event
    → запись InteractionEvent в SC (граф + очередь триггеров)
    → ScEventTriggerAgent читает очередь из SC
    → Module A обновляет модель пользователя (SC)
    → PackageAtoB → Module B (правила из SC catalog / JSON)
    → CommandBtoC → Module C → модель интерфейса в SC + browser runtime

Переменные:
  MODULE_A_USE_SC=1  MODULE_B_USE_SC=1  MODULE_C_USE_SC=1
  SC_REQUIRE=1  SC_CONNECT_RETRIES=12  SC_WS_URL=ws://127.0.0.1:8090/ws_json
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
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        name, value = line.split("=", 1)
        name, value = name.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if name:
            os.environ.setdefault(name, value)


_env = Path(os.environ.get("UI_ADAPTATION_ENV_FILE", ROOT.parent / ".env")).expanduser()
if not _env.is_absolute():
    _env = (ROOT / _env).resolve()
_load_env_file(_env)

from module_a import (  # noqa: E402
    AdaptationResult,
    EventType,
    HybridStorage,
    InMemoryStorage,
    InteractionEvent,
    ModuleA,
    ModuleAConfig,
)
from module_b import ModuleB  # noqa: E402
from module_c import ModuleC, SQLiteRepository, default_model, display_state
from module_c.model import AdaptationPolicy
from module_c.catalog import ADAPTABLE_PROPERTIES
from integration.sc_event_agent import ScEventTriggerAgent

PORT = int(os.environ.get("MODULE_A_PORT", "8765"))
HOST = os.environ.get("MODULE_A_HOST", "127.0.0.1")
SC_WS = os.environ.get("SC_WS_URL", "ws://127.0.0.1:8090/ws_json")
USE_SC = os.environ.get("MODULE_A_USE_SC", "1") not in ("0", "false", "False")
USE_SC_C = os.environ.get("MODULE_C_USE_SC", "1") not in ("0", "false", "False")
USE_SC_B = os.environ.get("MODULE_B_USE_SC", "1" if USE_SC else "0") not in (
    "0",
    "false",
    "False",
)
SC_CONNECT_RETRIES = int(os.environ.get("SC_CONNECT_RETRIES", "12"))
SC_REQUIRE = os.environ.get("SC_REQUIRE", "1" if USE_SC else "0") not in (
    "0",
    "false",
    "False",
)
_shared_default = "1" if USE_SC_C else "0"
USE_SC_SHARED_SESSION_MODEL = os.environ.get(
    "MODULE_C_ALLOW_SHARED_SESSION_MODEL", _shared_default
) not in ("0", "false", "False")
RULES_PATH = os.environ.get("ADAPTATION_RULES", "").strip()
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
GROQ_TRANSCRIPTION_MODEL = "whisper-large-v3-turbo"
MAX_GROQ_AUDIO_BYTES = 20 * 1024 * 1024
MAX_GROQ_REQUEST_BYTES = 28 * 1024 * 1024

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
    def __init__(self) -> None:
        self.pending: dict[str, Any] = {}

    async def activate(self, interface_id, model, *, user_id=None, session_id=None):
        token = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[token] = (interface_id, model, future, user_id, session_id)
        try:
            if not await future:
                raise RuntimeError("browser rejected update")
        finally:
            self.pending.pop(token, None)

    def commands(self, user_id, session_id):
        return [
            {"token": token, "interface_id": item[0], "model": item[1]}
            for token, item in self.pending.items()
            if item[3] == user_id and item[4] == session_id
        ]

    def acknowledge(self, token, success):
        item = self.pending.get(token)
        if item and not item[2].done():
            item[2].set_result(success)


def _run(coro):
    assert _loop is not None
    return asyncio.run_coroutine_threadsafe(coro, _loop).result(timeout=30)


async def _bootstrap() -> None:
    global _module_a, _module_b, _module_c, _ready, _sc_ok, _sc_c_ok
    global _runtime, _browser, _repository, _sc_trigger_agent

    cfg = ModuleAConfig(
        COLD_START_THRESHOLD=2,
        ERROR_RATE_THRESHOLD=0.25,
        HELP_THRESHOLD=3,
        PERIODIC_SNAPSHOT_MS=10 * 60 * 1000,
    )

    if USE_SC:
        hybrid = HybridStorage(config=cfg, ws_url=SC_WS, soft_fail=not SC_REQUIRE)
        _sc_ok = await hybrid.connect_sc(
            retries=max(1, SC_CONNECT_RETRIES), delay_s=1.0
        )
        storage = hybrid
        print(f"[module-a] sc connect: {_sc_ok} ({SC_WS})")
        if not _sc_ok and SC_REQUIRE:
            raise RuntimeError(
                f"SC required but not available at {SC_WS}. "
                "Check knowledge-base and MODULE_A_USE_SC/SC_WS_URL."
            )
    else:
        storage = InMemoryStorage(cfg)
        _sc_ok = False
        print("[module-a] in-memory only")

    _module_a = ModuleA(storage, cfg)

    # Rules: ADAPTATION_RULES path > SC catalog > rules_default.json > DEFAULT_RULES
    rules_src: Any = RULES_PATH if RULES_PATH else None
    if rules_src:
        print(f"[module-b] rules file: {rules_src}")
        _module_b = ModuleB(rules=rules_src)
    else:
        sc_rules = None
        if USE_SC_B and _sc_ok:
            try:
                from module_b import load_rules_from_sc, seed_default_rules_to_sc

                sc_rules = await load_rules_from_sc(SC_WS, soft_fail=not SC_REQUIRE)
                if not sc_rules:
                    default_json = ROOT / "module_b" / "rules_default.json"
                    seed_src = ModuleB(
                        rules=str(default_json) if default_json.is_file() else None
                    ).rules
                    if await seed_default_rules_to_sc(seed_src, SC_WS, soft_fail=True):
                        sc_rules = seed_src
                        print(f"[module-b] seeded {len(sc_rules)} rules to SC catalog")
            except Exception as exc:
                print(f"[module-b] SC rules load failed, fallback: {exc}")
                sc_rules = None
        if sc_rules:
            _module_b = ModuleB(rules=sc_rules)
            print(f"[module-b] rules from SC: {len(sc_rules)}")
        else:
            default_json = ROOT / "module_b" / "rules_default.json"
            if default_json.is_file():
                rules_src = str(default_json)
                print(f"[module-b] rules file: {rules_src}")
            else:
                print("[module-b] built-in DEFAULT_RULES")
            _module_b = ModuleB(rules=rules_src)

    _repository = SQLiteRepository(
        os.environ.get("MODULE_C_DB", str(ROOT / "module_c.sqlite3"))
    )
    if not USE_SC_C and not await _repository.current("python_tutor_model"):
        _repository.register("python_tutor_model", default_model())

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
            print(f"[module-c] MODULE_C_USE_SC failed, browser only: {exc}")
            _runtime = browser
    else:
        print("[module-c] browser/SQLite only")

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

    # Агент-триггер: очередь в БЗ (SC) → Module A → B → C
    # Используем HybridStorage целиком (публичный API очереди), а не приватный _sc.
    storage_for_agent = getattr(_module_a, "_storage", None)
    if storage_for_agent is not None and (
        hasattr(storage_for_agent, "enqueue_trigger_event")
        or getattr(storage_for_agent, "sc_storage", None) is not None
    ):
        _sc_trigger_agent = ScEventTriggerAgent(storage_for_agent, _module_a)
        await _sc_trigger_agent.start()
        mode = "SC" if _sc_ok else "local-fallback"
        print(f"[sc-agent] polling event trigger queue ({mode})")

    _ready = True
    print("[module-a] ready (SC pipeline)" if _sc_ok else "[module-a] ready")


async def _submit_event(event: InteractionEvent) -> None:
    """Все события идут через агент очереди БЗ (SC), если он поднят."""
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
    for _ in range(200):
        if _ready:
            break
        time.sleep(0.05)


async def _ensure_interface(interface_id: str) -> None:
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
    allowed = dict(_module_c.policy.allowed)
    for component in model["components"]:
        allowed[component["id"]] = set(ADAPTABLE_PROPERTIES)
    _module_c.policy = AdaptationPolicy(allowed)


def _json(handler: BaseHTTPRequestHandler, code: int, payload: Any) -> None:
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
    if not _sc_ok:
        raise RuntimeError("SC storage is not connected")

    async def read_state():
        model = await _module_a.get_user_model(user_id)
        events = await _module_a._storage.get_events(user_id, limit=500)
        return model, events

    model, events = _run(read_state())
    theme: Any = "light"
    if model and model.preferences.theme:
        preference = model.preferences.theme
        theme = getattr(preference, "value", preference)
        if theme not in ("light", "dark"):
            theme = "light"

    latest: dict[str, InteractionEvent] = {}
    for event in sorted(events, key=lambda item: item.timestamp):
        if (
            event.interface_id == "ostis_ui_editor"
            and event.event_type == EventType.MANUAL_OVERRIDE
            and event.property in ("speech_enabled", "voice_target")
        ):
            latest[event.property] = event

    speech_event = latest.get("speech_enabled")
    target_event = latest.get("voice_target")
    voice_target = target_event.new_value if target_event else None
    if not isinstance(voice_target, str) or not voice_target:
        voice_target = None
    return {
        "theme": theme,
        "speech_enabled": bool(speech_event.new_value) if speech_event else False,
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
    from groq import APIConnectionError, APIStatusError, Groq

    try:
        client = Groq(api_key=GROQ_API_KEY, timeout=45.0, max_retries=0)
        result = client.audio.transcriptions.create(
            file=("voice-command." + extension, audio, mime),
            model=GROQ_TRANSCRIPTION_MODEL,
            language="ru",
            response_format="json",
            temperature=0.0,
        )
    except APIStatusError as exc:
        raise GroqTranscriptionError(exc.status_code, str(exc)[:500]) from exc
    except APIConnectionError as exc:
        raise RuntimeError("could not reach Groq API: " + str(exc)) from exc
    transcript = getattr(result, "text", None)
    if not isinstance(transcript, str):
        raise RuntimeError("Groq returned no transcript text")
    return transcript.strip()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(f"[http] {self.address_string()} {fmt % args}")

    def do_OPTIONS(self):
        _json(self, 204, {})

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/api/health":
            _json(
                self,
                200,
                {
                    "ok": _ready,
                    "sc": bool(_sc_ok),
                    "sc_c": bool(_sc_c_ok),
                    "sc_agent": _sc_trigger_agent is not None,
                    "use_sc": USE_SC,
                    "use_sc_b": USE_SC_B,
                    "use_sc_c": USE_SC_C,
                    "groq_transcription_available": bool(GROQ_API_KEY),
                },
            )
            return

        if path == "/api/editor/state":
            user_id = (qs.get("user_id") or ["student_demo_replay"])[0]
            if not _ready or _module_a is None:
                _json(self, 503, {"ok": False, "error": "not ready"})
                return
            if not _sc_ok:
                _json(self, 503, {"ok": False, "error": "SC storage is not connected"})
                return
            try:
                state = _editor_accessibility_state(user_id)
                _json(self, 200, {
                    "ok": True,
                    "source": "sc-memory",
                    "user_id": user_id,
                    "groq_transcription_available": bool(GROQ_API_KEY),
                    "state": state,
                })
            except Exception as exc:
                _json(self, 502, {"ok": False, "error": str(exc)})
            return

        if path == "/api/events":
            user_id = (qs.get("user_id") or ["demo"])[0]
            limit = int((qs.get("limit") or ["50"])[0])
            if _module_a is None:
                _json(self, 503, {"error": "not_ready"})
                return
            events = _run(_module_a._storage.get_events(user_id, limit=limit))
            _json(
                self,
                200,
                {
                    "events": [
                        {
                            "id": e.id,
                            "user_id": e.user_id,
                            "interface_id": e.interface_id,
                            "event_type": getattr(e.event_type, "value", str(e.event_type)),
                            "element_id": e.element_id,
                            "timestamp": e.timestamp,
                            "action_id": e.action_id,
                        }
                        for e in events
                    ]
                },
            )
            return

        if path == "/api/commands":
            user_id = (qs.get("user_id") or ["demo"])[0]
            session_id = (qs.get("session_id") or ["default"])[0]
            if _browser is None:
                _json(self, 503, {"error": "not_ready"})
                return
            _json(self, 200, {"commands": _browser.commands(user_id, session_id)})
            return

        if path in ("/", "/index.html"):
            index = Path(__file__).resolve().parent / "static" / "index.html"
            if index.is_file():
                data = index.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

        _json(self, 404, {"error": "not found"})

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/editor/transcribe":
            if not GROQ_API_KEY:
                _json(self, 503, {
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
                    _json(self, 413, {"ok": False, "error": "audio exceeds the 20 MB limit"})
                    return
                transcript = _groq_transcribe(audio, mime_type)
                _json(self, 200, {
                    "ok": True,
                    "provider": "groq",
                    "model": GROQ_TRANSCRIPTION_MODEL,
                    "text": transcript,
                })
            except OverflowError as exc:
                _json(self, 413, {"ok": False, "error": str(exc)})
            except (ValueError, json.JSONDecodeError, UnicodeDecodeError, binascii.Error) as exc:
                _json(self, 400, {"ok": False, "error": str(exc)})
            except GroqTranscriptionError as exc:
                status = 429 if exc.status_code == 429 else 502
                _json(self, status, {
                    "ok": False,
                    "error": "Groq API error (" + str(exc.status_code) + "): " + str(exc),
                })
            except Exception as exc:
                _json(self, 502, {"ok": False, "error": str(exc)})
            return

        if path == "/api/editor/event":
            if not _ready or _module_a is None:
                _json(self, 503, {"ok": False, "error": "not ready"})
                return
            if not _sc_ok:
                _json(self, 503, {"ok": False, "error": "SC storage is not connected"})
                return
            try:
                data = _read_limited_json(self, 8192)
            except (ValueError, json.JSONDecodeError, UnicodeDecodeError, OverflowError) as exc:
                _json(self, 400, {"ok": False, "error": str(exc)})
                return

            property_name = data.get("property")
            value = data.get("new_value")
            if property_name not in ("theme", "speech_enabled", "voice_target"):
                _json(self, 400, {"ok": False, "error": "unsupported editor preference"})
                return
            if data.get("interface_id", "ostis_ui_editor") != "ostis_ui_editor":
                _json(self, 400, {"ok": False, "error": "invalid interface_id"})
                return
            if property_name == "theme" and value not in ("light", "dark"):
                _json(self, 400, {"ok": False, "error": "theme must be light or dark"})
                return
            if property_name == "speech_enabled" and not isinstance(value, bool):
                _json(self, 400, {"ok": False, "error": "speech_enabled must be boolean"})
                return
            if property_name == "voice_target" and (
                not isinstance(value, str) or len(value) > 512
            ):
                _json(self, 400, {"ok": False, "error": "voice_target must be a string up to 512 characters"})
                return

            user_id = str(data.get("user_id") or "student_demo_replay")
            session_id = str(data.get("session_id") or "") or None
            try:
                previous = _editor_accessibility_state(user_id)
                event = InteractionEvent(
                    id="e_" + uuid.uuid4().hex[:12],
                    user_id=user_id,
                    interface_id="ostis_ui_editor",
                    timestamp=str(data.get("timestamp") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
                    event_type=EventType.MANUAL_OVERRIDE,
                    session_id=session_id,
                    element_id="editor_accessibility_controls",
                    action_id="editor_set_" + property_name,
                    property=property_name,
                    old_value=previous.get(property_name),
                    new_value=value,
                )
                _run(_ensure_interface(event.interface_id))
                _run(_submit_event(event))
                state = _editor_accessibility_state(user_id)
                expected = None if property_name == "voice_target" and value == "" else value
                if state.get(property_name) != expected:
                    raise RuntimeError("SC did not confirm the saved preference")
                _json(self, 200, {
                    "ok": True,
                    "source": "sc-memory",
                    "event_id": event.id,
                    "state": state,
                })
            except (ValueError, KeyError) as exc:
                _json(self, 404, {"ok": False, "error": str(exc)})
            except Exception as exc:
                _json(self, 502, {"ok": False, "error": str(exc)})
            return

        if path == "/api/editor/interaction":
            if not _ready or _module_a is None:
                _json(self, 503, {"ok": False, "error": "not ready"})
                return
            if not _sc_ok or _sc_trigger_agent is None:
                _json(self, 503, {"ok": False, "error": "SC trigger agent is not connected"})
                return
            try:
                data = _read_limited_json(self, 8192)
            except (ValueError, json.JSONDecodeError, UnicodeDecodeError, OverflowError) as exc:
                _json(self, 400, {"ok": False, "error": str(exc)})
                return

            label = data.get("element_label")
            action_id = data.get("action_id")
            allowed_actions = (
                "click_control", "select_component", "select_library_type",
                "select_option", "toggle_library_group",
            )
            if not isinstance(label, str) or not label.strip() or len(label) > 200:
                _json(self, 400, {"ok": False, "error": "element_label must be 1-200 characters"})
                return
            if action_id not in allowed_actions:
                _json(self, 400, {"ok": False, "error": "unsupported action_id"})
                return
            event = InteractionEvent(
                id="e_" + uuid.uuid4().hex[:12],
                user_id=str(data.get("user_id") or "student_demo_replay"),
                interface_id="ostis_ui_editor",
                timestamp=str(data.get("timestamp") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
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
                _run(_ensure_interface(event.interface_id))
                _run(_submit_event(event))
                _json(self, 200, {
                    "ok": True,
                    "source": "sc-memory",
                    "event_id": event.id,
                    "processing_status": "processed",
                })
            except (ValueError, KeyError) as exc:
                _json(self, 404, {"ok": False, "error": str(exc), "event_id": event.id})
            except Exception as exc:
                _json(self, 502, {"ok": False, "error": str(exc), "event_id": event.id})
            return

        if path == "/api/event":
            data = _read_json(self)
            try:
                et = data.get("event_type") or data.get("type") or "ui_interaction"
                if isinstance(et, str):
                    try:
                        et = EventType(et)
                    except ValueError:
                        et = EventType.UI_INTERACTION
                event = InteractionEvent(
                    id=str(data.get("id") or uuid.uuid4().hex),
                    user_id=str(data.get("user_id") or "demo"),
                    interface_id=str(data.get("interface_id") or ""),
                    session_id=str(data.get("session_id") or "default"),
                    event_type=et,
                    timestamp=str(
                        data.get("timestamp")
                        or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                    ),
                    element_id=data.get("element_id"),
                    action_id=data.get("action_id"),
                    error_code=data.get("error_code"),
                    property=data.get("property"),
                    old_value=data.get("old_value"),
                    new_value=data.get("new_value"),
                )
            except Exception as exc:
                _json(self, 400, {"error": f"bad_event: {exc}"})
                return

            if not event.interface_id:
                _json(self, 400, {"error": "interface_id_required"})
                return

            try:
                _run(_ensure_interface(event.interface_id))
            except (ValueError, KeyError) as exc:
                _json(self, 404, {"error": str(exc)})
                return
            except Exception as exc:
                print(f"[api/event] ensure_interface: {exc}")

            try:
                _run(_submit_event(event))
                model = _run(_module_a.get_user_model(event.user_id)) if _module_a else None
                ui_state = None
                if _module_c is not None:
                    try:
                        st = _run(
                            _module_c.state(
                                event.interface_id, event.user_id, event.session_id
                            )
                        )
                        ui_state = display_state(st[1]) if st else None
                    except Exception:
                        ui_state = None
                _json(
                    self,
                    200,
                    {
                        "ok": True,
                        "sc": bool(_sc_ok),
                        "event_id": event.id,
                        "user_model": model.model_version if model else None,
                        "ui": ui_state,
                    },
                )
            except Exception as exc:
                print(f"[api/event] error: {exc}")
                _json(self, 500, {"error": str(exc)})
            return

        if path == "/api/ack":
            data = _read_json(self)
            token = data.get("token")
            success = bool(data.get("success", True))
            if _browser is None or not token:
                _json(self, 400, {"error": "bad_ack"})
                return
            _browser.acknowledge(token, success)
            _json(self, 200, {"ok": True})
            return

        _json(self, 404, {"error": "not found"})


def main() -> None:
    _start_async_loop()
    if not _ready:
        raise SystemExit("bootstrap failed")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"[server] http://{HOST}:{PORT}  sc={_sc_ok} sc_c={_sc_c_ok}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("[server] stop")


if __name__ == "__main__":
    main()
