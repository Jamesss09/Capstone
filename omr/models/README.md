# OMR model artifacts

The current checkpoints are small (about 150 KB each) and contain no applicant
images or names. They should be versioned directly with the repository together
with their JSON reports and model cards; Git LFS is not necessary at this size.

The raw answer-sheet dataset and generated crops remain ignored by Git because
they are larger and may contain personal information. Keep that dataset in a
separately access-controlled backup. A model card records the manifest SHA-256
so the exact local dataset index used for evaluation can be identified.

## Production candidate

`final_three_class/best.pt` is the current three-class candidate. Verify it from
the `omr/` directory:

```powershell
python tools/evaluate_model.py `
  --checkpoint models/final_three_class/best.pt `
  --manifest dataset/crops/_manifest.csv `
  --model-card models/final_three_class/model_card.json `
  --split test `
  --device cpu `
  --expected-report models/final_three_class/test_report.json
```

The evaluator first rejects any checkpoint or manifest whose SHA-256 differs
from the model card. Reference-report comparisons require CPU execution and must
then reproduce the saved class counts, confusion matrix, loss, accuracy,
balanced accuracy, and macro F1 before the checkpoint is used by the recognition
service.

## Production full-sheet validation

The production decision policy applies an erasure probability threshold of
`0.80`, selected on validation sheets 020–022. This addresses the raw argmax
model's known erasure false-positive rate without changing its weights. The
locked sheets 023–025 were not used to select the threshold and achieve 97.0%
exact item recognition.

The split-specific checks can be reproduced with `--split val` and
`--split test`; `--erasure-threshold` evaluates an explicit candidate without
changing the checkpoint or model card.

Validate truth-independent registration, all 410 crops, production bubble
decisions, and 100 item states across the local 25-sheet dataset:

```powershell
python tools/validate_pipeline.py `
  --split test
```

The recorded report has exact crop parity for all 10,250 crops, 99.23%
production bubble accuracy, 97.04% exact item accuracy, and 98.02% valid-answer
accuracy. These measurements use the existing scanned-sheet dataset; phone
captures still require field validation.

Omit `--split test` to check all 25 sheets. Reports print to stdout by default; use `--output NEW_REPORT.json` only for a new report path. Do not overwrite the locked `pipeline_report.json` or its model-card hash.

Production startup verifies the checkpoint, calibrated template, and packaged
reference image against the model card. The pipeline report is also hashed in
the card so the recorded full-sheet evidence cannot silently drift.

Recognize one sheet without truth labels:

```powershell
python tools/recognize_sheet.py `
  --image dataset/raw_sheets/sheet_001.jpg `
  --output recognition.json `
  --debug-overlay recognition-overlay.png
```

Add `--answer-key key.json` to validate the complete 100-item key and calculate
weighted points, percentage, correct/incorrect counts, and Passed/Failed status.

## Training reproducibility limitation

### Evaluation metric compatibility

New evaluator reports use `loss_aggregation: global_weighted_mean`: summed weighted cross-entropy divided by total target weight, independent of batch partition (up to floating-point rounding). `legacy_batch_mean_loss` retains the old batch-weighted mean solely for comparison with historical reports. Historical reference checks still verify the original loss, confusion matrix, and counts; saved reports are not rewritten.

Reference evaluation remains hash-strict. For separately collected crops, use `--dataset-role external --split preview --decision-policy both` with that collection's manifest. Checkpoint verification remains mandatory, but the report labels the different dataset and reports whether its manifest matches the reference. External reports cannot be used with `--expected-report`. Argmax and production-threshold results remain separate.

The original training script and full hyperparameter/augmentation recipe were
not preserved with these checkpoints. The network architecture, preprocessing,
checkpoint loading, and held-out evaluation are now reproducible, but retraining
an identical checkpoint is not yet guaranteed. A future training run must save
its complete configuration and command alongside the resulting model.

### Reproducible candidate training

The new baseline is an explicitly configured experiment, **not a reconstruction of the original lost training recipe**:

```powershell
python tools/train_model.py --config configs/training_baseline.json --manifest dataset/crops/_manifest.csv --output-dir models/candidates/NEW_RUN
```

For the approved single Plan A three-class candidate, use the separate
`configs/training_plan_a_one_candidate.json` and
`dataset/candidate_finetune_100/crops/_manifest.csv`. Pass both
`--init-checkpoint models/final_three_class/best.pt` and
`--init-model-card models/final_three_class/model_card.json`. The initializer
verifies the production checkpoint digest and ordered classes before writing
candidate output. The run starts with those weights and a **fresh** optimizer;
its snapshot reads training and validation crops only, never test crop pixels.
The earliest lowest validation loss selects the one saved `best.pt`.

The Plan A run remains `requires_validation`. It does not produce a server-ready
model card, select a decision threshold, change the server default, or approve
automatic scanning. The opt-in `final_shading` item rule must be evaluated
separately on identical automatic scans for both valid-final-answer rejection
and genuine-multiple-mark acceptance. A new independent physical-sheet field
gate still needs agreement before any production switch.

First adjudicate labels and assign physical-sheet families to splits. Known `physical_sheet_id` and `capture_id` provenance is required by default. `--allow-legacy-provenance` is an explicit, recorded limitation, not proof of independence. Preview intake is rejected; all training classes and complete canonical 410-crop sheets are required.

Defaults: CPU/seed 42, Adam 0.001, 20 epochs, batch 64, no balancing/augmentation. Optional inverse-frequency weights use training counts only. Optional bounded rotation/translation/brightness affects train only, never validation/test. The earliest minimum **global validation loss** selects `best.pt`.

Each new run saves resolved config, command/environment, group/content snapshot, full history, loader-compatible checkpoint, and `candidate.json` marked `requires_validation`. Test crop pixels are never read or hashed during training. Existing nonempty outputs, input-data roots, and production artifact directories are protected.

Training does not emit a production model card, calibrate thresholds, or replace `final_three_class/best.pt`. A candidate needs independent crop/full-sheet evaluation, validation-only threshold selection, and a separate approved promotion step. No field-readiness claim follows from a completed training command.

For the first argmax evaluation, explicitly pass the candidate metadata (the argument retains its historical name):

```powershell
python tools/evaluate_model.py --checkpoint models/candidates/NEW_RUN/best.pt --model-card models/candidates/NEW_RUN/candidate.json --manifest dataset/crops/_manifest.csv --split val --decision-policy argmax
```

Candidate metadata contains checkpoint/manifest provenance but no production thresholds or pipeline approval; it cannot start the production service as a production card.
