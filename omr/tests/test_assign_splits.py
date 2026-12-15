from copy import deepcopy
import csv
import json

import pytest


def test_unnamed_related_capture_blocks_partial_reassignment():
    from core.dataset_index import plan_assignments
    rows = [
        {"sheet_id": s, "split": "train", "class": "empty", "path": f"train/empty/{s}/x.png"}
        for s in ("s1", "s2")]
    provenance = {"schema_version": 1, "sheets": {
        s: {"physical_sheet_id": "paper-1", "capture_id": s} for s in ("s1", "s2")}}
    before = deepcopy(rows)
    with pytest.raises(ValueError, match="physical"):
        plan_assignments(rows, {"s1": "test"}, provenance)
    assert rows == before
    planned = plan_assignments(rows, {"s1": "test", "s2": "test"}, provenance)
    assert {row["split"] for row in planned} == {"test"}
    assert rows == before


def _cli_fixture(tmp_path):
    rows = [{"sheet_id": s, "split": "train", "class": "empty",
             "path": f"train/empty/{s}/x.png"} for s in ("s1", "s2")]
    for row in rows:
        path = tmp_path / row["path"]
        path.parent.mkdir(parents=True)
        path.write_bytes(row["sheet_id"].encode())
    manifest = tmp_path / "_manifest.csv"
    with manifest.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return manifest, rows


def test_dry_run_rejects_family_leakage(tmp_path, monkeypatch):
    from tools import assign_splits
    manifest, _ = _cli_fixture(tmp_path)
    (tmp_path / "_provenance.json").write_text(json.dumps({
        "schema_version": 1, "sheets": {s: {
            "physical_sheet_id": "paper-1", "capture_id": s} for s in ("s1", "s2")}}))
    monkeypatch.setattr("sys.argv", ["assign", "--manifest", str(manifest), "--test", "s1"])
    with pytest.raises(ValueError, match="physical"):
        assign_splits.main()


def test_failed_split_move_restores_originals(tmp_path, monkeypatch):
    from tools import assign_splits
    manifest, rows = _cli_fixture(tmp_path)
    before = manifest.read_bytes()
    original = assign_splits.shutil.move
    count = 0
    def fail_second(*args):
        nonlocal count
        count += 1
        if count == 2:
            raise OSError("injected move failure")
        return original(*args)
    monkeypatch.setattr(assign_splits.shutil, "move", fail_second)
    monkeypatch.setattr("sys.argv", ["assign", "--manifest", str(manifest), "--test", "s1", "s2", "--apply"])
    with pytest.raises(OSError, match="injected"):
        assign_splits.main()
    assert manifest.read_bytes() == before
    assert [(tmp_path / row["path"]).read_bytes() for row in rows] == [b"s1", b"s2"]


def test_colliding_split_destinations_preserve_both_source_crops(tmp_path, monkeypatch):
    from tools import assign_splits
    rows = [{"sheet_id": "s1", "split": "train", "class": "empty", "path": path}
            for path in ("old/a/same.png", "old/b/same.png")]
    for index, row in enumerate(rows):
        path = tmp_path / row["path"]
        path.parent.mkdir(parents=True)
        path.write_bytes(f"crop-{index}".encode())
    manifest = tmp_path / "_manifest.csv"
    with manifest.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    original = manifest.read_bytes()
    monkeypatch.setattr("sys.argv", ["assign", "--manifest", str(manifest), "--test", "s1", "--apply"])
    with pytest.raises(ValueError, match="duplicate.*destination"):
        assign_splits.main()
    assert manifest.read_bytes() == original
    assert [(tmp_path / row["path"]).read_bytes() for row in rows] == [b"crop-0", b"crop-1"]
    assert not (tmp_path / "test/empty/s1/same.png").exists()
