"""Загрузка декларативных правил адаптации из sc-памяти (OSTIS).

Читает экземпляры concept_adaptation_rule и связанные trigger/action
по схеме sc/adaptation_rules.scs. Результат — list[AdaptationRule],
совместимый с ModuleB / rule_engine.

При успешном чтении возвращает список SC-правил; пустой список означает, что
в базе знаний пока нет правил. None возвращается только при ошибке чтения.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Optional

from .rule_schema import (
    AdaptationRule,
    CompareOp,
    EventSequenceStep,
    RuleAction,
    RuleTrigger,
    TriggerKind,
)

logger = logging.getLogger(__name__)

_KIND_MAP = {
    "error_count": TriggerKind.ERROR_COUNT,
    "error_rate": TriggerKind.ERROR_RATE,
    "help_count": TriggerKind.HELP_COUNT,
    "success_count": TriggerKind.SUCCESS_COUNT,
    "event_count": TriggerKind.EVENT_COUNT,
    "event_pattern": TriggerKind.EVENT_PATTERN,
    "event_sequence": TriggerKind.EVENT_SEQUENCE,
    "always": TriggerKind.ALWAYS,
    "concept_trigger_kind_error_count": TriggerKind.ERROR_COUNT,
    "concept_trigger_kind_error_rate": TriggerKind.ERROR_RATE,
    "concept_trigger_kind_help_count": TriggerKind.HELP_COUNT,
    "concept_trigger_kind_success_count": TriggerKind.SUCCESS_COUNT,
    "concept_trigger_kind_event_count": TriggerKind.EVENT_COUNT,
    "concept_trigger_kind_event_pattern": TriggerKind.EVENT_PATTERN,
    "concept_trigger_kind_event_sequence": TriggerKind.EVENT_SEQUENCE,
    "concept_trigger_kind_always": TriggerKind.ALWAYS,
}

_OP_MAP = {
    "gte": CompareOp.GTE,
    "lte": CompareOp.LTE,
    "eq": CompareOp.EQ,
    "concept_compare_op_gte": CompareOp.GTE,
    "concept_compare_op_lte": CompareOp.LTE,
    "concept_compare_op_eq": CompareOp.EQ,
}

_EVENT_TYPE_IDS = {
    "concept_error_event": "error",
    "concept_help_request_event": "help_request",
    "concept_block_open_event": "block_open",
    "concept_block_close_event": "block_close",
    "concept_successful_action_event": "successful_action",
    "concept_focus_event": "focus",
    "concept_blur_event": "blur",
    "concept_manual_override_event": "manual_override",
    "concept_ui_interaction_event": "ui_interaction",
    "concept_time_spent_event": "time_spent",
    "concept_hint_hide_event": "hint_hide",
}


def _parse_bool(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    s = str(value).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    return default


def _parse_number(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _parse_sc_scalar(value: Any) -> Any:
    """Преобразовать SC-link literal в bool, число или оставить строкой."""
    if value is None:
        return None
    if isinstance(value, (bool, int, float)):
        return value
    s = str(value).strip()
    low = s.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    try:
        if "." in s:
            return float(s)
        return int(s)
    except ValueError:
        return s


def rule_dict_from_sc_payload(data: dict[str, Any]) -> Optional[AdaptationRule]:
    """Собрать AdaptationRule из распарсенных SC-графовых отношений."""
    try:
        rid = str(data.get("id") or data.get("rule_id") or "").strip()
        if not rid:
            return None
        tr = data.get("trigger") or {}
        ac = data.get("action") or {}
        kind_raw = str(tr.get("kind") or "event_count").strip()
        kind = _KIND_MAP.get(kind_raw)
        if kind is None:
            return None
        op_raw = str(tr.get("op") or "gte").strip()
        op = _OP_MAP.get(op_raw)
        if op is None:
            return None
        target = str(ac.get("target_element_id") or "").strip()
        prop = str(ac.get("property") or "").strip()
        if not target or not prop:
            return None
        if kind == TriggerKind.EVENT_PATTERN and not any(
            tr.get(key) is not None
            for key in (
                "event_type", "interface_id", "element_id", "action_id",
                "region", "property", "old_value", "new_value", "error_code",
                "help_type", "target_interface_id", "target_element_id",
                "target_scope", "target_label",
            )
        ):
            return None
        sequence = [
            EventSequenceStep(
                **{
                    key: (
                        _parse_sc_scalar(step.get(key))
                        if key in ("old_value", "new_value")
                        else step.get(key)
                    )
                    for key in EventSequenceStep.__dataclass_fields__
                }
            )
            for step in (tr.get("sequence") or [])
            if isinstance(step, dict)
        ]
        if kind == TriggerKind.EVENT_SEQUENCE and len(sequence) < 2:
            return None
        return AdaptationRule(
            id=rid,
            trigger=RuleTrigger(
                kind=kind,
                threshold=_parse_number(tr.get("threshold"), 1.0),
                op=op,
                element_id=tr.get("element_id"),
                action_id=tr.get("action_id"),
                event_type=tr.get("event_type"),
                interface_id=tr.get("interface_id"),
                region=tr.get("region"),
                property=tr.get("property"),
                old_value=_parse_sc_scalar(tr.get("old_value")),
                new_value=_parse_sc_scalar(tr.get("new_value")),
                error_code=tr.get("error_code"),
                help_type=tr.get("help_type"),
                target_interface_id=tr.get("target_interface_id"),
                target_element_id=tr.get("target_element_id"),
                target_scope=tr.get("target_scope"),
                target_label=tr.get("target_label"),
                require_no_success=_parse_bool(tr.get("require_no_success"), False),
                sequence=sequence,
            ),
            action=RuleAction(
                target_element_id=target,
                property=prop,
                new_value=_parse_sc_scalar(ac.get("new_value")),
                old_value=_parse_sc_scalar(ac.get("old_value")),
            ),
            priority=int(_parse_number(data.get("priority"), 100)),
            enabled=_parse_bool(data.get("enabled"), True),
            repeatable=_parse_bool(data.get("repeatable"), False),
            description=str(data.get("description") or ""),
            respect_hint_hidden=_parse_bool(data.get("respect_hint_hidden"), False),
            constraints=list(data.get("constraints") or []),
        )
    except Exception as exc:
        logger.warning("sc_rules_loader: skip malformed rule payload: %s", exc)
        return None


def _open_sc_writer(url: str, soft_fail: bool):
    from module_a.storage.sc_event_writer import ScEventWriter
    from sc_client.client import is_connected

    writer = ScEventWriter(
        ws_url=url,
        write_json=False,
        write_semantic=False,
        soft_fail=soft_fail,
    )
    already_connected = bool(is_connected())
    if already_connected:
        writer._connected = True
    return writer, already_connected


def _sc_keynode(writer: Any, identifier: str) -> Any:
    addr = writer._resolve_system(identifier)  # noqa: SLF001
    if addr is None:
        raise RuntimeError(f"missing SC keynode: {identifier}")
    return addr


def _sc_members(writer: Any, class_id: str) -> list[Any]:
    from sc_client.client import search_by_template
    from sc_client.constants import sc_type
    from sc_client.models import ScTemplate

    template = ScTemplate()
    template.triple(
        _sc_keynode(writer, class_id),
        sc_type.VAR_PERM_POS_ARC,
        sc_type.VAR_NODE >> "_member",
    )
    return [row.get("_member") for row in search_by_template(template)]


def _sc_scalar_values(writer: Any, owner: Any, relation_id: str) -> list[str]:
    from sc_client.client import search_by_template
    from sc_client.constants import sc_type
    from sc_client.models import ScTemplate

    template = ScTemplate()
    template.quintuple(
        owner,
        sc_type.VAR_COMMON_ARC,
        sc_type.VAR_NODE_LINK >> "_value",
        sc_type.VAR_PERM_POS_ARC,
        _sc_keynode(writer, relation_id),
    )
    values: list[str] = []
    for row in search_by_template(template):
        value = writer._get_link_data(row.get("_value"))  # noqa: SLF001
        if value is not None:
            values.append(value)
    return values


def _sc_scalar(writer: Any, owner: Any, relation_id: str) -> Optional[str]:
    values = _sc_scalar_values(writer, owner, relation_id)
    if len(values) > 1:
        raise RuntimeError(f"ambiguous SC rule relation: {relation_id}")
    return values[0] if values else None


def _sc_related_node(writer: Any, owner: Any, relation_id: str) -> Any | None:
    from sc_client.client import search_by_template
    from sc_client.constants import sc_type
    from sc_client.models import ScTemplate

    template = ScTemplate()
    template.quintuple(
        owner,
        sc_type.VAR_COMMON_ARC,
        sc_type.VAR_NODE >> "_target",
        sc_type.VAR_PERM_POS_ARC,
        _sc_keynode(writer, relation_id),
    )
    rows = search_by_template(template)
    if len(rows) > 1:
        raise RuntimeError(f"ambiguous SC rule relation: {relation_id}")
    return rows[0].get("_target") if rows else None


def _sc_related_nodes(writer: Any, owner: Any, relation_id: str) -> list[Any]:
    from sc_client.client import search_by_template
    from sc_client.constants import sc_type
    from sc_client.models import ScTemplate

    template = ScTemplate()
    template.quintuple(
        owner,
        sc_type.VAR_COMMON_ARC,
        sc_type.VAR_NODE >> "_target",
        sc_type.VAR_PERM_POS_ARC,
        _sc_keynode(writer, relation_id),
    )
    return [row.get("_target") for row in search_by_template(template)]


def _sc_concept_value(
    writer: Any,
    owner: Any,
    relation_id: str,
    candidates: dict[str, str],
) -> Optional[str]:
    target = _sc_related_node(writer, owner, relation_id)
    if target is None:
        return None
    for identifier, value in candidates.items():
        candidate = writer._resolve_system(identifier)  # noqa: SLF001
        if candidate is not None and str(candidate) == str(target):
            return value
    return None


def _read_sc_rule_graphs(writer: Any) -> list[AdaptationRule]:
    rules: list[AdaptationRule] = []
    kind_ids = {
        "concept_trigger_kind_error_count": "error_count",
        "concept_trigger_kind_error_rate": "error_rate",
        "concept_trigger_kind_help_count": "help_count",
        "concept_trigger_kind_success_count": "success_count",
        "concept_trigger_kind_event_count": "event_count",
        "concept_trigger_kind_event_pattern": "event_pattern",
        "concept_trigger_kind_event_sequence": "event_sequence",
        "concept_trigger_kind_always": "always",
    }
    op_ids = {
        "concept_compare_op_gte": "gte",
        "concept_compare_op_lte": "lte",
        "concept_compare_op_eq": "eq",
    }
    event_type_ids = _EVENT_TYPE_IDS

    for rule_node in _sc_members(writer, "concept_adaptation_rule"):
        try:
            rule_id = _sc_scalar(writer, rule_node, "nrel_rule_id")
            trigger_node = _sc_related_node(writer, rule_node, "nrel_rule_has_trigger")
            action_node = _sc_related_node(writer, rule_node, "nrel_rule_has_action")
            if not rule_id or trigger_node is None or action_node is None:
                continue

            kind = _sc_concept_value(
                writer, trigger_node, "nrel_trigger_kind", kind_ids
            )
            op = _sc_concept_value(writer, trigger_node, "nrel_trigger_op", op_ids)
            if not kind or not op:
                continue

            sequence_steps = []
            for step_node in _sc_related_nodes(
                writer, trigger_node, "nrel_trigger_sequence_step"
            ):
                position_value = _sc_scalar(writer, step_node, "nrel_sequence_position")
                try:
                    position = int(position_value) if position_value is not None else 0
                except ValueError:
                    position = 0
                sequence_steps.append((position, {
                    "event_type": _sc_concept_value(
                        writer, step_node, "nrel_sequence_event_type", event_type_ids
                    ),
                    "interface_id": _sc_scalar(writer, step_node, "nrel_sequence_interface_id"),
                    "element_id": _sc_scalar(writer, step_node, "nrel_sequence_element_id"),
                    "action_id": _sc_scalar(writer, step_node, "nrel_sequence_action_id"),
                    "region": _sc_scalar(writer, step_node, "nrel_sequence_region"),
                    "property": _sc_scalar(writer, step_node, "nrel_sequence_property"),
                    "old_value": _sc_scalar(writer, step_node, "nrel_sequence_old_value"),
                    "new_value": _sc_scalar(writer, step_node, "nrel_sequence_new_value"),
                    "error_code": _sc_scalar(writer, step_node, "nrel_sequence_error_code"),
                    "help_type": _sc_scalar(writer, step_node, "nrel_sequence_help_type"),
                    "target_interface_id": _sc_scalar(writer, step_node, "nrel_sequence_target_interface"),
                    "target_element_id": _sc_scalar(writer, step_node, "nrel_sequence_target_element"),
                    "target_scope": _sc_scalar(writer, step_node, "nrel_sequence_target_scope"),
                    "target_label": _sc_scalar(writer, step_node, "nrel_sequence_target_label"),
                }))
            sequence_steps.sort(key=lambda item: item[0])

            payload = {
                "id": rule_id,
                "description": _sc_scalar(writer, rule_node, "nrel_rule_description") or "",
                "priority": _sc_scalar(writer, rule_node, "nrel_rule_priority") or 100,
                "enabled": _sc_scalar(writer, rule_node, "nrel_rule_enabled"),
                "repeatable": _sc_scalar(writer, rule_node, "nrel_rule_repeatable"),
                "respect_hint_hidden": _sc_scalar(
                    writer, rule_node, "nrel_rule_respect_hint_hidden"
                ),
                "constraints": _sc_scalar_values(
                    writer, rule_node, "nrel_rule_constraint"
                ),
                "trigger": {
                    "kind": kind,
                    "threshold": _sc_scalar(
                        writer, trigger_node, "nrel_trigger_threshold"
                    ) or 1,
                    "op": op,
                    "element_id": _sc_scalar(
                        writer, trigger_node, "nrel_trigger_element_id"
                    ),
                    "action_id": _sc_scalar(
                        writer, trigger_node, "nrel_trigger_action_id"
                    ),
                    "event_type": _sc_concept_value(
                        writer, trigger_node, "nrel_trigger_event_type", event_type_ids
                    ),
                    "interface_id": _sc_scalar(
                        writer, trigger_node, "nrel_trigger_interface_id"
                    ),
                    "region": _sc_scalar(
                        writer, trigger_node, "nrel_trigger_region"
                    ),
                    "property": _sc_scalar(
                        writer, trigger_node, "nrel_trigger_property"
                    ),
                    "old_value": _sc_scalar(
                        writer, trigger_node, "nrel_trigger_old_value"
                    ),
                    "new_value": _sc_scalar(
                        writer, trigger_node, "nrel_trigger_new_value"
                    ),
                    "error_code": _sc_scalar(
                        writer, trigger_node, "nrel_trigger_error_code"
                    ),
                    "help_type": _sc_scalar(
                        writer, trigger_node, "nrel_trigger_help_type"
                    ),
                    "target_interface_id": _sc_scalar(
                        writer, trigger_node, "nrel_trigger_target_interface"
                    ),
                    "target_element_id": _sc_scalar(
                        writer, trigger_node, "nrel_trigger_target_element"
                    ),
                    "target_scope": _sc_scalar(
                        writer, trigger_node, "nrel_trigger_target_scope"
                    ),
                    "target_label": _sc_scalar(
                        writer, trigger_node, "nrel_trigger_target_label"
                    ),
                    "require_no_success": _sc_scalar(
                        writer, trigger_node, "nrel_trigger_require_no_success"
                    ),
                    "sequence": [step for _, step in sequence_steps],
                },
                "action": {
                    "target_element_id": _sc_scalar(
                        writer, action_node, "nrel_action_target_element"
                    ),
                    "property": _sc_scalar(
                        writer, action_node, "nrel_action_property"
                    ),
                    "old_value": _sc_scalar(
                        writer, action_node, "nrel_action_old_value"
                    ),
                    "new_value": _sc_scalar(
                        writer, action_node, "nrel_action_new_value"
                    ),
                },
            }
            rule = rule_dict_from_sc_payload(payload)
            if rule is not None:
                rules.append(rule)
        except Exception as exc:
            logger.warning("sc_rules_loader: skip malformed SC rule graph: %s", exc)
    return rules


def _create_sc_scalar_relation(writer: Any, owner: Any, relation_id: str, value: Any) -> None:
    from sc_client.client import generate_elements
    from sc_client.constants import sc_type
    from sc_client.models import ScConstruction, ScLinkContent, ScLinkContentType

    relation = _sc_keynode(writer, relation_id)
    construction = ScConstruction()
    construction.generate_link(
        sc_type.CONST_NODE_LINK,
        ScLinkContent(str(value), ScLinkContentType.STRING),
        "_value",
    )
    construction.generate_connector(
        sc_type.CONST_COMMON_ARC, owner, "_value", "_attribute"
    )
    construction.generate_connector(
        sc_type.CONST_PERM_POS_ARC, relation, "_attribute"
    )
    if len(generate_elements(construction)) != 3:
        raise RuntimeError(f"failed to write SC rule relation: {relation_id}")


def _create_sc_object_relation(
    writer: Any, owner: Any, relation_id: str, target: Any
) -> None:
    from sc_client.client import generate_elements
    from sc_client.constants import sc_type
    from sc_client.models import ScConstruction

    relation = _sc_keynode(writer, relation_id)
    construction = ScConstruction()
    construction.generate_connector(
        sc_type.CONST_COMMON_ARC, owner, target, "_attribute"
    )
    construction.generate_connector(
        sc_type.CONST_PERM_POS_ARC, relation, "_attribute"
    )
    if len(generate_elements(construction)) != 2:
        raise RuntimeError(f"failed to write SC rule relation: {relation_id}")


def _seed_sc_rule_graph(writer: Any, rule: AdaptationRule) -> None:
    rule_node = writer._create_node()  # noqa: SLF001
    trigger_node = writer._create_node()  # noqa: SLF001
    action_node = writer._create_node()  # noqa: SLF001
    writer._member_of(rule_node, "concept_adaptation_rule")  # noqa: SLF001
    writer._member_of(trigger_node, "concept_rule_trigger")  # noqa: SLF001
    writer._member_of(action_node, "concept_rule_action")  # noqa: SLF001

    for relation, value in (
        ("nrel_rule_id", rule.id),
        ("nrel_rule_description", rule.description),
        ("nrel_rule_priority", rule.priority),
        ("nrel_rule_enabled", str(rule.enabled).lower()),
        ("nrel_rule_repeatable", str(rule.repeatable).lower()),
        ("nrel_rule_respect_hint_hidden", str(rule.respect_hint_hidden).lower()),
    ):
        _create_sc_scalar_relation(writer, rule_node, relation, value)
    for constraint in rule.constraints:
        _create_sc_scalar_relation(writer, rule_node, "nrel_rule_constraint", constraint)

    _create_sc_object_relation(writer, rule_node, "nrel_rule_has_trigger", trigger_node)
    _create_sc_object_relation(writer, rule_node, "nrel_rule_has_action", action_node)
    _create_sc_object_relation(
        writer,
        trigger_node,
        "nrel_trigger_kind",
        _sc_keynode(writer, "concept_trigger_kind_" + rule.trigger.kind.value),
    )
    _create_sc_scalar_relation(
        writer, trigger_node, "nrel_trigger_threshold", rule.trigger.threshold
    )
    _create_sc_object_relation(
        writer,
        trigger_node,
        "nrel_trigger_op",
        _sc_keynode(writer, "concept_compare_op_" + rule.trigger.op.value),
    )
    for relation, value in (
        ("nrel_trigger_element_id", rule.trigger.element_id),
        ("nrel_trigger_action_id", rule.trigger.action_id),
        ("nrel_trigger_interface_id", rule.trigger.interface_id),
        ("nrel_trigger_region", rule.trigger.region),
        ("nrel_trigger_property", rule.trigger.property),
        ("nrel_trigger_old_value", rule.trigger.old_value),
        ("nrel_trigger_new_value", rule.trigger.new_value),
        ("nrel_trigger_error_code", rule.trigger.error_code),
        ("nrel_trigger_help_type", rule.trigger.help_type),
        ("nrel_trigger_target_interface", rule.trigger.target_interface_id),
        ("nrel_trigger_target_element", rule.trigger.target_element_id),
        ("nrel_trigger_target_scope", rule.trigger.target_scope),
        ("nrel_trigger_target_label", rule.trigger.target_label),
        ("nrel_trigger_require_no_success", str(rule.trigger.require_no_success).lower()),
    ):
        if value is not None:
            _create_sc_scalar_relation(writer, trigger_node, relation, value)
    if rule.trigger.event_type is not None:
        event_type_id = next(
            (
                identifier
                for identifier, value in _EVENT_TYPE_IDS.items()
                if value == rule.trigger.event_type
            ),
            None,
        )
        if event_type_id is None:
            raise ValueError(f"unsupported event type in SC rule: {rule.trigger.event_type}")
        _create_sc_object_relation(
            writer,
            trigger_node,
            "nrel_trigger_event_type",
            _sc_keynode(writer, event_type_id),
        )
    for position, step in enumerate(rule.trigger.sequence, start=1):
        step_node = writer._create_node()  # noqa: SLF001
        writer._member_of(step_node, "concept_event_sequence_step")  # noqa: SLF001
        _create_sc_object_relation(
            writer, trigger_node, "nrel_trigger_sequence_step", step_node
        )
        _create_sc_scalar_relation(writer, step_node, "nrel_sequence_position", position)
        for relation, value in (
            ("nrel_sequence_interface_id", step.interface_id),
            ("nrel_sequence_element_id", step.element_id),
            ("nrel_sequence_action_id", step.action_id),
            ("nrel_sequence_region", step.region),
            ("nrel_sequence_property", step.property),
            ("nrel_sequence_old_value", step.old_value),
            ("nrel_sequence_new_value", step.new_value),
            ("nrel_sequence_error_code", step.error_code),
            ("nrel_sequence_help_type", step.help_type),
            ("nrel_sequence_target_interface", step.target_interface_id),
            ("nrel_sequence_target_element", step.target_element_id),
            ("nrel_sequence_target_scope", step.target_scope),
            ("nrel_sequence_target_label", step.target_label),
        ):
            if value is not None:
                _create_sc_scalar_relation(writer, step_node, relation, value)
        if step.event_type is not None:
            event_type_id = next(
                (
                    identifier
                    for identifier, value in _EVENT_TYPE_IDS.items()
                    if value == step.event_type
                ),
                None,
            )
            if event_type_id is None:
                raise ValueError(
                    f"unsupported event type in SC sequence step: {step.event_type}"
                )
            _create_sc_object_relation(
                writer,
                step_node,
                "nrel_sequence_event_type",
                _sc_keynode(writer, event_type_id),
            )
    for relation, value in (
        ("nrel_action_target_element", rule.action.target_element_id),
        ("nrel_action_property", rule.action.property),
        ("nrel_action_new_value", rule.action.new_value),
    ):
        _create_sc_scalar_relation(writer, action_node, relation, value)
    if rule.action.old_value is not None:
        _create_sc_scalar_relation(
            writer, action_node, "nrel_action_old_value", rule.action.old_value
        )


async def load_rules_from_sc(
    ws_url: Optional[str] = None,
    *,
    soft_fail: bool = True,
) -> Optional[list[AdaptationRule]]:
    """Read formal rule, trigger, and action graphs from SC-memory."""
    url = ws_url or os.environ.get("SC_WS_URL", "ws://127.0.0.1:8090/ws_json")
    writer = None
    already_connected = False
    try:
        writer, already_connected = _open_sc_writer(url, soft_fail)
        if not already_connected:
            await writer.connect()
        rules = _read_sc_rule_graphs(writer)
        return rules
    except Exception as exc:
        if not soft_fail:
            raise
        logger.warning("sc_rules_loader: graph read failed: %s", exc)
        return None
    finally:
        if writer is not None and not already_connected:
            try:
                await writer.disconnect()
            except Exception:
                pass


async def seed_default_rules_to_sc(
    rules: list[AdaptationRule],
    ws_url: Optional[str] = None,
    *,
    soft_fail: bool = True,
) -> bool:
    """Seed missing defaults as SC rule graphs, never as JSON link payloads."""
    url = ws_url or os.environ.get("SC_WS_URL", "ws://127.0.0.1:8090/ws_json")
    writer = None
    already_connected = False
    try:
        writer, already_connected = _open_sc_writer(url, soft_fail)
        if not already_connected:
            await writer.connect()
        existing = {
            rule.id for rule in _read_sc_rule_graphs(writer)
        }
        for rule in rules:
            if rule.id not in existing:
                _seed_sc_rule_graph(writer, rule)
                existing.add(rule.id)
        return True
    except Exception as exc:
        if not soft_fail:
            raise
        logger.warning("sc_rules_loader: graph seed failed: %s", exc)
        return False
    finally:
        if writer is not None and not already_connected:
            try:
                await writer.disconnect()
            except Exception:
                pass
