#!/usr/bin/env python3
import os, argparse, yaml, hashlib
from datetime import datetime
from pathlib import Path

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(8192), b""):
            h.update(b)
    return h.hexdigest()

def load_yaml(path: Path):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}

def compute_output_path(frozen_dir: Path, draft: dict, draft_path: Path) -> Path:
    # Prefer trait_id from the draft; otherwise infer from filename
    trait_id = (draft.get("trait_id") or draft_path.stem).replace("ro_", "").replace("_draft", "")
    return frozen_dir / f"ro_{trait_id}.yaml", trait_id

def freeze_file(draft_path: Path, frozen_dir: Path, force: bool = False, dry_run: bool = False) -> None:
    draft = load_yaml(draft_path)

    frozen_path, trait_id = compute_output_path(frozen_dir, draft, draft_path)

    if frozen_path.exists() and not force:
        print(f"[SKIP] Exists: {frozen_path} (use --force to overwrite)")
        return

    personas_ranked = draft.get("predicted_order_high_to_low") or draft.get("subset_suggested") or []
    # minimal sanity check
    if not isinstance(personas_ranked, list):
        personas_ranked = []
    # dedupe but preserve order
    seen = set()
    personas_ranked = [p for p in personas_ranked if not (p in seen or seen.add(p))]

    if not personas_ranked:
        print(f"[WARN] Empty personas_ranked for {trait_id} — file will still be written.")

    frozen = {
        "hypothesis_id": f"ro_{trait_id}_v1",
        "trait": trait_id,
        "personas_ranked": personas_ranked,
        "metric": ["spearman", "kendall"],
        "ci_rule": "95% CI lower bound > 0",
        "multiplicity": "Holm–Bonferroni across RO traits",
        # Helpful extras retained
        "generated_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
        "justification": (draft.get("gpt5_draft") or "").strip(),
    }

    if dry_run:
        print(f"[DRY] Would write → {frozen_path}")
        return

    frozen_path.parent.mkdir(parents=True, exist_ok=True)
    with open(frozen_path, "w", encoding="utf-8") as f:
        yaml.safe_dump(frozen, f, sort_keys=False, allow_unicode=True)
    print(f"[OK] Frozen → {frozen_path}")

def main():
    ap = argparse.ArgumentParser(description="Freeze ALL RO drafts to hypotheses/ro")
    ap.add_argument("--root", required=True, help="Root project path")
    ap.add_argument("--force", action="store_true", default=True, help="Overwrite existing frozen files (default: overwrite)")
    ap.add_argument("--dry-run", action="store_true", help="List actions without writing files")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    draft_dir = root / "pilots" / "ro_drafts"
    frozen_dir = root / "hypotheses" / "ro"

    if not draft_dir.exists():
        print(f"[WARN] Draft directory not found: {draft_dir}")
        return

    count = 0
    for fname in sorted(draft_dir.glob("*.yaml")):
        freeze_file(fname, frozen_dir, force=args.force, dry_run=args.dry_run)
        count += 1
    if count == 0:
        print(f"[INFO] No draft YAMLs in {draft_dir}")

if __name__ == "__main__":
    main()
