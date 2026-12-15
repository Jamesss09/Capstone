# OMR data, training, evaluation, and alignment improvements

## Intent and approval boundary

The owner approved proceeding with previously discussed steps 1–4: safer dataset preparation, better evaluation, reproducible training, and selective automatic-alignment improvements. This document records that scope and identifies implementation choices for review with the implementation plan. It does not authorize replacing the production model, changing examination rules, or modifying private data.

The purpose is to make future model improvements measurable and repeatable without confusing manually reviewed crops with automatic full-sheet performance.

## Existing behavior and evidence

- The architecture is registration → printed-ring lattice refinement → 410 grayscale 44×44 crops → BubbleCNN → 100 item decisions → optional weighted scoring.
- The existing 25-sheet dataset has 10,250 automatically reproducible crops. Its recorded and reproduced item accuracy is 97.04% overall and 97% on three test sheets.
- Batch 2 has 27 preview-only sheets. A diagnostic automatic run matched 1,994/2,700 items (73.85%); classifier evaluation on saved reviewed crops matched 2,024/2,700 (74.96%). These are diagnostics against current annotations, not an adjudicated deployment benchmark.
- Five Batch 2 sheets have reviewed geometry unavailable to production. Reviewed crop alignment must not be presented as automatic alignment.
- Existing user modifications in `omr/tools/crop_bubbles.py` and `omr/tests/test_crop_bubbles.py` must be preserved.

## Approaches

1. **Gather more images and retrain only.** Lowest initial code effort, but preserves weak QA, missing provenance, and misleading aggregate evaluation.
2. **Improve the existing pipeline and development tools. Recommended and selected direction.** Retains the documented architecture and introduces compatible validation, provenance, evaluation, training, and alignment diagnostics.
3. **Replace template extraction or the network architecture.** Larger experiment with no current evidence that a rewrite addresses the dominant failures. Excluded.

## Global constraints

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

## Step 1: dataset preparation

### Truth validation

Add shared tooling validation for duplicate items, invalid sections/ranges, malformed letters, inconsistent states, image/truth IDs, and optional complete annotation. Retain the current explicit `erased` semantics and the legacy erasure-on-marked-option rule. Preserve explicit `invalid` annotations; report when their cause cannot be represented by the three bubble classes instead of relabeling them.

Normalize validated sparse truth to all canonical items in memory. Do not rewrite original JSON. Existing commands remain sparse-compatible; `--require-complete` enforces all 100 explicit annotations.

### Provenance and grouping

Keep the four-column CSV format unchanged. Add optional, versioned `_provenance.json` beside each manifest, keyed by `sheet_id`. Record declared `physical_sheet_id`, `capture_id`, capture metadata, image/truth/template/reference hashes, extraction mode, and overridden sections.

Absent physical identity means unknown, not proof of independence. Legacy datasets remain readable with explicit warnings. Strict provenance checks require identities for all participating sheets. Physical identity belongs in optional top-level truth fields and is copied to the sidecar; do not infer it from answers or image similarity.

Validate whole-sheet and physical-family exclusivity across the entire train/validation/test manifest before filtering a split. Split reassignment must preflight the proposed final assignments, including related sheets that were not named in the command.

### QA and write safety

Keep the existing contact-sheet overview and overlay, and add paginated all-crop QA with section/item/option/class captions. A 410-crop sheet produces six pages at 80 crops per page.

Keep reviewed overrides available to annotation tools. Provide explicit `automatic` and `reviewed` extraction choices; preserve the existing reviewed-compatible default. Report actual use of overrides. Refuse to mix different extraction modes for one sheet in the same provenance-tracked output without directing the operator to a separate dataset root.

Prepare and verify all replacement crop files before replacing old assets. Check image-write results; use same-volume staging and atomic JSON/CSV replacement; restore originals on caught promotion errors. Document that multi-file replacement is not a database transaction and can require recovery after process termination. No claim of crash-atomic directory/manifest promotion.

## Step 2: evaluation

### Crop classifier evaluation

Keep checkpoint SHA verification mandatory. Default reference evaluation also verifies the manifest SHA. Add explicitly labeled external-dataset evaluation for different manifests and preview splits; it cannot be used with `--expected-report`.

Report raw argmax and production-threshold metrics separately. Never reinterpret one policy's saved metrics as the other's.

Use a global weighted cross-entropy numerator divided by the sum of target weights. Preserve the old batch-mean loss as a separately named legacy metric. Reference verification of old reports compares their `loss` with the legacy metric; versioned new reports compare global loss. Prediction and confusion-matrix verification remains strict.

### Full-sheet evaluation

Expose a callable evaluator and add a production-default `automatic` mode, plus an explicitly labeled `reviewed-crops` diagnostic mode. Reviewed mode evaluates stored crops and cannot claim production capture acceptance or registration success.

Accept JPEG/JPEG-extension/PNG sources deterministically, detect ambiguous stems, support preview manifests, and validate manifest/truth completeness rather than silently collapsing duplicates. Keep truth away from recognition until predictions exist.

Automatic evaluation reports per-sheet rejections without losing the rest of the run, accepted-only accuracy with its denominator, attempted/accepted counts, rejection reasons, exact-sheet counts, item-state transitions, and condition groups. All-rejected datasets have null accuracy, not a fabricated zero or division by zero.

Keep automatic-vs-stored crop parity separate from recognition accuracy. Default parity remains strict; add explicit report-only parity for external reviewed datasets. Never claim parity for rejected/unprocessed crops.

Optional `--answer-key` evaluates the same explicit key against recognized and ideal truth-derived item decisions using the existing scoring engine. With no supplied key, report scoring evidence as unavailable. Do not invent official keys from `answer_key_id: null`.

## Step 3: reproducible training

Add a JSON-configured CLI and reusable training module using the existing BubbleCNN. Implementation defaults are a baseline experiment, not a reconstruction of the lost original recipe:

- CPU device; seed 42; 20 epochs; batch size 64; Adam learning rate 0.001; weight decay 0.
- Unweighted loss and shuffled training batches by default; optional inverse-frequency class weights computed from training samples only.
- No augmentation by default. Optional training-only rotation ±3°, translation ±2 pixels per axis, and brightness factor 0.9–1.1; white borders; no flips or geometric augmentation on validation/test.
- Save the earliest epoch achieving the lowest global validation loss; never choose epochs/thresholds on test.
- Require nonempty train/validation, all three classes in train, manifest integrity, and known physical groups by default. Legacy provenance requires an explicit override recorded as a limitation.

Write only to a new explicitly chosen run directory. Refuse existing nonempty output directories. Save resolved config, command/environment, dataset/group/content fingerprints, epoch history, selected checkpoint, and candidate metadata. Fingerprint the entire manifest's assignments but hash/read crop content only for train and validation during training; explicitly record test content as not inspected. Checkpoints must load with the existing strict loader. Candidate metadata must say `requires_validation` and must not imply production promotion.

Do not load test crops during training. No automatic threshold search or production-card generation. Smoke tests use synthetic temporary assets only.

## Step 4: selective alignment improvement

The initial deliverable is truthful diagnostics beyond coverage. Keep current fitted offsets and extracted pixels unchanged.

Add deterministic, one-to-one ring association for diagnostics around fitted centers, per-section residual percentiles, unmatched positions, and duplicate-nearest-association counts. No-ring residuals are null. Additional diagnostics flow through existing lattice reports and external evaluation.

Do not introduce arbitrary new rejection thresholds or per-photo geometry. A later coordinate-changing candidate requires a separate evidence-backed decision using the improved evaluator and an independent validation set. This scope improves diagnosis, not a claim that alignment or generalization is solved.

## Documentation

Update `obsidian/Dataset Gathering Workflow.md`, `omr/README.md`, and `omr/models/README.md` alongside affected tools. Explain sparse-compatible versus complete intake, provenance limits, six-page QA, reviewed/automatic distinction, new evaluation modes, loss versioning, training commands, and candidate-only status.

Retain the historical 25-sheet evidence as historical evidence; identify Batch 2 as intake. Do not change the SDD architecture, marking policy, permissions, or accuracy targets.

## Acceptance

- Existing override tests and sparse annotation behavior remain supported.
- No private asset, production artifact, or pre-existing user change is overwritten.
- New unit/integration tests exercise malformed truth, group leakage, failed writes, reference-loss compatibility, external evaluation, rejected sheets, and deterministic training.
- Existing checkpoint predictions and automatic crop pixels remain unchanged; old reference comparison still succeeds.
- New diagnostics are not equated with safe automatic scoring.
- Full pytest verification and documented CLI help succeed. Synthetic training outputs load successfully and do not touch production paths.
- Implementation reports explicitly distinguish tooling completion from an actual new, field-validated model.
