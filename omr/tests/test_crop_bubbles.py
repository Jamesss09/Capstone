from copy import deepcopy
import json
from pathlib import Path

import numpy as np
import pytest

from core.extract import extract_bubbles
from tools import crop_bubbles
from tools.crop_bubbles import (
    TEMPLATE_PATH,
    apply_refinement_overrides,
    classify,
    crop_sheet,
)


def test_erased_bubble_is_smudge_and_final_mark_is_shaded():
    row = {"marked": "C", "state": "erasure", "erased": "A"}

    assert classify(row, "A") == "erasure_smudge"
    assert classify(row, "C") == "shaded"
    assert classify(row, "B") == "empty"


def test_multiple_erased_letters_are_supported():
    row = {"marked": "D", "state": "erasure", "erased": ["A", "C"]}

    assert classify(row, "A") == "erasure_smudge"
    assert classify(row, "C") == "erasure_smudge"
    assert classify(row, "D") == "shaded"


def test_invalid_item_keeps_marked_bubble_shaded():
    row = {"marked": "A", "state": "invalid"}

    assert classify(row, "A") == "shaded"
    assert classify(row, "B") == "empty"


def test_truth_can_override_refinement_coefficients():
    offsets = {"math": (np.array([0.0]), np.array([0.0]))}
    truth = {
        "alignment": {
            "refinement_overrides": {
                "math": {
                    "dx_coefficients": [0.25, 1.5],
                    "dy_coefficients": [-0.5, 2.0],
                }
            }
        }
    }

    assert apply_refinement_overrides(offsets, truth) == ["math"]
    assert np.array_equal(offsets["math"][0], np.array([0.25, 1.5]))
    assert np.array_equal(offsets["math"][1], np.array([-0.5, 2.0]))


def _small_center_fixture():
    template = {
        "size": [160, 160], "roi_size": 44,
        "sections": [{
            "name": "math", "items": 2, "options": 2,
            "x0": 50, "dx": 60, "y0": 50, "dy": 60,
        }],
    }
    truth = {
        "items": [{"section": "math", "item": 1, "state": "valid", "marked": "A"}],
        "alignment": {
            "status": "reviewed",
            "bubble_center_overrides": {
                "math": [[[45.25, 46.75], [110, 50]], [[50, 110], [110, 110]]],
            },
        },
    }
    return template, truth


def test_center_overrides_require_complete_section_geometry():
    template, truth = _small_center_fixture()
    centers = crop_bubbles.load_bubble_center_overrides(truth, template)

    assert len(centers) == 4
    assert centers[("math", 1, 0)] == (45.25, 46.75)
    assert crop_bubbles.load_bubble_center_overrides({"items": []}, template) == {}


@pytest.mark.parametrize("raw", [
    None,
    [],
    {"unknown": []},
    {"math": []},
    {"math": [[[50, 50]]]},
    {"math": [[[50, 50]], [[50, 110]]]},
])
def test_center_overrides_reject_malformed_sections(raw):
    template, truth = _small_center_fixture()
    truth["alignment"]["bubble_center_overrides"] = raw

    with pytest.raises(ValueError):
        crop_bubbles.load_bubble_center_overrides(truth, template)


@pytest.mark.parametrize("point", [
    [float("nan"), 50], [50, float("inf")], ["50", 50], [True, 50],
    [50], [50, 50, 50], None, [-1, 50], [50, 10], [160, 50], [50, 160],
])
def test_center_overrides_reject_invalid_or_out_of_bounds_points(point):
    template, truth = _small_center_fixture()
    truth["alignment"]["bubble_center_overrides"]["math"][0][0] = point

    with pytest.raises(ValueError):
        crop_bubbles.load_bubble_center_overrides(truth, template)


def test_center_override_uses_exact_pixels_without_changing_labels():
    template = json.loads(TEMPLATE_PATH.read_text(encoding="utf-8"))
    width, height = template["size"]
    warped = np.tile(np.arange(width, dtype=np.uint8), (height, 1))
    truth = {
        "items": [{"section": "math", "item": 1, "state": "valid", "marked": "A"}],
        "alignment": {
            "status": "reviewed",
            "bubble_center_overrides": {
                "math": [
                    [[100 + 60 * option, 100 + 60 * row] for option in range(4)]
                    for row in range(30)
                ],
            },
        },
    }
    truth["alignment"]["bubble_center_overrides"]["math"][0][0] = [45.25, 46.75]
    original = warped.copy()

    records = crop_sheet(warped, template, truth, {})
    first_math = next(r for r in records if r["name"] == "math_i01_A")

    assert first_math["label"] == "shaded"
    assert np.array_equal(first_math["image"], warped[25:69, 23:67])
    assert np.array_equal(original, warped)

    changed_labels = deepcopy(truth)
    changed_labels["items"][0] = {
        "section": "math", "item": 1, "state": "blank", "marked": [],
    }
    relabeled = crop_sheet(warped, template, changed_labels, {})
    relabeled_math = next(r for r in relabeled if r["name"] == "math_i01_A")
    assert relabeled_math["label"] == "empty"
    assert np.array_equal(relabeled_math["image"], first_math["image"])


def test_sheets_without_center_overrides_keep_extractor_pixels():
    template = json.loads(TEMPLATE_PATH.read_text(encoding="utf-8"))
    width, height = template["size"]
    warped = np.tile(np.arange(width, dtype=np.uint8), (height, 1))
    bubbles = extract_bubbles(warped, template, {})

    records = crop_sheet(warped, template, {"items": []}, {})

    assert len(records) == len(bubbles) == 410
    assert all(np.array_equal(r["image"], b.image) for r, b in zip(records, bubbles))


def test_reviewed_centers_do_not_depend_on_discarded_automatic_windows():
    template = json.loads(TEMPLATE_PATH.read_text(encoding="utf-8"))
    width, height = template["size"]
    warped = np.tile(np.arange(width, dtype=np.uint8), (height, 1))
    truth = {
        "items": [],
        "alignment": {
            "status": "reviewed",
            "bubble_center_overrides": {
                "math": [
                    [[100 + 60 * option, 100 + 60 * row] for option in range(4)]
                    for row in range(30)
                ],
            },
        },
    }
    offsets = {"math": (np.array([10000.0]), np.array([10000.0]))}

    records = crop_sheet(warped, template, truth, offsets)

    assert len(records) == 410
    first_math = next(r for r in records if r["name"] == "math_i01_A")
    assert np.array_equal(first_math["image"], warped[78:122, 78:122])
    assert records[0]["name"] == "inductive_i01_A"
    assert np.array_equal(records[0]["image"], warped[608:652, 204:248])


def test_pending_alignment_blocks_crop_extraction(monkeypatch):
    template, truth = _small_center_fixture()
    truth["alignment"]["status"] = "pending_review"
    called = []
    monkeypatch.setattr(crop_bubbles, "extract_bubbles", lambda *_: called.append(True))

    with pytest.raises(ValueError, match="pending review"):
        crop_sheet(np.zeros((160, 160), dtype=np.uint8), template, truth, {})
    assert not called


def test_overlay_uses_the_same_reviewed_centers(monkeypatch):
    template, truth = _small_center_fixture()
    centers = crop_bubbles.load_bubble_center_overrides(truth, template)
    drawn = []
    monkeypatch.setattr(crop_bubbles.cv2, "circle", lambda image, center, *_: drawn.append(center))
    monkeypatch.setattr(crop_bubbles.cv2, "imwrite", lambda *_: True)

    crop_bubbles.overlay(
        np.zeros((160, 160, 3), dtype=np.uint8), template, {}, Path("unused.png"), centers,
    )

    assert drawn == [(45, 47), (110, 50), (50, 110), (110, 110)]


def test_all_crop_qa_pages_cover_410_identified_positions(tmp_path, monkeypatch):
    records = [{"image": np.zeros((44, 44), np.uint8), "label": "empty",
                "section": "math", "item": n, "letter": "A", "name": f"math_i{n:03d}_A"}
               for n in range(1, 411)]
    captions = []
    original = crop_bubbles.cv2.putText
    def capture(image, text, *args):
        captions.append(text)
        return original(image, text, *args)
    monkeypatch.setattr(crop_bubbles.cv2, "putText", capture)
    pages = crop_bubbles.contact_sheet_pages(records, tmp_path / "qa.png", scale=1)
    assert len(pages) == 6
    assert len([text for text in captions if text.startswith("math/")]) == 410
    assert len(set(text for text in captions if text.startswith("math/"))) == 410
    assert all(crop_bubbles.cv2.imread(str(path)) is not None for path in pages)


def test_automatic_crop_mode_ignores_reviewed_geometry():
    template = json.loads(TEMPLATE_PATH.read_text())
    warped = np.tile(np.arange(2404, dtype=np.uint8), (3328, 1))
    truth = {"items": [], "alignment": {"bubble_center_overrides": {
        "math": [[[100 + 60 * option, 100 + 60 * row] for option in range(4)] for row in range(30)]}}}
    actual, mode, sections = crop_bubbles.prepare_crops(warped, template, truth, {}, extraction_mode="automatic")
    expected = extract_bubbles(warped, template, {})
    assert all(np.array_equal(a["image"], b.image) for a, b in zip(actual, expected))
    assert mode == "automatic"
    assert sections == []
