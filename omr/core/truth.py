"""Tooling-only annotation validation. Production recognition never imports truth."""
from __future__ import annotations

from copy import deepcopy

STATES = {"valid", "blank", "multi", "erasure", "invalid"}


def _letters(value: object, allowed: str, field: str) -> list[str]:
    if value is None:
        return []
    values = [value] if isinstance(value, str) else value
    if not isinstance(values, list) or any(
        not isinstance(v, str) or len(v) != 1 or v not in allowed for v in values
    ):
        raise ValueError(f"{field} must contain allowed option letters {allowed}")
    if len(values) != len(set(values)):
        raise ValueError(f"{field} contains duplicate letters")
    return values


def validate_truth(
    truth: object, template: dict, *, expected_sheet_id: str | None = None,
    require_complete: bool = False,
) -> dict:
    """Return a normalized copy; omitted questions remain intentional legacy blanks."""
    if not isinstance(truth, dict) or not isinstance(truth.get("items"), list):
        raise ValueError("truth must be an object with an items array")
    if expected_sheet_id is not None and truth.get("sheet_id") != expected_sheet_id:
        raise ValueError("truth sheet_id must match the image filename")
    for field in ("physical_sheet_id", "capture_id"):
        value = truth.get(field)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f"{field} must be a nonempty string or null")
    if not isinstance(truth.get("capture", {}), dict):
        raise ValueError("capture must be an object")
    if not isinstance(truth.get("alignment", {}), dict):
        raise ValueError("alignment must be an object")
    sections = {s["name"]: s for s in template["sections"]}
    indexed = {}
    for row in truth["items"]:
        if not isinstance(row, dict) or row.get("section") not in sections:
            raise ValueError("truth item has an unknown section")
        section = sections[row["section"]]
        number = row.get("item")
        if isinstance(number, bool) or not isinstance(number, int) or not 1 <= number <= section["items"]:
            raise ValueError(f"invalid item number in {row['section']}")
        key = (row["section"], number)
        if key in indexed:
            raise ValueError(f"duplicate truth item {key}")
        state = row.get("state", "blank")
        if not isinstance(state, str) or state not in STATES:
            raise ValueError(f"invalid truth state for {key}")
        allowed = "ABCDE"[:section["options"]]
        marked = _letters(row.get("marked"), allowed, "marked")
        erased = _letters(row.get("erased"), allowed, "erased")
        if state == "valid" and len(marked) != 1:
            raise ValueError(f"valid item {key} requires one mark")
        if state == "blank" and marked:
            raise ValueError(f"blank item {key} cannot be marked")
        if state == "multi" and len(marked) < 2:
            raise ValueError(f"multi item {key} requires multiple marks")
        if state == "erasure" and not (erased if row.get("erased") is not None else marked):
            raise ValueError(f"erasure item {key} needs an erased or legacy marked option")
        indexed[key] = {**deepcopy(row), "state": state, "marked": deepcopy(row.get("marked", []))}
    expected = [(s["name"], n) for s in template["sections"] for n in range(1, s["items"] + 1)]
    if require_complete and len(indexed) != len(expected):
        raise ValueError(f"truth is missing {len(expected) - len(indexed)} explicit item(s)")
    result = deepcopy(truth)
    result["items"] = [
        indexed.get((section, number), {
            "section": section, "item": number, "state": "blank", "marked": []})
        for section, number in expected
    ]
    return result


def truth_warnings(truth: dict, template: dict) -> list[str]:
    """Surface legacy omissions and item states the bubble vocabulary cannot explain."""
    validated = validate_truth(truth, template)
    warnings = []
    missing = len(validated["items"]) - len(truth["items"])
    if missing:
        warnings.append(f"{missing} omitted item(s) treated as legacy implicit blanks")
    for row in truth["items"]:
        if row.get("state", "blank") != "erasure" and row.get("erased"):
            warnings.append(f"{row['section']} item {row['item']}: erased history ignored outside erasure state; existing bubble labels preserved")
        if row.get("state") == "invalid":
            warnings.append(f"{row['section']} item {row['item']}: explicit invalid cause may not be representable by bubble classes")
        if row.get("state") == "erasure" and row.get("erased") is not None:
            allowed = "ABCDE"
            if set(_letters(row.get("marked"), allowed, "marked")) & set(_letters(row["erased"], allowed, "erased")):
                warnings.append(f"{row['section']} item {row['item']}: marked/erased overlap; erasure takes precedence")
    return warnings
