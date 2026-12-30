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


def _contact_records():
    template = json.loads(TEMPLATE_PATH.read_text())
    records = []
    for section in template["sections"]:
        for item in range(1, section["items"] + 1):
            for letter in "ABCDE"[:section["options"]]:
                index = len(records)
                records.append({
                    "image": np.full((44, 44), index % 251, np.uint8),
                    "label": "empty" if index < 350 else "shaded" if index < 395 else "erasure_smudge",
                    "section": section["name"], "item": item, "letter": letter,
                    "name": f"{section['name']}_i{item:02d}_{letter}",
                })
    return records


def test_ungrouped_contact_sheet_contains_all_410_crops_and_full_captions(tmp_path, monkeypatch):
    records = _contact_records()
    originals = [record["image"].copy() for record in records]
    captions = []
    original_put_text = crop_bubbles.cv2.putText

    def capture(image, text, *args):
        captions.append(text)
        return original_put_text(image, text, *args)

    monkeypatch.setattr(crop_bubbles.cv2, "putText", capture)
    output = tmp_path / "qa.png"
    crop_bubbles.contact_sheet(records, output, scale=1, group_by_label=False)

    image = crop_bubbles.cv2.imread(str(output))
    assert image.shape == (41 * 88, 10 * 190, 3)
    assert captions[::2] == [
        f"{record['section']}/{record['item']}/{record['letter']}" for record in records
    ]
    assert captions[1::2] == [record["label"] for record in records]
    assert len(set(captions[::2])) == 410
    for index, record in enumerate(records):
        row, column = divmod(index, 10)
        x, y = column * 190 + 4, row * 88 + 4
        expected = np.repeat(record["image"][:, :, None], 3, axis=2)
        assert np.array_equal(image[y:y + 44, x:x + 44], expected)
        assert np.array_equal(record["image"], originals[index])
    assert sorted(tmp_path.iterdir()) == [output]


def test_contact_sheet_sampling_requires_an_explicit_limit(tmp_path, monkeypatch):
    captions = []
    monkeypatch.setattr(
        crop_bubbles.cv2, "putText",
        lambda image, text, *args: captions.append(text),
    )
    crop_bubbles.contact_sheet(
        _contact_records(), tmp_path / "sample.png", per_class=2, scale=1, group_by_label=False,
    )
    assert len(captions) == 12
    assert captions[1::2] == ["shaded"] * 2 + ["empty"] * 2 + ["erasure_smudge"] * 2


def test_grouped_contact_sheet_covers_all_crops_under_class_headers(tmp_path, monkeypatch):
    records = _contact_records()
    original_order = [record["name"] for record in records]
    captions = []
    original_put_text = crop_bubbles.cv2.putText

    def capture(image, text, *args):
        captions.append(text)
        return original_put_text(image, text, *args)

    monkeypatch.setattr(crop_bubbles.cv2, "putText", capture)
    output = tmp_path / "grouped.png"
    crop_bubbles.contact_sheet(records, output, scale=1)
    image = crop_bubbles.cv2.imread(str(output))
    expected_captions = []
    top = 0
    for label, title in (
        ("shaded", "Shaded"), ("empty", "Empty"), ("erasure_smudge", "Erasure / Smudge"),
    ):
        bucket = [record for record in records if record["label"] == label]
        expected_captions.append(f"{title} ({len(bucket)} crops)")
        top += 52
        for index, record in enumerate(bucket):
            row, column = divmod(index, 10)
            x, y = column * 190 + 4, top + row * 88 + 4
            expected = np.repeat(record["image"][:, :, None], 3, axis=2)
            assert np.array_equal(image[y:y + 44, x:x + 44], expected)
            expected_captions.extend([
                f"{record['section']}/{record['item']}/{record['letter']}", label,
            ])
        top += ((len(bucket) + 9) // 10) * 88
    assert image.shape == (top, 1900, 3)
    assert captions == expected_captions
    assert len([text for text in captions if "/" in text and text != "Erasure / Smudge (15 crops)"]) == 410
    assert [record["name"] for record in records] == original_order


def test_grouped_contact_sheet_displays_empty_class_headers(tmp_path, monkeypatch):
    captions = []
    monkeypatch.setattr(
        crop_bubbles.cv2, "putText",
        lambda image, text, *args: captions.append(text),
    )
    output = tmp_path / "grouped.png"
    crop_bubbles.contact_sheet(_contact_records()[:2], output, scale=1)
    assert "Shaded (0 crops)" in captions
    assert "Empty (2 crops)" in captions
    assert "Erasure / Smudge (0 crops)" in captions
    assert crop_bubbles.cv2.imread(str(output)).shape == (3 * 52 + 88, 1900, 3)


def test_grouped_contact_sheet_rejects_unknown_labels_instead_of_omitting_crops(tmp_path):
    records = _contact_records()[:1]
    records[0]["label"] = "valid"
    output = tmp_path / "grouped.png"
    with pytest.raises(ValueError, match="unknown contact sheet label"):
        crop_bubbles.contact_sheet(records, output, scale=1)
    assert not output.exists()


@pytest.mark.parametrize("kwargs", [{"scale": 0}, {"per_class": 0}])
def test_contact_sheet_rejects_invalid_sizes(tmp_path, kwargs):
    with pytest.raises(ValueError, match="positive"):
        crop_bubbles.contact_sheet(_contact_records(), tmp_path / "qa.png", **kwargs)


def test_contact_sheet_reports_encoding_failure(tmp_path, monkeypatch):
    output = tmp_path / "qa.png"
    output.write_bytes(b"previous QA image")
    monkeypatch.setattr(crop_bubbles.cv2, "imencode", lambda *_: (False, None))
    with pytest.raises(OSError, match="could not encode QA image"):
        crop_bubbles.contact_sheet(_contact_records()[:1], output, scale=1)
    assert output.read_bytes() == b"previous QA image"
    assert list(tmp_path.iterdir()) == [output]


def test_contact_sheet_replacement_stays_in_destination_folder(tmp_path, monkeypatch):
    output = tmp_path / "preview" / "qa.png"
    calls = []
    original_replace = crop_bubbles.os.replace

    def replace(source, destination):
        source, destination = Path(source), Path(destination)
        assert source.parent == destination.parent == output.parent
        assert source != destination and source.is_file()
        assert crop_bubbles.cv2.imread(str(source)) is not None
        calls.append((source, destination))
        original_replace(source, destination)

    monkeypatch.setattr(crop_bubbles.os, "replace", replace)
    crop_bubbles.contact_sheet(_contact_records()[:1], output, scale=1)
    assert len(calls) == 1
    assert crop_bubbles.cv2.imread(str(output)) is not None
    assert list(output.parent.iterdir()) == [output]


def test_contact_sheet_failed_replacement_preserves_old_image_and_cleans_temp(tmp_path, monkeypatch):
    output = tmp_path / "qa.png"
    output.write_bytes(b"previous QA image")

    def fail_replace(*_):
        raise OSError("replacement failed")

    monkeypatch.setattr(crop_bubbles.os, "replace", fail_replace)
    with pytest.raises(OSError, match="replacement failed"):
        crop_bubbles.contact_sheet(_contact_records()[:1], output, scale=1)
    assert output.read_bytes() == b"previous QA image"
    assert list(tmp_path.iterdir()) == [output]


def test_qa_image_regeneration_preserves_pixels_without_temp_residue(tmp_path):
    output = tmp_path / "qa.png"
    first = np.full((44, 44, 3), 20, np.uint8)
    second = np.full((44, 44, 3), 200, np.uint8)
    crop_bubbles._write_qa_image(output, first)
    assert np.array_equal(crop_bubbles.cv2.imread(str(output)), first)
    crop_bubbles._write_qa_image(output, second)
    assert np.array_equal(crop_bubbles.cv2.imread(str(output)), second)
    assert list(tmp_path.iterdir()) == [output]


def test_qa_image_temp_collision_does_not_delete_existing_files(tmp_path, monkeypatch):
    from types import SimpleNamespace

    output = tmp_path / "qa.png"
    output.write_bytes(b"previous QA image")
    collision = tmp_path / ".qa-fixed.tmp"
    collision.write_bytes(b"unrelated existing file")
    monkeypatch.setattr(crop_bubbles, "uuid4", lambda: SimpleNamespace(hex="fixed"))
    with pytest.raises(FileExistsError):
        crop_bubbles._write_qa_image(output, np.zeros((44, 44, 3), np.uint8))
    assert output.read_bytes() == b"previous QA image"
    assert collision.read_bytes() == b"unrelated existing file"


def test_empty_contact_sheet_does_not_write_an_image(tmp_path):
    output = tmp_path / "qa.png"
    crop_bubbles.contact_sheet([], output)
    assert not output.exists()


@pytest.mark.parametrize("paginated", [False, True])
def test_preview_defaults_to_one_complete_contact_sheet(tmp_path, monkeypatch, capsys, paginated):
    image_path, truth_path = tmp_path / "sheet_099.jpg", tmp_path / "sheet_099.json"
    image_path.write_bytes(b"synthetic image; registration is stubbed")
    truth_path.write_text(json.dumps({"sheet_id": "sheet_099", "items": []}))
    records = _contact_records()
    calls = []
    args = [
        "crop_bubbles.py", "preview", "--image", str(image_path),
        "--truth", str(truth_path), "--dataset", str(tmp_path),
    ]
    if paginated:
        args.append("--contact-sheet-pages")
    monkeypatch.setattr(crop_bubbles.sys, "argv", args)
    monkeypatch.setattr(
        crop_bubbles, "register_file",
        lambda *_: (np.zeros((1, 1, 3), np.uint8), {"method": "sift", "matches": 100, "inliers": 100}),
    )
    monkeypatch.setattr(crop_bubbles, "refine_lattice", lambda *_: (
        {}, {"quality": "good", "matched_rows": 100, "expected_rows": 100,
             "ring_matches": 410, "expected_bubbles": 410},
    ))
    monkeypatch.setattr(crop_bubbles, "prepare_crops", lambda *args, **kwargs: (records, "automatic", []))
    monkeypatch.setattr(crop_bubbles, "write_crops", lambda *args: {"empty": 350, "shaded": 45, "erasure_smudge": 15})
    monkeypatch.setattr(crop_bubbles, "contact_sheet", lambda rows, path: calls.append(("single", len(rows), path.name)))

    def pages(rows, path):
        calls.append(("pages", len(rows), path.name))
        return [path.with_name(f"{path.stem}_p{page:03d}.png") for page in range(1, 7)]

    monkeypatch.setattr(crop_bubbles, "contact_sheet_pages", pages)
    monkeypatch.setattr(crop_bubbles, "overlay", lambda *_: None)
    crop_bubbles.main()
    assert calls == [
        ("single", 410, "_contact_sheet_sheet_099.png"),
    ] + ([("pages", 410, "_contact_sheet_sheet_099.png")] if paginated else [])
    output = capsys.readouterr().out
    assert "one grouped contact sheet; inspect all 410 crops" in output
    assert ("optional paginated QA: 6 pages" in output) == paginated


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
