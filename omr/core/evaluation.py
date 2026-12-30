"""Shared metrics for tooling; neither annotation nor test data enters recognition."""
from __future__ import annotations

from copy import deepcopy
import torch
from torch.nn import functional as F
from collections import Counter


def classification_metrics(confusion: list[list[int]], classes: tuple[str, ...]) -> dict:
    size = len(classes)
    if not size or len(confusion) != size or any(len(row) != size for row in confusion):
        raise ValueError("confusion matrix dimensions must match classes")
    total = sum(map(sum, confusion))
    per_class = {}
    for index, name in enumerate(classes):
        correct = confusion[index][index]
        support = sum(confusion[index])
        predicted = sum(row[index] for row in confusion)
        precision = correct / predicted if predicted else 0.
        recall = correct / support if support else 0.
        per_class[name] = {
            "precision": precision, "recall": recall,
            "f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.,
            "support": support,
        }
    return {
        "accuracy": sum(confusion[i][i] for i in range(size)) / total if total else 0.,
        "balanced_accuracy": sum(row["recall"] for row in per_class.values()) / size,
        "macro_f1": sum(row["f1"] for row in per_class.values()) / size,
        "confusion_matrix": confusion, "per_class": per_class,
    }


def classification_loss_totals(
    logits: torch.Tensor, targets: torch.Tensor, weights: torch.Tensor | None = None,
) -> tuple[float, float]:
    if targets.numel() == 0:
        return 0., 0.
    numerator = F.cross_entropy(logits, targets, weight=weights, reduction="sum")
    denominator = float(weights[targets].sum().item()) if weights is not None else float(targets.numel())
    return float(numerator.item()), denominator


def truth_state(row: dict) -> str:
    state = row.get("state", "blank")
    if state == "valid":
        return "answered"
    if state not in {"blank", "multi", "erasure", "invalid"}:
        raise ValueError(f"unknown truth state {state!r}")
    return state


def recognized_state(item: dict) -> str:
    if "erasure" in item["flags"]:
        return "erasure"
    if "multi_shade" in item["flags"]:
        return "multi"
    return item["status"]


def marked_letter(row: dict):
    value = row.get("marked")
    return value[0] if isinstance(value, list) and len(value) == 1 else value


def final_answer_truth(truth: dict) -> dict:
    """Derive TMC final marks for evaluation without changing QA annotations.

    With explicit ``erased``, ``marked`` records the current marks. In legacy
    rows without that field, ``marked`` names the erased trace itself.
    """
    result = deepcopy(truth)
    for row in result["items"]:
        if row.get("state") != "erasure":
            continue
        if row.get("erased") is None:
            row["state"], row["marked"] = "blank", []
            continue
        marked = row.get("marked") or []
        count = len(marked) if isinstance(marked, list) else 1
        row["state"] = "blank" if count == 0 else "valid" if count == 1 else "multi"
        if count == 0:
            row["marked"] = []
    return result


def compare_items(items: list[dict], truth: dict) -> dict:
    expected = {(row["section"], row["item"]): row for row in truth["items"]}
    if len(expected) != len(truth["items"]):
        raise ValueError("duplicate truth items")
    actual = {(item["section"], item["item_number"]): item for item in items}
    if len(actual) != len(items) or set(actual) != set(expected):
        raise ValueError("recognized item keys must match truth exactly")
    totals, truth_counts, actual_counts, errors, transitions = (Counter() for _ in range(5))
    for key, target in expected.items():
        item = actual[key]
        state, observed = truth_state(target), recognized_state(item)
        same_answer = item["marked_answer"] == marked_letter(target)
        same_state = state == observed
        exact = same_state and (same_answer if state == "answered" else True)
        collapsed = (state if state not in {"multi", "erasure"} else "invalid") == (
            observed if observed not in {"multi", "erasure"} else "invalid")
        totals.update(items=1, state_correct=int(same_state), exact_correct=int(exact),
                      collapsed_invalid_correct=int(collapsed and (same_answer if state == "answered" else True)),
                      valid_total=int(state == "answered"),
                      valid_correct=int(state == "answered" and item["status"] == "answered" and same_answer))
        truth_counts[state] += 1
        actual_counts[observed] += 1
        transitions[f"{state}->{observed}"] += 1
        if not exact:
            errors[f"{state}->{observed}"] += 1
    return {**dict(totals), "truth_state_counts": dict(truth_counts),
            "recognized_state_counts": dict(actual_counts), "errors": dict(errors),
            "state_transitions": dict(transitions)}
