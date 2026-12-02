#!/usr/bin/env python3
"""Тесты Модуля B (решение об адаптации + декларативные правила)."""

from __future__ import annotations

import asyncio
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from module_a.types import (
    EventType,
    InteractionEvent,
    ObservationWindow,
    PackageAtoB,
    PackageTrigger,
    UserCounters,
    UserModel,
    UserPreferences,
    UserCharacteristics,
)
from module_b import ModuleB, DecisionStatus, RejectReason

passed = failed = 0
errors: list[str] = []


def assert_(cond: bool, msg: str) -> None:
    global passed, failed
    if cond:
        passed += 1
        print(".", end="", flush=True)
    else:
        failed += 1
        errors.append(msg)
        print("F", end="", flush=True)


def make_pkg(
    *,
    errors: int = 0,
    helps: int = 0,
    successes: int = 0,
    cold: bool = False,
    manual: bool = False,
    error_rate: float = 0.0,
    n_pad: int = 0,
) -> PackageAtoB:
    evs: list[InteractionEvent] = []
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    for i in range(errors):
        evs.append(
            InteractionEvent(
                id=f"err{i}_{uuid.uuid4().hex[:4]}",
                user_id="u1",
                interface_id="python_tutor_task_1",
                event_type=EventType.ERROR,
                timestamp=ts,
                element_id="hints_panel",
                error_code="validation",
            )
        )
    for i in range(helps):
        evs.append(
            InteractionEvent(
                id=f"help{i}_{uuid.uuid4().hex[:4]}",
                user_id="u1",
                interface_id="python_tutor_task_1",
                event_type=EventType.HELP_REQUEST,
                timestamp=ts,
            )
        )
    for i in range(successes):
        evs.append(
            InteractionEvent(
                id=f"ok{i}_{uuid.uuid4().hex[:4]}",
                user_id="u1",
                interface_id="python_tutor_task_1",
                event_type=EventType.SUCCESSFUL_ACTION,
                timestamp=ts,
                action_id="check_run",
            )
        )
    for i in range(n_pad):
        evs.append(
            InteractionEvent(
                id=f"pad{i}_{uuid.uuid4().hex[:4]}",
                user_id="u1",
                interface_id="python_tutor_task_1",
                event_type=EventType.FOCUS,
                timestamp=ts,
            )
        )
    model = UserModel(
        user_id="u1",
        model_version=2,
        is_cold_start=cold,
        counters=UserCounters(
            total_events=len(evs),
            total_errors=errors,
            help_requests=helps,
            successful_actions=successes,
        ),
        observation=ObservationWindow(
            event_count=len(evs),
            recent_error_rate=error_rate if error_rate else (errors / max(len(evs), 1)),
        ),
        preferences=UserPreferences(),
        characteristics=UserCharacteristics(),
    )
    return PackageAtoB(
        user_id="u1",
        interface_id="python_tutor_task_1",
        model_version=2,
        model_snapshot=model,
        observation_window={"event_count": len(evs)},
        interaction_events=evs,
        manual_override=manual,
        trigger=PackageTrigger.COLD_START if cold else PackageTrigger.THRESHOLD,
        timestamp=ts,
    )


async def run() -> None:
    global passed, failed
    print("Module B suite\n")
    b = ModuleB()
    b.set_version_provider(lambda _: 'ui_v1')

    r = await b.decide(make_pkg(errors=5, n_pad=3, manual=True))
    assert_(r.status == DecisionStatus.REJECTED and r.reject_reason == RejectReason.MANUAL_OVERRIDE, "manual")

    r = await b.decide(make_pkg(errors=5, n_pad=3, cold=True))
    assert_(r.status == DecisionStatus.COMMAND, "cold-start package with at least three events")

    r = await b.decide(make_pkg(errors=1))
    assert_(
        r.status == DecisionStatus.REJECTED and r.reject_reason == RejectReason.INSUFFICIENT_DATA,
        "insufficient",
    )

    b.reset_anti_flicker()
    r = await b.decide(make_pkg(errors=3, n_pad=1))
    assert_(r.status == DecisionStatus.COMMAND and r.command is not None, "R1 command")
    assert_(r.command is not None and r.command.rule_id == "R_hint_after_2_errors", "R1 rule")
    assert_(r.command is not None and r.command.target_semantic_role == "assistance_region", "R1 target")
    assert_(r.command is not None and r.command.property == "visible" and r.command.new_value is True, "R1 val")

    async def applied(cmd):
        from types import SimpleNamespace
        return SimpleNamespace(status='applied')
    b.set_command_handler(applied)
    await b.handle_package(make_pkg(errors=3, n_pad=1))
    r2 = await b.decide(make_pkg(errors=3, n_pad=1))
    assert_(
        r2.status == DecisionStatus.REJECTED and r2.reject_reason == RejectReason.NO_RULE_MATCHED,
        "anti-flicker",
    )

    b.reset_anti_flicker()
    no_change_calls = []

    async def already_satisfied(cmd):
        no_change_calls.append(cmd)
        return SimpleNamespace(status="rejected", failure_reason="no_change_required")

    b.set_command_handler(already_satisfied)
    first_no_change = await b.handle_package(make_pkg(errors=3, n_pad=1))
    second_no_change = await b.handle_package(make_pkg(errors=3, n_pad=1))
    assert_(first_no_change is not None, "no-change rule first command")
    assert_(
        second_no_change is None and len(no_change_calls) == 1,
        f"no-change anti-flicker expected 1 command, got {len(no_change_calls)}; "
        f"second_command={second_no_change is not None}",
    )

    b.reset_anti_flicker()
    r = await b.decide(make_pkg(helps=4))
    assert_(r.status == DecisionStatus.COMMAND and r.command is not None, "history command")
    assert_(r.command is not None and r.command.rule_id == "R_collapse_history_on_help_without_check", "history rule")
    assert_(r.command is not None and r.command.target_semantic_role == "history_region" and r.command.property == "visible" and r.command.new_value is False, "history property")

    b.reset_anti_flicker()
    r = await b.decide(make_pkg(successes=3))
    assert_(
        r.status == DecisionStatus.REJECTED and r.reject_reason == RejectReason.NO_RULE_MATCHED,
        "no match",
    )

    b.reset_anti_flicker()
    seen = []

    async def on_cmd(cmd):
        seen.append(cmd)

    b.set_command_handler(on_cmd)
    cmd = await b.handle_package(make_pkg(errors=4, n_pad=1))
    assert_(cmd is not None and len(seen) == 1, "handler called")

    # --- декларативное правило «из редактора» ---
    print("\nDeclarative")
    custom = [
        {
            "id": "R_theme_on_many_errors",
            "priority": 1,
            "enabled": True,
            "trigger": {"kind": "error_count", "threshold": 4, "op": "gte"},
            "action": {
                "target_element_id": "app_shell",
                "property": "theme",
                "old_value": "light",
                "new_value": "dark",
            },
        }
    ]
    b3 = ModuleB(rules=custom)
    b3.set_version_provider(lambda _: 'ui_v1')
    r = await b3.decide(make_pkg(errors=5, n_pad=1))
    assert_(r.status == DecisionStatus.COMMAND and r.command is not None, "custom command")
    assert_(r.command is not None and r.command.rule_id == "R_theme_on_many_errors", "custom id")
    assert_(r.command is not None and r.command.new_value == "dark", "custom value")

    path = Path(__file__).resolve().parents[1] / "module_b" / "rules_default.json"
    b4 = ModuleB(rules=path)
    b4.set_version_provider(lambda _: 'ui_v1')
    r = await b4.decide(make_pkg(errors=3, n_pad=1))
    assert_(r.status == DecisionStatus.COMMAND, "json file rules")

    # Generic event target: the interface-specific element ID comes only from the event.
    event_pkg = make_pkg(n_pad=3)
    event_pkg.interaction_events.append(InteractionEvent(
        id="open-generic-panel",
        user_id="u1",
        interface_id=event_pkg.interface_id,
        event_type=EventType.BLOCK_OPEN,
        timestamp=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        element_id="panel_created_by_editor",
    ))
    event_rule = [{
        "id": "R_generic_open",
        "priority": 1,
        "trigger": {
            "kind": "event_pattern",
            "event_type": "block_open",
            "threshold": 1,
        },
        "action": {
            "target_element_id": "$event_element",
            "property": "visible",
            "old_value": False,
            "new_value": True,
        },
    }]
    generic_b = ModuleB(rules=event_rule)
    generic_b.set_version_provider(lambda _: "ui_v1")
    generic_result = await generic_b.decide(event_pkg)
    assert_(
        generic_result.status == DecisionStatus.COMMAND
        and generic_result.command is not None
        and generic_result.command.target_element_id == "panel_created_by_editor",
        "generic event target resolution",
    )

    semantic_role_rule = [{
        "id": "R_semantic_role",
        "priority": 1,
        "trigger": {"kind": "event_pattern", "event_type": "block_open", "threshold": 1},
        "action": {
            "target_element_id": "$semantic_role:content_region",
            "property": "visible",
            "old_value": False,
            "new_value": True,
        },
    }]
    semantic_b = ModuleB(rules=semantic_role_rule)
    semantic_b.set_version_provider(lambda _: "ui_v1")
    semantic_result = await semantic_b.decide(event_pkg)
    assert_(
        semantic_result.status == DecisionStatus.COMMAND
        and semantic_result.command is not None
        and semantic_result.command.target_element_id == ""
        and semantic_result.command.target_semantic_role == "content_region",
        "semantic role selector is carried to Module C",
    )

    # A reversible demo action must follow the latest click, even when both
    # action IDs are still present in the observation window.
    toggle_rules = [
        {
            "id": f"R_demo_{action}", "priority": 0, "repeatable": True,
            "trigger": {"kind": "event_pattern", "event_type": "ui_interaction",
                        "interface_id": "ex_login", "element_id": element,
                        "action_id": action, "threshold": 1},
            "action": {"target_element_id": "$semantic_role:primary_action",
                       "property": "background_color", "old_value": old,
                       "new_value": new},
        }
        for action, element, old, new in (
            ("auth_submit", "ex_login_cmp_10", "#2f6fed", "#16a34a"),
            ("auth_guest", "ex_login_cmp_11", "#16a34a", "#2f6fed"),
        )
    ]
    toggle_b = ModuleB(rules=toggle_rules)
    toggle_b.set_version_provider(lambda _: "ui_v1")
    toggle_b.set_command_handler(applied)
    toggle_pkg = make_pkg()
    toggle_pkg.interface_id = "ex_login"
    for index, (action, element, expected) in enumerate((
        ("auth_submit", "ex_login_cmp_10", "#16a34a"),
        ("auth_guest", "ex_login_cmp_11", "#2f6fed"),
        ("auth_submit", "ex_login_cmp_10", "#16a34a"),
    )):
        toggle_pkg.interaction_events.append(InteractionEvent(
            id=f"toggle_{index}", user_id="u1", interface_id="ex_login",
            session_id="demo", event_type=EventType.UI_INTERACTION,
            timestamp=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            element_id=element, action_id=action,
        ))
        command = await toggle_b.handle_package(toggle_pkg)
        assert_(command is not None and command.new_value == expected,
                f"repeatable demo toggle {index}")

    print(f"\n\npassed={passed} failed={failed}")
    for e in errors:
        print(" -", e)
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(run())
