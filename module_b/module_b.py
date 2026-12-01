"""Module B evaluates declarative rules loaded from SC and emits commands."""

from __future__ import annotations

import json
import inspect
import os
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional, Sequence, Union

from module_a.types import PackageAtoB, PackageTrigger

from .models import (
    DEFAULT_B_CONFIG,
    CommandBtoC,
    DecisionResult,
    DecisionStatus,
    ModuleBConfig,
    RejectReason,
)
from .rule_engine import choose_minimal_intervention, evaluate_declarative_rules
from .rule_schema import (
    DEFAULT_RULES,
    AdaptationRule,
    rules_from_jsonable,
)

CommandHandler = Callable[[CommandBtoC], Awaitable[None] | None]
RulesSource = Union[Sequence[AdaptationRule], Sequence[dict[str, Any]], str, Path, None]


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _load_rules(source: RulesSource) -> list[AdaptationRule]:
    if source is None:
        return list(DEFAULT_RULES)
    if isinstance(source, (str, Path)):
        path = Path(source)
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "rules" in data:
            data = data["rules"]
        return rules_from_jsonable(list(data))
    if not source:
        return []
    first = source[0]
    if isinstance(first, AdaptationRule):
        return list(source)  # type: ignore[arg-type]
    return rules_from_jsonable(list(source))  # type: ignore[arg-type]


def is_forbidden_target(target_element_id: str, cfg: ModuleBConfig) -> bool:
    """Reject protected UI state for every interface, not only the legacy tutor."""
    target = (target_element_id or "").strip().lower()
    if not target:
        return False
    for forbidden in cfg.FORBIDDEN_TARGETS:
        protected = forbidden.strip().lower()
        if target == protected or target.startswith(protected + "."):
            return True
    return False


class ModuleB:
    """Фасад модуля принятия решения об адаптации."""

    def __init__(
        self,
        config: Optional[ModuleBConfig] = None,
        rules: RulesSource = None,
    ) -> None:
        self.config = config or DEFAULT_B_CONFIG
        self._rules: list[AdaptationRule] = _load_rules(rules)
        self._on_command: Optional[CommandHandler] = None
        self._applied: set[str] = set()
        self._version_provider = None

    def set_version_provider(self, provider) -> None:
        self._version_provider = provider

    @property
    def rules(self) -> list[AdaptationRule]:
        return list(self._rules)

    def set_rules(self, rules: RulesSource) -> None:
        """Replace active rules after they have been loaded from SC or code."""
        self._rules = _load_rules(rules)

    def set_command_handler(self, handler: CommandHandler) -> None:
        self._on_command = handler

    def _key(self, user_id: str, rule_id: str, session_id: str = 'default', interface_id: str = '') -> str:
        return f"{user_id}|{interface_id}|{session_id}|{rule_id}"

    def reset_anti_flicker(self, user_id: Optional[str] = None) -> None:
        if user_id is None:
            self._applied.clear()
        else:
            prefix = user_id + "|"
            self._applied = {k for k in self._applied if not k.startswith(prefix)}

    async def handle_package(self, pkg: PackageAtoB) -> Optional[CommandBtoC]:
        result = await self.decide(pkg)
        if os.environ.get("UI_RUNTIME_DEBUG") == "1":
            last = pkg.interaction_events[-1] if pkg.interaction_events else None
            print(
                "[debug][B]",
                "interface=", pkg.interface_id,
                "events=", len(pkg.interaction_events),
                "last_action=", getattr(last, "action_id", None),
                "last_targets=", getattr(last, "new_value", None),
                "status=", result.status,
                "reject=", result.reject_message,
                "command=", result.command,
                flush=True,
            )
        if result.status == DecisionStatus.COMMAND and result.command is not None:
            if self._on_command is not None:
                out = self._on_command(result.command)
                if inspect.isawaitable(out):
                    out = await out
                if os.environ.get("UI_RUNTIME_DEBUG") == "1":
                    print(
                        "[debug][C]",
                        "status=", getattr(out, 'status', None),
                        "failure=", getattr(out, 'failure_reason', None),
                        "target=", result.command.target_element_id,
                        "property=", result.command.property,
                        flush=True,
                    )
                if (
                    getattr(out, 'status', None) == 'applied'
                    or getattr(out, 'success', False)
                    or getattr(out, 'failure_reason', None) == 'no_change_required'
                ):
                    session = (pkg.interaction_events[-1].session_id or 'default') if pkg.interaction_events else 'default'
                    self._applied.add(self._key(pkg.user_id, result.command.rule_id, session, pkg.interface_id))
            return result.command
        return None

    async def decide(self, pkg: PackageAtoB) -> DecisionResult:
        cfg = self.config

        last = pkg.interaction_events[-1] if pkg.interaction_events else None
        session_id = last.session_id if last else None
        # Manual mode is an absolute veto and precedes every special-case path.
        if pkg.manual_override or pkg.trigger == PackageTrigger.MANUAL_OVERRIDE:
            return DecisionResult(
                status=DecisionStatus.REJECTED,
                reject_reason=RejectReason.MANUAL_OVERRIDE,
                reject_message="ручной режим / manual_override — авто-команды запрещены",
            )

        n_events = len(pkg.interaction_events)
        if n_events == 0:
            n_events = int(getattr(pkg.model_snapshot.observation, "event_count", 0) or 0)

        version = None
        if self._version_provider:
            parameters = inspect.signature(self._version_provider).parameters
            if len(parameters) >= 3:
                version = self._version_provider(pkg.interface_id, pkg.user_id, session_id)
            else:
                version = self._version_provider(pkg.interface_id)
        if inspect.isawaitable(version):
            version = await version
        if not version:
            return DecisionResult(status=DecisionStatus.REJECTED, reject_reason=RejectReason.INSUFFICIENT_DATA, reject_message='активная версия интерфейса недоступна')
        # Backward-compatible controls for the original Python Lab demo only.
        if pkg.interface_id == 'python_tutor_model' and last and last.event_type.value == 'hint_hide':
            return DecisionResult(status=DecisionStatus.COMMAND, command=CommandBtoC(
                request_id=f'req_{uuid.uuid4().hex}', interface_id=pkg.interface_id,
                user_id=pkg.user_id, base_version_id=version, target_element_id='hints_panel',
                property='visible', old_value=True, new_value=False, reason='пользователь скрыл подсказку',
                rule_id='user_hide_hint', source_event_ids=[last.id], created_at=_now_iso(), session_id=session_id))
        if pkg.interface_id == 'python_tutor_model' and last and last.event_type.value == 'block_open' and last.element_id == 'history_content':
            return DecisionResult(status=DecisionStatus.COMMAND, command=CommandBtoC(
                request_id=f'req_{uuid.uuid4().hex}', interface_id=pkg.interface_id,
                user_id=pkg.user_id, base_version_id=version, target_element_id='history_content',
                property='visible', old_value=False, new_value=True, reason='пользователь развернул историю',
                rule_id='user_open_history', source_event_ids=[last.id], created_at=_now_iso(), session_id=session_id))

        import copy
        scoped = copy.copy(pkg)
        if last:
            scoped.interaction_events = [e for e in pkg.interaction_events if e.interface_id == pkg.interface_id and e.session_id == last.session_id]
        matches = evaluate_declarative_rules(scoped, self._rules)
        forbidden_matches = [m for m in matches if is_forbidden_target(m.target_element_id, cfg)]
        matches = [m for m in matches if not is_forbidden_target(m.target_element_id, cfg)]
        if not matches and forbidden_matches:
            return DecisionResult(
                status=DecisionStatus.REJECTED,
                reject_reason=RejectReason.CONSTRAINT_VIOLATION,
                reject_message=f"запрещённая цель: {forbidden_matches[0].target_element_id}",
            )

        # A rule with its own explicit evidence threshold may act before the
        # generic three-event window is full (e.g. two errors or a named action).
        matched_rule_ids = {match.rule_id for match in matches}
        matched_rules = [rule for rule in self._rules if rule.id in matched_rule_ids]
        has_rule_specific_evidence = any(
            (
                rule.trigger.kind.value == "error_count"
                and rule.trigger.threshold >= 2
            )
            or (
                rule.trigger.kind.value == "success_count"
                and bool(rule.trigger.action_id)
            )
            or (
                rule.trigger.kind.value == "event_pattern"
                and rule.trigger.threshold >= 1
            )
            for rule in matched_rules
        )
        if n_events < cfg.MIN_EVENTS_IN_WINDOW and not has_rule_specific_evidence:
            return DecisionResult(
                status=DecisionStatus.REJECTED,
                reject_reason=RejectReason.INSUFFICIENT_DATA,
                reject_message=f"событий в окне {n_events} < {cfg.MIN_EVENTS_IN_WINDOW}",
            )
        if cfg.ANTI_FLICKER:
            session = (last.session_id or 'default') if last else 'default'
            matches = [m for m in matches if self._key(pkg.user_id, m.rule_id, session, pkg.interface_id) not in self._applied]
        if not matches:
            return DecisionResult(
                status=DecisionStatus.REJECTED,
                reject_reason=RejectReason.NO_RULE_MATCHED,
                reject_message="ни одно правило не сработало",
            )

        chosen = choose_minimal_intervention(matches)
        if chosen is None:
            return DecisionResult(
                status=DecisionStatus.REJECTED,
                reject_reason=RejectReason.NO_RULE_MATCHED,
                reject_message="после стратегии минимального вмешательства пусто",
            )

        constraints = list(chosen.constraints)

        cmd = CommandBtoC(
            request_id=f"req_{uuid.uuid4().hex[:10]}",
            interface_id=pkg.interface_id,
            user_id=pkg.user_id,
            base_version_id=version,
            target_element_id=chosen.target_element_id,
            property=chosen.property,
            old_value=chosen.old_value,
            new_value=chosen.new_value,
            reason=chosen.reason,
            rule_id=chosen.rule_id,
            source_event_ids=list(chosen.source_event_ids),
            constraints=constraints,
            source_package_trigger=pkg.trigger.value if pkg.trigger else None,
            created_at=_now_iso(),
            session_id=session_id,
        )

        if is_forbidden_target(cmd.target_element_id, cfg):
            return DecisionResult(
                status=DecisionStatus.REJECTED,
                reject_reason=RejectReason.CONSTRAINT_VIOLATION,
                reject_message=f"запрещённая цель: {cmd.target_element_id}",
            )

        return DecisionResult(status=DecisionStatus.COMMAND, command=cmd)
