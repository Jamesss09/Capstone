import json
from pathlib import Path

import pytest

from core.bubble_model import file_sha256
from tools.evaluate_model import (
    classification_metrics,
    require_reference_cpu,
    verify_expected,
    verify_model_card_hashes,
)


def test_classification_metrics_match_saved_test_confusion_matrix():
    metrics = classification_metrics(
        [[278, 0, 16], [0, 924, 4], [1, 0, 7]],
        ("shaded", "empty", "erasure_smudge"),
    )

    assert metrics["accuracy"] == pytest.approx(0.9829268292682927)
    assert metrics["balanced_accuracy"] == pytest.approx(0.9387559621549769)
    assert metrics["macro_f1"] == pytest.approx(0.7893905869729374)
    assert metrics["per_class"]["shaded"]["recall"] == pytest.approx(0.9455782312925171)
    assert metrics["per_class"]["erasure_smudge"]["precision"] == pytest.approx(
        0.25925925925925924
    )


def _write_model_card(path: Path, checkpoint: Path, manifest: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "architecture": "BubbleCNN",
                "checkpoint_sha256": file_sha256(checkpoint),
                "dataset": {"manifest_sha256": file_sha256(manifest)},
            }
        ),
        encoding="utf-8",
    )


def test_model_card_hashes_accept_matching_artifacts(tmp_path: Path):
    checkpoint = tmp_path / "best.pt"
    manifest = tmp_path / "_manifest.csv"
    model_card = tmp_path / "model_card.json"
    checkpoint.write_bytes(b"checkpoint")
    manifest.write_bytes(b"manifest")
    _write_model_card(model_card, checkpoint, manifest)

    card = verify_model_card_hashes(model_card, checkpoint, manifest)

    assert card["checkpoint_sha256"] == file_sha256(checkpoint)


@pytest.mark.parametrize(
    ("artifact", "message"),
    (("checkpoint", "checkpoint SHA-256 mismatch"), ("manifest", "manifest SHA-256 mismatch")),
)
def test_model_card_hashes_reject_changed_artifacts(
    tmp_path: Path, artifact: str, message: str
):
    checkpoint = tmp_path / "best.pt"
    manifest = tmp_path / "_manifest.csv"
    model_card = tmp_path / "model_card.json"
    checkpoint.write_bytes(b"checkpoint")
    manifest.write_bytes(b"manifest")
    _write_model_card(model_card, checkpoint, manifest)
    if artifact == "checkpoint":
        checkpoint.write_bytes(b"changed checkpoint")
    else:
        manifest.write_bytes(b"changed manifest")

    with pytest.raises(RuntimeError, match=message):
        verify_model_card_hashes(model_card, checkpoint, manifest)


def test_reference_verification_accepts_explicit_cpu():
    require_reference_cpu("cpu")


@pytest.mark.parametrize("device_name", ("auto", "cuda"))
def test_reference_verification_rejects_unpinned_or_non_cpu_device(device_name: str):
    with pytest.raises(ValueError, match="requires --device cpu"):
        require_reference_cpu(device_name)


def test_saved_report_comparison_rejects_non_cpu_result(tmp_path: Path):
    with pytest.raises(ValueError, match="requires --device cpu"):
        verify_expected({"device": "cuda"}, tmp_path / "not-read.json")


def test_global_weighted_loss_is_independent_of_batch_partition():
    import torch
    from core.evaluation import classification_loss_totals
    logits = torch.tensor([[2., 0., -1.], [0., 1., 2.], [3., 2., 0.], [0., 0., 0.]])
    targets = torch.tensor([0, 2, 1, 2])
    weights = torch.tensor([1., 2., 7.])
    whole_num, whole_den = classification_loss_totals(logits, targets, weights)
    assert whole_den == 17
    for size in (1, 2, 4):
        parts = [classification_loss_totals(logits[i:i + size], targets[i:i + size], weights)
                 for i in range(0, 4, size)]
        assert sum(x[0] for x in parts) / sum(x[1] for x in parts) == pytest.approx(whole_num / whole_den, abs=1e-6)


def test_historical_loss_uses_legacy_metric_but_not_legacy_predictions(tmp_path):
    from copy import deepcopy
    metrics = classification_metrics([[1, 0], [0, 1]], ("a", "b"))
    old = {"classes": ["a", "b"], "sheets": ["s1"], "counts": {"a": 1, "b": 1},
           "metrics": {**metrics, "loss": 0.1}, "device": "cpu"}
    path = tmp_path / "expected.json"
    path.write_text(json.dumps(old))
    actual = deepcopy(old)
    actual["metrics"].update(loss=0.4, legacy_batch_mean_loss=0.1, loss_aggregation="global_weighted_mean")
    verify_expected(actual, path)
    actual["metrics"]["confusion_matrix"] = [[0, 1], [0, 1]]
    with pytest.raises(RuntimeError, match="confusion"):
        verify_expected(actual, path)


def test_external_evaluation_preserves_checkpoint_verification(tmp_path):
    import cv2
    import numpy as np
    import torch
    from core.bubble_model import BubbleCNN
    from tools.evaluate_model import evaluate
    model = BubbleCNN(3)
    with torch.no_grad():
        for parameter in model.parameters():
            parameter.zero_()
        model.classifier[-1].bias.copy_(torch.tensor([0., -1., 0.5]))
    checkpoint = tmp_path / "best.pt"
    torch.save({"model": "BubbleCNN", "num_classes": 3,
                "classes": ["shaded", "empty", "erasure_smudge"], "state_dict": model.state_dict()}, checkpoint)
    cv2.imwrite(str(tmp_path / "one.png"), np.zeros((44, 44), np.uint8))
    manifest = tmp_path / "_manifest.csv"
    manifest.write_text("sheet_id,split,class,path\ns1,preview,shaded,one.png\n")
    card = tmp_path / "card.json"
    card.write_text(json.dumps({"architecture": "BubbleCNN", "checkpoint_sha256": file_sha256(checkpoint),
                               "dataset": {"manifest_sha256": "0" * 64},
                               "production_decision": {"erasure_probability_threshold": 0.8}}))
    report = evaluate(checkpoint, manifest, "preview", card, dataset_role="external", decision_policy="both")
    assert report["dataset_role"] == "external"
    assert report["reference_manifest_matches"] is False
    assert report["metrics"]["confusion_matrix"] == [[0, 0, 1], [0, 0, 0], [0, 0, 0]]
    assert report["production_policy"]["confusion_matrix"] == [[1, 0, 0], [0, 0, 0], [0, 0, 0]]
    with pytest.raises(RuntimeError, match="manifest"):
        evaluate(checkpoint, manifest, "test", card)
    checkpoint.write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="checkpoint"):
        evaluate(checkpoint, manifest, "preview", card, dataset_role="external")


def test_evaluator_output_cannot_overwrite_checkpoint(tmp_path, monkeypatch):
    from tools import evaluate_model
    checkpoint = tmp_path / "best.pt"
    checkpoint.write_bytes(b"protected")
    monkeypatch.setattr(evaluate_model, "evaluate", lambda **kwargs: {"result": "synthetic"})
    monkeypatch.setattr("sys.argv", ["evaluate", "--checkpoint", str(checkpoint),
                                   "--manifest", str(tmp_path / "manifest.csv"), "--output", str(checkpoint)])
    with pytest.raises(ValueError, match="new"):
        evaluate_model.main()
    assert checkpoint.read_bytes() == b"protected"
