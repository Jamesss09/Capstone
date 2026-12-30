from tools.validate_pipeline import _truth_state
import json
import csv
from copy import deepcopy

import pytest

from data_helpers import add_sheet, StubService


def test_final_answer_truth_preserves_annotations_and_distinguishes_legacy_erasure():
    from core.evaluation import compare_items, final_answer_truth

    truth = {"sheet_id": "example", "items": [
        {"section": "math", "item": 1, "state": "erasure", "marked": "C", "erased": "A"},
        {"section": "math", "item": 2, "state": "erasure", "marked": [], "erased": "B"},
        {"section": "math", "item": 3, "state": "erasure", "marked": ["A", "C"], "erased": "B"},
        {"section": "math", "item": 4, "state": "erasure", "marked": "B"},
    ]}
    final = final_answer_truth(truth)
    assert [row["state"] for row in final["items"]] == ["valid", "blank", "multi", "blank"]
    assert [row["state"] for row in truth["items"]] == ["erasure"] * 4
    items = [
        {"section": "math", "item_number": 1, "status": "answered", "flags": [], "marked_answer": "C"},
        {"section": "math", "item_number": 2, "status": "blank", "flags": [], "marked_answer": None},
        {"section": "math", "item_number": 3, "status": "invalid", "flags": ["multi_shade"], "marked_answer": None},
        {"section": "math", "item_number": 4, "status": "blank", "flags": [], "marked_answer": None},
    ]
    assert compare_items(items, final)["exact_correct"] == 4


def test_final_mark_pipeline_reports_two_critical_errors_separately(tmp_path):
    from tools.validate_pipeline import evaluate_pipeline

    truth, run = add_sheet(tmp_path, "s1")
    truth["items"][0].update(state="multi", marked=["A", "C"])
    truth["items"][1].update(state="erasure", marked="C", erased="A")
    (tmp_path / "raw/s1.json").write_text(json.dumps(truth), encoding="utf-8")

    result = evaluate_pipeline(
        tmp_path / "raw", tmp_path / "_manifest.csv",
        service=StubService(run), truth_policy="final_mark",
    )
    assert result["truth_policy"] == "final_mark"
    assert result["capture_acceptance"] == {"attempted": 1, "accepted": 1, "rejected": 0}
    assert result["critical_errors"] == {
        "valid_total": 1, "valid_rejected_or_wrong": 1,
        "erased_reshaded_total": 1, "erased_reshaded_rejected_or_wrong": 1,
        "multiple_total": 1, "multiple_accepted": 1,
    }


def test_explicit_invalid_truth_state_is_supported():
    assert _truth_state({"marked": "A", "state": "invalid"}) == "invalid"


def test_mixed_capture_acceptance_and_parity_denominators(tmp_path):
    from tools.validate_pipeline import evaluate_pipeline
    _, run = add_sheet(tmp_path, "s1")
    add_sheet(tmp_path, "s2", marker=0)
    result = evaluate_pipeline(tmp_path / "raw", tmp_path / "_manifest.csv", service=StubService(run))
    assert result["capture_acceptance"] == {"attempted": 2, "accepted": 1, "rejected": 1}
    assert result["item_recognition"]["exact_item_accuracy"] == 1.
    assert result["crop_parity"]["matching"] == 410
    assert result["crop_parity"]["unprocessed"] == 410
    assert result["perfect_sheets"] == 1
    assert result["scoring_evaluation"] is None
    assert result["per_condition"]["device"]["unknown"]["sheets"] == 1


def test_all_rejected_is_not_zero_accuracy_or_exact_parity(tmp_path):
    from tools.validate_pipeline import evaluate_pipeline
    _, run = add_sheet(tmp_path, "s1")
    report = evaluate_pipeline(tmp_path / "raw", tmp_path / "_manifest.csv", service=StubService(run, reject=True))
    assert report["item_recognition"]["exact_item_accuracy"] is None
    assert report["crop_parity"]["exact"] is None
    assert report["capture_acceptance"]["rejected"] == 1


def test_reviewed_crops_do_not_claim_capture_acceptance(tmp_path):
    from tools.validate_pipeline import evaluate_pipeline
    _, run = add_sheet(tmp_path, "s1")
    report = evaluate_pipeline(tmp_path / "raw", tmp_path / "_manifest.csv",
                               service=StubService(run, reject=True), extraction_mode="reviewed-crops")
    assert report["evaluation_mode"] == "reviewed-crops"
    assert report["capture_acceptance"] is None
    assert report["crop_parity"] is None
    assert report["per_sheet"][0]["registration_method"] is None


def test_sparse_truth_and_no_valid_answers_are_safe(tmp_path):
    from tools.validate_pipeline import evaluate_pipeline
    _, run = add_sheet(tmp_path, "s1")
    path = tmp_path / "raw/s1.json"
    path.write_text(json.dumps({"sheet_id": "s1", "items": []}))
    report = evaluate_pipeline(path.parent, tmp_path / "_manifest.csv", service=StubService(run))
    assert report["item_recognition"]["valid_answer_accuracy"] is None
    assert report["item_recognition"]["exact_item_accuracy"] == .98


def test_bad_truth_and_ambiguous_source_names_are_rejected(tmp_path):
    from tools.validate_pipeline import evaluate_pipeline
    truth, run = add_sheet(tmp_path, "s1")
    truth["items"].append(truth["items"][0])
    (tmp_path / "raw/s1.json").write_text(json.dumps(truth))
    with pytest.raises(ValueError, match="duplicate"):
        evaluate_pipeline(tmp_path / "raw", tmp_path / "_manifest.csv", service=StubService(run))
    (tmp_path / "raw/s1.jpg").write_bytes((tmp_path / "raw/s1.png").read_bytes())
    with pytest.raises(ValueError, match="ambiguous"):
        evaluate_pipeline(tmp_path / "raw", tmp_path / "_manifest.csv", service=StubService(run))


def test_exact_and_scoring_equivalent_states_are_separate():
    from core.evaluation import compare_items
    truth = {"items": [
        {"section": "math", "item": 1, "state": "valid", "marked": "A"},
        {"section": "math", "item": 2, "state": "erasure", "marked": "B"},
    ]}
    items = [
        {"section": "math", "item_number": 1, "status": "answered", "marked_answer": "B", "flags": []},
        {"section": "math", "item_number": 2, "status": "invalid", "marked_answer": None, "flags": ["multi_shade"]},
    ]
    result = compare_items(items, truth)
    assert result["exact_correct"] == 0
    assert result["collapsed_invalid_correct"] == 1
    assert result["errors"] == {"answered->answered": 1, "erasure->multi": 1}


def test_explicit_key_measures_score_and_pass_fail_changes(tmp_path):
    from tools.validate_pipeline import evaluate_pipeline
    truth, run = add_sheet(tmp_path, "s1")
    changed = deepcopy(run.report)
    changed["items"][0].update(status="blank", marked_answer=None)
    from dataclasses import replace
    service = StubService(replace(run, report=changed))
    key = {"passing_score": 1, "items": [
        {"section": row["section"], "item_number": row["item"], "correct_answer": "A"}
        for row in truth["items"]]}
    report = evaluate_pipeline(tmp_path / "raw", tmp_path / "_manifest.csv", service=service, answer_key=key)
    assert report["scoring_evaluation"]["mean_absolute_score_error"] == 1.
    assert report["scoring_evaluation"]["pass_fail_flips"] == 1


def test_cli_parity_is_strict_unless_explicit_report_policy(tmp_path, monkeypatch):
    from tools import validate_pipeline
    import cv2
    import numpy as np
    _, run = add_sheet(tmp_path, "s1")
    crop = next((tmp_path / "preview").rglob("*.png"))
    cv2.imwrite(str(crop), np.zeros((44, 44), np.uint8))
    monkeypatch.setattr(validate_pipeline, "RecognitionService", lambda **kwargs: StubService(run))
    args = ["validate", "--sheets", str(tmp_path / "raw"), "--manifest", str(tmp_path / "_manifest.csv")]
    monkeypatch.setattr("sys.argv", args)
    with pytest.raises(SystemExit, match="automatic crops"):
        validate_pipeline.main()
    monkeypatch.setattr("sys.argv", args + ["--parity-policy", "report"])
    validate_pipeline.main()


def test_prefix_free_canonical_names_have_complete_classification_metrics(tmp_path):
    from tools.validate_pipeline import evaluate_pipeline
    _, run = add_sheet(tmp_path, "s1")
    manifest = tmp_path / "_manifest.csv"
    with manifest.open(newline="") as handle:
        rows = list(csv.DictReader(handle))
    for row in rows:
        original = tmp_path / row["path"]
        destination = original.with_name(original.name.removeprefix("s1_"))
        original.rename(destination)
        row["path"] = destination.relative_to(tmp_path).as_posix()
    with manifest.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    report = evaluate_pipeline(tmp_path / "raw", manifest, service=StubService(run), extraction_mode="reviewed-crops")
    assert report["evaluated_sheets"] == 1
    assert sum(map(sum, report["bubble_classification"]["confusion_matrix"])) == 410
    assert report["per_sheet"][0]["missing_stored_crops"] == 0


def test_incomplete_source_collection_cannot_claim_full_evaluation(tmp_path):
    from tools.validate_pipeline import evaluate_pipeline
    _, run = add_sheet(tmp_path, "s1")
    add_sheet(tmp_path, "s2")
    (tmp_path / "raw/s2.png").unlink()
    with pytest.raises(ValueError, match="missing source"):
        evaluate_pipeline(tmp_path / "raw", tmp_path / "_manifest.csv", service=StubService(run))
    subset = evaluate_pipeline(tmp_path / "raw", tmp_path / "_manifest.csv", service=StubService(run), limit=1)
    assert subset["source_coverage"]["missing_sheet_ids"] == ["s2"]
    assert subset["source_coverage"]["evaluated_sheet_ids"] == ["s1"]
    assert subset["source_coverage"]["complete"] is False
    assert subset["source_coverage"]["subset_requested"] is True


def test_unmatched_classified_target_cannot_publish_partial_metrics(tmp_path):
    from dataclasses import replace
    from tools.validate_pipeline import evaluate_pipeline
    _, run = add_sheet(tmp_path, "s1")
    invalid_crop = replace(run.crops[0], letter="Z")
    bad = replace(run, crops=(invalid_crop, *run.crops[1:]))
    with pytest.raises(ValueError, match="classified crop"):
        evaluate_pipeline(tmp_path / "raw", tmp_path / "_manifest.csv", service=StubService(bad))
