from copy import deepcopy

import numpy as np
import pytest

from core.extract import load_template
from tools.crop_bubbles import crop_sheet


def test_sparse_truth_expands_to_100_without_mutation():
    from core.truth import validate_truth, truth_warnings
    truth = {"sheet_id": "s1", "items": [
        {"section": "math", "item": 1, "state": "valid", "marked": "A"}]}
    original = deepcopy(truth)
    normalized = validate_truth(truth, load_template(), expected_sheet_id="s1")
    assert len(normalized["items"]) == 100
    assert normalized["items"][0] == {
        "section": "inductive", "item": 1, "state": "blank", "marked": []}
    assert truth == original
    assert any("99" in warning for warning in truth_warnings(truth, load_template()))


def test_complete_mode_rejects_missing_items():
    from core.truth import validate_truth
    with pytest.raises(ValueError, match="missing"):
        validate_truth({"items": []}, load_template(), require_complete=True)


@pytest.mark.parametrize("row", [
    {"section": "math", "item": True, "marked": "A", "state": "valid"},
    {"section": "math", "item": 31, "marked": "A", "state": "valid"},
    {"section": "unknown", "item": 1, "marked": "A", "state": "valid"},
    {"section": "math", "item": 1, "marked": "E", "state": "valid"},
    {"section": "math", "item": 1, "marked": ["A", "A"], "state": "multi"},
    {"section": "math", "item": 1, "marked": "A", "state": "wat"},
    {"section": "math", "item": 1, "marked": [], "state": "valid"},
    {"section": "math", "item": 1, "marked": "A", "state": "blank"},
    {"section": "math", "item": 1, "marked": "A", "state": "multi"},
    {"section": "math", "item": 1, "marked": [], "state": "erasure"},
    {"section": "math", "item": 1, "marked": {}, "state": "blank"},
])
def test_bad_truth_rows_are_rejected(row):
    from core.truth import validate_truth
    with pytest.raises(ValueError):
        validate_truth({"items": [row]}, load_template())


def test_duplicates_and_mismatched_ids_are_rejected_before_cropping():
    from core.truth import validate_truth
    row = {"section": "math", "item": 1, "marked": "A", "state": "valid"}
    with pytest.raises(ValueError, match="duplicate"):
        crop_sheet(np.zeros((3328, 2404), np.uint8), load_template(),
                   {"items": [row, row]}, {})
    with pytest.raises(ValueError, match="sheet_id"):
        validate_truth({"sheet_id": "wrong", "items": []},
                       load_template(), expected_sheet_id="right")


def test_erased_and_unsupported_invalid_semantics_are_preserved():
    from core.truth import validate_truth, truth_warnings
    truth = {"items": [
        {"section": "math", "item": 1, "state": "erasure", "marked": "C", "erased": "A"},
        {"section": "math", "item": 2, "state": "invalid", "marked": "A"},
        {"section": "math", "item": 3, "state": "erasure", "marked": "A", "erased": "A"},
    ]}
    normalized = validate_truth(truth, load_template())
    assert next(r for r in normalized["items"] if r["section"] == "math" and r["item"] == 1)["erased"] == "A"
    warnings = truth_warnings(truth, load_template())
    assert any("invalid" in w for w in warnings)
    assert any("overlap" in w for w in warnings)


def test_legacy_blank_with_erased_history_is_preserved_with_warning():
    from core.truth import validate_truth, truth_warnings
    from tools.crop_bubbles import classify
    truth = {"items": [{"section": "english", "item": 17, "state": "blank", "marked": [], "erased": "D"}]}
    normalized = validate_truth(truth, load_template())
    row = next(r for r in normalized["items"] if r["section"] == "english" and r["item"] == 17)
    assert row["state"] == "blank"
    assert classify(row, "D") == "empty"
    assert any("ignored" in warning for warning in truth_warnings(truth, load_template()))
