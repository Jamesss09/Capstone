"""Reproducible candidate experiments, not production model promotion."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import math
import os
from pathlib import Path
import platform
import random
import sys
import tempfile

import cv2
import numpy as np
import torch
from torch.nn import functional as F
from torch.utils.data import DataLoader

from core.bubble_model import (
    BubbleCNN, bubble_to_tensor, file_sha256, load_bubble_model, resolve_device,
    verify_checkpoint_model_card,
)
from core.dataset import BubbleDataset, CLASSES
from core.dataset_index import dataset_fingerprint, load_manifest, load_provenance, validate_manifest
from core.dataset_io import atomic_write
from core.evaluation import classification_loss_totals, classification_metrics

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class TrainingConfig:
    device: str = "cpu"
    seed: int = 42
    epochs: int = 20
    batch_size: int = 64
    learning_rate: float = .001
    weight_decay: float = 0.
    class_balancing: str = "none"
    augmentation: bool = False
    rotation_degrees: float = 3.
    translation_pixels: float = 2.
    brightness_min: float = .9
    brightness_max: float = 1.1

    def __post_init__(self):
        for name in ("epochs", "batch_size", "seed"):
            value = getattr(self, name)
            if type(value) is not int or value < (0 if name == "seed" else 1):
                raise ValueError(f"invalid {name}")
        if self.seed >= 2 ** 32:
            raise ValueError("seed must fit NumPy's unsigned 32-bit range")
        for name in ("learning_rate", "weight_decay", "rotation_degrees", "translation_pixels", "brightness_min", "brightness_max"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"invalid {name}")
        if self.learning_rate <= 0 or self.weight_decay < 0:
            raise ValueError("invalid learning rate or weight decay")
        if self.class_balancing not in ("none", "inverse_frequency") or type(self.augmentation) is not bool:
            raise ValueError("invalid balancing or augmentation")
        if not (0 <= self.rotation_degrees <= 3 and 0 <= self.translation_pixels <= 2
                and .9 <= self.brightness_min <= 1 <= self.brightness_max <= 1.1):
            raise ValueError("invalid augmentation bounds")
        if not isinstance(self.device, str):
            raise ValueError("device must be a string")
        try:
            resolve_device(self.device)
        except (RuntimeError, TypeError, ValueError) as error:
            raise ValueError(f"invalid/unavailable training device: {self.device}") from error


def load_training_config(path: Path) -> TrainingConfig:
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError("training config must be an object")
    try:
        return TrainingConfig(**document)
    except TypeError as error:
        raise ValueError(f"unknown training config fields: {error}") from error


def augment_bubble(image: np.ndarray, config: TrainingConfig, rng: np.random.Generator) -> torch.Tensor:
    """Small training-only perturbations; white borders, no flips or label changes."""
    factor = rng.uniform(config.brightness_min, config.brightness_max)
    bright = np.clip(image.astype(np.float32) * factor, 0, 255).astype(np.uint8)
    matrix = cv2.getRotationMatrix2D((21.5, 21.5), rng.uniform(-config.rotation_degrees, config.rotation_degrees), 1.)
    matrix[:, 2] += rng.uniform(-config.translation_pixels, config.translation_pixels, 2)
    transformed = cv2.warpAffine(bright, matrix, (44, 44), flags=cv2.INTER_LINEAR, borderValue=255)
    return bubble_to_tensor(transformed)


def _check_output(output: Path, manifest: Path) -> None:
    protected = [ROOT / "models/final_three_class", ROOT / "models/pilot_binary",
                 ROOT / "core/templates", ROOT / "dataset", manifest.parent]
    protected.extend(parent for parent in manifest.parents if parent.name == "dataset")
    if any(output.is_relative_to(path.resolve()) for path in protected):
        raise ValueError("training output cannot be inside protected artifacts or input data")
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError("training output must be a new or empty run directory")


def _epoch(model, loader, device, weights, optimizer=None) -> dict:
    training = optimizer is not None
    model.train(training)
    confusion = [[0] * 3 for _ in range(3)]
    numerator = denominator = 0.
    with torch.set_grad_enabled(training):
        for images, targets in loader:
            images, targets = images.to(device), targets.to(device)
            if training:
                optimizer.zero_grad(set_to_none=True)
            logits = model(images)
            loss_num, loss_den = classification_loss_totals(logits, targets, weights)
            numerator += loss_num
            denominator += loss_den
            if training:
                F.cross_entropy(logits, targets, weight=weights).backward()
                optimizer.step()
            for truth, prediction in zip(targets.cpu().tolist(), logits.detach().argmax(1).cpu().tolist()):
                confusion[truth][prediction] += 1
    loss = numerator / denominator
    if not math.isfinite(loss):
        raise ValueError("non-finite training/validation loss; candidate is not valid")
    return {**classification_metrics(confusion, CLASSES), "loss": loss,
            "loss_aggregation": "global_weighted_mean"}


def _write_json(path: Path, document) -> None:
    atomic_write(path, (json.dumps(document, indent=2, allow_nan=False) + "\n").encode("utf-8"))


def train_candidate(
    config: TrainingConfig, manifest: Path, output_dir: Path, *,
    provenance: Path | None = None, allow_legacy_provenance: bool = False,
    init_checkpoint: Path | None = None, init_model_card: Path | None = None,
) -> dict:
    manifest, output = Path(manifest).resolve(), Path(output_dir).resolve()
    _check_output(output, manifest)
    if (init_checkpoint is None) != (init_model_card is None):
        raise ValueError("fine-tuning requires both init_checkpoint and init_model_card")
    rows = load_manifest(manifest)
    provenance_path = Path(provenance) if provenance else manifest.parent / "_provenance.json"
    provenance_document = load_provenance(provenance_path)
    limitations = validate_manifest(
        rows, manifest.parent, provenance_document,
        require_provenance=not allow_legacy_provenance, require_complete_sheets=True,
    )
    if any(row["split"] == "preview" for row in rows):
        raise ValueError("preview intake is not an assigned training dataset")
    if not any(row["split"] == "train" for row in rows) or not any(row["split"] == "val" for row in rows):
        raise ValueError("nonempty train and validation splits are required")
    counts = {name: sum(row["class"] == name and row["split"] == "train" for row in rows) for name in CLASSES}
    if not all(counts.values()):
        raise ValueError("training requires all three classes")
    snapshot = dataset_fingerprint(manifest, provenance_document, splits=("train", "val"))
    if allow_legacy_provenance:
        limitations.insert(0, "Explicit legacy-provenance override: physical independence may be unknown")
    device = resolve_device(config.device)
    random.seed(config.seed)
    np.random.seed(config.seed)
    torch.manual_seed(config.seed)
    if device.type == "cuda":
        torch.cuda.manual_seed_all(config.seed)
        limitations.append("Exact reproducibility across different GPU/runtime environments is not guaranteed")
    initial_checkpoint = None
    loaded = None
    if init_checkpoint is not None:
        checkpoint_path = Path(init_checkpoint).resolve()
        card_path = Path(init_model_card).resolve()
        card = verify_checkpoint_model_card(card_path, checkpoint_path)
        loaded = load_bubble_model(checkpoint_path, device=device)
        if loaded.classes != tuple(CLASSES) or card.get("classes") != list(CLASSES):
            raise ValueError("initial checkpoint and model card classes must match training class order")
        initial_checkpoint = {
            "path": str(checkpoint_path), "sha256": loaded.checkpoint_sha256,
            "model_card": str(card_path), "model_card_sha256": file_sha256(card_path),
        }
    rng = np.random.default_rng(config.seed)
    transform = (lambda image: augment_bubble(image, config, rng)) if config.augmentation else None
    train = BubbleDataset(manifest, split="train", transform=transform, provenance=provenance_path)
    validation = BubbleDataset(manifest, split="val", provenance=provenance_path)
    generator = torch.Generator().manual_seed(config.seed)
    train_loader = DataLoader(train, batch_size=config.batch_size, shuffle=True, generator=generator, num_workers=0)
    val_loader = DataLoader(validation, batch_size=config.batch_size, shuffle=False, num_workers=0)
    class_weights = [len(train) / (3 * counts[name]) for name in CLASSES] if config.class_balancing == "inverse_frequency" else None
    weights = torch.tensor(class_weights, device=device, dtype=torch.float32) if class_weights else None
    model = loaded.model if loaded is not None else BubbleCNN(3).to(device)
    optimizer = torch.optim.Adam(model.parameters(), lr=config.learning_rate, weight_decay=config.weight_decay)
    metadata = {
        "command": sys.argv, "manifest": str(manifest), "output_dir": str(output),
        "python": platform.python_version(), "pytorch": torch.__version__, "opencv": cv2.__version__,
        "numpy": np.__version__, "device": str(device), "optimizer": "Adam",
        "seed": config.seed, "deterministic_algorithms": True, "torch_threads": torch.get_num_threads(),
        "class_counts": counts, "class_weights": class_weights,
        "selection_rule": "earliest minimum global validation loss",
        "test_content_inspected": False, "allow_legacy_provenance": allow_legacy_provenance,
        "training_mode": "fine_tune" if initial_checkpoint is not None else "from_scratch",
        "initial_checkpoint": initial_checkpoint,
        "limitations": limitations,
    }
    # Recheck after all preflight work; no existing files may be replaced.
    _check_output(output, manifest)
    output.mkdir(parents=True, exist_ok=True)
    _write_json(output / "config.json", asdict(config))
    _write_json(output / "dataset_snapshot.json", snapshot)
    _write_json(output / "run_metadata.json", metadata)
    history, best_loss, best_epoch = [], math.inf, None
    previous_determinism = torch.are_deterministic_algorithms_enabled()
    previous_warn_only = torch.is_deterministic_algorithms_warn_only_enabled()
    torch.use_deterministic_algorithms(True)
    try:
        for epoch in range(1, config.epochs + 1):
            train_metrics = _epoch(model, train_loader, device, weights, optimizer)
            validation_metrics = _epoch(model, val_loader, device, weights)
            history.append({"epoch": epoch, "train": train_metrics, "val": validation_metrics})
            if validation_metrics["loss"] < best_loss:
                best_loss, best_epoch = validation_metrics["loss"], epoch
                checkpoint = {
                    "model": "BubbleCNN", "num_classes": 3, "classes": list(CLASSES),
                    "state_dict": {key: value.detach().cpu() for key, value in model.state_dict().items()},
                    "seed": config.seed, "best_epoch": best_epoch, "class_weights": class_weights,
                }
                fd, name = tempfile.mkstemp(dir=output, suffix=".pt")
                os.close(fd)
                try:
                    torch.save(checkpoint, name)
                    os.replace(name, output / "best.pt")
                finally:
                    Path(name).unlink(missing_ok=True)
            _write_json(output / "history.json", history)
    finally:
        torch.use_deterministic_algorithms(previous_determinism, warn_only=previous_warn_only)
    candidate = {
        "status": "requires_validation", "checkpoint": "best.pt",
        "architecture": "BubbleCNN", "classes": list(CLASSES),
        "dataset": {"manifest": str(manifest), "manifest_sha256": snapshot["manifest_sha256"],
                    "split_unit": "declared physical_sheet_id or explicitly overridden legacy sheet_id"},
        "checkpoint_sha256": file_sha256(output / "best.pt"),
        "best_epoch": best_epoch, "validation_loss": best_loss, "class_weights": class_weights,
        "manifest_sha256": snapshot["manifest_sha256"], "content_sha256": snapshot["content_sha256"],
        "limitations": limitations, "production_promoted": False,
        "training_mode": metadata["training_mode"], "initial_checkpoint": initial_checkpoint,
    }
    _write_json(output / "candidate.json", candidate)
    return candidate
