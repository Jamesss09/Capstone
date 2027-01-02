from pathlib import Path

import numpy as np
import pytest

from core.bubble_model import file_sha256
from core.extract import BubbleCrop
from core.recognition import (
    BubblePrediction,
    RecognitionError,
    analyze_capture_quality,
    capture_quality_warnings,
    decide_items,
    select_bubble_class,
    summarize_items,
    validate_capture_image_quality,
    verify_pipeline_artifacts,
)


def prediction(
    section: str,
    item: int,
    option: int,
    class_name: str,
    confidence: float = 0.99,
) -> BubblePrediction:
    letters = "ABCDE"
    crop = BubbleCrop(
        section=section,
        item_number=item,
        option_index=option,
        letter=letters[option],
        center_x=100 + option * 60,
        center_y=100 + item * 60,
        image=np.zeros((44, 44), dtype=np.uint8),
    )
    probabilities = {"shaded": 0.005, "empty": 0.005, "erasure_smudge": 0.005}
    probabilities[class_name] = confidence
    return BubblePrediction(crop, class_name, confidence, probabilities)


def item_predictions(item: int, classes: list[tuple[str, float]]) -> list[BubblePrediction]:
    return [
        prediction("math", item, option, class_name, confidence)
        for option, (class_name, confidence) in enumerate(classes)
    ]


def test_item_decisions_cover_answer_blank_multi_erasure_and_low_confidence():
    predictions = []
    predictions += item_predictions(
        1,
        [("empty", 0.99), ("shaded", 0.97), ("empty", 0.99), ("empty", 0.99)],
    )
    predictions += item_predictions(2, [("empty", 0.99)] * 4)
    predictions += item_predictions(
        3,
        [("shaded", 0.95), ("empty", 0.99), ("shaded", 0.92), ("empty", 0.99)],
    )
    predictions += item_predictions(
        4,
        [("empty", 0.99), ("erasure_smudge", 0.91), ("shaded", 0.98), ("empty", 0.99)],
    )
    predictions += item_predictions(
        5,
        [("empty", 0.99), ("empty", 0.99), ("empty", 0.99), ("shaded", 0.70)],
    )

    items = decide_items(predictions, low_confidence_threshold=0.80)

    assert items[0]["status"] == "answered"
    assert items[0]["marked_answer"] == "B"
    assert items[0]["flags"] == []
    assert items[1]["status"] == "blank"
    assert items[1]["marked_answer"] is None
    assert items[2]["status"] == "invalid"
    assert items[2]["flags"] == ["multi_shade"]
    assert items[3]["status"] == "invalid"
    assert items[3]["flags"] == ["erasure"]
    assert items[4]["status"] == "answered"
    assert items[4]["marked_answer"] == "D"
    assert items[4]["flags"] == ["low_confidence"]

    assert summarize_items(items) == {
        "answered": 2,
        "blank": 1,
        "invalid": 2,
        "multi_shade": 1,
        "erasure": 1,
        "low_confidence": 1,
    }


def test_erasure_takes_priority_over_multiple_shades():
    predictions = item_predictions(
        1,
        [
            ("shaded", 0.99),
            ("shaded", 0.99),
            ("erasure_smudge", 0.99),
            ("empty", 0.99),
        ],
    )

    item = decide_items(predictions)[0]

    assert item["status"] == "invalid"
    assert item["marked_answer"] is None
    assert item["flags"] == ["erasure"]


def test_opt_in_final_shading_counts_final_mark_despite_erasure_trace():
    predictions = item_predictions(
        1, [("empty", 0.99), ("erasure_smudge", 0.91),
            ("shaded", 0.97), ("empty", 0.99)],
    )
    default = decide_items(predictions)[0]
    final = decide_items(predictions, erasure_policy="final_shading")[0]
    assert (default["status"], default["marked_answer"]) == ("invalid", None)
    assert (final["status"], final["marked_answer"], final["flags"]) == (
        "answered", "C", [],
    )
    assert final["bubbles"][1]["classification"] == "erasure_smudge"


def test_opt_in_final_shading_does_not_accept_two_shades():
    predictions = item_predictions(
        1, [("shaded", 0.97), ("erasure_smudge", 0.91),
            ("shaded", 0.92), ("empty", 0.99)],
    ) + item_predictions(
        2, [("empty", 0.99), ("erasure_smudge", 0.91),
            ("empty", 0.99), ("empty", 0.99)],
    )
    multi, blank = decide_items(predictions, erasure_policy="final_shading")
    assert (multi["status"], multi["marked_answer"], multi["flags"]) == (
        "invalid", None, ["multi_shade"],
    )
    assert (blank["status"], blank["marked_answer"]) == ("blank", None)


def test_unknown_erasure_policy_is_rejected():
    with pytest.raises(ValueError, match="erasure_policy"):
        decide_items(item_predictions(1, [("empty", 0.99)] * 4), erasure_policy="guess")


def test_production_policy_requires_erasure_probability_threshold():
    below_threshold = {
        "shaded": 0.35,
        "empty": 0.05,
        "erasure_smudge": 0.60,
    }
    above_threshold = {
        "shaded": 0.10,
        "empty": 0.05,
        "erasure_smudge": 0.85,
    }

    assert select_bubble_class(below_threshold, 0.80) == ("shaded", 0.35)
    assert select_bubble_class(above_threshold, 0.80) == ("erasure_smudge", 0.85)


def test_capture_image_quality_rejects_dark_and_blurry_images():
    dark = analyze_capture_quality(np.zeros((600, 400, 3), dtype=np.uint8))
    with pytest.raises(RecognitionError, match="too dark"):
        validate_capture_image_quality(dark)

    blurry = analyze_capture_quality(np.full((600, 400, 3), 200, dtype=np.uint8))
    with pytest.raises(RecognitionError, match="too blurry"):
        validate_capture_image_quality(blurry)

    checker = np.indices((600, 400)).sum(axis=0) % 2 * 255
    sharp = analyze_capture_quality(
        np.repeat(checker.astype(np.uint8)[..., None], 3, axis=2)
    )
    validate_capture_image_quality(sharp)


def test_capture_quality_requires_sift_and_reliable_lattice_coverage():
    good_lattice = {
        "quality": "good",
        "row_coverage": 0.90,
        "ring_coverage": 0.75,
        "sections": {
            "aptitude": {"expected_bubbles": 40},
        },
        "alignment_residuals": {
            "sections": {
                "aptitude": {"matched_unique_rings": 40, "residual_p95_px": 4.0},
            },
        },
    }
    assert capture_quality_warnings({"method": "sift"}, good_lattice) == []

    with pytest.raises(RecognitionError, match="printed content"):
        capture_quality_warnings({"method": "quad"}, good_lattice)

    with pytest.raises(RecognitionError, match="bubble rows"):
        capture_quality_warnings(
            {"method": "sift"},
            {"quality": "degraded", "row_coverage": 0.79, "ring_coverage": 0.69},
        )


def test_capture_quality_rejects_local_ring_loss_despite_good_global_coverage():
    lattice = {
        "quality": "good", "row_coverage": 0.93, "ring_coverage": 359 / 410,
        "sections": {"aptitude": {"expected_bubbles": 40}},
        "alignment_residuals": {"sections": {
            "aptitude": {"matched_unique_rings": 17, "residual_p95_px": 8.0},
        }},
    }
    with pytest.raises(RecognitionError, match="aptitude"):
        capture_quality_warnings({"method": "sift"}, lattice)


def test_capture_quality_rejects_local_drift_even_when_all_rings_are_matched():
    lattice = {
        "quality": "good", "row_coverage": 1.0, "ring_coverage": 1.0,
        "sections": {"math": {"expected_bubbles": 120}},
        "alignment_residuals": {"sections": {
            "math": {"matched_unique_rings": 120, "residual_p95_px": 24.0},
        }},
    }
    with pytest.raises(RecognitionError, match="math"):
        capture_quality_warnings({"method": "sift"}, lattice)


def test_pipeline_artifact_hashes_detect_changed_reference(tmp_path: Path):
    template = tmp_path / "template.json"
    reference = tmp_path / "reference.jpg"
    template.write_bytes(b"template")
    reference.write_bytes(b"reference")
    card = {
        "pipeline_artifacts": {
            "template_sha256": file_sha256(template),
            "reference_sha256": file_sha256(reference),
        }
    }

    assert verify_pipeline_artifacts(card, template, reference) == (
        file_sha256(template),
        file_sha256(reference),
    )
    reference.write_bytes(b"changed reference")

    with pytest.raises(RuntimeError, match="reference SHA-256 mismatch"):
        verify_pipeline_artifacts(card, template, reference)


def test_production_report_preserves_alignment_diagnostics(monkeypatch):
    from types import SimpleNamespace
    import numpy as np
    import core.extract as extract
    from core.recognition import RecognitionService
    service = RecognitionService()
    template = service.template
    circles = np.array([(*extract.template_center(section, number, option), 18.)
                        for section in template["sections"]
                        for number in range(1, section["items"] + 1)
                        for option in range(section["options"])])
    monkeypatch.setattr(extract, "detect_bubble_rings", lambda _: circles)
    registered = np.full((3328, 2404), 255, np.uint8)
    service.registrar = SimpleNamespace(register=lambda image: (registered, {"method": "sift", "inliers": 100}))
    checker = np.tile(np.array([0, 255], np.uint8), (100, 100))
    report = service.process(checker).report
    assert report["lattice"]["alignment_residuals"]["matched_unique_rings"] == 410
    assert report["lattice"]["alignment_residuals"]["residual_p95_px"] < 1e-6
    assert report["bubble_count"] == 410


def test_binary_alignment_recovers_drifting_section_and_rejects_missing_rows(monkeypatch):
    import core.extract as extract
    from core.recognition import RecognitionService

    service = RecognitionService(model_profile="binary_improved")
    circles = []
    for section in service.template["sections"]:
        for n in range(1, section["items"] + 1):
            for option in range(section["options"]):
                x, y = extract.template_center(section, n, option)
                if section["name"] == "math":
                    x += 2 * (n - 1)
                circles.append((x, y, 18.))
    rings = np.array(circles)
    monkeypatch.setattr(extract, "detect_bubble_rings", lambda _: rings)
    registration = {"method": "sift"}
    _, old = extract.refine_lattice(service.reference, service.template)
    with pytest.raises(RecognitionError, match="math"):
        capture_quality_warnings(registration, old)
    crops, lattice = service._aligned_crops(service.reference, registration)
    assert lattice["tracked_sections"] == ["math"]
    assert lattice["alignment_residuals"]["matched_unique_rings"] == 410
    assert np.allclose([(c.center_x, c.center_y) for c in crops], rings[:, :2], atol=1)
    with pytest.raises(RecognitionError, match="printed content"):
        service._aligned_crops(service.reference, {"method": "quad"})
    rings = np.delete(rings, np.s_[50:54], axis=0)
    with pytest.raises(RecognitionError, match="recapture"):
        service._aligned_crops(service.reference, registration)


def test_binary_rejects_whole_row_shift_despite_good_residuals(monkeypatch):
    import core.extract as extract
    from core.recognition import RecognitionService

    service = RecognitionService(model_profile="binary_improved")
    rings = []
    for section in service.template["sections"]:
        for n in range(1, section["items"] + 1):
            for option in range(section["options"]):
                # All ten printed rows exist, but the fitted grid begins one
                # row early. Nine of ten rows still match near-perfectly.
                shift = int(section["name"] == "aptitude")
                rings.append((*extract.template_center(section, n + shift, option), 18.))
    monkeypatch.setattr(extract, "detect_bubble_rings", lambda _: np.array(rings))
    registration = {"method": "sift"}
    _, lattice = extract.refine_lattice(service.reference, service.template)
    assert capture_quality_warnings(registration, lattice) == []
    with pytest.raises(RecognitionError, match="aptitude.*recapture"):
        service._aligned_crops(service.reference, registration)


@pytest.mark.parametrize("scenario", ["print", "faint", "unstable", "no_peer"])
def test_dark_print_requires_stable_predictions_and_visible_paper(monkeypatch, scenario):
    from dataclasses import replace
    import core.recognition as recognition

    # One apparent extra A, two reference As and two genuine marks on item 1.
    raw = [prediction("math", i, 0, "empty", 0.95) for i in (2, 3)]
    raw += [prediction("math", 1, i, "shaded") for i in range(3)]
    for p in raw:
        p.crop.image.fill(180)
        p.crop.image[:, ::2] = 50
        p.probabilities["shaded"] = 0.05 if p.class_name == "empty" else 0.9
    if scenario == "faint":
        raw[2].crop.image[7:37, 7:37] -= 20
    if scenario == "no_peer":
        raw[1].crop.image.fill(170)
    adjusted = list(raw)
    adjusted[2] = replace(raw[2], class_name="empty", confidence=0.9)
    passes = iter([adjusted, raw if scenario == "unstable" else adjusted])
    monkeypatch.setattr(recognition, "classify_bubbles", lambda *_: next(passes))
    if scenario != "print":
        with pytest.raises(RecognitionError, match="recapture"):
            recognition._check_print_contrast(raw, None, 128)
        return
    result, details = recognition._check_print_contrast(raw, None, 128)
    assert details["print_matches"] == [["math", 1, "A"]]
    assert decide_items(result)[-1]["flags"] == ["multi_shade"]
    assert raw[2].class_name == "shaded"
