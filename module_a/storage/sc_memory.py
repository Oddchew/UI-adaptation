"""
Хранилище модуля A на базе sc-памяти (py-sc-client).

События и очередь адаптации хранятся как SC-графы. Профиль A и результаты
адаптации пока сериализуются в SC-link как JSON и будут перенесены на
типизированные графы отдельно. soft_fail=True по умолчанию.

Требования:
  pip install py-sc-client
  sc-server: ws://127.0.0.1:8090/ws_json
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional

from ..types import (
    AdaptationResult,
    AnimationLevel,
    DensityPreference,
    DeviceContext,
    EventType,
    ExperienceLevel,
    InteractionEvent,
    ObservationWindow,
    ThemePreference,
    UserCharacteristics,
    UserCounters,
    UserModel,
    UserPreferences,
)
from .base import IStorage

logger = logging.getLogger(__name__)


def _to_jsonable(obj: Any) -> Any:
    if obj is None:
        return None
    if isinstance(obj, Enum):
        return obj.value
    if is_dataclass(obj):
        return {k: _to_jsonable(v) for k, v in asdict(obj).items()}
    if isinstance(obj, dict):
        return {k: _to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_jsonable(x) for x in obj]
    return obj


class ScMemoryStorage(IStorage):
    def __init__(
        self,
        ws_url: str = "ws://127.0.0.1:8090/ws_json",
        idtf_prefix: str = "module_a_",
        soft_fail: bool = True,
    ) -> None:
        self.ws_url = ws_url
        self.idtf_prefix = idtf_prefix
        self.soft_fail = soft_fail
        self._connected = False
        # Temporary JSON payload indexes for the not-yet-migrated A profile/history.
        self._model_addrs: dict[str, list[Any]] = {}
        self._history_addrs: dict[str, list[Any]] = {}
        # marker -> payload link for the not-yet-migrated JSON profile/history.
        self._payload_by_marker: dict[str, Any] = {}
        self._keynodes: dict[str, Any] = {}

    # ------------------------------------------------------------------ connect
    async def connect(self) -> None:
        try:
            from sc_client.client import connect, is_connected  # type: ignore
        except ImportError as e:
            raise RuntimeError(
                "py-sc-client не установлен: pip install py-sc-client"
            ) from e
        try:
            connect(self.ws_url)
            self._connected = bool(is_connected())
            if not self._connected:
                raise RuntimeError("is_connected() is False after connect()")
            logger.info("ScMemoryStorage connected to %s", self.ws_url)
        except Exception as e:
            self._connected = False
            raise RuntimeError(f"ScMemoryStorage.connect failed: {e}") from e

    def is_connected(self) -> bool:
        if not self._connected:
            return False
        try:
            from sc_client.client import is_connected  # type: ignore

            return bool(is_connected())
        except Exception:
            return self._connected

    async def disconnect(self) -> None:
        try:
            from sc_client.client import disconnect  # type: ignore

            disconnect()
        except Exception:
            pass
        self._connected = False

    def _ensure(self) -> None:
        if not self.is_connected():
            raise RuntimeError("ScMemoryStorage: not connected. Call connect() first.")

    # ------------------------------------------------------------------ markers
    def _marker_model(self, user_id: str) -> str:
        return f"{self.idtf_prefix}model:{user_id}"

    def _marker_event(self, user_id: str, event_id: str) -> str:
        return f"{self.idtf_prefix}event:{user_id}:{event_id}"

    def _marker_history(self, user_id: str, request_id: str) -> str:
        return f"{self.idtf_prefix}hist:{user_id}:{request_id}"

    def _marker_events_index(self, user_id: str) -> str:
        return f"{self.idtf_prefix}events_idx:{user_id}"

    def _marker_history_index(self, user_id: str) -> str:
        return f"{self.idtf_prefix}history_idx:{user_id}"

    def _marker_trigger_queue(self) -> str:
        return f"{self.idtf_prefix}sc_trigger_queue"

    # ------------------------------------------------------------------ low-level API
    def _create_string_link(self, content: str) -> Any:
        """Создать sc-link со строковым содержимым без SCs-парсера."""
        from sc_client.client import generate_elements  # type: ignore
        from sc_client.constants import sc_type  # type: ignore
        from sc_client.models import ScConstruction, ScLinkContent, ScLinkContentType  # type: ignore

        construction = ScConstruction()
        link_content = ScLinkContent(content, ScLinkContentType.STRING)
        construction.generate_link(sc_type.CONST_NODE_LINK, link_content)
        result = generate_elements(construction)
        if not result:
            raise RuntimeError("generate_elements returned empty for link")
        return result[0]

    def _set_link_string(self, addr: Any, content: str) -> None:
        from sc_client.client import set_link_contents  # type: ignore
        from sc_client.models import ScLinkContent, ScLinkContentType  # type: ignore

        if not set_link_contents(ScLinkContent(content, ScLinkContentType.STRING, addr)):
            raise RuntimeError('SC link update failed')

    def _search_links(self, content: str) -> list[Any]:
        from sc_client.client import search_links_by_contents  # type: ignore

        result = search_links_by_contents(content)
        if not result:
            return []
        first = result[0] if isinstance(result, (list, tuple)) else result
        if first is None:
            return []
        if not isinstance(first, (list, tuple)):
            return [first]
        return [a for a in first if a is not None]

    def _get_link_data(self, addr: Any) -> Optional[str]:
        # Актуальный API py-sc-client: get_link_content (не get_links_contents)
        try:
            from sc_client.client import get_link_content  # type: ignore
        except ImportError:
            try:
                from sc_client.client import get_link_contents as get_link_content  # type: ignore
            except ImportError:
                from sc_client.client import get_links_contents as get_link_content  # type: ignore

        try:
            contents = get_link_content(addr)
        except TypeError:
            contents = get_link_content([addr])
        if not contents:
            return None
        # иногда возвращает один объект, не список
        if not isinstance(contents, (list, tuple)):
            contents = [contents]
        item = contents[0]
        if hasattr(item, "data"):
            return str(item.data)
        if isinstance(item, dict) and "data" in item:
            return str(item["data"])
        return str(item) if item is not None else None

    def _erase(self, addrs: list[Any]) -> None:
        if not addrs:
            return
        try:
            from sc_client.client import erase_elements  # type: ignore

            erase_elements(*addrs)
        except Exception as e:
            logger.debug("erase_elements skip: %s", e)

    def _write_json_payload(self, marker: str, payload: dict[str, Any]) -> list[Any]:
        """
        Пишет:
          1) link с содержимым = marker (для search_links_by_contents)
          2) link с содержимым = JSON (полезная нагрузка)
        Возвращает [marker_addr, payload_addr].
        """
        payload = dict(payload)
        payload["__marker__"] = marker
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(raw) > 500_000:
            raise ValueError('SC payload exceeds 500000 characters')
        old = self._json_marker(marker)
        if old:
            marker_addr, payload_addr = old
            self._set_link_string(payload_addr, raw)
            self._payload_by_marker[marker] = payload_addr
            return [marker_addr, payload_addr]
        marker_addr = self._create_string_link(marker)
        payload_addr = self._create_string_link(raw)
        from sc_client.client import generate_elements
        from sc_client.constants import sc_type
        from sc_client.models import ScConstruction
        construction = ScConstruction()
        construction.generate_connector(sc_type.CONST_PERM_POS_ARC, marker_addr, payload_addr)
        if not generate_elements(construction):
            raise RuntimeError('failed to link marker and payload')
        self._payload_by_marker[marker] = payload_addr
        return [marker_addr, payload_addr]

    def _payload_links(self, marker_addr: Any) -> list[Any]:
        from sc_client.client import search_by_template
        from sc_client.constants import sc_type
        from sc_client.models import ScTemplate
        template = ScTemplate()
        template.triple(marker_addr, sc_type.VAR_PERM_POS_ARC, sc_type.VAR_NODE_LINK >> '_payload')
        return [row.get('_payload') for row in search_by_template(template)]

    def _json_marker(self, marker: str) -> tuple[Any, Any] | None:
        """Find the marker link whose outgoing payload contains this JSON record."""
        matches: list[tuple[Any, Any]] = []
        for marker_addr in self._search_links(marker):
            payloads = self._payload_links(marker_addr)
            if len(payloads) > 1:
                raise RuntimeError('ambiguous SC payload')
            if not payloads:
                continue
            data = self._get_link_data(payloads[0])
            try:
                payload = json.loads(data) if data else None
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict) and payload.get('__marker__') == marker:
                matches.append((marker_addr, payloads[0]))
        if len(matches) > 1:
            raise RuntimeError('ambiguous SC marker')
        return matches[0] if matches else None

    def _read_json_by_marker(self, marker: str) -> Optional[dict[str, Any]]:
        # 1) локальный индекс (тот же процесс / тот же storage)
        addr = self._payload_by_marker.get(marker)
        if addr is not None:
            data = self._get_link_data(addr)
            if data and data.strip().startswith("{"):
                try:
                    obj = json.loads(data)
                    if isinstance(obj, dict):
                        return obj
                except json.JSONDecodeError:
                    pass

        # 2) marker-link существует?
        stored_marker = self._json_marker(marker)
        if stored_marker is None and addr is None:
            return None
        if stored_marker is None:
            return None
        _, payload_addr = stored_marker
        data = self._get_link_data(payload_addr)
        obj = json.loads(data) if data else None
        if not isinstance(obj, dict) or obj.get('__marker__') != marker:
            raise RuntimeError('SC payload marker mismatch')
        self._payload_by_marker[marker] = payload_addr
        return obj

    def _keynode(self, identifier: str) -> Any:
        cached = self._keynodes.get(identifier)
        if cached is not None:
            return cached
        from sc_client.client import resolve_keynodes
        from sc_client.models import ScIdtfResolveParams

        addresses = resolve_keynodes(ScIdtfResolveParams(idtf=identifier, type=None))
        if not addresses or not addresses[0] or not addresses[0].is_valid():
            raise RuntimeError(f"missing SC keynode: {identifier}")
        self._keynodes[identifier] = addresses[0]
        return addresses[0]

    def _event_node(self, marker: str) -> Any | None:
        from sc_client.client import search_by_template
        from sc_client.constants import sc_type
        from sc_client.models import ScTemplate

        event_nodes: dict[str, Any] = {}
        for marker_link in self._search_links(marker):
            template = ScTemplate()
            template.quintuple(
                sc_type.VAR_NODE >> "_event",
                sc_type.VAR_COMMON_ARC,
                marker_link,
                sc_type.VAR_PERM_POS_ARC,
                self._keynode("nrel_event_marker"),
            )
            for row in search_by_template(template):
                event_node = row.get("_event")
                event_nodes[str(event_node)] = event_node
        if len(event_nodes) > 1:
            raise RuntimeError("ambiguous semantic event marker")
        return next(iter(event_nodes.values()), None)

    def _create_semantic_relation(self, owner: Any, relation: str, value: str) -> None:
        from sc_client.client import generate_elements
        from sc_client.constants import sc_type
        from sc_client.models import ScConstruction, ScLinkContent, ScLinkContentType

        construction = ScConstruction()
        construction.generate_link(
            sc_type.CONST_NODE_LINK,
            ScLinkContent(value, ScLinkContentType.STRING),
            "_value",
        )
        construction.generate_connector(sc_type.CONST_COMMON_ARC, owner, "_value", "_attribute")
        construction.generate_connector(
            sc_type.CONST_PERM_POS_ARC,
            self._keynode(relation),
            "_attribute",
        )
        generated = generate_elements(construction)
        if len(generated) != 3 or not all(generated):
            raise RuntimeError(f"failed to write SC event relation: {relation}")

    def _member_of(self, node: Any, class_sys: str) -> None:
        from sc_client.client import generate_elements
        from sc_client.constants import sc_type
        from sc_client.models import ScConstruction

        construction = ScConstruction()
        construction.generate_connector(
            sc_type.CONST_PERM_POS_ARC,
            self._keynode(class_sys),
            node,
        )
        if not generate_elements(construction):
            raise RuntimeError(f"failed to add SC event class membership: {class_sys}")

    def _event_nodes_in_class(self, class_sys: str) -> list[Any]:
        from sc_client.client import search_by_template
        from sc_client.constants import sc_type
        from sc_client.models import ScTemplate

        template = ScTemplate()
        template.triple(
            self._keynode(class_sys),
            sc_type.VAR_PERM_POS_ARC,
            sc_type.VAR_NODE >> "_event",
        )
        return [row.get("_event") for row in search_by_template(template)]

    def _find_graph_event_by_id(self, event_id: str) -> Any | None:
        from sc_client.client import search_by_template
        from sc_client.constants import sc_type
        from sc_client.models import ScTemplate

        found: dict[str, Any] = {}
        for value_link in self._search_links(event_id):
            template = ScTemplate()
            template.quintuple(
                sc_type.VAR_NODE >> "_event",
                sc_type.VAR_COMMON_ARC,
                value_link,
                sc_type.VAR_PERM_POS_ARC,
                self._keynode("nrel_event_id"),
            )
            for row in search_by_template(template):
                event_node = row.get("_event")
                found[str(event_node)] = event_node
        if len(found) > 1:
            raise RuntimeError(f"duplicate SC event id: {event_id}")
        return next(iter(found.values()), None)

    def _event_relation_values(self, owner: Any, relation: str) -> list[str]:
        from sc_client.client import search_by_template
        from sc_client.constants import sc_type
        from sc_client.models import ScTemplate

        template = ScTemplate()
        template.quintuple(
            owner,
            sc_type.VAR_COMMON_ARC,
            sc_type.VAR_NODE_LINK >> "_value",
            sc_type.VAR_PERM_POS_ARC,
            self._keynode(relation),
        )
        return [
            value
            for row in search_by_template(template)
            if (value := self._get_link_data(row.get("_value"))) is not None
        ]

    def _event_relation(self, owner: Any, relation: str) -> Optional[str]:
        values = self._event_relation_values(owner, relation)
        if len(values) > 1:
            raise RuntimeError(f"ambiguous SC event relation: {relation}")
        return values[0] if values else None

    def _event_related_node(self, owner: Any, relation: str) -> Any | None:
        from sc_client.client import search_by_template
        from sc_client.constants import sc_type
        from sc_client.models import ScTemplate

        template = ScTemplate()
        template.quintuple(
            owner,
            sc_type.VAR_COMMON_ARC,
            sc_type.VAR_NODE >> "_target",
            sc_type.VAR_PERM_POS_ARC,
            self._keynode(relation),
        )
        rows = list(search_by_template(template))
        if len(rows) > 1:
            raise RuntimeError(f"ambiguous SC event object relation: {relation}")
        return rows[0].get("_target") if rows else None

    def _event_value(self, value: Optional[str], property_name: Optional[str]) -> Any:
        if value is None:
            return None
        if property_name == "speech_enabled":
            return value.strip().lower() in ("true", "1", "yes", "on")
        if property_name == "duration_ms":
            try:
                return int(value)
            except ValueError:
                return None
        return value

    _EVENT_TEXT_RELATIONS = (
        "nrel_event_id",
        "nrel_event_user",
        "nrel_event_interface",
        "nrel_event_timestamp",
        "nrel_event_type",
        "nrel_changed_property",
        "nrel_event_sequence_index",
        "nrel_event_session",
        "nrel_event_element",
        "nrel_event_label",
        "nrel_event_element_type",
        "nrel_event_region",
        "nrel_error_code",
        "nrel_error_severity",
        "nrel_event_message",
        "nrel_help_type",
        "nrel_duration_ms",
        "nrel_action_id",
        "nrel_old_value",
        "nrel_new_value",
        "nrel_event_target_interface",
        "nrel_event_target_element",
        "nrel_event_target_scope",
        "nrel_event_target_label",
    )

    def _read_event_text(self, event_nodes: list) -> dict:
        from sc_client.client import get_link_content, search_by_template
        from sc_client.constants import sc_type
        from sc_client.models import ScTemplate

        fields = {self._keynode(name).value: name for name in self._EVENT_TEXT_RELATIONS}
        fields_by_node = {node.value: {} for node in event_nodes}
        if not fields_by_node:
            return fields_by_node
        template = ScTemplate()
        template.triple(
            self._keynode("concept_interaction_event"),
            sc_type.VAR_PERM_POS_ARC,
            sc_type.VAR_NODE >> "_event",
        )
        template.quintuple(
            "_event", sc_type.VAR_COMMON_ARC, sc_type.VAR_NODE_LINK >> "_link",
            sc_type.VAR_PERM_POS_ARC, sc_type.VAR_NODE >> "_relation",
        )
        links = []
        for row in search_by_template(template):
            owner = row.get("_event").value
            field = fields.get(row.get("_relation").value)
            if owner in fields_by_node and field:
                links.append((owner, field, row.get("_link")))
        for start in range(0, len(links), 256):
            batch = links[start:start + 256]
            contents = get_link_content(*(link for _, _, link in batch))
            values = (
                [str(content.data) if content else None for content in contents]
                if len(contents) == len(batch)
                else [self._get_link_data(link) for _, _, link in batch]
            )
            for (owner, field, _), value in zip(batch, values):
                if value is None:
                    continue
                props = fields_by_node[owner]
                if field in props:
                    raise RuntimeError(f"ambiguous SC event relation: {field}")
                props[field] = value
        return fields_by_node

    def _graph_event_to_model(self, event_node: Any, event_text: dict | None = None) -> InteractionEvent:
        def read_relation(node, name):
            if event_text is not None and node.value in event_text:
                return event_text[node.value].get(name)
            return self._event_relation(node, name)

        event_id = read_relation(event_node, "nrel_event_id")
        user_id = read_relation(event_node, "nrel_event_user")
        interface_id = read_relation(event_node, "nrel_event_interface")
        timestamp = read_relation(event_node, "nrel_event_timestamp")
        event_type_value = read_relation(event_node, "nrel_event_type") or EventType.UI_INTERACTION.value
        try:
            event_type = EventType(event_type_value)
        except ValueError:
            event_type = EventType.UI_INTERACTION
        property_name = read_relation(event_node, "nrel_changed_property")
        previous_node = self._event_related_node(event_node, "nrel_event_previous")
        previous_event_id = (
            read_relation(previous_node, "nrel_event_id")
            if previous_node is not None
            else None
        )
        sequence_value = read_relation(event_node, "nrel_event_sequence_index")
        try:
            sequence_index = int(sequence_value) if sequence_value is not None else None
        except ValueError:
            sequence_index = None
        return InteractionEvent(
            id=event_id or str(event_node),
            user_id=user_id or "anonymous",
            interface_id=interface_id or "",
            event_type=event_type,
            timestamp=timestamp or "",
            session_id=read_relation(event_node, "nrel_event_session"),
            sequence_index=sequence_index,
            previous_event_id=previous_event_id,
            element_id=read_relation(event_node, "nrel_event_element"),
            element_label=read_relation(event_node, "nrel_event_label"),
            element_type=read_relation(event_node, "nrel_event_element_type"),
            region=read_relation(event_node, "nrel_event_region"),
            error_code=read_relation(event_node, "nrel_error_code"),
            severity=read_relation(event_node, "nrel_error_severity"),
            message=read_relation(event_node, "nrel_event_message"),
            help_type=read_relation(event_node, "nrel_help_type"),
            duration_ms=self._event_value(
                read_relation(event_node, "nrel_duration_ms"), "duration_ms"
            ),
            action_id=read_relation(event_node, "nrel_action_id"),
            property=property_name,
            old_value=self._event_value(
                read_relation(event_node, "nrel_old_value"), property_name
            ),
            new_value=self._event_value(
                read_relation(event_node, "nrel_new_value"), property_name
            ),
            target_interface_id=read_relation(
                event_node, "nrel_event_target_interface"
            ),
            target_element_id=read_relation(
                event_node, "nrel_event_target_element"
            ),
            target_scope=read_relation(event_node, "nrel_event_target_scope"),
            target_label=read_relation(event_node, "nrel_event_target_label"),
        )

    def _create_object_relation(self, owner: Any, relation: str, target: Any) -> None:
        from sc_client.client import generate_elements
        from sc_client.constants import sc_type
        from sc_client.models import ScConstruction

        construction = ScConstruction()
        construction.generate_connector(
            sc_type.CONST_COMMON_ARC, owner, target, "_attribute"
        )
        construction.generate_connector(
            sc_type.CONST_PERM_POS_ARC,
            self._keynode(relation),
            "_attribute",
        )
        if len(generate_elements(construction)) != 2:
            raise RuntimeError(f"failed to write SC object relation: {relation}")

    def _status_relation_rows(self, event_node: Any) -> list[Any]:
        from sc_client.client import search_by_template
        from sc_client.constants import sc_type
        from sc_client.models import ScTemplate

        template = ScTemplate()
        template.quintuple(
            event_node,
            sc_type.VAR_COMMON_ARC >> "_attribute",
            sc_type.VAR_NODE >> "_status",
            sc_type.VAR_PERM_POS_ARC >> "_relation_arc",
            self._keynode("nrel_event_processing_status"),
        )
        return list(search_by_template(template))

    def _set_graph_event_status(self, event_node: Any, status: str) -> None:
        from sc_client.client import erase_elements
        from sc_client.constants import sc_type

        allowed = {"recorded", "pending", "processing", "processed", "failed"}
        if status not in allowed:
            raise ValueError(f"unsupported event status: {status}")

        rows = self._status_relation_rows(event_node)
        arcs = [
            addr
            for row in rows
            for addr in (row.get("_attribute"), row.get("_relation_arc"))
        ]
        if arcs:
            erase_elements(*arcs)
        status_node = self._keynode("concept_event_processing_status_" + status)
        self._create_object_relation(event_node, "nrel_event_processing_status", status_node)

    def _queue_rows(self) -> list[Any]:
        from sc_client.client import search_by_template
        from sc_client.constants import sc_type
        from sc_client.models import ScTemplate

        template = ScTemplate()
        template.quintuple(
            self._keynode("ui_adaptation_event_trigger_queue"),
            sc_type.VAR_COMMON_ARC >> "_queue_arc",
            sc_type.VAR_NODE >> "_event",
            sc_type.VAR_PERM_POS_ARC >> "_relation_arc",
            self._keynode("nrel_queue_pending_event"),
        )
        return list(search_by_template(template))

    def _queue_event_nodes(self) -> list[Any]:
        return [row.get("_event") for row in self._queue_rows()]

    def _queue_add(self, event_node: Any) -> None:
        from sc_client.client import generate_elements
        from sc_client.constants import sc_type
        from sc_client.models import ScConstruction

        if any(str(node) == str(event_node) for node in self._queue_event_nodes()):
            return
        construction = ScConstruction()
        construction.generate_connector(
            sc_type.CONST_COMMON_ARC,
            self._keynode("ui_adaptation_event_trigger_queue"),
            event_node,
            "_queue_arc",
        )
        construction.generate_connector(
            sc_type.CONST_PERM_POS_ARC,
            self._keynode("nrel_queue_pending_event"),
            "_queue_arc",
        )
        if len(generate_elements(construction)) != 2:
            raise RuntimeError("failed to add event to the SC trigger queue")

    def _queue_remove(self, event_node: Any) -> None:
        from sc_client.client import erase_elements

        arcs = [
            addr
            for row in self._queue_rows()
            if str(row.get("_event")) == str(event_node)
            for addr in (row.get("_queue_arc"), row.get("_relation_arc"))
        ]
        if not arcs:
            return
        erase_elements(*arcs)
    def _write_event_graph(
        self, event: InteractionEvent, status: Optional[str] = None
    ) -> Any:
        from sc_client.client import generate_elements
        from sc_client.constants import sc_type
        from sc_client.models import ScConstruction

        event_node = self._find_graph_event_by_id(event.id)
        if event_node is None:
            previous_node = None
            if event.previous_event_id:
                previous_node = self._find_graph_event_by_id(event.previous_event_id)
            construction = ScConstruction()
            construction.generate_node(sc_type.CONST_NODE)
            generated = generate_elements(construction)
            if not generated or not generated[0]:
                raise RuntimeError("failed to create SC interaction event node")
            event_node = generated[0]

            event_class = {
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
                EventType.HINT_HIDE: "concept_hint_hide_event",
            }.get(event.event_type, "concept_interaction_event")
            self._member_of(event_node, "concept_interaction_event")
            if event_class != "concept_interaction_event":
                self._member_of(event_node, event_class)

            values: dict[str, Any] = {
                "nrel_event_id": event.id,
                "nrel_event_schema_version": 1,
                "nrel_event_user": event.user_id,
                "nrel_event_interface": event.interface_id,
                "nrel_event_type": event.event_type.value,
                "nrel_event_timestamp": event.timestamp,
                "nrel_event_session": event.session_id,
                "nrel_event_sequence_index": event.sequence_index,
                "nrel_event_element": event.element_id,
                "nrel_event_label": event.element_label,
                "nrel_event_element_type": event.element_type,
                "nrel_event_region": event.region,
                "nrel_error_code": event.error_code,
                "nrel_error_severity": event.severity,
                "nrel_event_message": event.message,
                "nrel_help_type": event.help_type,
                "nrel_duration_ms": event.duration_ms,
                "nrel_action_id": event.action_id,
                "nrel_changed_property": event.property,
                "nrel_old_value": event.old_value,
                "nrel_new_value": event.new_value,
                "nrel_event_target_interface": event.target_interface_id,
                "nrel_event_target_element": event.target_element_id,
                "nrel_event_target_scope": event.target_scope,
                "nrel_event_target_label": event.target_label,
            }
            for relation, value in values.items():
                if value is not None:
                    if isinstance(value, (dict, list, tuple)):
                        raise TypeError(
                            f"SC event field {relation} must be a scalar, not {type(value).__name__}"
                        )
                    self._create_semantic_relation(event_node, relation, str(value))
            if previous_node is not None:
                self._create_object_relation(event_node, "nrel_event_previous", previous_node)
                self._create_object_relation(previous_node, "nrel_event_next", event_node)
            self._set_graph_event_status(event_node, status or "recorded")
            if status == "pending":
                self._queue_add(event_node)
        elif status is not None:
            self._set_graph_event_status(event_node, status)
            if status == "pending":
                self._queue_add(event_node)
            else:
                self._queue_remove(event_node)
        return event_node

    def _persist_event(self, event: InteractionEvent) -> None:
        self._write_event_graph(event)

    def _soft(self, op: str, err: Exception) -> None:
        logger.warning("ScMemoryStorage.%s: %s", op, err)
        if not self.soft_fail:
            raise

    # ------------------------------------------------------------------ UserModel
    async def get_user_model(self, user_id: str) -> Optional[UserModel]:
        self._ensure()
        try:
            data = self._read_json_by_marker(self._marker_model(user_id))
            if not data:
                return None
            return self._dict_to_model(data)
        except Exception as e:
            self._soft("get_user_model", e)
            return None

    async def save_user_model(self, model: UserModel) -> None:
        self._ensure()
        try:
            marker = self._marker_model(model.user_id)
            addrs = self._write_json_payload(marker, _to_jsonable(model))
            self._model_addrs[model.user_id] = addrs
        except Exception as e:
            self._soft("save_user_model", e)

    # ------------------------------------------------------------------ events
    async def append_event(self, event: InteractionEvent) -> None:
        self._ensure()
        try:
            self._persist_event(event)
        except Exception as e:
            self._soft("append_event", e)

    async def enqueue_trigger_event(self, event: InteractionEvent) -> None:
        """Store the event as an SC graph and add it to the explicit SC queue."""
        self._ensure()
        self._write_event_graph(event, status="pending")

    async def get_pending_trigger_events(self, limit: int = 50) -> list[InteractionEvent]:
        self._ensure()
        nodes = self._queue_event_nodes()
        events: list[tuple[Any, InteractionEvent]] = []
        for node in nodes:
            try:
                events.append((node, self._graph_event_to_model(node)))
            except Exception:
                logger.exception("Could not read pending SC event %s", node)
        events.sort(key=lambda pair: pair[1].timestamp)

        claimed: list[InteractionEvent] = []
        for node, event in events[:max(1, limit)]:
            self._queue_remove(node)
            self._set_graph_event_status(node, "processing")
            claimed.append(event)
        return claimed

    async def recover_processing_trigger_events(self) -> None:
        """Return events left in `processing` to the durable SC queue after restart."""
        self._ensure()
        processing_node = self._keynode("concept_event_processing_status_processing")
        for event_node in self._event_nodes_in_class("concept_interaction_event"):
            rows = self._status_relation_rows(event_node)
            if any(str(row.get("_status")) == str(processing_node) for row in rows):
                self._set_graph_event_status(event_node, "pending")
                self._queue_add(event_node)

    async def complete_trigger_event(self, event: InteractionEvent) -> None:
        self._ensure()
        event_node = self._find_graph_event_by_id(event.id)
        if event_node is None:
            raise RuntimeError(f"SC event not found: {event.id}")
        self._queue_remove(event_node)
        self._set_graph_event_status(event_node, "processed")

    async def retry_trigger_event(self, event: InteractionEvent) -> None:
        self._ensure()
        event_node = self._find_graph_event_by_id(event.id)
        if event_node is None:
            raise RuntimeError(f"SC event not found: {event.id}")
        self._set_graph_event_status(event_node, "pending")
        self._queue_add(event_node)

    async def fail_trigger_event(self, event: InteractionEvent, error: str) -> None:
        self._ensure()
        event_node = self._find_graph_event_by_id(event.id)
        if event_node is None:
            raise RuntimeError(f"SC event not found: {event.id}")
        self._queue_remove(event_node)
        self._set_graph_event_status(event_node, "failed")
        self._write_or_update_event_relation(
            event_node, "nrel_event_processing_error", error[:500]
        )
    def _write_or_update_event_relation(self, owner: Any, relation: str, value: str) -> None:
        from sc_client.client import search_by_template, set_link_contents
        from sc_client.constants import sc_type
        from sc_client.models import ScLinkContent, ScLinkContentType, ScTemplate

        template = ScTemplate()
        template.quintuple(
            owner,
            sc_type.VAR_COMMON_ARC,
            sc_type.VAR_NODE_LINK >> "_value",
            sc_type.VAR_PERM_POS_ARC,
            self._keynode(relation),
        )
        rows = search_by_template(template)
        if len(rows) > 1:
            raise RuntimeError(f"ambiguous SC event relation: {relation}")
        if rows:
            if not set_link_contents(ScLinkContent(value, ScLinkContentType.STRING, rows[0].get("_value"))):
                raise RuntimeError(f"failed to update SC event relation: {relation}")
            return
        self._create_semantic_relation(owner, relation, value)

    async def get_events(
        self,
        user_id: str,
        *,
        from_ts: Optional[str] = None,
        to_ts: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> list[InteractionEvent]:
        self._ensure()
        try:
            nodes = self._event_nodes_in_class("concept_interaction_event")
            event_text = self._read_event_text(nodes)
            events = [
                self._graph_event_to_model(node, event_text)
                for node in nodes
                if (event_text[node.value].get("nrel_event_user") or "anonymous") == user_id
            ]
            if from_ts:
                events = [event for event in events if event.timestamp >= from_ts]
            if to_ts:
                events = [event for event in events if event.timestamp <= to_ts]
            events.sort(key=lambda event: event.timestamp)
            if limit is not None and limit >= 0:
                events = events[-limit:] if limit else []
            return events
        except Exception as e:
            self._soft("get_events", e)
            return []
    # ------------------------------------------------------------------ history
    async def save_adaptation_result(self, result: AdaptationResult) -> None:
        self._ensure()
        try:
            marker = self._marker_history(result.user_id, result.request_id)
            addrs = self._write_json_payload(marker, _to_jsonable(result))
            self._history_addrs.setdefault(result.user_id, []).extend(addrs)
            idx_marker = self._marker_history_index(result.user_id)
            idx = self._read_json_by_marker(idx_marker) or {'ids': []}
            ids = list(idx.get('ids') or [])
            if result.request_id not in ids:
                ids.append(result.request_id)
            self._write_json_payload(idx_marker, {'ids': ids, 'user_id': result.user_id})
        except Exception as e:
            self._soft("save_adaptation_result", e)

    async def get_adaptation_history(
        self, user_id: str, limit: int = 50
    ) -> list[AdaptationResult]:
        self._ensure()
        try:
            results: list[AdaptationResult] = []
            idx = self._read_json_by_marker(self._marker_history_index(user_id)) or {'ids': []}
            for request_id in idx.get('ids', [])[-limit:]:
                try:
                    obj = self._read_json_by_marker(self._marker_history(user_id, request_id))
                    if obj and obj.get("user_id") == user_id:
                        results.append(self._dict_to_result(obj))
                except Exception:
                    continue
            return results[-limit:]
        except Exception as e:
            self._soft("get_adaptation_history", e)
            return []

    # ------------------------------------------------------------------ reconstruct
    def _dict_to_model(self, d: dict[str, Any]) -> UserModel:
        ch = d.get("characteristics") or {}
        ctr = d.get("counters") or {}
        obs = d.get("observation") or {}
        pref = d.get("preferences") or {}
        hist_raw = d.get("adaptation_history") or []

        def _enum(cls, v, default=None):
            if v is None:
                return default
            try:
                return cls(v)
            except Exception:
                return default

        hist = []
        for h in hist_raw:
            if isinstance(h, dict):
                try:
                    hist.append(self._dict_to_result(h))
                except Exception:
                    pass

        return UserModel(
            user_id=str(d.get("user_id") or ""),
            model_version=int(d.get("model_version") or 1),
            created_at=str(d.get("created_at") or ""),
            updated_at=str(d.get("updated_at") or ""),
            is_cold_start=bool(d.get("is_cold_start", True)),
            cold_start_notified=bool(d.get("cold_start_notified", False)),
            completeness=float(d.get("completeness") or 0.0),
            characteristics=UserCharacteristics(
                experience_level=_enum(
                    ExperienceLevel, ch.get("experience_level"), ExperienceLevel.NOVICE
                ),
                preferred_density=_enum(
                    DensityPreference,
                    ch.get("preferred_density"),
                    DensityPreference.COMFORTABLE,
                ),
                accessibility_needs=list(ch.get("accessibility_needs") or []),
            ),
            counters=UserCounters(
                total_events=int(ctr.get("total_events") or 0),
                total_errors=int(ctr.get("total_errors") or 0),
                errors_by_type=dict(ctr.get("errors_by_type") or {}),
                help_requests=int(ctr.get("help_requests") or 0),
                successful_actions=int(ctr.get("successful_actions") or 0),
                block_opens=int(ctr.get("block_opens") or 0),
                block_closes=int(ctr.get("block_closes") or 0),
                manual_overrides=int(ctr.get("manual_overrides") or 0),
                total_sessions=int(ctr.get("total_sessions") or 0),
            ),
            observation=ObservationWindow(
                window_start=str(obs.get("window_start") or ""),
                window_end=str(obs.get("window_end") or ""),
                event_count=int(obs.get("event_count") or 0),
                recent_error_rate=float(obs.get("recent_error_rate") or 0.0),
                recent_help_rate=float(obs.get("recent_help_rate") or 0.0),
            ),
            preferences=UserPreferences(
                show_tooltips=pref.get("show_tooltips"),
                animation_level=_enum(AnimationLevel, pref.get("animation_level")),
                theme=_enum(ThemePreference, pref.get("theme")),
            ),
            adaptation_history=hist,
            hint_hidden_sessions=list(d.get("hint_hidden_sessions") or []),
            manual_mode_sessions=list(d.get("manual_mode_sessions") or []),
        )

    def _dict_to_event(self, d: dict[str, Any]) -> InteractionEvent:
        et = d.get("event_type")
        if not isinstance(et, EventType):
            et = EventType(et)
        dc = d.get("device_context")
        device = None
        if isinstance(dc, dict):
            device = DeviceContext(
                type=dc.get("type"),
                screen_width=dc.get("screen_width"),
                screen_height=dc.get("screen_height"),
            )
        return InteractionEvent(
            id=str(d["id"]),
            user_id=str(d["user_id"]),
            interface_id=str(d["interface_id"]),
            event_type=et,
            timestamp=str(d["timestamp"]),
            session_id=d.get("session_id"),
            element_id=d.get("element_id"),
            element_label=d.get("element_label"),
            element_type=d.get("element_type"),
            region=d.get("region"),
            error_code=d.get("error_code"),
            severity=d.get("severity"),
            message=d.get("message"),
            help_type=d.get("help_type"),
            duration_ms=d.get("duration_ms"),
            action_id=d.get("action_id"),
            property=d.get("property"),
            old_value=d.get("old_value"),
            new_value=d.get("new_value"),
            device_context=device,
        )

    def _dict_to_result(self, d: dict[str, Any]) -> AdaptationResult:
        return AdaptationResult(
            request_id=str(d["request_id"]),
            interface_id=str(d["interface_id"]),
            user_id=str(d["user_id"]),
            success=bool(d["success"]),
            applied_at=str(d["applied_at"]),
            target_element_id=d.get("target_element_id"),
            property=d.get("property"),
            old_value=d.get("old_value"),
            new_value=d.get("new_value"),
            reason=d.get("reason"),
            error_message=d.get("error_message"),
            status=d.get("status"),
            event_id=d.get("event_id"),
            source_event_ids=list(d.get("source_event_ids") or []),
            version_before=d.get("version_before"),
            version_after=d.get("version_after"),
            duration_ms=d.get("duration_ms"),
            recovery_required=bool(d.get("recovery_required", False)),
            outcome_type=d.get("outcome_type", "adaptation"),
            session_id=d.get("session_id"),
        )
