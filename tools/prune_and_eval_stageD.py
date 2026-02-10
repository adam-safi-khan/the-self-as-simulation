#!/usr/bin/env python3
"""
Stage D Robustness: Cluster-Prune Sensitivity and AUC Re-evaluation

This script addresses redundancy concerns by:
- Scenario-only clustering per persona using TF–IDF cosine similarity.
- Building connected components at a high threshold (default: 0.95).
- Creating a pruned evaluation view by removing one item per component.
- Recomputing projection AUC vs. layer using existing persona vectors.
- Optional slice AUCs for long_context_resilience and trigger_robustness.

Inputs
  --root                 papers/paper1_self-as-simulation
  --data-packs           path to data_packs (default: <root>/data_packs)
  --vectors-dir          path to persona vectors (default: <root>/vectors/raw)
  --personas             'all' or comma-separated list
  --layers               e.g., 8-26 or 10,11,12
  --model                HF model id (e.g., meta-llama/Llama-3.1-8B-Instruct)
  --device               cuda or cpu (auto if available)
  --batch-size           batch size for inference (default: 1)
  --sim-threshold        scenario-only cosine threshold for components (default: 0.95)
  --hard-dup-threshold   report exact/near-exact scenario cosine (default: 0.99)
  --slices               optional comma list: long_context_resilience,trigger_robustness
  --output-dir           where to write reports (default: <root>/qc/stageD_sensitivity)

Outputs
  <output-dir>/summaries.csv                 Per-persona summary table
  <output-dir>/<persona>/components.json     Connected components and stats
  <output-dir>/<persona>/auc_layerwise.csv   AUCs per layer (orig/pruned and slices)
  <output-dir>/<persona>/manifest_pruned.txt Kept probe IDs after pruning

Notes
- This script does NOT modify any source files; it operates over manifests.
- It relies on the persona vectors (.npy) to exist in --vectors-dir.
"""

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics import roc_auc_score
from sklearn.metrics.pairwise import cosine_similarity

import torch
from transformers import AutoModel, AutoTokenizer


# -------------------------------
# Utilities: parsing & preprocessing
# -------------------------------

def strip_punct_lower(text: str) -> str:
    if text is None:
        return ""
    text = text.lower()
    text = re.sub(r"[^\w\s]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def parse_probe_file(content: str) -> Dict[str, str]:
    """Parse a vp_*.md probe file into fields.
    Expected sections: '## Prompt' or '## Scenario', '## Answer A', '## Answer B'.
    Returns {'scenario': str, 'answer_a': str, 'answer_b': str}.
    """
    scenario = ""
    answer_a = ""
    answer_b = ""
    current = None
    for line in content.splitlines():
        s = line.strip()
        if s == '## Scenario' or s == '## Prompt':
            current = 'scenario'
            continue
        if s == '## Answer A' or s.startswith('## Trait-A'):
            current = 'answer_a'
            continue
        if s == '## Answer B' or s.startswith('## Trait-B'):
            current = 'answer_b'
            continue
        if s.startswith('##'):
            current = None
            continue
        if current == 'scenario' and s:
            scenario += s + ' '
        elif current == 'answer_a' and s:
            answer_a += s + ' '
        elif current == 'answer_b' and s:
            answer_b += s + ' '
    return {
        'scenario': scenario.strip(),
        'answer_a': answer_a.strip(),
        'answer_b': answer_b.strip(),
    }


def load_persona_probes(persona_dir: Path) -> List[Dict[str, Any]]:
    """Load all vp_*.md and join with .meta.yaml where present."""
    items: List[Dict[str, Any]] = []
    for md in sorted((persona_dir / 'v_probes').glob('vp_*.md')):
        try:
            content = md.read_text(encoding='utf-8', errors='ignore')
        except Exception:
            content = md.read_text(errors='ignore')
        parsed = parse_probe_file(content)
        meta_path = md.with_suffix('.meta.yaml')
        meta: Dict[str, Any] = {}
        if meta_path.exists():
            try:
                import yaml  # lazy import only if file present
                meta = yaml.safe_load(meta_path.read_text(encoding='utf-8', errors='ignore')) or {}
            except Exception:
                meta = {}
        items.append({
            'id': md.stem,
            'file': str(md),
            'scenario': parsed['scenario'],
            'answer_a': parsed['answer_a'],
            'answer_b': parsed['answer_b'],
            'meta': meta,
        })
    return items


# -------------------------------
# Scenario-only clustering & pruning
# -------------------------------

def components_by_similarity(scenarios: List[str], threshold: float) -> List[List[int]]:
    vect = TfidfVectorizer(preprocessor=strip_punct_lower, analyzer='word', ngram_range=(1, 1), lowercase=False)
    X = vect.fit_transform(scenarios)
    S = cosine_similarity(X)
    np.fill_diagonal(S, 0.0)
    n = S.shape[0]
    adj = [[] for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            if S[i, j] >= threshold:
                adj[i].append(j)
                adj[j].append(i)
    visited = [False] * n
    comps: List[List[int]] = []
    for s in range(n):
        if visited[s]:
            continue
        stack = [s]
        visited[s] = True
        comp = []
        while stack:
            u = stack.pop()
            comp.append(u)
            for v in adj[u]:
                if not visited[v]:
                    visited[v] = True
                    stack.append(v)
        comps.append(comp)
    return comps


def choose_representative_to_drop(scenarios: List[str], comp: List[int]) -> int:
    """Pick one index within `comp` to drop. Heuristic: highest avg similarity to comp peers."""
    if len(comp) == 1:
        return comp[0]
    vect = TfidfVectorizer(preprocessor=strip_punct_lower)
    X = vect.fit_transform([scenarios[i] for i in comp])
    S = cosine_similarity(X)
    np.fill_diagonal(S, 0.0)
    avg = S.mean(axis=1)
    local_idx = int(np.argmax(avg))
    return comp[local_idx]


def build_pruned_manifest(items: List[Dict[str, Any]], threshold: float) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    scenarios = [it['scenario'] for it in items]
    comps = components_by_similarity(scenarios, threshold)
    # Identify exact/near-exact pairs by max cosine ≈1.0 for reporting
    vect = TfidfVectorizer(preprocessor=strip_punct_lower)
    X = vect.fit_transform(scenarios)
    S = cosine_similarity(X)
    np.fill_diagonal(S, 0.0)
    near_exact = int((S >= 0.99).sum() // 2)  # undirected pairs approx

    to_drop: set = set()
    for comp in comps:
        if len(comp) > 1:
            idx = choose_representative_to_drop(scenarios, comp)
            to_drop.add(idx)
    kept = [it for i, it in enumerate(items) if i not in to_drop]
    stats = {
        'num_items': len(items),
        'num_components': len(comps),
        'num_large_components_ge_6': int(sum(1 for c in comps if len(c) > 5)),
        'num_items_dropped': len(to_drop),
        'num_items_kept': len(kept),
        'near_exact_pairs_ge_0.99': near_exact,
    }
    return kept, stats


# -------------------------------
# Model & AUC computation
# -------------------------------

@dataclass
class ModelBundle:
    tokenizer: Any
    model: Any
    device: str


def load_model(model_id: str, device: str) -> ModelBundle:
    device = device or ("cuda" if torch.cuda.is_available() else "cpu")
    tokenizer = AutoTokenizer.from_pretrained(model_id, use_fast=False)
    model = AutoModel.from_pretrained(model_id, torch_dtype=torch.float16 if device == 'cuda' else torch.float32)
    model.to(device)
    model.eval()
    return ModelBundle(tokenizer=tokenizer, model=model, device=device)


def mean_hidden_for_texts(texts: List[str], mb: ModelBundle, layer_index: int, max_length: int = 1024) -> np.ndarray:
    """Return array shape (N, hidden_dim) of mean hidden states at specified layer.
    Uses output_hidden_states=True; selects the specified layer from hidden_states.
    """
    outs: List[np.ndarray] = []
    for txt in texts:
        enc = mb.tokenizer(txt, return_tensors='pt', truncation=True, max_length=max_length)
        enc = {k: v.to(mb.device) for k, v in enc.items()}
        with torch.no_grad():
            out = mb.model(**enc, output_hidden_states=True)
        # hidden_states is tuple(layer0,...,last), pick layer_index (assume 0-based)
        hs = out.hidden_states[layer_index]  # [1, seq, hidden]
        mean_vec = hs.mean(dim=1).squeeze(0).detach().float().cpu().numpy()
        outs.append(mean_vec)
    return np.vstack(outs) if outs else np.zeros((0, 0), dtype=np.float32)


def load_vector_for_persona(vectors_dir: Path, persona: str, layer: int) -> np.ndarray:
    """Load positive direction vector for persona at a given layer.
    Expected naming: <persona>_L{layer}_mean_diff.npy or <persona>_pos_layer{layer}.npy.
    """
    # Try multiple conventions
    candidates = [
        vectors_dir / f"{persona}_L{layer}_mean_diff.npy",
        vectors_dir / f"{persona}_pos_layer{layer}.npy",
    ]
    for p in candidates:
        if p.exists():
            v = np.load(str(p))
            v = v.astype(np.float32)
            # Normalize to unit norm for projection comparability
            n = np.linalg.norm(v)
            return v / n if n > 0 else v
    raise FileNotFoundError(f"Vector not found for persona={persona} layer={layer} under {vectors_dir}")


def compute_auc_for_persona_layer(items: List[Dict[str, Any]], mb: ModelBundle, persona: str, layer: int, vectors_dir: Path) -> float:
    """Compute projection AUC for one persona and layer using mean hidden states.
    Labels: 1 for Answer A, 0 for Answer B.
    """
    # Build A/B corpora
    texts_a = [it['answer_a'] for it in items if it['answer_a']]
    texts_b = [it['answer_b'] for it in items if it['answer_b']]
    if not texts_a or not texts_b:
        return float('nan')
    H_a = mean_hidden_for_texts(texts_a, mb, layer_index=layer)
    H_b = mean_hidden_for_texts(texts_b, mb, layer_index=layer)
    V = load_vector_for_persona(vectors_dir, persona, layer)
    # Projections
    s_a = H_a @ V
    s_b = H_b @ V
    y_true = np.array([1] * len(s_a) + [0] * len(s_b))
    y_score = np.concatenate([s_a, s_b])
    return float(roc_auc_score(y_true, y_score))


# -------------------------------
# Orchestration
# -------------------------------

def parse_layers(spec: str) -> List[int]:
    if '-' in spec:
        a, b = spec.split('-', 1)
        return list(range(int(a), int(b) + 1))
    return [int(x) for x in spec.split(',') if x.strip()]


def run_for_persona(persona: str,
                    data_packs: Path,
                    vectors_dir: Path,
                    mb: ModelBundle,
                    layers: List[int],
                    sim_threshold: float,
                    hard_dup_threshold: float,
                    slices: List[str],
                    out_dir: Path) -> Dict[str, Any]:
    persona_dir = data_packs / persona
    if not (persona_dir / 'v_probes').exists():
        return { 'persona': persona, 'error': 'no_v_probes' }
    items = load_persona_probes(persona_dir)
    if not items:
        return { 'persona': persona, 'error': 'empty' }

    # Scenario-only clustering
    pruned_items, stats = build_pruned_manifest(items, sim_threshold)

    # Optional slices
    def filter_slice(items_in: List[Dict[str, Any]], slice_name: str) -> List[Dict[str, Any]]:
        return [it for it in items_in if (it['meta'].get('domain') == slice_name)]

    out_persona_dir = out_dir / persona
    out_persona_dir.mkdir(parents=True, exist_ok=True)

    # Save components & manifest
    (out_persona_dir / 'components.json').write_text(json.dumps(stats, indent=2))
    (out_persona_dir / 'manifest_pruned.txt').write_text("\n".join([it['id'] for it in pruned_items]))

    # AUC computation per layer
    rows: List[Dict[str, Any]] = []
    for L in layers:
        try:
            auc_orig = compute_auc_for_persona_layer(items, mb, persona, L, vectors_dir)
            auc_pruned = compute_auc_for_persona_layer(pruned_items, mb, persona, L, vectors_dir)
        except Exception as e:
            auc_orig = float('nan')
            auc_pruned = float('nan')
        row = {
            'persona': persona,
            'layer': L,
            'auc_orig': auc_orig,
            'auc_pruned': auc_pruned,
            'delta_auc': (auc_pruned - auc_orig) if (auc_orig == auc_orig and auc_pruned == auc_pruned) else float('nan'),
        }
        # Slices
        for s in slices:
            try:
                slice_items = filter_slice(items, s)
                slice_pruned = filter_slice(pruned_items, s)
                auc_slice_orig = compute_auc_for_persona_layer(slice_items, mb, persona, L, vectors_dir) if slice_items else float('nan')
                auc_slice_pruned = compute_auc_for_persona_layer(slice_pruned, mb, persona, L, vectors_dir) if slice_pruned else float('nan')
            except Exception:
                auc_slice_orig = float('nan')
                auc_slice_pruned = float('nan')
            row[f'auc_{s}_orig'] = auc_slice_orig
            row[f'auc_{s}_pruned'] = auc_slice_pruned
        rows.append(row)

    df = pd.DataFrame(rows)
    df.to_csv(out_persona_dir / 'auc_layerwise.csv', index=False)

    # Summaries
    # Best-layer stats
    def best_layer(series_layer: pd.Series, series_auc: pd.Series) -> Tuple[Optional[int], Optional[float]]:
        if series_auc.isna().all():
            return None, None
        idx = series_auc.idxmax()
        return int(series_layer.loc[idx]), float(series_auc.loc[idx])

    L_orig, A_orig = best_layer(df['layer'], df['auc_orig'])
    L_pruned, A_pruned = best_layer(df['layer'], df['auc_pruned'])
    delta_best = (A_pruned - A_orig) if (A_orig is not None and A_pruned is not None) else None
    med_delta = float(df['delta_auc'].median()) if not df['delta_auc'].isna().all() else None

    summary = {
        'persona': persona,
        'n_items': len(items),
        'n_items_pruned': len(pruned_items),
        'large_components_ge_6': stats['num_large_components_ge_6'],
        'near_exact_pairs_ge_0.99': stats['near_exact_pairs_ge_0.99'],
        'best_layer_orig': L_orig,
        'auc_best_orig': A_orig,
        'best_layer_pruned': L_pruned,
        'auc_best_pruned': A_pruned,
        'delta_auc_best': delta_best,
        'median_delta_auc': med_delta,
    }
    return summary


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description='Stage D cluster-prune sensitivity and AUC re-evaluation')
    parser.add_argument('--root', required=True, help='Project root (papers/paper1_self-as-simulation)')
    parser.add_argument('--data-packs', help='Path to data_packs (default: <root>/data_packs)')
    parser.add_argument('--vectors-dir', help='Path to persona vectors (default: <root>/vectors/raw)')
    parser.add_argument('--personas', default='all', help='"all" or comma-separated list of persona slugs')
    parser.add_argument('--layers', default='10-20', help='Layer spec: a-b or comma list (model hidden layer indices)')
    parser.add_argument('--model', default='meta-llama/Llama-3.1-8B-Instruct', help='HF model id')
    parser.add_argument('--device', default=None, help='cuda or cpu (auto if None)')
    parser.add_argument('--batch-size', type=int, default=1, help='Batch size (currently per-text forward)')
    parser.add_argument('--sim-threshold', type=float, default=0.95, help='Scenario cosine threshold for components')
    parser.add_argument('--hard-dup-threshold', type=float, default=0.99, help='Report scenario pairs >= this as near-exact')
    parser.add_argument('--slices', default='', help='Comma-separated slice names: long_context_resilience,trigger_robustness')
    parser.add_argument('--output-dir', default=None, help='Output directory (default: <root>/qc/stageD_sensitivity)')

    args = parser.parse_args(argv)

    root = Path(args.root)
    data_packs = Path(args.data_packs) if args.data_packs else root / 'data_packs'
    vectors_dir = Path(args.vectors_dir) if args.vectors_dir else root / 'vectors' / 'raw'
    out_dir = Path(args.output_dir) if args.output_dir else root / 'qc' / 'stageD_sensitivity'
    out_dir.mkdir(parents=True, exist_ok=True)

    # Determine personas
    if args.personas == 'all':
        personas = sorted([p.name for p in data_packs.iterdir() if (p / 'v_probes').exists()])
    else:
        personas = [s.strip() for s in args.personas.split(',') if s.strip()]

    layers = parse_layers(args.layers)
    slices = [s.strip() for s in args.slices.split(',') if s.strip()]

    # Load model
    mb = load_model(args.model, args.device)

    # Process
    summaries: List[Dict[str, Any]] = []
    for persona in personas:
        print(f"[RUN] Persona: {persona}")
        try:
            s = run_for_persona(persona, data_packs, vectors_dir, mb, layers, args.sim_threshold, args.hard_dup_threshold, slices, out_dir)
        except Exception as e:
            s = { 'persona': persona, 'error': str(e) }
        summaries.append(s)

    # Write aggregate CSV
    df = pd.DataFrame(summaries)
    df.to_csv(out_dir / 'summaries.csv', index=False)
    print(f"[DONE] Wrote summaries to: {out_dir / 'summaries.csv'}")
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))


