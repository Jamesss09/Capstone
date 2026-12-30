"""Automatic full-sheet evidence and separately labeled reviewed-crop diagnostics."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.bubble_model import file_sha256
from core.dataset_index import canonical_crop_name, load_manifest, load_provenance, resolve_crop, validate_manifest
from core.evaluation import (
    classification_metrics, compare_items, final_answer_truth, marked_letter,
    truth_state as _truth_state, recognized_state as _recognized_state,
)
from core.extract import BubbleCrop
from core.preprocess import TEMPLATE_JSON
from core.recognition import (
    DEFAULT_CHECKPOINT, DEFAULT_MODEL_CARD, DEFAULT_REFERENCE,
    RecognitionError, RecognitionService, classify_bubbles, decide_items, summarize_items,
)
from core.scoring import normalize_answer_key, score_items
from core.truth import validate_truth, truth_warnings

CLASSES = ("shaded", "empty", "erasure_smudge")


def _accuracy(totals: Counter) -> dict:
    count, valid = totals["items"], totals["valid_total"]
    return {
        "state_accuracy": totals["state_correct"] / count if count else None,
        "exact_item_accuracy": totals["exact_correct"] / count if count else None,
        "collapsed_invalid_accuracy": totals["collapsed_invalid_correct"] / count if count else None,
        "valid_answer_accuracy": totals["valid_correct"] / valid if valid else None,
        "valid_answer_correct": totals["valid_correct"], "valid_answer_total": valid,
        "items": count,
    }


def _add_metrics(totals: Counter, comparison: dict) -> None:
    for key in ("items", "state_correct", "exact_correct", "collapsed_invalid_correct", "valid_correct", "valid_total"):
        totals[key] += comparison[key]


def _source_images(sheets: Path) -> list[Path]:
    paths = sorted((p for p in sheets.iterdir() if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg", ".png"}),
                   key=lambda p: p.name)
    stems = [p.stem.casefold() for p in paths]
    if len(stems) != len(set(stems)):
        raise ValueError("ambiguous source filenames with the same sheet stem")
    return paths


def _reviewed_predictions(rows: list[dict], manifest: Path, sheet: str, service):
    crops = []
    for row in rows:
        path = resolve_crop(manifest.parent, row["path"])
        image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if image is None or image.shape != (44, 44):
            raise ValueError(f"invalid stored 44x44 crop: {path}")
        section, number, letter = canonical_crop_name(sheet, path).rsplit("_", 2)
        crops.append(BubbleCrop(section, int(number[1:]), ord(letter) - 65, letter, 0., 0., image))
    predictions = classify_bubbles(crops, service.loaded_model, service.batch_size, service.erasure_threshold)
    return crops, predictions


def evaluate_pipeline(
    sheets: Path, manifest: Path, *, service: RecognitionService,
    extraction_mode: str = "automatic", split: str | None = None,
    answer_key: dict | None = None, provenance: Path | None = None, limit: int | None = None,
    truth_policy: str = "annotated",
) -> dict:
    if extraction_mode not in ("automatic", "reviewed-crops"):
        raise ValueError("unknown extraction mode")
    if truth_policy not in ("annotated", "final_mark"):
        raise ValueError("unknown truth policy")
    if limit is not None and limit < 1:
        raise ValueError("limit must be positive")
    if split is not None and split not in ("train", "val", "test", "preview"):
        raise ValueError("unknown split")
    if answer_key is not None:
        normalize_answer_key(answer_key)
    sheets, manifest = Path(sheets), Path(manifest)
    rows = load_manifest(manifest)
    provenance_document = load_provenance(provenance or manifest.parent / "_provenance.json")
    warnings = validate_manifest(rows, manifest.parent, provenance_document, require_complete_sheets=True)
    by_sheet = defaultdict(list)
    for row in rows:
        by_sheet[row["sheet_id"]].append(row)
    images = _source_images(sheets)
    expected_ids = {sheet for sheet, entries in by_sheet.items() if split is None or entries[0]["split"] == split}
    if split is None and any(path.stem not in by_sheet for path in images):
        raise ValueError("source sheet has no manifest crops")
    images = [path for path in images if path.stem in expected_ids]
    discovered_ids = {path.stem for path in images}
    missing_source_ids = sorted(expected_ids - discovered_ids)
    if missing_source_ids and limit is None:
        raise ValueError(f"missing source images for manifest sheets: {', '.join(missing_source_ids)}; use an explicit --limit only for intentional subset diagnostics")
    if limit is not None:
        images = images[:limit]
    if not images:
        raise ValueError(f"no supported sheet images found in {sheets}")
    source_coverage = {
        "expected_sheet_ids": sorted(expected_ids),
        "discovered_sheet_ids": sorted(discovered_ids),
        "missing_sheet_ids": missing_source_ids,
        "evaluated_sheet_ids": [path.stem for path in images],
        "subset_requested": limit is not None,
        "complete": {path.stem for path in images} == expected_ids,
    }

    confusion = [[0] * 3 for _ in range(3)]
    totals, truth_counts, actual_counts, errors, transitions = (Counter() for _ in range(5))
    split_totals = defaultdict(Counter)
    conditions = {field: defaultdict(Counter) for field in ("device", "lighting", "angle", "instrument")}
    critical = Counter()
    per_sheet, score_rows = [], []
    accepted = mismatched = missing = compared = perfect = 0
    for image_path in images:
        sheet = image_path.stem
        original_truth = json.loads(image_path.with_suffix(".json").read_text(encoding="utf-8"))
        truth = validate_truth(original_truth, service.template, expected_sheet_id=sheet)
        if truth_policy == "final_mark":
            truth = final_answer_truth(truth)
        warnings.extend(f"{sheet}: {warning}" for warning in truth_warnings(original_truth, service.template))
        sheet_rows = by_sheet[sheet]
        sheet_split = sheet_rows[0]["split"]
        if extraction_mode == "automatic":
            image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
            try:
                if image is None:
                    raise RecognitionError("unreadable source image")
                # Deliberately image-only: no truth, geometry overrides, or labels.
                run = service.process(image)
            except (RecognitionError, ValueError, cv2.error) as error:
                per_sheet.append({"sheet_id": sheet, "split": sheet_split, "accepted": False, "reason": str(error)})
                continue
            crops, predictions, items = run.crops, run.predictions, run.report["items"]
            registration = run.report["registration"]
            lattice = run.report["lattice"]
        else:
            crops, predictions = _reviewed_predictions(sheet_rows, manifest, sheet, service)
            items = decide_items(
                predictions, service.low_confidence_threshold,
                erasure_policy=getattr(service, "erasure_policy", "invalidate"),
            )
            registration, lattice = {}, {}
        if len(crops) != 410 or len(predictions) != 410 or len(items) != 100:
            raise ValueError("incomplete recognition output")
        comparison = compare_items(items, truth)
        item_lookup = {(item["section"], item["item_number"]): item for item in items}
        source_lookup = {(item["section"], item["item"]): item for item in original_truth["items"]}
        for target in truth["items"]:
            key = (target["section"], target["item"])
            observed = item_lookup[key]
            if target["state"] == "valid":
                critical["valid_total"] += 1
                wrong = observed["status"] != "answered" or observed["marked_answer"] != marked_letter(target)
                critical["valid_rejected_or_wrong"] += int(wrong)
                if source_lookup.get(key, {}).get("state") == "erasure":
                    critical["erased_reshaded_total"] += 1
                    critical["erased_reshaded_rejected_or_wrong"] += int(wrong)
            elif target["state"] == "multi":
                critical["multiple_total"] += 1
                critical["multiple_accepted"] += int(observed["status"] == "answered")
        accepted += 1
        perfect += comparison["exact_correct"] == 100
        _add_metrics(totals, comparison)
        _add_metrics(split_totals[sheet_split], comparison)
        split_totals[sheet_split]["sheets"] += 1
        for target, key in ((truth_counts, "truth_state_counts"), (actual_counts, "recognized_state_counts"),
                            (errors, "errors"), (transitions, "state_transitions")):
            target.update(comparison[key])
        for field, groups in conditions.items():
            value = truth.get("capture", {}).get(field)
            value = value if isinstance(value, str) and value.strip() else "unknown"
            _add_metrics(groups[value], comparison)
            groups[value]["sheets"] += 1
        indexed = {canonical_crop_name(sheet, row["path"]): row for row in sheet_rows}
        actual_names = [crop.name for crop in crops]
        if len(set(actual_names)) != 410 or set(actual_names) != set(indexed):
            raise ValueError(f"{sheet}: classified crop targets do not match the 410 stored targets")
        sheet_mismatches = sheet_missing = 0
        for crop, prediction in zip(crops, predictions):
            row = indexed[crop.name]
            if prediction.crop.name != crop.name:
                raise ValueError("classified crop prediction order does not match extracted targets")
            confusion[CLASSES.index(row["class"])][CLASSES.index(prediction.class_name)] += 1
            if extraction_mode == "automatic":
                saved = cv2.imread(str(resolve_crop(manifest.parent, row["path"])), cv2.IMREAD_GRAYSCALE)
                sheet_mismatches += saved is None or not np.array_equal(saved, crop.image)
                compared += 1
        mismatched += sheet_mismatches
        missing += sheet_missing
        row_report = {
            "sheet_id": sheet, "split": sheet_split,
            "accepted": True if extraction_mode == "automatic" else None,
            "registration_method": registration.get("method"), "registration_inliers": registration.get("inliers"),
            "lattice_quality": lattice.get("quality"), "alignment_residuals": lattice.get("alignment_residuals"),
            "crop_mismatches": sheet_mismatches if extraction_mode == "automatic" else None,
            "missing_stored_crops": sheet_missing,
            **_accuracy(Counter(comparison)), "recognition_summary": summarize_items(items),
            "errors": comparison["errors"],
        }
        if answer_key is not None:
            ideal = [{
                "section": target["section"], "item_number": target["item"],
                "status": "answered" if _truth_state(target) == "answered" else (
                    "blank" if _truth_state(target) == "blank" else "invalid"),
                "marked_answer": marked_letter(target) if _truth_state(target) == "answered" else None,
                "flags": [],
            } for target in truth["items"]]
            actual_score, ideal_score = score_items(items, answer_key), score_items(ideal, answer_key)
            scoring = {
                "sheet_id": sheet, "recognized_score": actual_score["score"], "truth_score": ideal_score["score"],
                "absolute_score_error": abs(actual_score["score"] - ideal_score["score"]),
                "pass_fail_flip": actual_score["status"] != ideal_score["status"],
            }
            score_rows.append(scoring)
            row_report["scoring_evaluation"] = scoring
        per_sheet.append(row_report)
    if sum(map(sum, confusion)) != accepted * 410:
        raise ValueError("classified crop denominator does not match evaluated sheets")
    bubble_metrics = classification_metrics(confusion, CLASSES)
    if not accepted:
        bubble_metrics.update(accuracy=None, balanced_accuracy=None, macro_f1=None)
    return {
        "evaluation_mode": extraction_mode,
        "truth_policy": truth_policy,
        "erasure_policy": getattr(service, "erasure_policy", "invalidate"),
        "source_coverage": source_coverage,
        "checkpoint_sha256": service.loaded_model.checkpoint_sha256,
        "manifest_sha256": file_sha256(manifest),
        "template_id": service.template.get("template_id"),
        "template_sha256": service.template_sha256, "reference_sha256": service.reference_sha256,
        "low_confidence_threshold": service.low_confidence_threshold, "erasure_threshold": service.erasure_threshold,
        "sheets": len(images), "items": accepted * 100, "crops": accepted * 410,
        "capture_acceptance": {"attempted": len(images), "accepted": accepted, "rejected": len(images) - accepted}
            if extraction_mode == "automatic" else None,
        "evaluated_sheets": accepted, "perfect_sheets": perfect,
        "perfect_sheet_rate": perfect / accepted if accepted else None,
        "crop_parity": {
            "scope": "accepted_crops_only", "compared": compared,
            "matching": compared - mismatched, "mismatched": mismatched, "missing": missing,
            "unprocessed": (len(images) - accepted) * 410,
            "exact": mismatched == 0 and missing == 0 if compared else None,
        } if extraction_mode == "automatic" else None,
        "bubble_classification": bubble_metrics,
        "item_recognition": {**_accuracy(totals), "truth_state_counts": dict(truth_counts),
                             "recognized_state_counts": dict(actual_counts), "errors": dict(errors),
                             "state_transitions": dict(transitions)},
        "critical_errors": {key: critical[key] for key in (
            "valid_total", "valid_rejected_or_wrong", "erased_reshaded_total",
            "erased_reshaded_rejected_or_wrong", "multiple_total", "multiple_accepted",
        )},
        "split_item_recognition": {key: {"sheets": count["sheets"], **_accuracy(count)}
                                   for key, count in sorted(split_totals.items())},
        "per_condition": {field: {name: {"sheets": count["sheets"], **_accuracy(count)}
                                  for name, count in sorted(groups.items())}
                          for field, groups in conditions.items()},
        "scoring_evaluation": {
            "evaluated_sheets": len(score_rows),
            "mean_absolute_score_error": sum(r["absolute_score_error"] for r in score_rows) / len(score_rows),
            "pass_fail_flips": sum(r["pass_fail_flip"] for r in score_rows),
        } if score_rows else None,
        "integrity_warnings": warnings, "per_sheet": per_sheet,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sheets", type=Path, default=ROOT / "dataset/raw_sheets")
    parser.add_argument("--manifest", type=Path, default=ROOT / "dataset/crops/_manifest.csv")
    parser.add_argument("--checkpoint", type=Path, default=DEFAULT_CHECKPOINT)
    parser.add_argument("--model-card", type=Path, default=DEFAULT_MODEL_CARD)
    parser.add_argument("--template", type=Path, default=TEMPLATE_JSON)
    parser.add_argument("--reference", type=Path, default=DEFAULT_REFERENCE)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument("--low-confidence-threshold", type=float)
    parser.add_argument("--erasure-threshold", type=float)
    parser.add_argument("--erasure-policy", choices=("invalidate", "final_shading"), default="invalidate")
    parser.add_argument("--truth-policy", choices=("annotated", "final_mark"), default="annotated")
    parser.add_argument("--split", choices=("train", "val", "test", "preview"))
    parser.add_argument("--limit", type=int)
    parser.add_argument("--extraction-mode", choices=("automatic", "reviewed-crops"), default="automatic")
    parser.add_argument("--parity-policy", choices=("require", "report"), default="require")
    parser.add_argument("--answer-key", type=Path)
    parser.add_argument("--provenance", type=Path)
    parser.add_argument("--output", type=Path)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    service = RecognitionService(
        checkpoint_path=args.checkpoint, model_card_path=args.model_card, template_path=args.template,
        reference_path=args.reference, device=args.device, batch_size=args.batch_size,
        low_confidence_threshold=args.low_confidence_threshold, erasure_threshold=args.erasure_threshold,
        erasure_policy=args.erasure_policy,
    )
    report = evaluate_pipeline(
        args.sheets, args.manifest, service=service, extraction_mode=args.extraction_mode, split=args.split,
        answer_key=json.loads(args.answer_key.read_text(encoding="utf-8")) if args.answer_key else None,
        provenance=args.provenance, limit=args.limit,
        truth_policy=args.truth_policy,
    )
    rendered = json.dumps(report, indent=2)
    if args.output:
        protected = {Path(args.checkpoint).resolve(), Path(args.model_card).resolve(),
                     Path(args.template).resolve(), Path(args.reference).resolve(), Path(args.manifest).resolve()}
        if args.output.resolve() in protected or args.output.exists():
            raise ValueError("output must be a new report path, not an existing artifact")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    if args.extraction_mode == "automatic" and args.parity_policy == "require" and report["crop_parity"]["exact"] is not True:
        raise SystemExit("automatic crops do not exactly match stored crops; use report policy for external diagnostics")


if __name__ == "__main__":
    main()
