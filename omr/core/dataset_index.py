"""Manifest/provenance integrity without changing the four-column CSV contract."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import csv
from hashlib import sha256
import json
from pathlib import Path, PureWindowsPath
import re

from core.bubble_model import file_sha256

FIELDS = ("sheet_id", "split", "class", "path")
CLASSES = ("shaded", "empty", "erasure_smudge")
SPLITS = ("train", "val", "test", "preview")


def safe_identifier(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", value) is not None


def load_manifest(path: Path) -> list[dict]:
    with Path(path).open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None or len(reader.fieldnames) != 4 or set(reader.fieldnames) != set(FIELDS):
            raise ValueError("manifest requires sheet_id,split,class,path columns")
        rows = list(reader)
    if any(set(row) != set(FIELDS) or any(value is None for value in row.values()) for row in rows):
        raise ValueError("malformed manifest row")
    return rows


def _validate_provenance(document: object) -> dict:
    if (
        not isinstance(document, dict) or type(document.get("schema_version")) is not int
        or document["schema_version"] != 1 or not isinstance(document.get("sheets"), dict)
    ):
        raise ValueError("invalid provenance schema")
    for sheet, entry in document["sheets"].items():
        if not safe_identifier(sheet) or not isinstance(entry, dict):
            raise ValueError("invalid provenance sheet")
        for field in ("physical_sheet_id", "capture_id"):
            value = entry.get(field)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"invalid provenance {field}")
        mode = entry.get("extraction_mode")
        if mode is not None and mode not in ("automatic", "reviewed"):
            raise ValueError("invalid provenance extraction mode")
    return document


def load_provenance(path: Path) -> dict:
    if not Path(path).exists():
        return {"schema_version": 1, "sheets": {}}
    return _validate_provenance(json.loads(Path(path).read_text(encoding="utf-8")))


def _validate_groups(rows: list[dict], provenance: dict, strict: bool = False) -> list[str]:
    _validate_provenance(provenance)
    sheet_splits = defaultdict(set)
    family_splits = defaultdict(set)
    warnings = []
    for row in rows:
        if not safe_identifier(row.get("sheet_id")) or row.get("split") not in SPLITS or row.get("class") not in CLASSES:
            raise ValueError("invalid sheet_id, split, or class in manifest")
        sheet_splits[row["sheet_id"]].add(row["split"])
    for sheet, splits in sheet_splits.items():
        if len(splits) != 1:
            raise ValueError(f"sheet {sheet} occurs across splits")
        entry = provenance["sheets"].get(sheet, {})
        if not entry.get("physical_sheet_id") or not entry.get("capture_id"):
            if strict:
                raise ValueError(f"provenance requires physical_sheet_id and capture_id for {sheet}")
            warnings.append(f"{sheet}: missing physical/capture provenance; independence is unknown")
        # Namespaced fallback cannot collide with a declared physical identity.
        family = ("physical", entry["physical_sheet_id"]) if entry.get("physical_sheet_id") else ("legacy", sheet)
        family_splits[family].update(splits)
    if any(len(splits) != 1 for splits in family_splits.values()):
        raise ValueError("physical-sheet family occurs across splits")
    return warnings


def resolve_crop(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative or PureWindowsPath(relative).drive:
        raise ValueError("crop path must be relative")
    path = Path(relative.replace("\\", "/"))
    root = Path(root).resolve()
    destination = (root / path).resolve()
    if path.is_absolute() or ".." in path.parts or not destination.is_relative_to(root):
        raise ValueError("crop path escapes manifest root")
    return destination


def canonical_crop_name(sheet_id: str, path: str | Path) -> str:
    """Normalize the supported prefixed and prefix-free canonical filenames."""
    return Path(path).stem.removeprefix(f"{sheet_id}_")


def validate_manifest(
    rows: list[dict], root: Path, provenance: dict | None = None, *,
    require_provenance: bool = False, require_complete_sheets: bool = False,
) -> list[str]:
    warnings = _validate_groups(rows, provenance if provenance is not None else {"schema_version": 1, "sheets": {}}, require_provenance)
    paths = set()
    by_sheet = defaultdict(list)
    for row in rows:
        path = resolve_crop(root, row.get("path"))
        if path in paths:
            raise ValueError("duplicate crop path in manifest")
        paths.add(path)
        if not path.is_file():
            raise ValueError(f"missing crop file: {path}")
        by_sheet[row["sheet_id"]].append(row)
    if require_complete_sheets:
        from core.extract import load_template
        template = load_template()
        names = {f"{s['name']}_i{n:02d}_{letter}" for s in template["sections"]
                 for n in range(1, s["items"] + 1) for letter in "ABCDE"[:s["options"]]}
        for sheet, sheet_rows in by_sheet.items():
            actual = {canonical_crop_name(sheet, r["path"]) for r in sheet_rows}
            if len(sheet_rows) != 410 or actual != names:
                raise ValueError(f"{sheet} requires 410 unique canonical crops")
    return warnings


def dataset_fingerprint(
    manifest: Path, provenance: dict | None = None, *, splits: tuple[str, ...] | None = None,
) -> dict:
    manifest = Path(manifest)
    rows = load_manifest(manifest)
    provenance = provenance if provenance is not None else load_provenance(manifest.parent / "_provenance.json")
    warnings = validate_manifest(rows, manifest.parent, provenance)
    selected = sorted(set(splits if splits is not None else (r["split"] for r in rows)))
    crops = [{
        **row, "sha256": file_sha256(resolve_crop(manifest.parent, row["path"]))
    } for row in sorted(rows, key=lambda row: row["path"]) if row["split"] in selected]
    payload = {
        "manifest_sha256": file_sha256(manifest), "provenance": provenance,
        "content_inspected_splits": selected, "crops": crops, "warnings": warnings,
    }
    payload["content_sha256"] = sha256(json.dumps(crops, sort_keys=True).encode()).hexdigest()
    return payload


def plan_assignments(rows: list[dict], assignments: dict[str, str], provenance: dict) -> list[dict]:
    known = {row["sheet_id"] for row in rows}
    if set(assignments) - known:
        raise ValueError("assignment contains unknown sheets")
    if any(split not in ("train", "val", "test") for split in assignments.values()):
        raise ValueError("invalid assignment split")
    planned = deepcopy(rows)
    for row in planned:
        if row["sheet_id"] in assignments:
            row["split"] = assignments[row["sheet_id"]]
            row["path"] = (Path(row["split"]) / row["class"] / row["sheet_id"] / Path(row["path"]).name).as_posix()
    if len({Path(row["path"]) for row in planned}) != len(planned):
        raise ValueError("duplicate planned crop destination")
    _validate_groups(planned, provenance)
    return planned
