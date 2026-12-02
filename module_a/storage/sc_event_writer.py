"""Запись действий пользователя в SC (БД OSTIS) через py-sc-client."""
from __future__ import annotations
import json, logging
from dataclasses import asdict, is_dataclass
from enum import Enum
from typing import Any, Optional
from ..types import DeviceContext, EventType, InteractionEvent
logger = logging.getLogger(__name__)
EVENT_TYPE_TO_CONCEPT = {
    EventType.ERROR: "concept_error_event",
    EventType.HELP_REQUEST: "concept_help_request_event",
    EventType.BLOCK_OPEN: "concept_block_open_event",
    EventType.BLOCK_CLOSE: "concept_block_close_event",
    EventType.SUCCESSFUL_ACTION: "concept_successful_action_event",
    EventType.FOCUS: "concept_focus_event",
    EventType.BLUR: "concept_blur_event",
    EventType.MANUAL_OVERRIDE: "concept_manual_override_event",
    EventType.UI_INTERACTION: "concept_ui_interaction_event",
    EventType.TIME_SPENT: "concept_time_spent_event",
    EventType.HINT_HIDE: "concept_interaction_event",
}
def _to_jsonable(obj: Any) -> Any:
    if obj is None: return None
    if isinstance(obj, Enum): return obj.value
    if is_dataclass(obj): return {k: _to_jsonable(v) for k, v in asdict(obj).items()}
    if isinstance(obj, dict): return {k: _to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)): return [_to_jsonable(x) for x in obj]
    return obj
class ScEventWriter:
    def __init__(self, ws_url: str = "ws://127.0.0.1:8090/ws_json", idtf_prefix: str = "module_a_", *, write_json: bool = True, write_semantic: bool = True, soft_fail: bool = True) -> None:
        self.ws_url, self.idtf_prefix = ws_url, idtf_prefix
        self.write_json, self.write_semantic, self.soft_fail = write_json, write_semantic, soft_fail
        self._connected = False
        self._sys_cache: dict[str, Any] = {}
        self._payload_by_marker: dict[str, Any] = {}
    async def connect(self) -> None:
        from sc_client.client import connect, is_connected  # type: ignore
        connect(self.ws_url)
        self._connected = bool(is_connected())
        if not self._connected: raise RuntimeError("ScEventWriter: not connected")
    def is_connected(self) -> bool:
        if not self._connected: return False
        try:
            from sc_client.client import is_connected  # type: ignore
            return bool(is_connected())
        except Exception: return self._connected
    async def disconnect(self) -> None:
        try:
            from sc_client.client import disconnect  # type: ignore
            disconnect()
        except Exception: pass
        self._connected = False
    def _soft(self, op: str, err: Exception) -> None:
        logger.warning("ScEventWriter.%s: %s", op, err)
        if not self.soft_fail: raise err
    def _marker_event(self, user_id: str, event_id: str) -> str:
        return f"{self.idtf_prefix}event:{user_id}:{event_id}"
    def _marker_events_index(self, user_id: str) -> str:
        return f"{self.idtf_prefix}events_idx:{user_id}"
    def _create_string_link(self, content: str) -> Any:
        from sc_client.client import generate_elements  # type: ignore
        from sc_client.constants import sc_type  # type: ignore
        from sc_client.models import ScConstruction, ScLinkContent, ScLinkContentType  # type: ignore
        c = ScConstruction(); c.generate_link(sc_type.CONST_NODE_LINK, ScLinkContent(content, ScLinkContentType.STRING))
        r = generate_elements(c)
        if not r: raise RuntimeError("link create failed")
        return r[0]
    def _set_link_string(self, addr: Any, content: str) -> None:
        from sc_client.client import set_link_contents  # type: ignore
        from sc_client.models import ScLinkContent, ScLinkContentType  # type: ignore
        if not set_link_contents(ScLinkContent(content, ScLinkContentType.STRING, addr)):
            raise RuntimeError("link update failed")
    def _search_links(self, content: str) -> list[Any]:
        from sc_client.client import search_links_by_contents  # type: ignore
        result = search_links_by_contents(content) or []
        first = result[0] if isinstance(result, (list, tuple)) and result else result
        if first is None: return []
        if not isinstance(first, (list, tuple)): return [first]
        return [a for a in first if a is not None]
    def _get_link_data(self, addr: Any) -> Optional[str]:
        try:
            from sc_client.client import get_link_content as glc  # type: ignore
        except ImportError:
            from sc_client.client import get_link_contents as glc  # type: ignore
        try: contents = glc(addr)
        except TypeError: contents = glc([addr])
        if not contents: return None
        if not isinstance(contents, (list, tuple)): contents = [contents]
        item = contents[0]
        if hasattr(item, "data"): return str(item.data)
        if isinstance(item, dict) and "data" in item: return str(item["data"])
        return str(item) if item is not None else None
    def _write_json_payload(self, marker: str, payload: dict[str, Any]) -> None:
        payload = dict(payload); payload["__marker__"] = marker
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        old = self._search_links(marker)
        if old:
            from sc_client.client import search_by_template  # type: ignore
            from sc_client.constants import sc_type  # type: ignore
            from sc_client.models import ScTemplate  # type: ignore
            t = ScTemplate(); t.triple(old[0], sc_type.VAR_PERM_POS_ARC, sc_type.VAR_NODE_LINK >> "_p")
            pls = [row.get("_p") for row in search_by_template(t) if row.get("_p")]
            if pls:
                self._set_link_string(pls[0], raw); self._payload_by_marker[marker] = pls[0]; return
            ma = old[0]
        else:
            ma = self._create_string_link(marker)
        pa = self._create_string_link(raw)
        from sc_client.client import generate_elements  # type: ignore
        from sc_client.constants import sc_type  # type: ignore
        from sc_client.models import ScConstruction  # type: ignore
        c = ScConstruction(); c.generate_connector(sc_type.CONST_PERM_POS_ARC, ma, pa)
        if not generate_elements(c): raise RuntimeError("marker-payload link failed")
        self._payload_by_marker[marker] = pa
    def _read_json_by_marker(self, marker: str) -> Optional[dict[str, Any]]:
        addr = self._payload_by_marker.get(marker)
        if addr is not None:
            data = self._get_link_data(addr)
            if data and data.strip().startswith("{"):
                try:
                    o = json.loads(data)
                    if isinstance(o, dict): return o
                except json.JSONDecodeError: pass
        links = self._search_links(marker)
        if not links: return None
        from sc_client.client import search_by_template  # type: ignore
        from sc_client.constants import sc_type  # type: ignore
        from sc_client.models import ScTemplate  # type: ignore
        t = ScTemplate(); t.triple(links[0], sc_type.VAR_PERM_POS_ARC, sc_type.VAR_NODE_LINK >> "_p")
        for row in search_by_template(t):
            p = row.get("_p")
            if not p: continue
            data = self._get_link_data(p)
            if data and data.strip().startswith("{"):
                try:
                    o = json.loads(data)
                    if isinstance(o, dict):
                        self._payload_by_marker[marker] = p; return o
                except json.JSONDecodeError: continue
        return None
    def _create_node(self) -> Any:
        from sc_client.client import generate_elements  # type: ignore
        from sc_client.constants import sc_type  # type: ignore
        from sc_client.models import ScConstruction  # type: ignore
        c = ScConstruction(); c.generate_node(sc_type.CONST_NODE)
        r = generate_elements(c)
        if not r: raise RuntimeError("node create failed")
        return r[0]
    def _arc(self, src: Any, tgt: Any) -> Any:
        from sc_client.client import generate_elements  # type: ignore
        from sc_client.constants import sc_type  # type: ignore
        from sc_client.models import ScConstruction  # type: ignore
        c = ScConstruction(); c.generate_connector(sc_type.CONST_PERM_POS_ARC, src, tgt)
        r = generate_elements(c)
        if not r: raise RuntimeError("arc create failed")
        return r[0]
    def _resolve_system(self, sys_idtf: str) -> Optional[Any]:
        if sys_idtf in self._sys_cache: return self._sys_cache[sys_idtf]
        try:
            from sc_client.client import get_elements_by_system_identifier  # type: ignore
            addrs = get_elements_by_system_identifier(sys_idtf)
            if not addrs: return None
            addr = addrs[0] if isinstance(addrs, (list, tuple)) else addrs
            self._sys_cache[sys_idtf] = addr; return addr
        except Exception: return None
    def _link_relation(self, src: Any, rel_sys: str, value: str) -> None:
        rel = self._resolve_system(rel_sys) or self._create_string_link(rel_sys)
        vl = self._create_string_link(value)
        arc = self._arc(src, vl); self._arc(rel, arc)
    def _member_of(self, node: Any, class_sys: str) -> None:
        cls = self._resolve_system(class_sys) or self._create_string_link(class_sys)
        self._arc(cls, node)
    def _write_semantic_event(self, event: InteractionEvent) -> None:
        node = self._create_node()
        concept = EVENT_TYPE_TO_CONCEPT.get(event.event_type, "concept_interaction_event")
        self._member_of(node, concept)
        if concept != "concept_interaction_event":
            self._member_of(node, "concept_interaction_event")
        self._link_relation(node, "nrel_main_idtf", event.id)
        self._link_relation(node, "nrel_event_user", event.user_id)
        self._link_relation(node, "nrel_event_interface", event.interface_id)
        self._link_relation(node, "nrel_event_timestamp", event.timestamp)
        if event.session_id: self._link_relation(node, "nrel_event_session", event.session_id)
        if event.element_id: self._link_relation(node, "nrel_event_element", event.element_id)
        if event.error_code: self._link_relation(node, "nrel_error_code", event.error_code)
        if event.property: self._link_relation(node, "nrel_changed_property", event.property)
    async def append_event(self, event: InteractionEvent) -> None:
        if not self.is_connected():
            if self.soft_fail: return
            raise RuntimeError("not connected")
        try:
            if self.write_json:
                self._write_json_payload(self._marker_event(event.user_id, event.id), _to_jsonable(event))
                idx_m = self._marker_events_index(event.user_id)
                idx = self._read_json_by_marker(idx_m) or {"ids": []}
                ids = list(idx.get("ids") or [])
                if event.id not in ids: ids.append(event.id)
                self._write_json_payload(idx_m, {"ids": ids[-500:], "user_id": event.user_id})
            if self.write_semantic:
                self._write_semantic_event(event)
        except Exception as e:
            self._soft("append_event", e)
    async def get_events(self, user_id: str, *, from_ts: Optional[str] = None, to_ts: Optional[str] = None, limit: Optional[int] = None) -> list[InteractionEvent]:
        if not self.is_connected(): return []
        try:
            idx = self._read_json_by_marker(self._marker_events_index(user_id))
            ids = list((idx or {}).get("ids") or [])
            events: list[InteractionEvent] = []
            for eid in ids:
                data = self._read_json_by_marker(self._marker_event(user_id, eid))
                if not data: continue
                try: events.append(self._dict_to_event(data))
                except Exception: continue
            def _ts(e: InteractionEvent) -> str: return e.timestamp or ""
            if from_ts: events = [e for e in events if _ts(e) >= from_ts]
            if to_ts: events = [e for e in events if _ts(e) <= to_ts]
            events.sort(key=_ts)
            if limit is not None and limit >= 0: events = events[-limit:]
            return events
        except Exception as e:
            self._soft("get_events", e); return []
    def _dict_to_event(self, d: dict[str, Any]) -> InteractionEvent:
        et = d.get("event_type")
        if not isinstance(et, EventType): et = EventType(et)
        dc = d.get("device_context")
        device = DeviceContext(type=dc.get("type"), screen_width=dc.get("screen_width"), screen_height=dc.get("screen_height")) if isinstance(dc, dict) else None
        return InteractionEvent(id=str(d["id"]), user_id=str(d["user_id"]), interface_id=str(d["interface_id"]), event_type=et, timestamp=str(d["timestamp"]), session_id=d.get("session_id"), element_id=d.get("element_id"), error_code=d.get("error_code"), severity=d.get("severity"), message=d.get("message"), help_type=d.get("help_type"), duration_ms=d.get("duration_ms"), action_id=d.get("action_id"), property=d.get("property"), old_value=d.get("old_value"), new_value=d.get("new_value"), device_context=device)
class ActionLogLayer:
    def __init__(self, ws_url: str = "ws://127.0.0.1:8090/ws_json", *, write_json: bool = True, write_semantic: bool = True, soft_fail: bool = True) -> None:
        self._writer = ScEventWriter(ws_url=ws_url, write_json=write_json, write_semantic=write_semantic, soft_fail=soft_fail)
    async def connect(self) -> bool:
        try:
            await self._writer.connect(); return self._writer.is_connected()
        except Exception as e:
            logger.warning("ActionLogLayer.connect: %s", e); return False
    def is_ready(self) -> bool: return self._writer.is_connected()
    async def disconnect(self) -> None: await self._writer.disconnect()
    async def log(self, event: InteractionEvent) -> None:
        if not self._writer.is_connected():
            if self._writer.soft_fail: return
            raise RuntimeError("not connected")
        await self._writer.append_event(event)
    async def log_batch(self, events: list[InteractionEvent]) -> int:
        n = 0
        for e in events:
            try: await self.log(e); n += 1
            except Exception as ex: logger.warning("log_batch: %s", ex)
        return n
    async def get_user_actions(self, user_id: str, *, from_ts: Optional[str] = None, to_ts: Optional[str] = None, limit: Optional[int] = None) -> list[InteractionEvent]:
        return await self._writer.get_events(user_id, from_ts=from_ts, to_ts=to_ts, limit=limit)
    @property
    def writer(self) -> ScEventWriter: return self._writer
