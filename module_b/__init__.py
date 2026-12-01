"""Модуль B — принятие решения об адаптации (run-time A→B→C)."""

from .module_b import ModuleB
from .models import (
    DEFAULT_B_CONFIG,
    CommandBtoC,
    DecisionResult,
    DecisionStatus,
    ModuleBConfig,
    RejectReason,
)
from .rule_schema import (
    DEFAULT_RULES,
    AdaptationRule,
    EventSequenceStep,
    RuleAction,
    RuleTrigger,
    TriggerKind,
    CompareOp,
    rules_from_jsonable,
    rules_to_jsonable,
)
from .sc_rules_loader import (
    load_rules_from_sc,
    seed_default_rules_to_sc,
    rule_dict_from_sc_payload,
)

__all__ = [
    "ModuleB",
    "DEFAULT_B_CONFIG",
    "CommandBtoC",
    "DecisionResult",
    "DecisionStatus",
    "ModuleBConfig",
    "RejectReason",
    "DEFAULT_RULES",
    "AdaptationRule",
    "EventSequenceStep",
    "RuleAction",
    "RuleTrigger",
    "TriggerKind",
    "CompareOp",
    "rules_from_jsonable",
    "rules_to_jsonable",
    "load_rules_from_sc",
    "seed_default_rules_to_sc",
    "rule_dict_from_sc_payload",
]

__version__ = "0.3.0"
