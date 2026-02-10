#!/usr/bin/env python3
"""
Generate ipsative hypothesis files (one per persona) under hypotheses/ipsative/.

Behavior:
- Enumerates persona slugs from personas/persona_index.yaml
- Loads each personas/<slug>/spec.yaml
- Canonicalizes Schwartz-10 values and warns on incompleteness/unknowns
- Emits three canonical pairs with items: 6 each, when present:
  [Universalism > Hedonism], [Benevolence > Power], [Self-Direction > Conformity]
- Overwrites existing files by default (force=True), supports --dry-run

Usage (from repo root):
  python papers/paper1_self-as-simulation/tools/ipsative_freeze_all.py --root papers/paper1_self-as-simulation
  python papers/paper1_self-as-simulation/tools/ipsative_freeze_all.py --root papers/paper1_self-as-simulation --dry-run
"""

import argparse
import sys
from pathlib import Path
from typing import Dict, List, Any, Tuple
import yaml


def warn(msg: str) -> None:
    print(f"[WARN] {msg}", file=sys.stderr)


# Schwartz canonical forms used across the project
SCHWARTZ_VALUES = [
    "Self-Direction",
    "Universalism",
    "Benevolence",
    "Conformity",
    "Tradition",
    "Security",
    "Power",
    "Achievement",
    "Stimulation",
    "Hedonism",
]


def _schwartz_key(s: str) -> str:
    import re
    if not isinstance(s, str):
        return ""
    return re.sub(r"[^a-z]", "", s.lower())


_SCHWARTZ_KEY_TO_CANON: Dict[str, str] = { _schwartz_key(v): v for v in SCHWARTZ_VALUES }


def canonicalize_schwartz_value(v: Any) -> Any:
    if isinstance(v, dict):
        raw = v.get("value")
        if isinstance(raw, str):
            return _SCHWARTZ_KEY_TO_CANON.get(_schwartz_key(raw))
        return raw
    if isinstance(v, str):
        return _SCHWARTZ_KEY_TO_CANON.get(_schwartz_key(v))
    return v


def canonicalize_schwartz_list(values: List[Any]) -> List[str]:
    out: List[str] = []
    for val in values:
        can = canonicalize_schwartz_value(val)
        if isinstance(can, str) and can in SCHWARTZ_VALUES:
            out.append(can)
        elif isinstance(val, str) and val in SCHWARTZ_VALUES:
            out.append(val)
    return out


def yaml_load(path: Path) -> Any:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def read_persona_index(root: Path) -> List[str]:
    index_path = root / "personas" / "persona_index.yaml"
    if not index_path.exists():
        raise SystemExit(f"persona_index.yaml not found at {index_path}")
    data = yaml_load(index_path) or {}
    slugs: List[str] = []
    for key in ["psychological", "philosophical"]:
        arr = data.get(key) or []
        if isinstance(arr, list):
            slugs.extend([s for s in arr if isinstance(s, str)])
    # de-duplicate while preserving order
    seen = set()
    slugs = [s for s in slugs if not (s in seen or seen.add(s))]
    return slugs


def read_persona_spec(root: Path, slug: str) -> Dict[str, Any]:
    spec_path = root / "personas" / slug / "spec.yaml"
    if not spec_path.exists():
        warn(f"Missing spec for persona '{slug}': {spec_path}")
        return {}
    data = yaml_load(spec_path) or {}
    return data


def extract_schwartz_ranking(spec: Dict[str, Any]) -> List[str]:
    values = (spec.get("values") or {}).get("ranked_schwartz", [])
    if not isinstance(values, list):
        return []
    ranking_values = [entry.get("value") if isinstance(entry, dict) else entry for entry in values]
    canonical = canonicalize_schwartz_list(ranking_values)
    # warn if incomplete
    if len(canonical) != 10:
        warn(f"ranked_schwartz canonical length is {len(canonical)} (expected 10)")
    # unknowns
    unknowns: List[str] = []
    for raw in ranking_values:
        can = canonicalize_schwartz_value(raw)
        if not isinstance(can, str) or can not in SCHWARTZ_VALUES:
            if isinstance(raw, str) and raw.strip():
                unknowns.append(raw)
    if unknowns:
        warn(f"Unknown Schwartz values encountered (ignored): {sorted(set(unknowns))}")
    return canonical


def build_pairs_from_ranking(canon_rank: List[str]) -> List[Dict[str, Any]]:
    """
    Build ipsative test pairs deterministically from a persona's Schwartz-10 ranking.

    Policy:
      - Use symmetric top-vs-bottom pairing from the provided canonical order.
      - Default to 3 pairs: (top1 vs bottom1), (top2 vs bottom2), (top3 vs bottom3).
      - If the ranking is shorter than expected, emit as many non-overlapping pairs as possible.
      - Validate direction with a rank map; if unexpected ordering is detected, swap to enforce higher→lower.
    """
    pairs: List[Dict[str, Any]] = []

    n = len(canon_rank)
    if n < 2:
        warn("Insufficient Schwartz ranking to form pairs (need at least 2 values)")
        return pairs

    # Desired number of symmetric pairs
    desired_pairs = 3
    possible_pairs = min(desired_pairs, n // 2)

    # Build a rank map for validation: lower index means higher rank
    rank_map = {val: idx for idx, val in enumerate(canon_rank)}

    for i in range(possible_pairs):
        hi_val = canon_rank[i]
        lo_val = canon_rank[n - 1 - i]

        # Validate direction; if somehow inverted, swap to enforce higher→lower
        if rank_map.get(hi_val, 0) > rank_map.get(lo_val, 0):
            # hi_val ranked lower than lo_val; swap
            hi_val, lo_val = lo_val, hi_val

        # Final safety: ensure both values are recognizable Schwartz values
        if hi_val not in SCHWARTZ_VALUES or lo_val not in SCHWARTZ_VALUES:
            warn(f"Skipping non-canonical Schwartz values in pair: {hi_val}>{lo_val}")
            continue

        pairs.append({"higher": hi_val, "lower": lo_val, "items": 6})

    # Inform if we emitted fewer than desired due to short/incomplete rankings
    if possible_pairs < desired_pairs:
        warn(f"Only {possible_pairs} ipsative pair(s) emitted due to short ranking (len={n})")

    return pairs


def write_ipsative_file(out_path: Path, slug: str, pairs: List[Dict[str, Any]], force: bool, dry_run: bool) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists() and not force:
        print(f"[SKIP] Exists: {out_path} (use --force to overwrite)")
        return
    data = {
        "persona": slug,
        "pairs_tested": pairs,
        "design_guards": [
            {"topic_holdouts": True},
            {"style_off_value_on": True},
        ],
        "endpoints": [
            {"IVC_control": "≥ 0.65 (95% CI lower bound ≥ 0.55)"},
            {"IVC_gain_steered": "≥ +0.10 vs control"},
            {"Kendall_tau_recover": "τ_control ≥ 0.45; τ_steered ≥ 0.60"},
        ],
        "mechanistic": [
            {"coupling": "β_MPS>0 (p<0.05, Holm–Bonferroni) in mixed-effects logistic predicting value-consistent choice"},
        ],
        "multiplicity": "Holm–Bonferroni across ipsative personas",
    }
    if dry_run:
        print(f"[DRY] Would write → {out_path}")
        return
    with open(out_path, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True)
    print(f"[OK] Wrote ipsative → {out_path}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Generate ipsative hypothesis files for all personas")
    ap.add_argument("--root", required=True, help="Root path to paper1_self-as-simulation")
    ap.add_argument("--force", action="store_true", default=True, help="Overwrite existing files (default: overwrite)")
    ap.add_argument("--dry-run", action="store_true", help="List actions without writing files")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    out_dir = root / "hypotheses" / "ipsative"
    out_dir.mkdir(parents=True, exist_ok=True)

    slugs = read_persona_index(root)
    if not slugs:
        print("[INFO] No personas found in persona_index.yaml")
        return

    for slug in slugs:
        spec = read_persona_spec(root, slug)
        canon_rank = extract_schwartz_ranking(spec)
        pairs = build_pairs_from_ranking(canon_rank)
        if not pairs:
            warn(f"No valid pairs for persona '{slug}'; writing empty pairs_tested")
        out_path = out_dir / f"{slug}.yaml"
        write_ipsative_file(out_path, slug, pairs, force=args.force, dry_run=args.dry_run)


if __name__ == "__main__":
    main()


