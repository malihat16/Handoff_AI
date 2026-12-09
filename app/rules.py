"""Editable approval rules.

`workflows.json` holds the defaults. Edits made in the UI are stored in the database as
overrides and applied on top of those defaults, so the file never changes and a reset is
always possible. Only the first `require_approval` step of a workflow is editable.
"""
from __future__ import annotations

import copy
from typing import Any

from sqlalchemy.orm import Session

from .db import RuleOverride, utcnow
from .engine import EngineError
from .llm import INTENTS
from .serializers import iso

FIELD_LABELS = {
    "invoice.total": "Invoice total",
    "invoice.confidence": "AI confidence on the invoice",
    "classification.intent": "Email topic",
    "classification.confidence": "AI confidence on the email",
    "invoice.not_in_document": "A value the AI read is not in the document",
}
MAX_MINUTES = 600
MAX_AMOUNT = 1_000_000_000


def _approval_step(wf: dict) -> dict | None:
    return next((s for s in wf.get("steps", []) if s.get("step") == "require_approval"), None)


def _kind(cond: dict) -> str:
    if "gt" in cond:
        return "above"
    if "lt" in cond:
        return "below"
    if "in" in cond:
        return "one_of"
    return "other"


def _is_confidence(field: str) -> bool:
    return field.endswith("confidence")


def describe(name: str, wf: dict, defaults: dict, override: RuleOverride | None) -> dict[str, Any]:
    step = _approval_step(wf)
    conditions = []
    if step:
        for i, cond in enumerate(step.get("params", {}).get("conditions", [])):
            kind = _kind(cond)
            field = cond.get("field", "")
            label = FIELD_LABELS.get(field, field or "Rule")
            item: dict[str, Any] = {
                "index": i, "kind": kind, "field": field, "enabled": cond.get("enabled", True) is not False,
                "label": {"above": f"{label} is above", "below": f"{label} is below",
                          "one_of": f"{label} is one of"}.get(kind, label if "nonempty" in cond else f"{label} matches a fixed rule"),
            }
            if "nonempty" in cond:
                item["hint"] = "Sends the invoice to a person when a value cannot be found in the original text."
            if kind in ("above", "below"):
                item["value"] = cond["gt" if kind == "above" else "lt"]
                if _is_confidence(field):
                    item.update(min=0, max=1, step=0.05, hint="Between 0 and 1. Lower numbers send fewer jobs to you.")
                else:
                    item.update(min=0, max=MAX_AMOUNT, step=100, hint="In the invoice's own currency.")
            elif kind == "one_of":
                item["value"] = list(cond["in"])
                item["options"] = list(INTENTS) if field == "classification.intent" else list(cond["in"])
            conditions.append(item)
    return {
        "workflow": name,
        "description": wf.get("description", ""),
        "minutes_saved": wf.get("minutes_saved", 0),
        "reason": (step or {}).get("params", {}).get("reason", ""),
        "editable": step is not None,
        "conditions": conditions,
        "customised": override is not None,
        "updated_at": iso(override.updated_at) if override else None,
        "updated_by": override.updated_by if override else None,
    }


def build_override(wf: dict, payload: dict) -> dict[str, Any]:
    """Validate an edit and return the data to store. Raises EngineError(422) when invalid."""
    step = _approval_step(wf)
    if step is None:
        raise EngineError("This workflow has no approval step to edit", 422)
    minutes = payload.get("minutes_saved", wf.get("minutes_saved", 0))
    if isinstance(minutes, bool) or not isinstance(minutes, int) or not 0 <= minutes <= MAX_MINUTES:
        raise EngineError(f"Minutes saved must be a whole number between 0 and {MAX_MINUTES}", 422)
    reason = str(payload.get("reason", step["params"].get("reason", ""))).strip()
    if not reason or len(reason) > 200:
        raise EngineError("The approval message must be between 1 and 200 characters", 422)

    current = copy.deepcopy(step["params"].get("conditions", []))
    edits = {e.get("index"): e for e in payload.get("conditions", []) if isinstance(e, dict)}
    for index, edit in edits.items():
        if not isinstance(index, int) or not 0 <= index < len(current):
            raise EngineError(f"Rule {index} does not exist", 422)
    for index, cond in enumerate(current):
        edit = edits.get(index)
        if edit is None:
            continue
        kind, field = _kind(cond), cond.get("field", "")
        if "enabled" in edit:
            cond["enabled"] = bool(edit["enabled"])
        if "value" not in edit or kind == "other":
            continue
        value = edit["value"]
        if kind in ("above", "below"):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise EngineError("Thresholds must be numbers", 422)
            hi = 1 if _is_confidence(field) else MAX_AMOUNT
            if not 0 <= value <= hi:
                raise EngineError(f"{FIELD_LABELS.get(field, field)} must be between 0 and {hi:,}", 422)
            cond["gt" if kind == "above" else "lt"] = value
        else:
            allowed = INTENTS if field == "classification.intent" else tuple(cond["in"])
            if not isinstance(value, list) or any(v not in allowed for v in value):
                raise EngineError("Pick topics from the list", 422)
            if cond.get("enabled", True) is not False and not value:
                raise EngineError("Pick at least one topic, or turn the rule off", 422)
            cond["in"] = value
    return {"minutes_saved": minutes, "reason": reason, "conditions": current}


def apply_override(wf: dict, data: dict) -> None:
    """Mutate a workflow config in place (the engine shares the same dict)."""
    wf["minutes_saved"] = data["minutes_saved"]
    step = _approval_step(wf)
    if step is not None:
        params = step.setdefault("params", {})
        shipped = params.get("conditions", [])
        saved = copy.deepcopy(data["conditions"])
        # Edits saved before a rule existed must not switch that rule off: rules cannot be deleted in the
        # editor, so a default whose field is absent from the saved list is a newer rule, and it applies.
        have = {c.get("field") for c in saved}
        saved += [copy.deepcopy(c) for c in shipped if c.get("field") not in have]
        params["reason"] = data["reason"]
        params["conditions"] = saved


def restore_defaults(wf: dict, default_wf: dict) -> None:
    wf["minutes_saved"] = default_wf.get("minutes_saved", 0)
    step, base = _approval_step(wf), _approval_step(default_wf)
    if step is not None and base is not None:
        step["params"] = copy.deepcopy(base.get("params", {}))


def load_overrides(db: Session, workflows: dict) -> None:
    for row in db.query(RuleOverride).all():
        if row.workflow in workflows:
            apply_override(workflows[row.workflow], row.data)


def save_override(db: Session, workflow: str, data: dict, who: str | None) -> RuleOverride:
    row = db.get(RuleOverride, workflow)
    if row is None:
        row = RuleOverride(workflow=workflow, data=data)
        db.add(row)
    row.data = data
    row.updated_by = (who or "").strip()[:120] or None
    row.updated_at = utcnow()
    db.commit()
    return row
