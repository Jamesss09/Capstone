# Code Nexus OMR service

The service converts one TMC answer-sheet image into 410 bubble predictions and
100 item decisions. It can also validate a complete answer key and calculate a
weighted percentage, correct/incorrect counts, and Passed/Failed status.

```text
JPEG/PNG capture
  -> SIFT registration (quadrilateral fallback)
  -> printed-ring lattice refinement
  -> 410 calibrated 44x44 crops
  -> BubbleCNN probabilities and production thresholds
  -> 100 answered / blank / invalid item states
  -> optional answer-key scoring
```

The PyTorch checkpoint runs on this server. The Android application should
capture and upload the sheet through Laravel; it should not bundle `best.pt`.

## Run locally

From `omr/`:

```powershell
python -m pip install -r requirements.txt
uvicorn app:app --host 0.0.0.0 --port 5005
```

Dependencies are pinned to the model-card-tested CPU environment. The Docker
image installs PyTorch from the official CPU wheel index so production builds
do not download unused CUDA libraries.

### Development and production models

`OMR_MODEL` selects the recognition pipeline at process startup. Development
Compose defaults to `binary_improved`. Production Compose pins `final_three_class`,
which is also the standalone Python default. `binary_improved` uses
`models/binary_improved/{best.pt,model_card.json}` and verifies the template
and reference against its parent `final_three_class/model_card.json`.
Keep both folders available. Unset custom `OMR_CHECKPOINT`, `OMR_MODEL_CARD`
and `OMR_ERASURE_THRESHOLD` when switching profiles.

From the repository root, with Docker Desktop running, use PowerShell:

```powershell
docker compose up -d --no-deps --force-recreate --wait omr
Invoke-RestMethod http://localhost:5005/health
```

Confirm `model_loaded` is true, `model_id` is `binary_improved`, and
`erasure_detection_enabled` is false. Use the
normal mobile scan flow against the **development** Laravel backend with a
fresh upload. Existing scores are not recomputed. For local Uvicorn, set
`$env:OMR_MODEL = "binary_improved"` before launching. To switch development
Compose back, set `$env:OMR_MODEL = "final_three_class"` and repeat the
`docker compose up` command above. Remove the override to restore the default.

The candidate counts `P(shaded) >= 0.5` as a mark. It has no erasure class:
`erasure_policy` and `erasure_threshold` are null in the report. A fully
erased mark may still be counted. After global registration and coverage
checks pass, failed sections can be retried by tracking neighboring printed
rows. `lattice.tracked_sections` lists those sections. The same alignment
limits apply after recovery; a failed retry requires recapture (HTTP 422).
Use this profile for evaluation only. It cannot implement the SDD/SRS
requirement to invalidate and persist explicitly detected erasures. A zero
erasure count with detection disabled does not mean the sheet had no erasures.
Laravel stores the detection capability in `recognition_metadata.model`
for new scans. Production keeps the three-class detector and invalidation rule.

Development serializes binary scans within each service process to limit
peak memory. It also rejects an apparent extra row of printed rings outside
a fitted section: a one-row shift can pass the usual residual checks.

**Phase 8 development replay (Docker, two clients):** 7 of 11 existing
validation photos were scored. Sheets 027, 065, 070 and 091 required
recapture. On accepted sheets, excluding one ambiguous item and counting
reviewed visible remnants as marks, shaded recall was 703/711 (98.87%),
precision 703/714 (98.46%), and exact item recognition 683/699 (97.71%).
Two visible-remnant items and one multiple were incorrectly accepted.
Independent recalculation agreed with all 700 item scores and all seven
weighted totals and pass/fail decisions given the recognized answers.
These results depend on registration in this runtime and exclude rejected
scans. They are not independent production validation.

Useful endpoints:

- `GET /health`
- `GET /sheet-config`
- `POST /recognize`
- Interactive API documentation: `GET /docs`

`POST /recognize` is multipart form data:

| Field | Required | Description |
| --- | --- | --- |
| `file` | yes | JPEG/PNG answer sheet, maximum 10 MB / 40 megapixels |
| `answer_key` | no | JSON text containing `passing_score` and all 100 key items |
| `answer_key_id` | no | Optional consistency check/response metadata; cannot replace `answer_key` |

Each key item uses `section`, `item_number`, `correct_answer`, and optional
`points`. A key must contain every canonical item exactly once. Unknown
sections, duplicate/missing items, and options outside the section range are
rejected with HTTP 422.
The serialized key is capped at 1 MB.

Without a key, the response status is `recognized`. With a valid key it is
`scored` and includes `scoring`. Both forms include registration and lattice
diagnostics, warnings, model/artifact hashes, thresholds, timings, all 100 item
decisions, and per-bubble probabilities. Poor lattice alignment is rejected
instead of returning an unsafe score.

## CLI and validation

```powershell
python tools/recognize_sheet.py `
  --image dataset/raw_sheets/sheet_001.jpg `
  --output recognition.json `
  --debug-overlay recognition-overlay.png

python tools/validate_pipeline.py `
  --split test
```

Add `--answer-key key.json` to the first command for scoring. The second command
uses truth only after recognition and verifies byte-for-byte crop parity against
the ignored local dataset.
Omit `--split test` for the full local dataset. Reports print by default; `--output` requires a new report path and never replaces historical evidence.
Use `--split val` or `--split test` for split-specific evidence, and
`--erasure-threshold` only when evaluating an explicit threshold candidate.

The recorded 25-sheet validation has exact parity for all 10,250 crops, 99.23%
production bubble accuracy, 97.04% exact item accuracy, and 98.02% valid-answer
accuracy. The locked three-sheet test split achieves 97.0% exact item accuracy.
Additional real phone captures under varied devices, angles, and lighting remain
required before broad field deployment.

## Configuration

### Dataset preview QA

`tools/crop_bubbles.py preview` writes one complete, scrollable `_contact_sheet_<sheet_id>.png` containing all 410 crops, grouped under Shaded, Empty, and Erasure / Smudge headers with counts. Each group retains extraction order, with section/item/option and class captions. Inspect the entire image at a readable zoom alongside `_overlay_<sheet_id>.png`. Optional `--contact-sheet-pages` also writes six 80-crop pages in extraction order; pagination is off by default. Older sampled contact sheets must be regenerated for complete single-image QA.

Contact sheets are encoded before replacement, using a temporary sibling file that inherits the destination folder's permissions. Call `contact_sheet()` with the final preview path; do not move a completed PNG from an external temporary directory, which can retain restrictive Windows permissions.

### Development evaluation modes

`tools/validate_pipeline.py` defaults to automatic image-only production extraction and strict stored-crop parity. It now reports attempted/accepted/rejected sheets, rejection reasons, accepted-only denominators, exact sheets, item-state errors, and capture-condition groups. An all-rejected batch has null accuracy. Missing identity/conditions remain explicit warnings/unknown groups.

Every selected manifest sheet must have a source image. A missing source fails full evaluation rather than silently shrinking the batch. Explicit `--limit N` permits intentional subset diagnostics; `source_coverage` lists expected, discovered, missing, and selected sheet IDs and whether source coverage is complete. This is separate from capture acceptance.

For external intake use `--sheets PATH --manifest PATH --split preview --parity-policy report`. Reviewed stored crops can instead be tested with `--extraction-mode reviewed-crops`; this is a **classifier diagnostic**, not automatic alignment or capture-acceptance evidence. Manual geometry never enters automatic recognition. Optional `--answer-key key.json` measures score error and pass/fail flips; absent a complete supplied key, scoring evidence is unavailable.

Reports are printed unless `--output NEW_PATH` is explicitly supplied; existing reports/artifacts are not replaced. Direct service evaluation does not exercise API ingestion limits or mobile upload behavior.

### Alignment diagnostics

Lattice reports now include `alignment_residuals`: unique one-to-one ring matches, unmatched positions, duplicate nearest associations, and p50/p95/max fitted-center distances in pixels, overall and per section. No detected matches means null residuals. The existing detected rings are reused; offsets and crop pixels are unchanged.

These are **diagnostic measurements**, not calibrated acceptance thresholds. High coverage or low residuals alone do not prove accurate recognition. No per-photo coordinates, new rejection gates, or truth-side overrides were added to production.

Artifact hashes and production thresholds are versioned in the model card.
Runtime paths and execution settings can be overridden for deployment:

- `OMR_CHECKPOINT`
- `OMR_MODEL_CARD`
- `OMR_TEMPLATE`
- `OMR_REFERENCE`
- `OMR_DEVICE` (default `cpu`)
- `OMR_BATCH_SIZE` (default `128`)
- `OMR_LOW_CONFIDENCE_THRESHOLD`
- `OMR_ERASURE_THRESHOLD`

The service refuses to start recognition if the checkpoint, template, or
reference image differs from the SHA-256 values recorded in the model card.
