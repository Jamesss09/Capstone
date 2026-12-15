import csv
from pathlib import Path

import pytest


def make_index(tmp_path):
    rows = [
        {"sheet_id": "s1", "split": "train", "class": "shaded", "path": "train/shaded/s1/a.png"},
        {"sheet_id": "s2", "split": "val", "class": "empty", "path": "val/empty/s2/b.png"},
    ]
    for row in rows:
        path = tmp_path / row["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"crop")
    manifest = tmp_path / "_manifest.csv"
    with manifest.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["sheet_id", "split", "class", "path"])
        writer.writeheader()
        writer.writerows(rows)
    return manifest, rows


def test_legacy_index_warns_without_rewriting_csv(tmp_path):
    from core.dataset_index import load_provenance, validate_manifest
    manifest, rows = make_index(tmp_path)
    before = manifest.read_bytes()
    provenance = load_provenance(tmp_path / "_provenance.json")
    assert provenance == {"schema_version": 1, "sheets": {}}
    assert len(validate_manifest(rows, tmp_path, provenance)) == 2
    assert manifest.read_bytes() == before
    with pytest.raises(ValueError, match="provenance"):
        validate_manifest(rows, tmp_path, provenance, require_provenance=True)


@pytest.mark.parametrize("bad", ["../outside.png", "/outside.png", "C:\\outside.png", "missing.png"])
def test_bad_paths_rejected(tmp_path, bad):
    from core.dataset_index import validate_manifest
    _, rows = make_index(tmp_path)
    rows[0]["path"] = bad
    with pytest.raises(ValueError):
        validate_manifest(rows, tmp_path)


def test_duplicate_and_cross_split_sheet_rejected_before_filtering(tmp_path):
    from core.dataset import BubbleDataset
    from core.dataset_index import validate_manifest
    manifest, rows = make_index(tmp_path)
    with pytest.raises(ValueError, match="duplicate"):
        validate_manifest(rows + [rows[0]], tmp_path)
    rows[1]["sheet_id"] = "s1"
    with manifest.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    with pytest.raises(ValueError, match="split"):
        BubbleDataset(manifest, split="train")


def test_physical_family_and_complete_sheet_checks(tmp_path):
    from core.dataset_index import validate_manifest
    _, rows = make_index(tmp_path)
    provenance = {"schema_version": 1, "sheets": {
        s: {"physical_sheet_id": "paper-1", "capture_id": s} for s in ("s1", "s2")}}
    with pytest.raises(ValueError, match="physical"):
        validate_manifest(rows, tmp_path, provenance)
    with pytest.raises(ValueError, match="410"):
        validate_manifest(rows, tmp_path, require_complete_sheets=True)


def test_fingerprint_excludes_test_crop_reads(tmp_path, monkeypatch):
    from core.dataset_index import dataset_fingerprint
    manifest, rows = make_index(tmp_path)
    rows[1]["split"] = "test"
    with manifest.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    blocked = (tmp_path / rows[1]["path"]).resolve()
    original = Path.open
    def guarded(path, *args, **kwargs):
        if path.resolve() == blocked:
            raise AssertionError("test crop read")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", guarded)
    result = dataset_fingerprint(manifest, splits=("train", "val"))
    assert len(result["crops"]) == 1
    assert result["content_inspected_splits"] == ["train", "val"]
