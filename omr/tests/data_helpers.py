"""Synthetic complete sheets; never reads the private collection."""
import csv
import json
from pathlib import Path

import cv2
import numpy as np

from core.extract import BubbleCrop, load_template
from core.recognition import BubblePrediction, RecognitionError, RecognitionRun, decide_items


def add_sheet(root: Path, sheet: str, split: str = "preview", marker: int = 100):
    template = load_template()
    raw = root / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(raw / f"{sheet}.png"), np.full((20, 20, 3), marker, np.uint8))
    truth = {"sheet_id": sheet, "physical_sheet_id": f"paper-{sheet}", "capture_id": f"photo-{sheet}",
             "capture": {}, "items": []}
    crops, predictions, rows = [], [], []
    for section in template["sections"]:
        for number in range(1, section["items"] + 1):
            state = "valid" if section["name"] == "inductive" and number == 1 else (
                "erasure" if section["name"] == "inductive" and number == 2 else "blank")
            marked = "A" if state == "valid" else ("B" if state == "erasure" else [])
            truth["items"].append({"section": section["name"], "item": number, "state": state, "marked": marked})
            for option, letter in enumerate("ABCDE"[:section["options"]]):
                label = ("shaded" if state == "valid" and letter == "A" else
                         "erasure_smudge" if state == "erasure" and letter == "B" else "empty")
                image = np.full((44, 44), {"shaded": 30, "erasure_smudge": 130, "empty": 240}[label], np.uint8)
                crop = BubbleCrop(section["name"], number, option, letter, 0., 0., image)
                path = Path(split) / label / sheet / f"{sheet}_{crop.name}.png"
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                cv2.imwrite(str(root / path), image)
                rows.append({"sheet_id": sheet, "split": split, "class": label, "path": path.as_posix()})
                crops.append(crop)
                probabilities = {name: 1. if name == label else 0. for name in ("shaded", "empty", "erasure_smudge")}
                predictions.append(BubblePrediction(crop, label, 1., probabilities))
    (raw / f"{sheet}.json").write_text(json.dumps(truth), encoding="utf-8")
    manifest = root / "_manifest.csv"
    existing = list(csv.DictReader(manifest.open(newline="", encoding="utf-8"))) if manifest.exists() else []
    with manifest.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["sheet_id", "split", "class", "path"])
        writer.writeheader()
        writer.writerows(existing + rows)
    provenance_path = root / "_provenance.json"
    provenance = json.loads(provenance_path.read_text()) if provenance_path.exists() else {"schema_version": 1, "sheets": {}}
    provenance["sheets"][sheet] = {"physical_sheet_id": truth["physical_sheet_id"],
                                  "capture_id": truth["capture_id"], "extraction_mode": "automatic"}
    provenance_path.write_text(json.dumps(provenance))
    report = {"items": decide_items(predictions), "registration": {"method": "sift", "inliers": 100},
              "lattice": {"quality": "good"}, "summary": {"low_confidence": 0}}
    return truth, RecognitionRun(report, np.zeros((20, 20, 3), np.uint8), tuple(crops), tuple(predictions))


class StubService:
    """Recognition boundary stub: only accepts image pixels, never annotations."""
    def __init__(self, run, reject=False):
        from core.bubble_model import load_bubble_model
        from core.recognition import DEFAULT_CHECKPOINT
        self.run = run
        self.reject = reject
        self.template = load_template()
        self.loaded_model = load_bubble_model(DEFAULT_CHECKPOINT)
        self.template_sha256 = "template"
        self.reference_sha256 = "reference"
        self.erasure_threshold = self.low_confidence_threshold = 0.8
        self.batch_size = 128

    def process(self, image):
        if self.reject or image[0, 0, 0] == 0:
            raise RecognitionError("synthetic bad capture")
        return self.run
