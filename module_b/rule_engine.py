"""Интерпретатор декларативных правил по PackageAtoB."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from module_a.types import EventType, PackageAtoB, session_key

from .rule_schema import AdaptationRule, CompareOp, TriggerKind


@dataclass
class RuleMatch:
    rule_id: str
    target_element_id: str
    property: str
    old_value: Any
    new_value: Any
    reason: str
    source_event_ids: list[str]
    priority: int
    constraints: list[str]
    target_semantic_role: Optional[str] = None


def _et_value(et: Any) -> str:
    if hasattr(et, "value"):
        return str(et.value)
    return str(et)


def _is_type(event_type: Any, expected: Any) -> bool:
    return _et_value(event_type) == _et_value(expected)


def _compare(value: float, threshold: float, op: CompareOp) -> bool:
    if op == CompareOp.GTE:
        return value >= threshold
    if op == CompareOp.LTE:
        return value <= threshold
    if op == CompareOp.EQ:
        return abs(value - threshold) < 1e-9
    return False


def _events(
    pkg: PackageAtoB,
    kind: Optional[str] = None,
    element_id: Optional[str] = None,
    action_id: Optional[str] = None,
):
    for e in pkg.interaction_events:
        if kind is not None and not _is_type(e.event_type, kind):
            continue
        if element_id is not None and (e.element_id or "") != element_id:
            continue
        if action_id is not None and e.action_id != action_id:
            continue
        yield e


def _same_event_value(actual: Any, expected: Any) -> bool:
    if isinstance(expected, bool):
        if isinstance(actual, bool):
            return actual is expected
        true_values = ("true", "1", "yes", "on")
        false_values = ("false", "0", "no", "off")
        return str(actual).strip().lower() in (
            true_values if expected else false_values
        )
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        try:
            return float(actual) == float(expected)
        except (TypeError, ValueError):
            return False
    return str(actual) == str(expected)


def _event_matches_pattern(event: Any, trigger: Any) -> bool:
    checks = (
        ("event_type", lambda value: _et_value(event.event_type) == value),
        ("interface_id", lambda value: event.interface_id == value),
        ("element_id", lambda value: event.element_id == value),
        ("action_id", lambda value: event.action_id == value),
        ("region", lambda value: event.region == value),
        ("property", lambda value: event.property == value),
        ("old_value", lambda value: _same_event_value(event.old_value, value)),
        ("new_value", lambda value: _same_event_value(event.new_value, value)),
        ("error_code", lambda value: event.error_code == value),
        ("help_type", lambda value: event.help_type == value),
        ("target_interface_id", lambda value: event.target_interface_id == value),
        ("target_element_id", lambda value: event.target_element_id == value),
        ("target_scope", lambda value: event.target_scope == value),
        ("target_label", lambda value: event.target_label == value),
    )
    for field, predicate in checks:
        expected = getattr(trigger, field, None)
        if expected is not None and not predicate(expected):
            return False
    return True


def _match_event_sequence(pkg: PackageAtoB, sequence: list[Any], *, latest_only: bool = False) -> list[Any]:
    """Return the latest contiguous chain matching the SC `previous` links."""
    if len(sequence) < 2:
        return []
    by_id = {event.id: event for event in pkg.interaction_events}
    terminals = pkg.interaction_events[-1:] if latest_only else pkg.interaction_events
    for terminal in reversed(terminals):
        if not _event_matches_pattern(terminal, sequence[-1]):
            continue
        chain = [terminal]
        current = terminal
        for step in reversed(sequence[:-1]):
            previous = by_id.get(getattr(current, "previous_event_id", None))
            if previous is None:
                break
            if (
                previous.interface_id != terminal.interface_id
                or previous.session_id != terminal.session_id
                or not _event_matches_pattern(previous, step)
            ):
                break
            chain.append(previous)
            current = previous
        if len(chain) == len(sequence):
            return list(reversed(chain))
    return []


def _count_event_type(pkg: PackageAtoB, et: Any, element_id: Optional[str] = None) -> int:
    n = sum(1 for _ in _events(pkg, _et_value(et), element_id))
    if n > 0:
        return n
    if pkg.interaction_events:
        return 0
    if element_id is not None:
        return 0
    c = pkg.model_snapshot.counters
    if _is_type(et, EventType.ERROR):
        return int(getattr(c, "total_errors", 0) or 0)
    if _is_type(et, EventType.HELP_REQUEST):
        return int(getattr(c, "help_requests", 0) or 0)
    if _is_type(et, EventType.SUCCESSFUL_ACTION):
        return int(getattr(c, "successful_actions", 0) or 0)
    return 0


def _has_success(pkg: PackageAtoB) -> bool:
    if pkg.interaction_events:
        return any(_is_type(e.event_type, EventType.SUCCESSFUL_ACTION) and e.action_id == 'check_run' for e in pkg.interaction_events)
    return int(getattr(pkg.model_snapshot.counters, "successful_actions", 0) or 0) > 0


def _hint_hidden(pkg: PackageAtoB) -> bool:
    snap = pkg.model_snapshot
    if getattr(snap.preferences, "show_tooltips", None) is False:
        return True
    if pkg.interaction_events:
        last = pkg.interaction_events[-1]
        hidden_key = session_key(pkg.interface_id, last.session_id)
        return hidden_key in (getattr(snap, "hint_hidden_sessions", None) or [])
    return False


def _metric(pkg: PackageAtoB, rule: AdaptationRule) -> tuple[float, list[str]]:
    tr = rule.trigger
    eid = tr.element_id

    if tr.kind == TriggerKind.ERROR_COUNT:
        evs = list(_events(pkg, EventType.ERROR.value, eid))
        ids = [e.id for e in evs]
        val = float(len(evs) if evs else _count_event_type(pkg, EventType.ERROR, eid))
        if not ids and val > 0:
            ids = [f"err_agg_{int(val)}"]
        return val, ids

    if tr.kind == TriggerKind.ERROR_RATE:
        rate = float(getattr(pkg.model_snapshot.observation, "recent_error_rate", 0.0) or 0.0)
        ids = [e.id for e in _events(pkg, EventType.ERROR.value, eid)]
        return rate, ids or [f"rate_{rate:.2f}"]

    if tr.kind == TriggerKind.HELP_COUNT:
        evs = list(_events(pkg, EventType.HELP_REQUEST.value, eid))
        ids = [e.id for e in evs]
        val = float(len(evs) if evs else _count_event_type(pkg, EventType.HELP_REQUEST, eid))
        if not ids and val > 0:
            ids = [f"help_agg_{int(val)}"]
        return val, ids

    if tr.kind == TriggerKind.SUCCESS_COUNT:
        evs = list(_events(pkg, EventType.SUCCESSFUL_ACTION.value, eid, tr.action_id))
        ids = [e.id for e in evs]
        if tr.action_id is not None:
            return float(len(evs)), ids
        val = float(len(evs) if evs else _count_event_type(pkg, EventType.SUCCESSFUL_ACTION, eid))
        return val, ids

    if tr.kind == TriggerKind.EVENT_COUNT:
        evs = list(_events(pkg, None, eid))
        n = len(evs) or int(getattr(pkg.model_snapshot.observation, "event_count", 0) or 0)
        return float(n), [e.id for e in evs]

    if tr.kind == TriggerKind.EVENT_PATTERN:
        evs = [e for e in pkg.interaction_events if _event_matches_pattern(e, tr)]
        return float(len(evs)), [e.id for e in evs]

    if tr.kind == TriggerKind.EVENT_SEQUENCE:
        matched = _match_event_sequence(pkg, tr.sequence, latest_only=rule.repeatable)
        return (1.0 if matched else 0.0), [event.id for event in matched]

    if tr.kind == TriggerKind.ALWAYS:
        return 1.0, []

    return 0.0, []


def _event_for_target(pkg: PackageAtoB, rule: AdaptationRule) -> Any | None:
    """Resolve a rule's dynamic target from the event evidence that matched it."""
    trigger = rule.trigger
    if trigger.kind == TriggerKind.EVENT_PATTERN:
        candidates = [
            event for event in pkg.interaction_events
            if _event_matches_pattern(event, trigger)
        ]
    elif trigger.kind == TriggerKind.EVENT_SEQUENCE:
        candidates = _match_event_sequence(pkg, trigger.sequence, latest_only=rule.repeatable)
    else:
        candidates = list(_events(
            pkg,
            trigger.event_type,
            trigger.element_id,
            trigger.action_id,
        ))
    return next(
        (event for event in reversed(candidates) if isinstance(event.element_id, str) and event.element_id.strip()),
        None,
    )


def rule_matches(pkg: PackageAtoB, rule: AdaptationRule) -> bool:
    if not rule.enabled:
        return False
    if rule.repeatable and rule.trigger.kind == TriggerKind.EVENT_PATTERN:
        if not pkg.interaction_events or not _event_matches_pattern(
            pkg.interaction_events[-1], rule.trigger
        ):
            return False
    if rule.trigger.kind == TriggerKind.EVENT_SEQUENCE and (
        len(rule.trigger.sequence) < 2
        or any(
            not any(
                getattr(step, field, None) is not None
                for field in (
                    "event_type", "interface_id", "element_id", "action_id",
                    "region", "property", "old_value", "new_value",
                    "error_code", "help_type", "target_interface_id",
                    "target_element_id", "target_scope", "target_label",
                )
            )
            for step in rule.trigger.sequence
        )
    ):
        return False
    if rule.trigger.kind == TriggerKind.EVENT_PATTERN and not any(
        getattr(rule.trigger, field, None) is not None
        for field in (
            "event_type", "interface_id", "element_id", "action_id",
            "region", "property", "old_value", "new_value", "error_code",
            "help_type", "target_interface_id", "target_element_id",
            "target_scope", "target_label",
        )
    ):
        return False
    if rule.respect_hint_hidden and _hint_hidden(pkg):
        return False
    if rule.trigger.require_no_success and _has_success(pkg):
        return False
    value, _ = _metric(pkg, rule)
    if not _compare(value, float(rule.trigger.threshold), rule.trigger.op):
        return False
    if rule.action.target_element_id == "$event_element":
        if _event_for_target(pkg, rule) is None:
            return False
    if rule.action.target_element_id == "$output_target":
        if not rule.trigger.action_id:
            return False
        matching = [
            event for event in pkg.interaction_events
            if event.action_id == rule.trigger.action_id
            and _is_type(event.event_type, EventType.SUCCESSFUL_ACTION)
        ]
        if not matching or not isinstance(matching[-1].new_value, dict):
            return False
        targets = matching[-1].new_value.get("output_target_ids")
        if not isinstance(targets, list) or len(targets) != 1 or not isinstance(targets[0], str):
            return False
    return True


def evaluate_declarative_rules(
    pkg: PackageAtoB, rules: list[AdaptationRule]
) -> list[RuleMatch]:
    matches: list[RuleMatch] = []
    scores = getattr(pkg.model_snapshot, "rule_scores", None) or {}
    for rule in rules:
        if not rule_matches(pkg, rule):
            continue
        # Skip rules that historically harm the user (mean effect score < -0.05, ≥3 samples)
        score_entry = scores.get(rule.id)
        if isinstance(score_entry, dict):
            mean = score_entry.get("mean_score")
            samples = int(score_entry.get("samples", 0) or 0)
        else:
            mean = score_entry
            samples = 0
        value, src_ids = _metric(pkg, rule)
        target_element_id = rule.action.target_element_id
        if target_element_id == "$output_target":
            matching = [
                event for event in pkg.interaction_events
                if event.action_id == rule.trigger.action_id
                and _is_type(event.event_type, EventType.SUCCESSFUL_ACTION)
            ]
            targets = matching[-1].new_value.get("output_target_ids", [])
            target_element_id = targets[0]
        elif target_element_id == "$event_element":
            target_event = _event_for_target(pkg, rule)
            if target_event is None:
                continue
            target_element_id = target_event.element_id
        semantic_role = None
        if target_element_id.startswith("$semantic_role:"):
            semantic_role = target_element_id.partition(":")[2].strip()
            if not semantic_role:
                continue
            target_element_id = ""
        # Adjust priority: lower priority number = preferred.
        # Positive effectiveness lowers effective priority (boosts rule).
        adj = 0
        if mean is not None and samples >= 3:
            if float(mean) > 0.05:
                adj = -1
            elif float(mean) < -0.05:
                adj = 2
        matches.append(
            RuleMatch(
                rule_id=rule.id,
                target_element_id=target_element_id,
                property=rule.action.property,
                old_value=rule.action.old_value,
                new_value=rule.action.new_value,
                reason=f"{rule.trigger.kind.value}={value} (threshold {rule.trigger.op.value} {rule.trigger.threshold})",
                source_event_ids=src_ids,
                priority=rule.priority + adj,
                constraints=list(rule.constraints),
                target_semantic_role=semantic_role,
            )
        )
    return matches


def choose_minimal_intervention(matches: list[RuleMatch]) -> Optional[RuleMatch]:
    if not matches:
        return None
    return min(matches, key=lambda m: (m.priority, m.rule_id))
