from copy import deepcopy

import numpy as np
import pytest

import core.extract as extract_module
from core.extract import (
    EXPECTED_BUBBLE_COUNT,
    EXPECTED_ITEM_COUNT,
    ExtractionError,
    extract_bubbles,
    load_template,
    refine_lattice,
)


def test_extracts_all_410_template_bubbles_in_sheet_order():
    template = load_template()
    width, height = template["size"]
    registered = np.full((height, width), 255, dtype=np.uint8)

    crops = extract_bubbles(registered, template)

    assert len(crops) == EXPECTED_BUBBLE_COUNT
    assert len({(crop.section, crop.item_number) for crop in crops}) == EXPECTED_ITEM_COUNT
    assert crops[0].name == "inductive_i01_A"
    assert crops[49].name == "inductive_i10_E"
    assert crops[-1].name == "aptitude_i10_D"
    assert all(crop.image.shape == (44, 44) for crop in crops)


def test_extraction_rejects_out_of_bounds_roi():
    template = deepcopy(load_template())
    template["sections"][0]["x0"] = 1
    width, height = template["size"]
    registered = np.full((height, width, 3), 255, dtype=np.uint8)

    with pytest.raises(ExtractionError, match="outside the registered page"):
        extract_bubbles(registered, template)


def test_lattice_refinement_handles_no_detected_rings(monkeypatch):
    template = load_template()
    width, height = template["size"]
    registered = np.full((height, width), 255, dtype=np.uint8)
    monkeypatch.setattr(
        extract_module,
        "detect_bubble_rings",
        lambda _gray: np.empty((0, 3), dtype=np.float32),
    )

    offsets, diagnostics = refine_lattice(registered, template)

    assert diagnostics["quality"] == "poor"
    assert diagnostics["matched_rows"] == 0
    assert diagnostics["ring_matches"] == 0
    assert set(offsets) == {"inductive", "math", "english", "science", "aptitude"}
    assert all(float(dx[0]) == 0 and float(dy[0]) == 0 for dx, dy in offsets.values())


def _canonical_circles(template):
    return np.array([(*extract_module.template_center(section, number, option), 18.)
                     for section in template["sections"]
                     for number in range(1, section["items"] + 1)
                     for option in range(section["options"])], dtype=np.float64)


def test_alignment_residuals_measure_centers_not_just_coverage():
    from core.extract import lattice_alignment_diagnostics
    template = load_template()
    circles = _canonical_circles(template)
    report = lattice_alignment_diagnostics(circles, template, {})
    assert report["matched_unique_rings"] == 410
    assert report["residual_p95_px"] == 0
    translated = circles.copy()
    translated[:, :2] += [3, 4]
    moved = lattice_alignment_diagnostics(translated, template, {})
    assert moved["matched_unique_rings"] == 410
    assert moved["residual_p50_px"] == pytest.approx(5.)
    assert moved["residual_max_px"] == pytest.approx(5.)


def test_alignment_diagnostics_handle_no_matches_and_unique_association():
    from core.extract import lattice_alignment_diagnostics
    template = load_template()
    empty = lattice_alignment_diagnostics(np.empty((0, 3)), template, {})
    assert empty["matched_unique_rings"] == 0
    assert empty["unmatched_positions"] == 410
    assert empty["residual_p95_px"] is None
    template["sections"][0]["dx"] = 1
    circle = np.array([[225.56, 629.71, 18.]])
    report = lattice_alignment_diagnostics(circle, template, {})
    assert report["matched_unique_rings"] == 1
    assert report["duplicate_nearest_associations"] == 4
    assert report == lattice_alignment_diagnostics(circle, template, {})
    outlier = lattice_alignment_diagnostics(np.array([[-1000., -1000., 18.]]), template, {})
    assert outlier["matched_unique_rings"] == 0


def test_refinement_reuses_rings_and_preserves_fitted_geometry(monkeypatch):
    template = load_template()
    circles = _canonical_circles(template)
    calls = []
    def detect(_):
        calls.append(1)
        return circles
    monkeypatch.setattr(extract_module, "detect_bubble_rings", detect)
    offsets, report = refine_lattice(np.zeros((3328, 2404), np.uint8), template)
    assert len(calls) == 1
    assert report["alignment_residuals"]["matched_unique_rings"] == 410
    assert all(np.max(np.abs(values)) < 1e-8 for pair in offsets.values() for values in pair)
    image = np.tile(np.arange(2404, dtype=np.uint8), (3328, 1))
    assert all(np.array_equal(a.image, b.image) for a, b in zip(
        extract_bubbles(image, template, offsets), extract_bubbles(image, template)))
