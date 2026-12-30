from dataclasses import asdict
import csv
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import pytest
import torch

from data_helpers import add_sheet


@pytest.fixture
def dataset(tmp_path):
    root = tmp_path / "data"
    add_sheet(root, "train1", "train")
    add_sheet(root, "val1", "val")
    add_sheet(root, "test1", "test")
    return root / "_manifest.csv"


@pytest.fixture(autouse=True)
def small_cpu_thread_pool():
    old = torch.get_num_threads()
    torch.set_num_threads(2)
    yield
    torch.set_num_threads(old)


@pytest.mark.parametrize("config", [
    {"unknown": 1}, {"epochs": 0}, {"batch_size": True}, {"learning_rate": 0},
    {"weight_decay": -1}, {"seed": -1}, {"device": "not-a-device"},
    {"class_balancing": "magic"}, {"rotation_degrees": -1},
    {"brightness_min": 1.2}, {"translation_pixels": -1}, {"learning_rate": float("nan")},
])
def test_bad_training_configs_rejected(tmp_path, config):
    from core.training import load_training_config
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    with pytest.raises(ValueError):
        load_training_config(path)


def test_baseline_config_is_resolved_without_claiming_original_recipe():
    from core.training import load_training_config
    config = load_training_config(Path(__file__).parents[1] / "configs/training_baseline.json")
    assert (config.device, config.seed, config.epochs, config.batch_size) == ("cpu", 42, 20, 64)
    assert config.learning_rate == .001
    assert config.weight_decay == 0
    assert config.class_balancing == "none"
    assert config.augmentation is False


def test_repeated_cpu_training_is_deterministic_and_never_reads_test(dataset, tmp_path, monkeypatch):
    from core.training import TrainingConfig, train_candidate
    from core.bubble_model import load_bubble_model
    original_open = Path.open
    def guarded(path, *args, **kwargs):
        if path.suffix == ".png" and "test" in path.parts:
            raise AssertionError("training read a test crop")
        return original_open(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", guarded)
    config = TrainingConfig(epochs=2, batch_size=256)
    outputs = [tmp_path / name for name in ("run-a", "run-b")]
    for output in outputs:
        result = train_candidate(config, dataset, output)
        assert result["status"] == "requires_validation"
        assert (output / "candidate.json").exists()
        assert not (output / "model_card.json").exists()
        snapshot = json.loads((output / "dataset_snapshot.json").read_text())
        assert snapshot["content_inspected_splits"] == ["train", "val"]
        assert len(snapshot["crops"]) == 820
    first, second = (load_bubble_model(output / "best.pt") for output in outputs)
    assert all(torch.equal(a, b) for a, b in zip(first.model.state_dict().values(), second.model.state_dict().values()))
    histories = [json.loads((output / "history.json").read_text()) for output in outputs]
    assert histories[0] == histories[1]
    assert first.best_epoch == min(histories[0], key=lambda row: row["val"]["loss"])["epoch"]
    assert json.loads((outputs[0] / "config.json").read_text()) == asdict(config)


def test_augmentation_applies_only_to_training_and_weighting_is_train_only(dataset, tmp_path, monkeypatch):
    from core import training
    count = 0
    original = training.augment_bubble
    def observed(*args):
        nonlocal count
        count += 1
        return original(*args)
    monkeypatch.setattr(training, "augment_bubble", observed)
    result = training.train_candidate(
        training.TrainingConfig(epochs=1, batch_size=256, augmentation=True, class_balancing="inverse_frequency"),
        dataset, tmp_path / "augmented")
    assert count == 410
    assert result["class_weights"] == pytest.approx([410 / 3, 410 / (3 * 408), 410 / 3])


def test_training_rejects_unknown_identity_unless_explicitly_allowed(dataset, tmp_path):
    from core.training import TrainingConfig, train_candidate
    (dataset.parent / "_provenance.json").unlink()
    with pytest.raises(ValueError, match="provenance"):
        train_candidate(TrainingConfig(epochs=1), dataset, tmp_path / "strict")
    assert not (tmp_path / "strict").exists()
    result = train_candidate(TrainingConfig(epochs=1, batch_size=256), dataset,
                             tmp_path / "legacy", allow_legacy_provenance=True)
    assert any("legacy" in warning.lower() for warning in result["limitations"])


@pytest.mark.parametrize("defect", ["no-val", "incomplete", "missing-class"])
def test_invalid_training_dataset_fails_before_outputs(dataset, tmp_path, defect):
    from core.training import TrainingConfig, train_candidate
    with dataset.open(newline="") as handle:
        rows = list(csv.DictReader(handle))
    if defect == "no-val":
        rows = [r for r in rows if r["split"] != "val"]
    elif defect == "incomplete":
        rows.pop(0)
    else:
        for row in rows:
            if row["split"] == "train" and row["class"] == "erasure_smudge":
                row["class"] = "empty"
    with dataset.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    with pytest.raises(ValueError):
        train_candidate(TrainingConfig(epochs=1), dataset, tmp_path / "invalid-run")
    assert not (tmp_path / "invalid-run").exists()


def test_training_refuses_existing_outputs_and_protected_paths(dataset, tmp_path):
    from core.training import TrainingConfig, train_candidate
    from core.recognition import DEFAULT_CHECKPOINT
    output = tmp_path / "existing"
    output.mkdir()
    (output / "keep.txt").write_bytes(b"original")
    protected = DEFAULT_CHECKPOINT.read_bytes()
    for path in (output, DEFAULT_CHECKPOINT.parent, dataset.parent / "run"):
        with pytest.raises(ValueError):
            train_candidate(TrainingConfig(epochs=1), dataset, path)
    assert DEFAULT_CHECKPOINT.read_bytes() == protected
    assert (output / "keep.txt").read_bytes() == b"original"


def test_candidate_metadata_can_drive_argmax_evaluation(dataset, tmp_path):
    from core.training import TrainingConfig, train_candidate
    from tools.evaluate_model import evaluate
    output = tmp_path / "evaluatable"
    train_candidate(TrainingConfig(epochs=1, batch_size=410), dataset, output)
    report = evaluate(output / "best.pt", dataset, "val", output / "candidate.json")
    assert report["reference_manifest_matches"] is True
    assert sum(report["counts"].values()) == 410
    assert report["decision_policy"] == "argmax"


def _starting_checkpoint(tmp_path, classes=("shaded", "empty", "erasure_smudge")):
    from core.bubble_model import BubbleCNN
    model = BubbleCNN(3)
    with torch.no_grad():
        model.classifier[2].bias.copy_(torch.tensor([7., 8., 9.]))
    path = tmp_path / "starting.pt"
    torch.save({
        "model": "BubbleCNN", "num_classes": 3, "classes": list(classes),
        "state_dict": model.state_dict(), "seed": 12, "best_epoch": 2,
        "class_weights": None,
    }, path)
    card = tmp_path / "starting_card.json"
    card.write_text(json.dumps({
        "architecture": "BubbleCNN", "classes": list(classes),
        "checkpoint_sha256": sha256(path.read_bytes()).hexdigest(),
        "dataset": {"manifest_sha256": "0" * 64},
    }))
    return path, card, model


def test_finetuning_uses_verified_initial_weights_without_reading_test(dataset, tmp_path, monkeypatch):
    from core import training
    checkpoint, card, original_model = _starting_checkpoint(tmp_path)
    original_bytes = checkpoint.read_bytes()
    observed = []
    real_epoch = training._epoch

    def capture_first_epoch(model, *args, **kwargs):
        if not observed:
            observed.append({key: value.detach().cpu().clone()
                             for key, value in model.state_dict().items()})
        return real_epoch(model, *args, **kwargs)

    monkeypatch.setattr(training, "_epoch", capture_first_epoch)
    original_open = Path.open

    def refuse_test_pixels(path, *args, **kwargs):
        if path.suffix == ".png" and "test" in path.parts:
            raise AssertionError("fine-tuning read a test crop")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", refuse_test_pixels)
    result = training.train_candidate(
        training.TrainingConfig(epochs=1, batch_size=410, learning_rate=1e-4),
        dataset, tmp_path / "fine-tuned", init_checkpoint=checkpoint, init_model_card=card,
    )
    assert observed
    assert all(torch.equal(observed[0][name], weight)
               for name, weight in original_model.state_dict().items())
    assert checkpoint.read_bytes() == original_bytes
    assert result["training_mode"] == "fine_tune"
    assert result["production_promoted"] is False
    assert result["initial_checkpoint"]["sha256"] == sha256(original_bytes).hexdigest()
    output = tmp_path / "fine-tuned"
    assert json.loads((output / "run_metadata.json").read_text())["initial_checkpoint"] == result["initial_checkpoint"]
    assert json.loads((output / "dataset_snapshot.json").read_text())["content_inspected_splits"] == ["train", "val"]
    assert len(json.loads((output / "dataset_snapshot.json").read_text())["crops"]) == 820


def test_finetuning_rejects_unverified_or_incompatible_weights_before_output(dataset, tmp_path):
    from core.training import TrainingConfig, train_candidate
    checkpoint, card, _ = _starting_checkpoint(tmp_path)
    config = TrainingConfig(epochs=1)

    with pytest.raises(ValueError, match="both"):
        train_candidate(config, dataset, tmp_path / "no-card", init_checkpoint=checkpoint)
    assert not (tmp_path / "no-card").exists()

    card.write_text(card.read_text().replace(sha256(checkpoint.read_bytes()).hexdigest(), "f" * 64))
    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        train_candidate(config, dataset, tmp_path / "wrong-hash",
                        init_checkpoint=checkpoint, init_model_card=card)
    assert not (tmp_path / "wrong-hash").exists()

    wrong_classes, wrong_card, _ = _starting_checkpoint(
        tmp_path, classes=("empty", "shaded", "erasure_smudge"),
    )
    with pytest.raises(ValueError, match="classes"):
        train_candidate(config, dataset, tmp_path / "wrong-classes",
                        init_checkpoint=wrong_classes, init_model_card=wrong_card)
    assert not (tmp_path / "wrong-classes").exists()
