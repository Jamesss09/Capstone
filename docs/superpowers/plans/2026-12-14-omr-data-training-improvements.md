# OMR Data and Training Improvements Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement approved steps 1–4 without rewriting private data or changing the production recognition/scoring policy.

**Architecture:** Keep registration, lattice refinement, 410 crops, BubbleCNN, and 100 item decisions. Introduce tooling-only truth/provenance boundaries, explicit evaluation modes, a reproducible candidate-training CLI, and non-invasive alignment diagnostics.

**Tech Stack:** Existing Python, PyTorch, OpenCV, NumPy, pytest; standard-library JSON/CSV and filesystem utilities. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-12-14-omr-data-training-improvements-design.md`

**Execution status:** Implemented natively in the approved isolated worktree, then integrated into `C:\Users\ACER\Capstone` at the owner's request. Worktree verification: 154 passing tests; independent review findings fixed with RED→GREEN regressions. The original checklists below describe the implementation contract. The detailed execution ledger remains in the preserved isolated worktree under `.superpowers/sdd/2026-12-14-omr-data-training-improvements/progress.md`; original-checkout integration verification is recorded below. No production model/data promotion or Git commit/merge/push was performed.

## Global Constraints

- Keep the existing Python/PyTorch/OpenCV stack; add no dependencies.
- Preserve 100 items, 410 crops, and 44×44 grayscale `/255` model inputs.
- Preserve class order `("shaded", "empty", "erasure_smudge")`.
- Preserve A–E only for inductive; all other sections remain A–D.
- Preserve exactly one shade as answered, multiple shades as invalid, erasures as invalid, and blanks as incorrect.
- Preserve documented sparse truth: omitted items mean blank by default; complete annotation is opt-in.
- Keep production extraction truth-independent; never feed manual centers, truth labels, or per-photo coefficients into production.
- Do not edit, regenerate, move, or relabel the owner's private dataset as part of implementation.
- Do not replace the production checkpoint, template, reference, model card, locked splits, or saved reports.
- Do not run a full training experiment on the private dataset until QA and group/split decisions are explicitly supplied.
- The owner commits; agents do not run `git commit` or `git push`.
- No mobile/backend behavior, role permissions, answer editing, or mandatory-review workflow changes in this scope.
- Preserve existing staged and unstaged edits in `omr/tools/crop_bubbles.py` and `omr/tests/test_crop_bubbles.py`; inspect diffs and extend rather than replacing them.
- Run commands below from `omr/`, unless an explicit path says otherwise. Test fixtures may write only synthetic assets under pytest temporary directories.

## Review Focus

- Sparse truth must remain sparse-compatible; implicit blanks cannot become silently missing evaluation targets. Task 1 pins both complete and sparse modes.
- A related physical sheet omitted from a reassignment command must still prevent cross-split leakage. Task 2 validates the entire proposed manifest.
- Failed encoding or promotion must not destroy previously valid crops or unrelated provenance entries. Task 3 injects failures and checks original bytes.
- Legacy weighted loss and a wholly rejected external batch must not invalidate historical evidence or fabricate accuracy. Tasks 4 and 5 exercise both.
- Training must not read test images, overwrite production outputs, or leak random augmentation into validation. Task 6 instruments reads and repeats CPU smoke runs.

---

## File map

| File | Responsibility |
| --- | --- |
| New `omr/core/truth.py` | Validate/normalize annotation documents without changing originals |
| New `omr/core/dataset_index.py` | Validate manifests, provenance, groups, paths, and fingerprints |
| New `omr/core/dataset_io.py` | Stage/verify crop replacements and atomically replace metadata |
| Existing `omr/tools/crop_bubbles.py` | Compatible annotation CLI, extraction mode, complete QA pages |
| Existing `omr/tools/assign_splits.py`, `omr/core/dataset.py` | Preflight family-safe splits and load validated indexes |
| New `omr/core/evaluation.py` | Shared batch-invariant loss and item comparison metrics |
| Existing `omr/tools/evaluate_model.py` | Reference/external crop evaluation and legacy verification |
| Existing `omr/tools/validate_pipeline.py` | Full-sheet and reviewed-crop diagnostic reports |
| New `omr/core/training.py`, `omr/tools/train_model.py` | Configured, seeded candidate training and CLI |
| Existing `omr/core/extract.py`, `omr/core/recognition.py` | Non-invasive alignment diagnostics |
| `omr/tests/test_*.py` | Synthetic regression and CLI integration tests |
| `obsidian/Dataset Gathering Workflow.md`, `omr/README.md`, `omr/models/README.md` | Operator/researcher instructions shipped with the relevant task |

### Task 1: validate truth while preserving sparse annotations

**Files:** Create `omr/core/truth.py`, `omr/tests/test_truth.py`; modify `omr/tools/crop_bubbles.py:80–164,348–387`, `omr/tests/test_crop_bubbles.py`, and the workflow's truth-schema section.

**Interfaces:**
- Consumes: canonical template sections and existing `classify()` erasure behavior.
- Produces: `validate_truth(truth: object, template: dict, *, expected_sheet_id: str | None = None, require_complete: bool = False) -> dict`; returns a normalized copy with all canonical item rows.
- Produces: `truth_warnings(truth: dict, template: dict) -> list[str]`; warns about implicit blanks and invalid states that cannot be inferred from the three bubble classes.
- Adds CLI `--require-complete` to preview/label without changing the default.

- [ ] **1. Write failing tests** `test_sparse_truth_expands_to_100_without_mutation`, `test_complete_mode_rejects_missing_items`, and parameterized duplicate/range/section/letter/state/ID tests. Assert:
  ```python
  original = deepcopy(sparse_truth)
  normalized = validate_truth(sparse_truth, template)
  assert len(normalized["items"]) == 100
  assert sparse_truth == original
  assert classify({"state": "erasure", "marked": "C", "erased": "A"}, "A") == "erasure_smudge"
  with pytest.raises(ValueError, match="missing"):
      validate_truth(sparse_truth, template, require_complete=True)
  ```
  Preserve explicit-invalid annotations and test a warning instead of relabeling. Reject booleans as item numbers, duplicate letters, unknown options, and erasures with no erased/legacy marked option. Permit overlapping erased/final letters according to current precedence, with an ambiguity warning.
- [ ] **2. Verify red:** `python -B -m pytest -p no:cacheprovider tests/test_truth.py -q`; new API tests fail because it is absent.
- [ ] **3. Implement the interfaces**, validate before registration/writes in the CLI and before constructing crop lookups, retain pending-review rejection and existing override semantics. Use normalized in-memory rows only; do not rewrite truth JSON.
- [ ] **4. Verify green:** `python -B -m pytest -p no:cacheprovider tests/test_truth.py tests/test_crop_bubbles.py -q`; all pass, including pre-existing reviewed-center tests.
- [ ] **5. Update the workflow** with explicit `erased`/`invalid` semantics and optional complete mode. Review `git diff` for only intended changes; do not commit.

### Task 2: provenance-backed family grouping and manifest validation

**Files:** Create `omr/core/dataset_index.py`, `omr/tests/test_dataset_index.py`, `omr/tests/test_assign_splits.py`; modify `omr/core/dataset.py:47–78`, `omr/tools/assign_splits.py:22–128`, crop-tool CLI provenance handling, and the workflow.

**Interfaces:**
- Consumes: Task 1 validated truth plus four-column CSV manifests.
- Produces: `load_provenance(path: Path) -> dict`, accepting absent sidecars as `{"schema_version": 1, "sheets": {}}`.
- Produces: `validate_manifest(rows: list[dict], root: Path, provenance: dict | None = None, *, require_provenance: bool = False, require_complete_sheets: bool = False) -> list[str]`; returns legacy warnings, raises on invalid indexes/group leakage.
- Produces: `dataset_fingerprint(manifest: Path, provenance: dict | None = None, *, splits: tuple[str, ...] | None = None) -> dict`; whole-manifest hash/group declarations, per-crop content hashes for selected splits, aggregate digest, and an explicit list of content-inspected splits.
- Produces: `plan_assignments(rows: list[dict], assignments: dict[str, str], provenance: dict) -> list[dict]`; returns copies with final paths/splits after whole-manifest validation.

- [ ] **1. Write failing tests** for the unchanged four-column CSV, missing-provenance warnings, strict provenance rejection, illegal preview/train mixing for a family, absolute/traversal/duplicate paths, missing files, and split validation before dataset filtering. Assert that two captures with physical ID `"paper-1"` cannot end in train/test even when only one capture is named in the requested move. Legacy sheet IDs are fallback groups with warnings, never certified physical identities.
- [ ] **2. Verify red:** `python -B -m pytest -p no:cacheprovider tests/test_dataset_index.py tests/test_assign_splits.py -q`.
- [ ] **3. Implement the interfaces and optional `--provenance` / `--require-provenance` checks.** The sidecar is `{"schema_version": 1, "sheets": {sheet_id: {...}}}` with nullable declared physical/capture IDs, hashes, capture metadata, actual extraction mode, and overridden sections. Validate all manifest rows before `BubbleDataset` selects a split; keep existing public positional arguments and `samples` tuple layout.
- [ ] **4. Preflight all split destinations and sources before moving any file.** Keep dry-run default and reject partial family reassignment that would leak. Use staged metadata replacement with rollback on caught move failures; never run `--apply` on owner data.
- [ ] **5. Verify green:** run Task 2 tests plus `tests/test_bubble_model.py`; extend fixtures only where explicit integrity is needed, not to hide failures.
- [ ] **6. Document physical versus capture identity, unknown legacy identities, sidecar schema, and dry-run commands.** Review diff; owner commits later.

### Task 3: complete QA, explicit crop modes, and safer writes

**Files:** Create `omr/core/dataset_io.py`, `omr/tests/test_dataset_io.py`; modify `omr/tools/crop_bubbles.py:241–345,348–407`, `omr/tests/test_crop_bubbles.py`, and the workflow.

**Interfaces:**
- Consumes: Tasks 1–2 validated records/provenance.
- Produces: `contact_sheet_pages(records: list[dict], path: Path, *, page_size: int = 80, scale: int = 4) -> list[Path]`; stable template ordering, captions with section/item/letter/class, `_p001` suffixes.
- Produces: `replace_sheet_crops(records: list[dict], out_dir: Path, sheet_id: str, split: str, manifest: Path, provenance_entry: dict | None = None) -> dict[str, int]`.
- Adds CLI `--extraction-mode automatic|reviewed`, default `reviewed` for compatibility. Automatic skips all truth-side geometry but still uses validated labels after extraction. Record `automatic` when no overrides were actually used.

- [ ] **1. Write failing tests** for 410 distinct records appearing exactly once across six pages, retained overview/overlay paths, label-identifying captions, and label-independent automatic pixels. Assert mode mismatch refuses same-sheet replacement in a provenance-tracked output; a different `--dataset` root is the supported separation.
- [ ] **2. Add failure tests** injecting `cv2.imwrite(...) == False`, staged verification failure, and caught promotion/move failure. Assert original crop bytes, unrelated sheet entries, CSV bytes, and sidecar entries survive unchanged. Include a split change and a class change.
- [ ] **3. Verify red:** `python -B -m pytest -p no:cacheprovider tests/test_dataset_io.py tests/test_crop_bubbles.py -q`.
- [ ] **4. Implement staging, checked image writes, atomic JSON/CSV replacements, and rollback of caught failures.** Keep `write_crops()` as a compatible wrapper. Use same-volume staging; preserve unexpected/unrelated files. Do not claim multi-file crash atomicity.
- [ ] **5. Wire all-page QA into preview**, retain the existing overview, report actual override use and output provenance, and ensure pending review still prevents writes.
- [ ] **6. Verify green** with the Task 3 test command; document extraction modes, six-page QA, and recovery limitations. Never regenerate existing private crops while testing.

### Task 4: batch-invariant crop metrics with historical compatibility

**Files:** Create `omr/core/evaluation.py`; modify `omr/tools/evaluate_model.py:90–186,189–227`, `omr/tests/test_evaluate_model.py`, and `omr/models/README.md`.

**Interfaces:**
- Produces: `classification_metrics(confusion: list[list[int]], classes: tuple[str, ...]) -> dict` in `core/evaluation.py`; keep a compatible import/re-export in the existing tool.
- Produces: `classification_loss_totals(logits: torch.Tensor, targets: torch.Tensor, weights: torch.Tensor | None = None) -> tuple[float, float]`; summed weighted loss and denominator.
- Extends `evaluate(..., *, dataset_role: str = "reference", decision_policy: str = "argmax", provenance: Path | None = None) -> dict` after existing parameters.
- Adds CLI dataset role `reference|external`, policy `argmax|production|both`, and external-only `preview` split support.

- [ ] **1. Write failing tests** comparing canonical weighted loss for batch sizes 1, 2, and all samples on fixed logits/weights:
  ```python
  whole_num, whole_den = classification_loss_totals(logits, targets, weights)
  parts = [
      classification_loss_totals(logits[i:i + 1], targets[i:i + 1], weights)
      for i in range(len(targets))
  ]
  assert whole_num / whole_den == pytest.approx(
      sum(part[0] for part in parts) / sum(part[1] for part in parts), abs=1e-6
  )
  ```
  Exercise the existing `verify_expected(actual, expected_path)` against a temporary legacy report, first with matching legacy loss and then with a changed confusion matrix; only the former succeeds.
  Test strict reference manifest/checkpoint hashes, external manifest mismatch labeling with mandatory checkpoint verification, external/reference-report incompatibility, and distinct policy confusion matrices.
- [ ] **2. Verify red:** `python -B -m pytest -p no:cacheprovider tests/test_evaluate_model.py -q`.
- [ ] **3. Implement global loss totals**, `metrics.loss_aggregation = "global_weighted_mean"`, and `metrics.legacy_batch_mean_loss`. Keep argmax fields compatible and add a clearly named production-policy block for `both`. `verify_expected()` chooses the legacy field only for historical reports lacking loss-version metadata; all class/count/prediction checks remain strict.
- [ ] **4. Verify green** with Task 4 tests and the original CPU reference command:
  ```powershell
  python -B tools/evaluate_model.py --checkpoint models/final_three_class/best.pt --manifest dataset/crops/_manifest.csv --split test --device cpu --expected-report models/final_three_class/test_report.json
  ```
  Do not rewrite the expected report, checkpoint, or model card.
- [ ] **5. Document loss migration, external dataset labeling, preview support, and both decision policies.** Owner commits later.

### Task 5: separate full-sheet and reviewed-crop evidence

**Files:** Extend `omr/core/evaluation.py`, refactor `omr/tools/validate_pipeline.py`, extend `omr/tests/test_validate_pipeline.py`, update `omr/README.md` and the workflow.

**Interfaces:**
- Consumes: truth normalization, manifest/provenance validation, shared classification metrics, existing `RecognitionService`, `BubblePrediction`, `decide_items`, and `score_items`.
- Produces: `compare_items(items: list[dict], truth: dict) -> dict` in `core/evaluation.py`.
- Produces: `evaluate_pipeline(sheets: Path, manifest: Path, *, service: RecognitionService, extraction_mode: str = "automatic", split: str | None = None, answer_key: dict | None = None, provenance: Path | None = None, limit: int | None = None) -> dict` in the pipeline tool.
- Adds CLI `--extraction-mode automatic|reviewed-crops`, `--parity-policy require|report` (default require), optional `--answer-key`, and preview split. No truth-side overrides enter automatic mode.

- [ ] **1. Write failing synthetic/stub-service tests** for one accepted/one rejected sheet, all rejected, no valid answers, sparse truth, malformed truth, duplicate manifest rows, JPEG/PNG discovery and duplicate stems, wrong letters versus invalid-reason mismatches, and per-condition unknown groups.
- [ ] **2. Pin denominators and mode boundaries:**
  ```python
  assert mixed["capture_acceptance"] == {"attempted": 2, "accepted": 1, "rejected": 1}
  assert all_rejected["item_recognition"]["exact_item_accuracy"] is None
  assert reviewed["evaluation_mode"] == "reviewed-crops"
  assert reviewed["capture_acceptance"] is None
  ```
  A spy rejects calls that pass truth/overrides into production. Rejected crops are excluded from parity denominators. Default strict parity still exits nonzero on mismatches; report mode returns all results without certifying parity.
- [ ] **3. Add optional scoring tests** using a complete explicit synthetic key: score difference, pass/fail flips, and absent-key `scoring_evaluation: null`. Preserve erasure/multi invalid semantics, keep unsupported invalid causes visible, and expose exact versus collapsed-invalid metrics separately.
- [ ] **4. Verify red:** `python -B -m pytest -p no:cacheprovider tests/test_validate_pipeline.py -q`.
- [ ] **5. Implement evaluator/reporting**, keeping recognition failures per-sheet while treating corrupt input truth/indexes as explicit input errors. Classify stored reviewed crops using current policy without claiming registration or capture acceptance. Expose existing model, template, reference, and manifest hashes; do not overwrite locked reports.
- [ ] **6. Verify green** with unit tests and read-only automatic evaluation of the old dataset and explicit report-only evaluation of Batch 2. Compare old item metrics and 10,250-crop parity to the baseline; report new fields separately. No automatic threshold adjustment.
- [ ] **7. Document the two modes**, rejected-sheet accounting, optional score evidence, and the intake-only status of Batch 2.

### Task 6: reproducible candidate training without production promotion

**Files:** Create `omr/core/training.py`, `omr/tools/train_model.py`, `omr/tests/test_training.py`, `omr/configs/training_baseline.json`; update `omr/models/README.md`.

**Interfaces:**
- Consumes: existing `BubbleCNN`, `bubble_to_tensor`, strict checkpoint loader, Task 2 fingerprints, Task 4 global loss.
- Produces: frozen `TrainingConfig` dataclass and `load_training_config(path: Path) -> TrainingConfig`.
- Produces: `train_candidate(config: TrainingConfig, manifest: Path, output_dir: Path, *, provenance: Path | None = None, allow_legacy_provenance: bool = False) -> dict`.
- CLI requires `--config`, `--manifest`, and `--output-dir`; optional `--provenance` and explicit `--allow-legacy-provenance`.

- [ ] **1. Write failing config tests** for exact baseline defaults: CPU, seed 42, 20 epochs, batch size 64, Adam 0.001, weight decay 0, class balancing `"none"`, augmentation disabled. Reject unknown keys, nonpositive epochs/batch/rate, invalid devices, unsupported class-balancing names, and invalid augmentation bounds.
- [ ] **2. Write synthetic training tests** with all three classes and independent group IDs. Assert test-crop file reads raise if attempted, including fingerprinting; validation augmentation raises if attempted; empty val, incomplete 410-crop sheets, and missing train classes fail before writing. Unknown physical groups require the explicit legacy flag. Where tiny training tests need small batches, create complete synthetic sheet manifests and configure a small model-compatible epoch rather than weakening production completeness checks.
- [ ] **3. Verify red:** `python -B -m pytest -p no:cacheprovider tests/test_training.py -q`.
- [ ] **4. Implement training/config/CLI** using seeded Python/NumPy/PyTorch and seeded DataLoader shuffle (`num_workers=0`). Use earliest minimum global validation loss for checkpoint selection. Optional inverse-frequency weights derive from train only; optional augmentation uses ±3° rotation, ±2-pixel translations, 0.9–1.1 brightness and white borders, training only.
- [ ] **5. Save a new-run bundle**: `config.json`, `run_metadata.json`, `dataset_snapshot.json`, `history.json`, `best.pt`, and `candidate.json` with `status: "requires_validation"`. Include command, versions, class order, seed, optimizer, augmentation, group/content hashes, best epoch, and validation metrics. Call Task 2 fingerprinting with `splits=("train", "val")`; record test content as not inspected. Checkpoints have existing loader-required `model`, `num_classes`, `classes`, `state_dict`, `seed`, `best_epoch`, and `class_weights` keys.
- [ ] **6. Refuse nonempty output directories and production artifact locations before mutation.** Do not emit a production model card, choose a production threshold, or read test crops. Write all smoke outputs only into pytest temporary directories.
- [ ] **7. Verify green:** repeat two tiny CPU runs with identical config and assert equal parameter tensors and histories excluding timing fields; assert loader-compatible outputs and unchanged protected sentinel files. Run CLI help. Do not launch full private-dataset training.
- [ ] **8. Document candidate commands**, strict/legacy provenance, train-only augmentation and balancing, and separate evaluation/promotion requirements. Explicitly state these defaults are not the lost original training recipe.

### Task 7: non-invasive automatic-alignment diagnostics

**Files:** Modify `omr/core/extract.py:181–254`, `omr/core/recognition.py:418–453`, `omr/tests/test_extract.py`, `omr/tests/test_recognition.py`, and `omr/README.md`.

**Interfaces:**
- Produces: `lattice_alignment_diagnostics(circles: np.ndarray, template: dict, offsets: dict, *, max_distance: float = 28.0) -> dict` in `core/extract.py`.
- Adds `diagnostics["alignment_residuals"]` without changing existing offsets, coverage fields, crop arrays, class decisions, or rejection thresholds.
- Consumes: fitted centers and detected rings only; no truth, filenames, manual coefficients, or answer labels.

- [ ] **1. Write failing synthetic ring tests** for perfectly centered rings, translated rings, outliers, no rings, and two targets competing for one ring. Assert one ring cannot count twice, ties are deterministic, zero residuals for perfect centers, finite percentiles for matches, and null percentiles without matches.
- [ ] **2. Pin the association algorithm:** enumerate candidate target/ring pairs within `max_distance`, sort by `(distance, canonical_target_index, ring_index)`, accept pairs with both endpoints unused, then aggregate counts and p50/p95/max pixel residuals overall and by section. Also report duplicate-nearest-association count before uniqueness filtering. These diagnostic associations do not replace the existing fitting associations.
- [ ] **3. Verify red:** `python -B -m pytest -p no:cacheprovider tests/test_extract.py tests/test_recognition.py -q`.
- [ ] **4. Implement the interface and lattice-report propagation** using already detected circles; avoid a second Hough pass. Preserve the existing `refine_lattice()` signature and coordinate calculations exactly.
- [ ] **5. Verify green** with Task 7 tests and old-dataset automatic parity. Using Task 5, report Batch 2 diagnostic results separately; do not tune new thresholds against test sheets or hardcode the five overridden sheets.
- [ ] **6. Document diagnostics as diagnostic evidence, not calibrated acceptance criteria.** Coordinate-changing refinement and new gates remain a later evidence-backed proposal.

### Task 8: integrated verification and handoff

**Files:** Review all changed source/tests/docs; no private data, production artifacts, or unrelated mobile/backend edits.

**Interfaces:** Consumes all previous tasks; produces a concise handoff with completed features, commands, results, limitations, and owner commit guidance.

- [ ] **1. Run the complete suite:** `python -B -m pytest -p no:cacheprovider tests -q`; expected zero failures. Do not claim historical tests alone prove new behavior.
- [ ] **2. Run documented CLI help** for crop, split, crop evaluation, pipeline validation, and training. Check every new README/workflow example against actual arguments.
- [ ] **3. Run the CPU reference command from Task 4**; expected unchanged confusion/counts and successful legacy reference comparison. Recheck original 10,250 automatic crop parity read-only. Do not save over historical reports.
- [ ] **4. Verify synthetic training/output protections** and document that full private-data retraining has not occurred. Check production checkpoint/template/reference/model-card/report hashes unchanged.
- [ ] **5. Review `git diff --check`, `git status --short`, and complete diffs.** Preserve the owner's pre-existing crop/test edits, update documentation alongside tooling, and remove only disposable assets created by this implementation if any.
- [ ] **6. Hand off** the implemented tooling versus remaining collection/QA/retraining work. State that automatic alignment is retained, reviewed crops remain useful, and mobile deployment readiness is not established. The owner reviews and commits; no agent commit/push.

## Execution handoff

Review this plan together with the design record before product-code changes.

- **Native:** one implementation context executes tasks in order with TDD and a fresh final review. Recommended here because truth/provenance, evaluation, and training share interfaces and the working tree contains owner edits.
- **Subagent-driven:** fresh implementer/reviewers per task, with sequential integration around shared crop/evaluation interfaces. More independent review, greater context cost.

Execution used the native approach. Changes are now integrated as uncommitted working-tree changes in `C:\Users\ACER\Capstone`; the isolated worktree remains available as a tested copy. Private data and production artifacts remain unchanged.

## Original-checkout integration — 2026-12-14

- Integrated the 29 reviewed source/test/config/documentation files after checking both checkouts share the expected HEAD and the original crop-tool/test edits match their preserved baseline.
- Existing staged entries and the staged diff were retained; no `git add`, commit, pull, merge, push, reset, or checkout was used.
- Before-write rollback backup and integrity manifest: `C:\Users\ACER\AppData\Local\Temp\opencode\omr-integration-backup-n7z_6bmz`.
- Byte hashes confirmed all 31,791 snapshotted dataset/model/template files unchanged.
- The historical classifier reference comparison succeeds from the original checkout.
- Full-suite verification in the original checkout: **154 passed**, with four expected legacy-provenance warnings (124.41 seconds). The historical classifier report also reproduces successfully without replacing the checkpoint or saved reports.
