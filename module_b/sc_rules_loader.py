"""Загрузка декларативных правил адаптации из sc-памяти (OSTIS).

Читает экземпляры concept_adaptation_rule и связанные trigger/action
по схеме sc/adaptation_rules.scs. Результат — list[AdaptationRule],
совместимый с ModuleB / rule_engine.

При недоступности SC или пустом наборе возвращает None (вызывающий
код использует DEFAULT_RULES / JSON).
"""

from __future__ import annotations

import logging
import os
from typing import Any, Optional

from .rule_schema import (
    AdaptationRule,
    CompareOp,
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
    "always": TriggerKind.ALWAYS,
    "concept_trigger_kind_error_count": TriggerKind.ERROR_COUNT,
    "concept_trigger_kind_error_rate": TriggerKind.ERROR_RATE,
    "concept_trigger_kind_help_count": TriggerKind.HELP_COUNT,
    "concept_trigger_kind_success_count": TriggerKind.SUCCESS_COUNT,
    "concept_trigger_kind_event_count": TriggerKind.EVENT_COUNT,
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


def _parse_jsonish(value: Any) -> Any:
    """Восстановить bool/int/float из строкового SC-link."""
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


def rule_dict_from_sc_payload(data: dict[str, Any]) -> Optional[AdaptationRule]::
    """Собрать AdaptationRule из плоского словаря (JSON-маркер или ручной разбор)."""
    try:
        rid = str(data.get("id") or data.get("rule_id") or "").strip()
        if not rid:
            return None
        tr = data.get("trigger") or {}
        ac = data.get("action") or {}
        kind_raw = str(tr.get("kind") or "event_count").strip()
        kind = _KIND_MAP.get(kind_raw, TriggerKind.EVENT_COUNT)
        op_raw = str(tr.get("op") or "gte").strip()
        op = _OP_MAP.get(op_raw, CompareOp.GTE)
        target = str(ac.get("target_element_id") or "").strip()
        prop = str(ac.get("property") or "").strip()
        if not target or not prop:
            return None
        return AdaptationRule(
            id=rid,
            trigger=RuleTrigger(
                kind=kind,
                threshold=_parse_number(tr.get("threshold"), 1.0),
                op=op,
                element_id=tr.get("element_id"),
                action_id=tr.get("action_id"),
                require_no_success=_parse_bool(tr.get("require_no_success"), False),
            ),
            action=RuleAction(
                target_element_id=target,
                property=prop,
                new_value=_parse_jsonish(ac.get("new_value")),
                old_value=_parse_jsonish(ac.get("old_value")),
            ),
            priority=int(_parse_number(data.get("priority"), 100)),
            enabled=_parse_bool(data.get("enabled"), True),
            description=str(data.get("description") or ""),
            respect_hint_hidden=_parse_bool(data.get("respect_hint_hidden"), False),
            constraints=list(data.get("constraints") or []),
        )
    except Exception as exc:
        logger.warning("sc_rules_loader: skip malformed rule payload: %s", exc)
        return None


async def load_rules_from_sc(
    ws_url: Optional[str] = None,
    *,
    soft_fail: bool = True,
) -> Optional[list[AdaptationRule]]:
    """Загрузить правила из SC.

    Стратегия (как у событий Module A):
      1) JSON-маркер module_b_rules:catalog — список dict;
      2) если пусто — None (fallback на DEFAULT_RULES / файл).

    Запись экземпляров из adaptation_rules.scs в runtime выполняется
    отдельным seed-скриптом / bootstrap KB; здесь читаем runtime-каталог.
    """
    url = ws_url or os.environ.get("SC_WS_URL", "ws://127.0.0.1:8090/ws_json")
    try:
        from module_a.storage.sc_event_writer import ScEventWriter
    except Exception as exc:
        if not soft_fail:
            raise
        logger.warning("sc_rules_loader: cannot import ScEventWriter: %s", exc)
        return None

    writer = ScEventWriter(ws_url=url, write_json=True, write_semantic=False, soft_fail=soft_fail)
    try:
        await writer.connect()
        if not writer.is_connected():
            if not soft_fail:
                raise RuntimeError(f"SC not connected at {url}")
            return None
        payload = writer._read_json_by_marker("module_b_rules:catalog")  # noqa: SLF001
        if not payload:
            logger.info("sc_rules_loader: no module_b_rules:catalog in SC")
            return None
        items = payload.get("rules") if isinstance(payload, dict) else payload
        if not isinstance(items, list) or not items:
            return None
        rules: list[AdaptationRule] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            rule = rule_dict_from_sc_payload(item)
            if rule is not None:
                rules.append(rule)
        if not rules:
            return None
        logger.info("sc_rules_loader: loaded %d rules from SC", len(rules))
        return rules
    except Exception as exc:
        if not soft_fail:
            raise
        logger.warning("sc_rules_loader: load failed: %s", exc)
        return None
    finally:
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
    """Записать каталог правил в SC (JSON-маркер module_b_rules:catalog)."""
    url = ws_url or os.environ.get("SC_WS_URL", "ws://127.0.0.1:8090/ws_json")
    try:
        from module_a.storage.sc_event_writer import ScEventWriter
    except Exception as exc:
        if not soft_fail:
            raise
        logger.warning("sc_rules_loader: seed import failed: %s", exc)
        return False

    writer = ScEventWriter(ws_url=url, write_json=True, write_semantic=False, soft_fail=soft_fail)
    try:
        await writer.connect()
        if not writer.is_connected():
            return False
        catalog = {"rules": [r.to_dict() for r in rules], "version": 1}
        writer._write_json_payload("module_b_rules:catalog", catalog)  # noqa: SLF001
        logger.info("sc_rules_loader: seeded %d rules to SC", len(rules))
        return True
    except Exception as exc:
        if not soft_fail:
            raise
        logger.warning("sc_rules_loader: seed failed: %s", exc)
        return False
    finally:
        try:
            await writer.disconnect()
        except Exception:
            pass
