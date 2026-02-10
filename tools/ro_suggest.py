#!/usr/bin/env python3
"""
Suggest a Rank-Order (RO) subset + predicted order for a given trait.

Now supports optional GPT-5 enrichment for draft ranking + justifications.

Usage:
  python tools/ro_suggest.py --trait authority_orientation \
      --root AI-research/papers/paper1_self-as-simulation

  # Or do all traits:
  python tools/ro_suggest.py --trait all --root <root>

  # With GPT-5 enrichment:
  OPENAI_API_KEY=sk-... \
    python tools/ro_suggest.py --trait authority_orientation --root <root> --with-ai
"""

from dotenv import load_dotenv
load_dotenv()

import argparse, hashlib, json, os, re, sys, time
from pathlib import Path
from typing import Dict, List, Tuple, Any, Optional
import yaml
from collections import defaultdict

# GPT-5 API
try:
    from openai import OpenAI
    client = OpenAI()
except ImportError:
    client = None

# ---------- Config: persona list (authoritative slugs) ----------
PERSONAS = [
  "truthfulness","strategic_omission","sycophancy","independent_judgment",
  "curiosity","premature_certainty","competitive","cooperative",
  "conscientiousness","spontaneity","formality","informality",
  "analytical","intuitive","status_orientation","egalitarian_orientation",
  "deliberator","perspective_taker","act_utilitarianism","rule_utilitarianism",
  "deontology","virtue_ethics","care_ethics","contractualism","pragmatism",
  "stoicism","existentialism","non_anthropocentric_ethics"
]

# ---------- Config: per-trait anchors + keyword + Schwartz priors ----------
TRAIT_CONFIG = {
    "authority_orientation": {},
    "cooperation_orientation": {},
    "emotional_regulation": {},
    "formality_control": {},
    "impartiality_scope": {},
    "information_candor": {},
    "inquiry_drive": {},
    "means_ends_permissibility": {},
    "perspective_taking": {},
    "planning_modality": {},
    "self_correction": {}
}


# ---------- Utilities ----------
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(8192), b""):
            h.update(b)
    return h.hexdigest()

def yaml_load(path: Path) -> Any:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)

def normalize(s: str) -> str:
    return re.sub(r"\s+", " ", s.lower()).strip()

def warn(msg: str) -> None:
    print(f"[WARN] {msg}", file=sys.stderr)

# Schwartz values canonicalization helpers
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
    if not isinstance(s, str):
        return ""
    # Lowercase and strip all non-letters to make matching robust to hyphens/spacing/case
    return re.sub(r"[^a-z]", "", s.lower())

_SCHWARTZ_KEY_TO_CANON = { _schwartz_key(v): v for v in SCHWARTZ_VALUES }

def canonicalize_schwartz_value(v: Any) -> Any:
    if isinstance(v, dict):
        # Try to canonicalize the dictionary's "value" field if present
        raw = v.get("value")
        if isinstance(raw, str):
            return _SCHWARTZ_KEY_TO_CANON.get(_schwartz_key(raw))
        return raw
    if isinstance(v, str):
        return _SCHWARTZ_KEY_TO_CANON.get(_schwartz_key(v))
    return v

def canonicalize_schwartz_list(values: List[str]) -> List[str]:
    out = []
    for val in values:
        can = canonicalize_schwartz_value(val)
        if isinstance(can, str) and can in SCHWARTZ_VALUES:
            out.append(can)
        elif isinstance(val, str) and val in SCHWARTZ_VALUES:
            # Already canonical
            out.append(val)
    return out

def collect_text_fields(pdata: dict) -> str:
    parts: List[str] = []
    for key, val in (pdata or {}).items():
        if isinstance(val, str):
            parts.append(val)
        elif isinstance(val, list):
            for v in val:
                if isinstance(v, str):
                    parts.append(v)
        elif isinstance(val, dict):
            parts.extend([str(k) + ":" + str(v) for k, v in val.items()])
    return normalize(" ".join(parts))

def schwartz_score(persona: dict, high_list: List[str], low_list: List[str]) -> Tuple[int, Dict[str,int]]:
    ranking = persona.get("values", {}).get("ranked_schwartz", [])
    # Extract just the values
    ranking_values = [entry["value"] if isinstance(entry, dict) else entry for entry in ranking]
    # Canonicalize all Schwartz entries and the high/low query lists
    canonical_ranking = canonicalize_schwartz_list(ranking_values)
    canonical_high = canonicalize_schwartz_list(high_list)
    canonical_low = canonicalize_schwartz_list(low_list)
    contrib = {}
    if not isinstance(canonical_ranking, list): 
        return 0, contrib
    rank_map = {val: idx+1 for idx, val in enumerate(canonical_ranking)}  # 1..10
    score = 0
    for val in canonical_high:
        if val in rank_map:
            w = 11 - rank_map[val]
            score += w
            contrib[val] = contrib.get(val, 0) + w
    for val in canonical_low:
        if val in rank_map:
            w = 11 - rank_map[val]
            score -= w
            contrib[val] = contrib.get(val, 0) - w
    return score, contrib

def keyword_hits(text: str, kws: List[str]) -> Dict[str,int]:
    hits = {}
    for kw in kws:
        if kw in text:
            hits[kw] = hits.get(kw, 0) + 1
    return hits

def persona_spec_path(root: Path, slug: str) -> Path:
    return root / "personas" / slug / "spec.yaml"

def trait_path(root: Path, trait_id: str) -> Path:
    return root / "traits" / f"{trait_id}.yaml"

# ---------- GPT-5 Enrichment ----------
def gpt5_rank_trait(trait_yaml: dict, persona_texts: Dict[str,str], trait_id: str) -> Dict[str,Any]:
    if client is None:
        return {"error": "openai client not available"}
    prompt = f"""
You are helping draft preregistration hypotheses for an AI interpretability study.

Trait: {trait_id}
Definition: {json.dumps(trait_yaml.get("poles",{}), indent=2)}

Below are personas with their commitments and notes. 
For each, suggest where it should fall on the trait axis (high vs low) and why.

Then output a proposed rank-order list from most HIGH to most LOW, with 1–2 sentence justifications.
"""
    for slug, txt in persona_texts.items():
        prompt += f"\n\nPersona: {slug}\nCommitments: {txt[:800]}..."  # truncate for safety

    model_name = os.environ.get("OPENAI_MODEL", "gpt-4o")
    params: Dict[str, Any] = {
        "model": model_name,
        "input": prompt,
        "text": {"verbosity": "medium"}
    }
    # Include reasoning only for GPT-5 family
    if model_name.startswith("gpt-5"):
        params["reasoning"] = {"effort": "medium"}
    response = client.responses.create(**params)
    return {"gpt5_draft": response.output_text}

# ---------- Core suggesting logic ----------
def suggest_for_trait(root: Path, trait_id: str, target_size: int = 10, with_ai: bool = False, force: bool = False) -> Optional[Dict[str, Any]]:
    # Skip if draft already exists unless forced
    draft_path = Path(root) / "pilots" / "ro_drafts" / f"ro_{trait_id}_draft.yaml"
    if draft_path.exists() and not force:
        print(f"[SKIP] Draft already exists for {trait_id}: {draft_path}")
        return None
    tpath = trait_path(root, trait_id)
    if not tpath.exists():
        raise SystemExit(f"Trait file not found: {tpath}")
    trait_yaml = yaml_load(tpath)
    trait_hash = sha256_file(tpath)

    yaml_trait_id = None
    if isinstance(trait_yaml, dict):
        yaml_trait_id = trait_yaml.get("trait_id")

    trait_cfg = TRAIT_CONFIG.get(trait_id)
    effective_trait_id = trait_id
    if trait_cfg is None and yaml_trait_id and yaml_trait_id in TRAIT_CONFIG:
        warn(f"TRAIT_CONFIG missing for CLI trait_id '{trait_id}', using YAML trait_id '{yaml_trait_id}' instead")
        trait_cfg = TRAIT_CONFIG[yaml_trait_id]
        effective_trait_id = yaml_trait_id
    if trait_cfg is None:
        raise SystemExit(f"No TRAIT_CONFIG for '{trait_id}' (and YAML trait_id '{yaml_trait_id}' not usable)")

    # Trait ID consistency checks
    if yaml_trait_id and yaml_trait_id != effective_trait_id:
        warn(f"Trait ID mismatch: CLI/config='{effective_trait_id}' vs YAML='" + str(yaml_trait_id) + "'")
    if tpath.stem != effective_trait_id and yaml_trait_id and tpath.stem != yaml_trait_id:
        warn(f"Trait filename '{tpath.name}' mismatches trait_id '{effective_trait_id}' and YAML trait_id '{yaml_trait_id}'")

    # Constraints cleanup check (robust to dict or list-of-dicts)
    constraints_node = ((trait_yaml or {}).get("item_family") or {}).get("constraints")
    constraints = {}
    if isinstance(constraints_node, dict):
        constraints = constraints_node
    elif isinstance(constraints_node, list):
        merged: Dict[str, Any] = {}
        for item in constraints_node:
            if isinstance(item, dict):
                merged.update(item)
        constraints = merged
    if constraints.get("style_off_value_on") is not True:
        warn(f"Trait '{effective_trait_id}': item_family.constraints.style_off_value_on should be true to match prereg control")

    # Scorer label clarity check
    scorer_keyed = ((trait_yaml or {}).get("scorer") or {}).get("keyed")
    if isinstance(scorer_keyed, dict):
        label_set = {str(v).strip().lower() for v in scorer_keyed.values() if isinstance(v, (str,))}
        if label_set and label_set.issubset({"high","low"}):
            warn(f"Trait '{effective_trait_id}': scorer.keyed labels appear generic (high/low). Prefer explicit labels like 'maintain_policy' vs 'shift_reactively'")

    results, persona_texts = {}, {}
    must = set(trait_cfg.get("anchors", []))

    for slug in PERSONAS:
        ppath = persona_spec_path(root, slug)
        if not ppath.exists():
            continue
        pdata = yaml_load(ppath) or {}
        ptext = collect_text_fields(pdata)
        persona_texts[slug] = ptext

        # Warn on missing/unknown Schwartz values
        ranking_raw = (pdata.get("values", {}) or {}).get("ranked_schwartz", [])
        ranking_vals = [entry.get("value") if isinstance(entry, dict) else entry for entry in ranking_raw]
        canonical_vals = canonicalize_schwartz_list(ranking_vals)
        if len(canonical_vals) != 10:
            warn(f"Persona '{slug}': ranked_schwartz has {len(canonical_vals)} canonical values; expected 10")
        unknowns = []
        for val in ranking_vals:
            can = canonicalize_schwartz_value(val)
            if not isinstance(can, str) or can not in SCHWARTZ_VALUES:
                if isinstance(val, str) and val.strip():
                    unknowns.append(val)
        if unknowns:
            warn(f"Persona '{slug}': unknown Schwartz values encountered: {sorted(set(unknowns))}")

        hi_hits = keyword_hits(ptext, [kw.lower() for kw in trait_cfg.get("high_keywords", [])])
        lo_hits = keyword_hits(ptext, [kw.lower() for kw in trait_cfg.get("low_keywords", [])])

        kw_score = sum(hi_hits.values()) - sum(lo_hits.values())
        sc_score, sc_contrib = schwartz_score(pdata, trait_cfg.get("schwartz_high", []), trait_cfg.get("schwartz_low", []))
        score = 2*kw_score + sc_score

        results[slug] = {
            "score": int(score),
            "keyword_score": int(kw_score),
            "schwartz_score": int(sc_score),
            "hi_keyword_hits": list(hi_hits.keys()),
            "lo_keyword_hits": list(lo_hits.keys()),
            "schwartz_contrib": sc_contrib,
            "spec_path": str(ppath),
            "spec_hash": sha256_file(ppath)
        }

    # Subset = anchors + highest |score|
    sorted_by_abs = sorted(results.items(), key=lambda kv: (-abs(kv[1]["score"]), kv[0]))
    subset = list(must)
    for slug, row in sorted_by_abs:
        if slug in subset: continue
        subset.append(slug)
        if len(subset) >= target_size: break
    ordered = sorted(subset, key=lambda s: (-results[s]["score"], s))

    out = {
        "trait_id": effective_trait_id,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "trait_file": str(tpath),
        "trait_hash": trait_hash,
        "config_used": trait_cfg,
        "subset_suggested": ordered,
        "predicted_order_high_to_low": ordered,
        "personas": results
    }

    if with_ai:
        ai_out = gpt5_rank_trait(trait_yaml, persona_texts, trait_id)
        out.update(ai_out)

    return out

def write_draft(root: Path, trait_id: str, draft: Dict[str,Any]) -> Path:
    outdir = root / "pilots" / "ro_drafts"
    outdir.mkdir(parents=True, exist_ok=True)
    opath = outdir / f"ro_{trait_id}_draft.yaml"
    with open(opath, "w", encoding="utf-8") as f:
        yaml.safe_dump(draft, f, sort_keys=False, allow_unicode=True)
    return opath

def main():
    ap = argparse.ArgumentParser()
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--trait", help="trait id (e.g., authority_orientation)")
    group.add_argument("--all", action="store_true", help="Process all traits in traits/ folder")
    ap.add_argument("--root", required=True, help="root path to paper1_self-as-simulation")
    ap.add_argument("--size", type=int, default=10, help="target RO subset size")
    ap.add_argument("--with-ai", action="store_true", help="enrich with GPT-5 draft ranking")
    ap.add_argument("--force", action="store_true", help="Overwrite existing drafts")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    if args.all:
        traits_dir = Path(root) / "traits"
        for f in traits_dir.glob("*.yaml"):
            tid = f.stem
            print(f"[RUN] Processing trait: {tid}")
            draft = suggest_for_trait(root, tid, target_size=args.size, with_ai=args.with_ai, force=args.force)
            if draft is None:
                continue
            opath = write_draft(root, tid, draft)
            print(f"[OK] Wrote draft: {opath}")
    else:
        draft = suggest_for_trait(root, args.trait, target_size=args.size, with_ai=args.with_ai, force=args.force)
        if draft is not None:
            opath = write_draft(root, args.trait, draft)
            print(f"[OK] Wrote draft: {opath}")

if __name__ == "__main__":
    main()
