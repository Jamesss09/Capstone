import json
from pathlib import Path

import cv2
import numpy as np
import pytest


def record(label="shaded", value=40):
    return {"name": "math_i01_A", "label": label, "image": np.full((44, 44), value, np.uint8)}


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("failure", ["encode", "verify", "promote", "metadata"])
def test_failed_replacement_preserves_old_and_unrelated_assets(tmp_path, monkeypatch, failure):
    from core import dataset_io
    manifest = tmp_path / "_manifest.csv"
    entry = {"physical_sheet_id": "paper", "capture_id": "photo", "extraction_mode": "automatic"}
    dataset_io.replace_sheet_crops([record()], tmp_path / "train", "s1", "train", manifest, entry)
    dataset_io.replace_sheet_crops([record()], tmp_path / "val", "s2", "val", manifest,
                                  {**entry, "physical_sheet_id": "other", "capture_id": "other"})
    unexpected = tmp_path / "train/shaded/s1/notes.txt"
    unexpected.write_bytes(b"do not remove")
    before = snapshot(tmp_path)
    if failure == "encode":
        monkeypatch.setattr(dataset_io.cv2, "imwrite", lambda *_: False)
    elif failure == "verify":
        monkeypatch.setattr(dataset_io.cv2, "imread", lambda *_: None)
    else:
        original = dataset_io.os.replace
        fired = False
        def fail_once(source, destination):
            nonlocal fired
            target = Path(destination)
            match = target.name == "_provenance.json" if failure == "metadata" else target.name == "s1_math_i01_A.png" and "test" in target.parts
            if match and not fired:
                fired = True
                raise OSError("injected promotion failure")
            return original(source, destination)
        monkeypatch.setattr(dataset_io.os, "replace", fail_once)
    with pytest.raises((OSError, ValueError)):
        dataset_io.replace_sheet_crops([record("empty", 210)], tmp_path / "test", "s1", "test", manifest, entry)
    assert snapshot(tmp_path) == before


def test_replacement_moves_only_named_sheet_and_refuses_mode_mixing(tmp_path):
    from core.dataset_io import replace_sheet_crops
    manifest = tmp_path / "_manifest.csv"
    replace_sheet_crops([record()], tmp_path / "train", "s1", "train", manifest,
                       {"extraction_mode": "reviewed"})
    before = snapshot(tmp_path)
    with pytest.raises(ValueError, match="separate"):
        replace_sheet_crops([record()], tmp_path / "test", "s1", "test", manifest,
                           {"extraction_mode": "automatic"})
    assert snapshot(tmp_path) == before
    replace_sheet_crops([record("empty", 210)], tmp_path / "test", "s1", "test", manifest,
                       {"extraction_mode": "reviewed"})
    assert not (tmp_path / "train/shaded/s1/s1_math_i01_A.png").exists()
    assert cv2.imread(str(tmp_path / "test/empty/s1/s1_math_i01_A.png"), 0)[0, 0] == 210
    assert json.loads((tmp_path / "_provenance.json").read_text())["sheets"]["s1"]["extraction_mode"] == "reviewed"
