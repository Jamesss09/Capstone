"""Train an explicitly configured candidate; never replaces the production model."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.training import load_training_config, train_candidate


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--provenance", type=Path)
    parser.add_argument("--allow-legacy-provenance", action="store_true")
    parser.add_argument("--init-checkpoint", type=Path)
    parser.add_argument("--init-model-card", type=Path)
    args = parser.parse_args()
    result = train_candidate(
        load_training_config(args.config), args.manifest, args.output_dir,
        provenance=args.provenance, allow_legacy_provenance=args.allow_legacy_provenance,
        init_checkpoint=args.init_checkpoint, init_model_card=args.init_model_card,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
