"""Checked, staged sheet replacement. Caught failures roll back; crashes need recovery."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import csv
import io
import json
import os
from pathlib import Path
import shutil
import tempfile

import cv2
import numpy as np

from core.dataset_index import (
    CLASSES, FIELDS, SPLITS, load_manifest, load_provenance, resolve_crop,
    safe_identifier, validate_manifest,
)


def atomic_write(path: Path, contents: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".metadata-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(contents)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def replace_sheet_crops(
    records: list[dict], out_dir: Path, sheet_id: str, split: str, manifest: Path,
    provenance_entry: dict | None = None,
) -> dict[str, int]:
    if not safe_identifier(sheet_id) or split not in SPLITS or not records:
        raise ValueError("nonempty records, safe sheet ID, and known split are required")
    manifest, out_dir = Path(manifest).resolve(), Path(out_dir).resolve()
    root = manifest.parent
    if not out_dir.is_relative_to(root):
        raise ValueError("output directory must be inside manifest root")
    existing = load_manifest(manifest) if manifest.exists() else []
    provenance_path = root / "_provenance.json"
    provenance = load_provenance(provenance_path)
    if existing:
        validate_manifest(existing, root, provenance)
    previous = provenance["sheets"].get(sheet_id, {})
    entry = deepcopy(provenance_entry if provenance_entry is not None else previous)
    if previous.get("extraction_mode") and entry.get("extraction_mode") != previous["extraction_mode"]:
        raise ValueError("use a separate dataset root for different extraction modes")
    proposed_provenance = deepcopy(provenance)
    proposed_provenance["sheets"][sheet_id] = entry
    rows = []
    names = set()
    for record in records:
        name, label, image = record.get("name"), record.get("label"), record.get("image")
        if not safe_identifier(name) or name in names or label not in CLASSES:
            raise ValueError("invalid or duplicate crop record")
        if not isinstance(image, np.ndarray) or image.shape != (44, 44) or image.dtype != np.uint8:
            raise ValueError("crop records must be 44x44 grayscale uint8")
        names.add(name)
        destination = out_dir / label / sheet_id / f"{sheet_id}_{name}.png"
        # Resolve again to reject symlink escapes before any writes.
        relative = destination.relative_to(root).as_posix()
        resolve_crop(root, relative)
        rows.append({"sheet_id": sheet_id, "split": split, "class": label, "path": relative})
    kept = [row for row in existing if row["sheet_id"] != sheet_id]
    merged = sorted(kept + rows, key=lambda row: tuple(row[field] for field in FIELDS))
    # Validate group relationships before staging; new files are not installed yet.
    from core.dataset_index import _validate_groups
    _validate_groups(merged, proposed_provenance)
    old_paths = {resolve_crop(root, row["path"]) for row in existing if row["sheet_id"] == sheet_id}
    destinations = [resolve_crop(root, row["path"]) for row in rows]
    for destination in destinations:
        if destination.exists() and destination not in old_paths:
            raise ValueError(f"refusing to overwrite untracked crop {destination}")
    root.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(dir=root, prefix=".crop-stage-"))
    backups, installed, metadata_changed = [], [], []
    cleanup = True
    metadata_before = {p: p.read_bytes() if p.exists() else None for p in (manifest, provenance_path)}
    try:
        staged = []
        for index, record in enumerate(records):
            path = stage / f"{index}.png"
            if not cv2.imwrite(str(path), record["image"]):
                raise OSError("crop encoding failed")
            decoded = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
            if decoded is None or not np.array_equal(decoded, record["image"]):
                raise OSError("staged crop verification failed")
            staged.append(path)
        for index, original in enumerate(sorted(old_paths)):
            backup = stage / f"backup-{index}.png"
            os.replace(original, backup)
            backups.append((original, backup))
        for staged_path, destination in zip(staged, destinations):
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staged_path, destination)
            installed.append(destination)
        text = io.StringIO(newline="")
        writer = csv.DictWriter(text, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(merged)
        for path, contents in (
            (manifest, text.getvalue().encode("utf-8")),
            (provenance_path, (json.dumps(proposed_provenance, indent=2) + "\n").encode()),
        ):
            atomic_write(path, contents)
            metadata_changed.append(path)
    except Exception:
        try:
            for path in reversed(metadata_changed):
                if metadata_before[path] is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_write(path, metadata_before[path])
            for destination in installed:
                destination.unlink(missing_ok=True)
            for original, backup in reversed(backups):
                original.parent.mkdir(parents=True, exist_ok=True)
                os.replace(backup, original)
        except Exception as rollback_error:
            cleanup = False
            raise RuntimeError(f"rollback incomplete; retain recovery assets at {stage}") from rollback_error
        raise
    finally:
        if cleanup:
            shutil.rmtree(stage)
    counts = Counter(record["label"] for record in records)
    return {label: counts[label] for label in CLASSES}
