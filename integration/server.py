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

    # Агент-триггер: события только из SC-очереди → A → B → C
    if USE_SC and _sc_ok:
        sc_storage = getattr(getattr(_module_a, "_storage", None), "_sc", None)
        if sc_storage is not None:
            _sc_trigger_agent = ScEventTriggerAgent(sc_storage, _module_a)
            await _sc_trigger_agent.start()
            print("[sc-agent] polling SC event trigger queue")

    _ready = True
    print("[module-a] ready (SC pipeline)" if _sc_ok else "[module-a] ready")


async def _submit_event(event: InteractionEvent) -> None:
    """Все события идут через SC-агент, если он поднят."""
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
                },
            )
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
                        "via_agent": _sc_trigger_agent is not None,
                        "ui": ui_state,
                        "packages": _packages[-5:],
                        "model": {
                            "version": model.model_version if model else None,
                            "events": model.counters.total_events if model else 0,
                            "error_rate": (
                                model.observation.recent_error_rate if model else 0
                            ),
                            "is_cold_start": model.is_cold_start if model else True,
                        },
                    },
                )
            except Exception as exc:
                _json(self, 500, {"error": str(exc)})
            return

        if path == "/api/ack":
            data = _read_json(self)
            token = data.get("token")
            success = bool(data.get("success", True))
            if _browser is not None and token:
                _browser.acknowledge(token, success)
            _json(self, 200, {"ok": True})
            return

        _json(self, 404, {"error": "not found"})


def main() -> None:
    _start_async_loop()
    if not _ready:
        print("[http] warning: bootstrap not ready yet")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    display_host = "127.0.0.1" if HOST in ("0.0.0.0", "::") else HOST
    print(f"[http] http://{display_host}:{PORT}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[http] stop")


if __name__ == "__main__":
    main()
