"""Crop template ROIs from a registered sheet and label them from the JSON truth.

Layout
------
Crops are grouped by class, then by sheet::

    crops/preview/shaded/sheet_001/sheet_001_math_i01_B.png
    crops/train/shaded/sheet_002/sheet_002_math_i01_B.png

Every filename carries its sheet id, and each crop is also listed in a manifest
so you can group or filter by sheet::

    crops/preview/_manifest.csv   sheet_id,split,class,path
    crops/_manifest.csv           sheet_id,split,class,path

``path`` is relative to the manifest's folder and includes the sheet folder.
Training reads the manifest, not ``ImageFolder``, because ``ImageFolder`` does
not see images nested one level below the class folder.

Modes
-----
preview : write crops to ``crops/preview/<class>/<sheet_id>/``, refresh the
          preview manifest, and build a per-sheet contact sheet for QA.
label   : write crops to ``crops/<split>/<class>/<sheet_id>/`` and refresh the
          training manifest.

Class rules (per bubble):
    state == erasure without "erased"    -> marked letter erasure_smudge
    state == erasure with "erased": X    -> X erasure_smudge, marked shaded
    state == invalid                     -> marked letter shaded
    letter marked                        -> shaded
    otherwise                            -> empty

Multi-mark items stay ``state: multi`` in the truth with every marked
letter listed. Each filled bubble is still a ``shaded`` crop: a 44x44
crop cannot see the neighbouring bubble, so multi is decided at item
level by counting shaded bubbles.

Explicitly invalid items follow the same per-bubble rule: their marked
letters remain ``shaded`` crops while ``state: invalid`` records the
item-level truth.

Optional ``alignment.bubble_center_overrides`` contains reviewed registered-image
``[x, y]`` pairs for every item and option of each supplied section. These only
recenter crop windows; they do not sharpen images or improve automatic alignment.
``alignment.status: pending_review`` blocks crop generation.

Usage (from omr/):
    python tools/crop_bubbles.py preview \
        --image dataset/raw_sheets/sheet_001.jpg \
        --truth dataset/raw_sheets/sheet_001.json
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.extract import BubbleCrop, extract_bubbles, refine_lattice, refined_center, validate_template
from core.preprocess import register_file
from core.truth import validate_truth, truth_warnings
from core.bubble_model import file_sha256
from core.dataset_io import replace_sheet_crops

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_PATH = ROOT / "core" / "templates" / "tmc_v1.json"
REFERENCE_PATH = TEMPLATE_PATH.parent / "Answer_Key_Format.jpg"
CLASSES = ("shaded", "empty", "erasure_smudge")
MANIFEST_FIELDS = ("sheet_id", "split", "class", "path")


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def classify(truth_row: dict, letter: str) -> str:
    state = truth_row.get("state", "blank")
    marked_set = _letter_set(truth_row.get("marked"))

    if state == "erasure":
        erased = truth_row.get("erased")
        if erased is None:
            # smudge sits on the marked option itself (e.g. sheet_006)
            if letter in marked_set:
                return "erasure_smudge"
        else:
            # fill on the marked option, smudge on a different option
            if letter in _letter_set(erased):
                return "erasure_smudge"
    if letter in marked_set:
        return "shaded"
    return "empty"


def _letter_set(value: object) -> set[str]:
    """Return one or more answer letters from a truth-field value."""
    if isinstance(value, str):
        return {value}
    if isinstance(value, list):
        return {item for item in value if isinstance(item, str)}
    return set()


def apply_refinement_overrides(
    offsets: dict[str, tuple[np.ndarray, np.ndarray]], truth: dict
) -> list[str]:
    """Apply optional, QA-reviewed polynomial coefficients from sheet truth."""
    overrides = truth.get("alignment", {}).get("refinement_overrides", {})
    if not isinstance(overrides, dict):
        raise ValueError("alignment.refinement_overrides must be an object")

    applied = []
    for section_name, value in overrides.items():
        if section_name not in offsets:
            raise ValueError(f"unknown refinement override section {section_name!r}")
        if not isinstance(value, dict):
            raise ValueError(f"refinement override for {section_name!r} must be an object")
        dx = np.asarray(value.get("dx_coefficients"), dtype=np.float64)
        dy = np.asarray(value.get("dy_coefficients"), dtype=np.float64)
        if (
            dx.ndim != 1
            or dy.ndim != 1
            or not dx.size
            or not dy.size
            or not np.isfinite(dx).all()
            or not np.isfinite(dy).all()
        ):
            raise ValueError(
                f"refinement override for {section_name!r} has invalid coefficients"
            )
        offsets[section_name] = (dx, dy)
        applied.append(section_name)
    return sorted(applied)


def crop_sheet(warped: np.ndarray, template: dict, truth: dict, offsets: dict) -> list[dict]:
    if truth.get("alignment", {}).get("status") == "pending_review":
        raise ValueError("crop alignment is pending review; no crops may be written")
    truth = validate_truth(truth, template)
    centers = load_bubble_center_overrides(truth, template)
    lookups = {(row["section"], row["item"]): row for row in truth["items"]}
    bubbles = (
        _reviewed_bubbles(warped, template, offsets, centers)
        if centers else extract_bubbles(warped, template, offsets)
    )

    records = []
    for bubble in bubbles:
        row = lookups.get(
            (bubble.section, bubble.item_number),
            {"marked": None, "state": "blank"},
        )
        records.append({
            "image": bubble.image,
            "label": classify(row, bubble.letter),
            "name": bubble.name,
            "section": bubble.section,
            "item": bubble.item_number,
            "letter": bubble.letter,
        })
    return records


def prepare_crops(
    warped: np.ndarray, template: dict, truth: dict, offsets: dict, *,
    extraction_mode: str = "reviewed",
) -> tuple[list[dict], str, list[str]]:
    """Keep automatic geometry independent of annotation-only corrections."""
    if extraction_mode not in ("automatic", "reviewed"):
        raise ValueError("unknown extraction mode")
    if extraction_mode == "automatic":
        automatic_truth = {**truth, "alignment": {"status": truth.get("alignment", {}).get("status")}}
        return crop_sheet(warped, template, automatic_truth, offsets), "automatic", []
    sections = apply_refinement_overrides(offsets, truth)
    centers = load_bubble_center_overrides(truth, template)
    sections = sorted(set(sections) | {key[0] for key in centers})
    return crop_sheet(warped, template, truth, offsets), "reviewed" if sections else "automatic", sections


def _reviewed_bubbles(warped: np.ndarray, template: dict, offsets: dict, centers: dict) -> list:
    """Crop reviewed positions directly, without validating discarded windows."""
    validate_template(template)
    if not isinstance(warped, np.ndarray) or not warped.size or warped.dtype != np.uint8:
        raise ValueError("registered sheet must be a non-empty uint8 image")
    if warped.ndim == 2:
        gray = warped
    elif warped.ndim == 3 and warped.shape[2] in (3, 4):
        gray = cv2.cvtColor(warped, cv2.COLOR_BGR2GRAY)
    else:
        raise ValueError("unsupported registered sheet shape")
    width, height = template["size"]
    if gray.shape != (height, width):
        raise ValueError("registered sheet dimensions do not match template")
    size = template["roi_size"]
    bubbles = []
    for section in template["sections"]:
        name = section["name"]
        for item in range(1, section["items"] + 1):
            for option in range(section["options"]):
                center = centers.get((name, item, option))
                if center is None:
                    center = refined_center(section, item, option, offsets)
                x, y = center
                x0, y0 = int(round(x)) - size // 2, int(round(y)) - size // 2
                if x0 < 0 or y0 < 0 or x0 + size > width or y0 + size > height:
                    raise ValueError(f"bubble ROI outside page for {name} item {item}")
                image = np.ascontiguousarray(gray[y0 : y0 + size, x0 : x0 + size]).copy()
                bubbles.append(BubbleCrop(name, item, option, chr(65 + option), x, y, image))
    return bubbles


def load_bubble_center_overrides(truth: dict, template: dict) -> dict:
    """Load reviewed [x, y] centers in registered-image coordinates.

    Each supplied section contains all rows, each containing all options.
    These crop-QA annotations do not alter automatic recognition or pixels.
    """
    raw = truth.get("alignment", {}).get("bubble_center_overrides", {})
    if not isinstance(raw, dict):
        raise ValueError("alignment.bubble_center_overrides must be an object")
    sections = {section["name"]: section for section in template["sections"]}
    width, height = template["size"]
    size = template["roi_size"]
    centers = {}
    for name, rows in raw.items():
        if name not in sections:
            raise ValueError(f"unknown bubble center override section {name!r}")
        section = sections[name]
        if not isinstance(rows, list) or len(rows) != section["items"]:
            raise ValueError(f"bubble center override for {name!r} must include every row")
        for item, options in enumerate(rows, 1):
            if not isinstance(options, list) or len(options) != section["options"]:
                raise ValueError(f"bubble center override for {name!r} must include every option")
            for option, point in enumerate(options):
                if (
                    not isinstance(point, list)
                    or len(point) != 2
                    or any(
                        isinstance(value, bool)
                        or not isinstance(value, (int, float))
                        or not np.isfinite(value)
                        for value in point
                    )
                ):
                    raise ValueError(f"invalid bubble center override for {name!r} item {item}")
                x, y = (float(value) for value in point)
                x0, y0 = int(round(x)) - size // 2, int(round(y)) - size // 2
                if x0 < 0 or y0 < 0 or x0 + size > width or y0 + size > height:
                    raise ValueError(f"bubble center override outside page for {name!r} item {item}")
                centers[(name, item, option)] = (x, y)
    return centers


def _update_manifest(path: Path, rows: list[dict]) -> None:
    """Replace this sheet's rows, keep the rows of every other sheet."""
    path.parent.mkdir(parents=True, exist_ok=True)
    sheets = {row["sheet_id"] for row in rows}
    kept = []
    if path.exists():
        with path.open(newline="", encoding="utf-8") as handle:
            kept = [
                row for row in csv.DictReader(handle)
                if row.get("sheet_id") not in sheets
            ]
    merged = sorted(
        kept + rows,
        key=lambda row: (row["sheet_id"], row["split"], row["class"], row["path"]),
    )
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=MANIFEST_FIELDS)
        writer.writeheader()
        writer.writerows(merged)


def _rows_for_sheet(path: Path, sheet_id: str) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as handle:
        return [row for row in csv.DictReader(handle) if row["sheet_id"] == sheet_id]


def write_crops(
    records: list[dict], out_dir: Path, sheet_id: str, split: str, manifest: Path,
    provenance_entry: dict | None = None,
) -> dict[str, int]:
    """Write ``sheet_id``-prefixed crops and list them in ``manifest``."""
    return replace_sheet_crops(records, out_dir, sheet_id, split, manifest, provenance_entry)


def _write_qa_image(path: Path, image: np.ndarray) -> None:
    """Replace QA images via a sibling file inheriting the destination ACL."""
    success, encoded = cv2.imencode(path.suffix, image)
    if not success:
        raise OSError(f"could not encode QA image {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.stem}-{uuid4().hex}.tmp")
    created = False
    try:
        # Normal exclusive creation inherits this folder's permissions. Moving
        # a file from an external temp directory can retain a restrictive ACL.
        with temporary.open("xb") as handle:
            created = True
            handle.write(encoded.tobytes())
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if created:
            temporary.unlink(missing_ok=True)


def _contact_sheet_image(records: list[dict], scale: int) -> np.ndarray:
    """Render every supplied crop in order, with position and class captions."""
    cell_w, cell_h = max(190, 44 * scale + 8), 44 * scale + 44
    image = np.full((((len(records) + 9) // 10) * cell_h, 10 * cell_w, 3), 255, np.uint8)
    for index, record in enumerate(records):
        row, column = divmod(index, 10)
        x, y = column * cell_w + 4, row * cell_h + 4
        crop = cv2.resize(record["image"], (44 * scale, 44 * scale), interpolation=cv2.INTER_NEAREST)
        image[y:y + 44 * scale, x:x + 44 * scale] = cv2.cvtColor(crop, cv2.COLOR_GRAY2BGR)
        for line, caption in enumerate((
            f"{record['section']}/{record['item']}/{record['letter']}", record["label"],
        )):
            cv2.putText(image, caption, (x, y + 44 * scale + 14 + 15 * line),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 0, 0), 1, cv2.LINE_AA)
    return image


def contact_sheet(
    records: list[dict], path: Path, per_class: int | None = None, scale: int = 4,
    *, group_by_label: bool = True,
) -> None:
    """One complete QA image grouped by class; sampling is explicitly opt-in."""
    if scale < 1 or (per_class is not None and per_class < 1):
        raise ValueError("scale and per_class must be positive")
    if any(record["label"] not in CLASSES for record in records):
        raise ValueError("unknown contact sheet label")
    cells = records if per_class is None else [
        record for name in CLASSES
        for record in [r for r in records if r["label"] == name][:per_class]
    ]
    if not cells:
        return
    if group_by_label:
        titles = {"shaded": "Shaded", "empty": "Empty", "erasure_smudge": "Erasure / Smudge"}
        width = 10 * max(190, 44 * scale + 8)
        bands = []
        for name in CLASSES:
            bucket = [record for record in cells if record["label"] == name]
            header = np.full((52, width, 3), 240, np.uint8)
            cv2.putText(
                header, f"{titles[name]} ({len(bucket)} crops)", (12, 34),
                cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 1, cv2.LINE_AA,
            )
            bands.append(header)
            if bucket:
                bands.append(_contact_sheet_image(bucket, scale))
        image = np.concatenate(bands, axis=0)
    else:
        image = _contact_sheet_image(cells, scale)
    _write_qa_image(path, image)


def contact_sheet_pages(
    records: list[dict], path: Path, *, page_size: int = 80, scale: int = 4,
) -> list[Path]:
    """Optional paginated copies of all records, in the same extraction order."""
    if page_size < 1 or scale < 1:
        raise ValueError("page_size and scale must be positive")
    pages = []
    path.parent.mkdir(parents=True, exist_ok=True)
    for start in range(0, len(records), page_size):
        output = path.with_name(f"{path.stem}_p{len(pages) + 1:03d}{path.suffix}")
        _write_qa_image(output, _contact_sheet_image(records[start:start + page_size], scale))
        pages.append(output)
    return pages


def overlay(
    warped: np.ndarray, template: dict, offsets: dict, path: Path,
    center_overrides: dict | None = None,
) -> None:
    vis = warped.copy()
    centers = center_overrides or {}
    for section in template["sections"]:
        for item in range(1, section["items"] + 1):
            for option in range(section["options"]):
                cx, cy = refined_center(section, item, option, offsets)
                cx, cy = centers.get((section["name"], item, option), (cx, cy))
                cv2.circle(vis, (int(round(cx)), int(round(cy))), template["roi_size"] // 2,
                           (0, 0, 255), 1)
    cv2.imwrite(str(path), cv2.resize(vis, None, fx=0.5, fy=0.5))


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="mode", required=True)

    preview = sub.add_parser("preview")
    preview.add_argument("--image", type=Path, required=True)
    preview.add_argument("--truth", type=Path, required=True)
    preview.add_argument("--template", type=Path, default=TEMPLATE_PATH)
    preview.add_argument("--dataset", type=Path, default=ROOT / "dataset")
    preview.add_argument("--sheet-id", default=None)
    preview.add_argument(
        "--contact-sheet-pages", action="store_true",
        help="also write optional 80-crop QA pages; the default is one complete contact sheet",
    )

    label = sub.add_parser("label")
    label.add_argument("--image", type=Path, required=True)
    label.add_argument("--truth", type=Path, required=True)
    label.add_argument("--template", type=Path, default=TEMPLATE_PATH)
    label.add_argument("--dataset", type=Path, default=ROOT / "dataset")
    label.add_argument("--split", choices=("train", "val", "test"), required=True)
    label.add_argument("--sheet-id", default=None)
    for command in (preview, label):
        command.add_argument("--require-complete", action="store_true")
        command.add_argument("--extraction-mode", choices=("automatic", "reviewed"), default="reviewed")

    args = parser.parse_args()
    template = load_json(args.template)
    sheet_id = args.sheet_id or args.image.stem
    original_truth = load_json(args.truth)
    truth = validate_truth(
        original_truth, template, expected_sheet_id=sheet_id,
        require_complete=args.require_complete,
    )
    for warning in truth_warnings(original_truth, template):
        print("truth warning:", warning)
    warped, info = register_file(args.image, REFERENCE_PATH)
    print(f"registration: {info['method']} matches={info['matches']} inliers={info['inliers']}")

    offsets, lattice = refine_lattice(warped, template)
    print(
        "lattice: "
        f"quality={lattice['quality']} "
        f"rows={lattice['matched_rows']}/{lattice['expected_rows']} "
        f"rings={lattice['ring_matches']}/{lattice['expected_bubbles']}"
    )
    records, actual_mode, sections = prepare_crops(
        warped, template, truth, offsets, extraction_mode=args.extraction_mode,
    )
    centers = load_bubble_center_overrides(truth, template) if actual_mode == "reviewed" else {}
    print(f"extraction mode: {actual_mode}; override sections: {sections}")
    provenance_entry = {
        "physical_sheet_id": truth.get("physical_sheet_id"), "capture_id": truth.get("capture_id"),
        "capture": truth.get("capture", {}), "image_sha256": file_sha256(args.image),
        "truth_sha256": file_sha256(args.truth), "template_sha256": file_sha256(args.template),
        "reference_sha256": file_sha256(REFERENCE_PATH), "extraction_mode": actual_mode,
        "overridden_sections": sections,
    }
    print(f"{sheet_id}: {len(records)} crops")

    if args.mode == "preview":
        out_dir = args.dataset / "crops" / "preview"
        manifest = out_dir / "_manifest.csv"
        counts = write_crops(records, out_dir, sheet_id, "preview", manifest, provenance_entry)
        print("classes:", counts)
        contact_sheet(records, out_dir / f"_contact_sheet_{sheet_id}.png")
        print(f"all-crop QA: one grouped contact sheet; inspect all {len(records)} crops")
        if args.contact_sheet_pages:
            pages = contact_sheet_pages(records, out_dir / f"_contact_sheet_{sheet_id}.png")
            print(f"optional paginated QA: {len(pages)} pages")
        overlay(warped, template, offsets, out_dir / f"_overlay_{sheet_id}.png", centers)
        print(f"wrote {out_dir}")
        print(f"  _manifest.csv                (sheet_id, split, class, path)")
        print(f"  _contact_sheet_{sheet_id}.png  (inspect this)")
        print(f"  _overlay_{sheet_id}.png        (ROI alignment)")
    else:
        out_dir = args.dataset / "crops" / args.split
        manifest = args.dataset / "crops" / "_manifest.csv"
        counts = write_crops(records, out_dir, sheet_id, args.split, manifest, provenance_entry)
        print("classes:", counts)
        print(f"wrote {out_dir}")
        print(f"manifest: {manifest}")


if __name__ == "__main__":
    main()
