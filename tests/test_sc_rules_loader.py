"""Unit tests for SC rule formalization bridge (no live SC required)."""

from __future__ import annotations

from module_b.rule_schema import CompareOp, TriggerKind
from module_b.sc_rules_loader import rule_dict_from_sc_payload


def test_rule_from_sc_payload_error_count():
    rule = rule_dict_from_sc_payload(
        {
            "id": "R_hint_after_2_errors",
            "description": "hints after errors",
            "priority": 1,
            "enabled": True,
            "respect_hint_hidden": True,
            "constraints": ["не изменять code_editor.content"],
            "trigger": {
                "kind": "error_count",
                "threshold": 2,
                "op": "gte",
            },
            "action": {
                "target_element_id": "hints_panel",
                "property": "visible",
                "old_value": False,
                "new_value": True,
            },
        }
    )
    assert rule is not None
    assert rule.id == "R_hint_after_2_errors"
    assert rule.trigger.kind == TriggerKind.ERROR_COUNT
    assert rule.trigger.threshold == 2.0
    assert rule.trigger.op == CompareOp.GTE
    assert rule.action.target_element_id == "hints_panel"
    assert rule.action.property == "visible"
    assert rule.action.new_value is True
    assert rule.respect_hint_hidden is True
    assert rule.priority == 1


def test_rule_from_sc_payload_concept_names():
    rule = rule_dict_from_sc_payload(
        {
            "id": "R_help",
            "trigger": {
                "kind": "concept_trigger_kind_help_count",
                "threshold": "3",
                "op": "concept_compare_op_gte",
                "require_no_success": "true",
            },
            "action": {
                "target_element_id": "history_content",
                "property": "visible",
                "old_value": "true",
                "new_value": "false",
            },
            "enabled": "true",
            "priority": "3",
        }
    )
    assert rule is not None
    assert rule.trigger.kind == TriggerKind.HELP_COUNT
    assert rule.trigger.require_no_success is True
    assert rule.action.old_value is True
    assert rule.action.new_value is False
    assert rule.priority == 3


def test_repeatable_rule_from_sc_payload():
    rule = rule_dict_from_sc_payload({
        "id": "R_demo_login_guest_reset",
        "repeatable": "true",
        "trigger": {"kind": "event_pattern", "op": "gte",
                    "action_id": "auth_guest"},
        "action": {"target_element_id": "$semantic_role:primary_action",
                   "property": "background_color", "old_value": "#16a34a",
                   "new_value": "#2f6fed"},
    })
    assert rule is not None and rule.repeatable is True


def test_rule_from_sc_payload_rejects_incomplete():
    assert rule_dict_from_sc_payload({"id": "x"}) is None
    assert rule_dict_from_sc_payload({"trigger": {}, "action": {}}) is None
