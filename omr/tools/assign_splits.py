"""Reassign whole sheets to train/val/test and update the training manifest.

A sheet always moves as a unit, so its crops can never end up in two splits.
Run without ``--apply`` to print the plan first.

Usage (from omr/):
    python tools/assign_splits.py --train sheet_001 sheet_002 --val sheet_009
    python tools/assign_splits.py --train sheet_001 sheet_002 --val sheet_009 --apply
"""
from __future__ import annotations

import argparse
import csv
import shutil
import os
import tempfile
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.dataset_index import (
    load_manifest as read_manifest, load_provenance, validate_manifest, plan_assignments,
    resolve_crop,
)

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_FIELDS = ("sheet_id", "split", "class", "path")
SPLITS = ("train", "val", "test")


def load_manifest(path: Path) -> list[dict]:
    if not path.exists():
        raise SystemExit(f"manifest not found: {path}")
    return read_manifest(path)


def write_manifest(path: Path, rows: list[dict]) -> None:
    rows = sorted(
        rows,
        key=lambda row: (row["sheet_id"], row["split"], row["class"], row["path"]),
    )
    fd, temporary = tempfile.mkstemp(dir=path.parent, suffix=".csv")
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=MANIFEST_FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def parse_assignments(args: argparse.Namespace) -> dict[str, str]:
    assignments: dict[str, str] = {}
    for split in SPLITS:
        for sheet in getattr(args, split):
            if sheet in assignments:
                raise SystemExit(
                    f"{sheet} is listed in both {assignments[sheet]} and {split}"
                )
            assignments[sheet] = split
    return assignments


def prune_empty(crops_root: Path) -> None:
    for split in SPLITS:
        root = crops_root / split
        if not root.exists():
            continue
        for path in sorted(root.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            if path.is_dir() and not any(path.iterdir()):
                path.rmdir()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=ROOT / "dataset")
    parser.add_argument(
        "--manifest", type=Path, default=None,
        help="default: <dataset>/crops/_manifest.csv",
    )
    parser.add_argument("--train", nargs="+", default=[], metavar="SHEET")
    parser.add_argument("--val", nargs="+", default=[], metavar="SHEET")
    parser.add_argument("--test", nargs="+", default=[], metavar="SHEET")
    parser.add_argument("--provenance", type=Path)
    parser.add_argument("--require-provenance", action="store_true")
    parser.add_argument(
        "--apply", action="store_true",
        help="move the files and rewrite the manifest (default is a dry run)",
    )
    args = parser.parse_args()

    manifest = args.manifest or args.dataset / "crops" / "_manifest.csv"
    crops_root = manifest.parent
    rows = load_manifest(manifest)
    provenance = load_provenance(args.provenance or manifest.parent / "_provenance.json")
    for warning in validate_manifest(rows, crops_root, provenance, require_provenance=args.require_provenance):
        print("warning:", warning)
    assignments = parse_assignments(args)
    if not assignments:
        raise SystemExit("assign at least one sheet with --train/--val/--test")

    known = {row["sheet_id"] for row in rows}
    unknown = sorted(set(assignments) - known)
    if unknown:
        raise SystemExit(f"sheets not in the manifest: {', '.join(unknown)}")

    by_sheet: dict[str, list[dict]] = {}
    for row in rows:
        by_sheet.setdefault(row["sheet_id"], []).append(row)

    plan = []
    for sheet, split in sorted(assignments.items()):
        targets = [
            (
                row,
                Path(split) / row["class"] / sheet / Path(row["path"]).name,
            )
            for row in by_sheet[sheet]
        ]
        plan.append((sheet, split, targets))

    planned = plan_assignments(rows, assignments, provenance)
    moves = []
    destinations = set()
    for old, new in zip(rows, planned):
        source, destination = resolve_crop(crops_root, old["path"]), resolve_crop(crops_root, new["path"])
        if destination in destinations:
            raise ValueError("duplicate resolved crop destination")
        destinations.add(destination)
        if source != destination:
            if destination.exists():
                raise ValueError(f"refusing to overwrite {destination}")
            moves.append((source, destination))
    for sheet, split, targets in plan:
        current = ", ".join(sorted({row["split"] for row, _ in targets}))
        print(f"{sheet}: {len(targets)} crops  {current} -> {split}")
    if not args.apply:
        print("\ndry run; pass --apply to move files and update the manifest")
        return
    completed = []
    try:
        for source, destination in moves:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(destination))
            completed.append((source, destination))
        write_manifest(manifest, planned)
    except Exception:
        for source, destination in reversed(completed):
            source.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(destination), str(source))
        raise
    prune_empty(crops_root)
    print(f"\nupdated {manifest}")


if __name__ == "__main__":
    main()
