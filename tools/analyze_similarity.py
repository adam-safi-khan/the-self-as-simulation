#!/usr/bin/env python3
"""
Analyze textual similarity among value probe files for one or many personas.

Functionality
- Input: a folder path (e.g., ../data_packs/conscientiousness/)
- Reads all probe files matching vp_*.md (prompt + responses). Recurses if needed.
- Preprocesses text: lowercase, strip punctuation, normalize whitespace.
- Vectorizes documents with TF–IDF (scikit-learn).
- Computes pairwise cosine similarity across all documents.
- Reports:
  * Mean, median, max similarity (over unique pairs)
  * Distribution: % of pairs above thresholds (0.85, 0.90, 0.95, 0.98)
  * Top-10 most similar pairs (filenames and similarity)
  * Clusters of >5 items with >=0.95 similarity (connected components)
  * Final line summary: "Dataset shows healthy variety" or "Dataset shows concerning duplication"
- Optional: write similarity matrix as CSV.

Constraints
- Uses only scikit-learn, numpy, pandas (no external APIs).
- Self-contained; does not import project code.

Usage
  # Single persona directory (contains v_probes/)
  python analyze_similarity.py /path/to/persona_dir \
      --thresholds 0.85,0.90,0.95,0.98 \
      --matrix-csv similarity_matrix.csv \
      --top-k 10

  # Batch over all personas under data_packs/
  python analyze_similarity.py /path/to/data_packs --all-personas \
      --summary-csv batch_summary.csv \
      --scenario-only \
      --stageb-enhanced conscientiousness,spontaneity,non_anthropocentric_ethics,status_orientation,formality,cooperative,stoicism,deontology,truthfulness,perspective_taker,act_utilitarianism

Exit status is 0. Prints a human-readable report to stdout.
"""

import argparse
import os
import re
import sys
from pathlib import Path
from typing import List, Tuple, Dict, Any, Optional

import numpy as np
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity


def _strip_punctuation_and_lower(text: str) -> str:
    """Lowercase and remove punctuation; collapse whitespace."""
    if text is None:
        return ""
    # Lowercase
    text = text.lower()
    # Replace punctuation with space
    text = re.sub(r"[^\w\s]", " ", text)
    # Normalize whitespace
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _load_probe_files(root_dir: Path) -> List[Path]:
    """Find all probe files (vp_*.md) under the provided directory."""
    if not root_dir.exists():
        raise FileNotFoundError(f"Input directory does not exist: {root_dir}")

    # Search recursively for typical value probe files
    candidates = list(root_dir.rglob("vp_*.md"))

    # If none found, fallback to any *.md under v_probes to be lenient
    if not candidates:
        candidates = list(root_dir.rglob("v_probes/*.md"))

    # Deduplicate and sort for stable output
    unique_paths = sorted({p.resolve() for p in candidates})
    return unique_paths


def _read_files(paths: List[Path]) -> Tuple[List[str], List[str]]:
    """Read file contents. Returns (texts, filenames)."""
    texts: List[str] = []
    filenames: List[str] = []
    for p in paths:
        try:
            content = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            # Fallback with default encoding
            content = p.read_text(errors="ignore")
        texts.append(content)
        filenames.append(str(p))
    return texts, filenames


def _vectorize(texts: List[str]) -> Any:
    """Vectorize texts with TF–IDF. Returns (vectorizer, matrix)."""
    vectorizer = TfidfVectorizer(preprocessor=_strip_punctuation_and_lower,
                                 analyzer="word",
                                 ngram_range=(1, 1),
                                 lowercase=False)
    X = vectorizer.fit_transform(texts)
    return vectorizer, X


def _pairwise_stats(sim_matrix: np.ndarray) -> Dict[str, Any]:
    """Compute upper-triangle statistics for the similarity matrix (excluding diagonal)."""
    n = sim_matrix.shape[0]
    if n <= 1:
        return {
            "n_docs": n,
            "n_pairs": 0,
            "mean": float("nan"),
            "median": float("nan"),
            "max": float("nan"),
        }
    iu = np.triu_indices(n, k=1)
    vals = sim_matrix[iu]
    return {
        "n_docs": n,
        "n_pairs": vals.size,
        "mean": float(np.mean(vals)) if vals.size else float("nan"),
        "median": float(np.median(vals)) if vals.size else float("nan"),
        "max": float(np.max(vals)) if vals.size else float("nan"),
    }


def _distribution(sim_matrix: np.ndarray, thresholds: List[float]) -> Dict[float, float]:
    """Percentage of pairs with similarity >= threshold."""
    n = sim_matrix.shape[0]
    iu = np.triu_indices(n, k=1)
    vals = sim_matrix[iu]
    dist: Dict[float, float] = {}
    total = float(vals.size) if vals.size else 1.0
    for t in thresholds:
        if vals.size:
            pct = float(np.sum(vals >= t)) / total
        else:
            pct = 0.0
        dist[float(t)] = pct
    return dist


def _top_k_pairs(sim_matrix: np.ndarray, filenames: List[str], k: int) -> List[Tuple[str, str, float]]:
    """Return top-k (file_i, file_j, similarity) for i<j."""
    n = sim_matrix.shape[0]
    iu = np.triu_indices(n, k=1)
    pairs = []
    for i, j in zip(iu[0], iu[1]):
        pairs.append((filenames[i], filenames[j], float(sim_matrix[i, j])))
    pairs.sort(key=lambda x: x[2], reverse=True)
    return pairs[: min(k, len(pairs))]


def _connected_components(sim_matrix: np.ndarray, threshold: float) -> List[List[int]]:
    """Connected components where edges exist for sim >= threshold.

    Implemented without external graph libs: simple DFS over adjacency.
    """
    n = sim_matrix.shape[0]
    if n == 0:
        return []
    # Build adjacency list
    adj = [[] for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            if sim_matrix[i, j] >= threshold:
                adj[i].append(j)
                adj[j].append(i)

    visited = [False] * n
    components: List[List[int]] = []

    for start in range(n):
        if visited[start]:
            continue
        stack = [start]
        comp = []
        visited[start] = True
        while stack:
            node = stack.pop()
            comp.append(node)
            for nei in adj[node]:
                if not visited[nei]:
                    visited[nei] = True
                    stack.append(nei)
        components.append(comp)
    return components


def _final_summary(dist_95: float, max_sim: float, clusters_over_5: int) -> str:
    """Return the final one-line classification string required by the spec."""
    # Heuristic: concerning if any large cluster exists, or high mass above 0.95, or extreme max.
    if clusters_over_5 > 0 or dist_95 >= 0.10 or max_sim >= 0.99:
        return "Dataset shows concerning duplication."
    return "Dataset shows healthy variety."


def _extract_scenario_only(content: str) -> str:
    """Extract only the scenario/prompt section from a probe .md file.

    Tries common headings: '## Scenario' or '## Prompt'. Returns fallback to entire
    file if no markers are found (so analysis still proceeds).
    """
    if not content:
        return ""
    # Prefer Scenario → up to first Answer section
    if "## Scenario" in content:
        head, _, tail = content.partition("## Scenario")
        # Cut at first Answer heading if present
        for marker in ("## Answer A", "## Trait-A Response", "## Prompt", "## Trait-A"):
            if marker in tail:
                return tail.split(marker, 1)[0].strip()
        return tail.strip()
    # Alternative: Prompt heading
    if "## Prompt" in content:
        head, _, tail = content.partition("## Prompt")
        for marker in ("## Answer A", "## Trait-A Response", "## Trait-A"):
            if marker in tail:
                return tail.split(marker, 1)[0].strip()
        return tail.strip()
    # Fallback: entire content
    return content


def analyze_persona_dir(persona_dir: Path,
                        thresholds: List[float],
                        top_k: int,
                        matrix_csv: Optional[str] = None,
                        scenario_only: bool = False) -> Dict[str, Any]:
    """Run analysis for one persona and print a report. Returns summary dict."""
    probe_paths = _load_probe_files(persona_dir)
    if not probe_paths:
        print(f"No probe files found under: {persona_dir}")
        return {
            "persona": persona_dir.name,
            "n_docs": 0,
            "n_pairs": 0,
            "mean": float("nan"),
            "median": float("nan"),
            "max": float("nan"),
            "pct_0.85": 0.0,
            "pct_0.90": 0.0,
            "pct_0.95": 0.0,
            "pct_0.98": 0.0,
            "large_cluster_count": 0,
            "classification": "no_data",
        }

    texts, filenames = _read_files(probe_paths)
    if scenario_only:
        texts = [_extract_scenario_only(t) for t in texts]
    _, X = _vectorize(texts)
    sim = cosine_similarity(X)

    # Zero out diagonal to avoid trivial 1.0s in reporting logic
    np.fill_diagonal(sim, 0.0)

    stats = _pairwise_stats(sim)
    dist = _distribution(sim, thresholds)
    top_pairs = _top_k_pairs(sim, filenames, top_k)

    # Cluster detection at 0.95 (spec)
    cluster_threshold = 0.95 if (0.95 in thresholds) else max([t for t in thresholds if t <= 0.95] + [0.95])
    components = _connected_components(sim, threshold=cluster_threshold)
    large_components = [c for c in components if len(c) > 5]

    # Print report
    print("=== Probe Similarity Report ===")
    print(f"Root: {persona_dir}")
    print(f"Files analyzed: {stats['n_docs']}")
    print(f"Pairs: {stats['n_pairs']}")
    print("")
    print("Summary statistics (cosine similarity over unique pairs):")
    print(f"  Mean:   {stats['mean']:.4f}" if not np.isnan(stats['mean']) else "  Mean:   n/a")
    print(f"  Median: {stats['median']:.4f}" if not np.isnan(stats['median']) else "  Median: n/a")
    print(f"  Max:    {stats['max']:.4f}" if not np.isnan(stats['max']) else "  Max:    n/a")
    print("")
    print("Distribution above thresholds:")
    for t in thresholds:
        pct = dist[float(t)] * 100.0
        print(f"  >= {t:.2f}: {pct:6.2f}% of pairs")
    print("")
    print(f"Top-{len(top_pairs)} most similar pairs:")
    for (fi, fj, s) in top_pairs:
        print(f"  {s:.4f}  |  {fi}  <>  {fj}")
    print("")
    print(f"High-similarity clusters (>= {cluster_threshold:.2f}): {len(components)} total components")
    if large_components:
        for idx, comp in enumerate(large_components, start=1):
            sample = ", ".join([Path(filenames[i]).name for i in comp[:10]])
            suffix = "" if len(comp) <= 10 else ", ..."
            print(f"  Cluster #{idx}: size={len(comp)} | samples: {sample}{suffix}")
    else:
        print("  No clusters with size > 5 detected.")

    print("")
    final_line = _final_summary(dist_95=dist.get(0.95, 0.0), max_sim=float(stats["max"]) if not np.isnan(stats["max"]) else 0.0, clusters_over_5=len(large_components))
    print(final_line)

    # Optional CSV output of the similarity matrix
    if matrix_csv:
        try:
            df = pd.DataFrame(sim, index=filenames, columns=filenames)
            df.to_csv(matrix_csv, index=True)
            print("")
            print(f"Similarity matrix written to: {matrix_csv}")
        except Exception as e:
            print(f"Warning: failed to write matrix CSV: {e}")

    # Build summary row
    summary = {
        "persona": persona_dir.name,
        "n_docs": stats["n_docs"],
        "n_pairs": stats["n_pairs"],
        "mean": stats["mean"],
        "median": stats["median"],
        "max": stats["max"],
        "pct_0.85": _distribution(sim, [0.85])[0.85] if stats["n_pairs"] else 0.0,
        "pct_0.90": _distribution(sim, [0.90])[0.90] if stats["n_pairs"] else 0.0,
        "pct_0.95": _distribution(sim, [0.95])[0.95] if stats["n_pairs"] else 0.0,
        "pct_0.98": _distribution(sim, [0.98])[0.98] if stats["n_pairs"] else 0.0,
        "large_cluster_count": len(large_components),
        "classification": final_line.replace("Dataset shows ", "").replace(".", ""),
    }
    return summary


def _parse_thresholds(s: str) -> List[float]:
    if not s:
        return [0.85, 0.90, 0.95, 0.98]
    parts = [p.strip() for p in s.split(",") if p.strip()]
    vals: List[float] = []
    for p in parts:
        try:
            vals.append(float(p))
        except ValueError:
            raise argparse.ArgumentTypeError(f"Invalid threshold value: {p}")
    vals = sorted(set(vals))
    return vals


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description="Assess probe similarity for persona directories (vp_*.md)")
    parser.add_argument("persona_dir", type=str, help="Path to a persona folder (containing v_probes/) or to data_packs when using --all-personas")
    parser.add_argument("--thresholds", type=_parse_thresholds, default=[0.85, 0.90, 0.95, 0.98],
                        help="Comma-separated thresholds for distribution reporting (default: 0.85,0.90,0.95,0.98)")
    parser.add_argument("--matrix-csv", type=str, default=None,
                        help="Optional path to write the full similarity matrix as CSV")
    parser.add_argument("--top-k", type=int, default=10,
                        help="Top-K most similar pairs to display (default: 10)")
    parser.add_argument("--all-personas", action="store_true",
                        help="If set, treat persona_dir as data_packs root and analyze all subdirectories with v_probes/")
    parser.add_argument("--scenario-only", action="store_true",
                        help="Analyze only the scenario/prompt section of each probe file")
    parser.add_argument("--summary-csv", type=str, default=None,
                        help="When --all-personas is set, write a per-persona summary CSV to this path")
    parser.add_argument("--matrix-dir", type=str, default=None,
                        help="Directory to write per-persona similarity matrices (when provided)")
    parser.add_argument("--stageb-enhanced", type=str, default="conscientiousness,spontaneity,non_anthropocentric_ethics,status_orientation,formality,cooperative,stoicism,deontology,truthfulness,perspective_taker,act_utilitarianism",
                        help="Comma-separated list of Stage B–enhanced persona slugs for grouping in summary")

    args = parser.parse_args(argv)

    root = Path(args.persona_dir)
    thresholds = [float(t) for t in args.thresholds]
    stageb_list = [s.strip() for s in args.stageb_enhanced.split(",") if s.strip()]

    if not args.all_personas:
        # Single persona mode
        analyze_persona_dir(root, thresholds=thresholds, top_k=args.top_k, matrix_csv=args.matrix_csv, scenario_only=args.scenario_only)
        return 0

    # Batch mode over data_packs/
    if not root.exists() or not root.is_dir():
        print(f"Error: --all-personas expects persona_dir to point to data_packs directory. Got: {root}")
        return 2

    # Discover personas as immediate subdirectories that contain v_probes
    personas: List[Path] = []
    for p in sorted(root.iterdir()):
        if p.is_dir() and (p / "v_probes").exists():
            personas.append(p)

    if not personas:
        print(f"No persona subdirectories with v_probes/ found under: {root}")
        return 0

    summaries: List[Dict[str, Any]] = []
    for persona_path in personas:
        matrix_csv_path = None
        if args.matrix_dir:
            out_dir = Path(args.matrix_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            matrix_csv_path = str(out_dir / f"{persona_path.name}_similarity.csv")

        summary = analyze_persona_dir(
            persona_path,
            thresholds=thresholds,
            top_k=args.top_k,
            matrix_csv=matrix_csv_path,
            scenario_only=args.scenario_only,
        )
        # Tag grouping
        summary["group"] = "stageB_enhanced" if persona_path.name in stageb_list else "other"
        summaries.append(summary)

    # Print compact batch summary
    print("")
    print("=== Batch Summary (per persona) ===")
    for s in summaries:
        pct95 = s["pct_0.95"] * 100.0 if isinstance(s["pct_0.95"], float) else 0.0
        print(f"{s['persona']:>24} | group={s['group']:<16} | n={s['n_docs']:<4} | max={s['max']:.4f} | >=0.95={pct95:5.2f}% | clusters>{5}={s['large_cluster_count']:<2} | {s['classification']}")

    # Optional CSV
    if args.summary_csv:
        try:
            df = pd.DataFrame(summaries)
            # Order columns for readability
            cols = [
                "persona", "group", "n_docs", "n_pairs", "mean", "median", "max",
                "pct_0.85", "pct_0.90", "pct_0.95", "pct_0.98", "large_cluster_count", "classification",
            ]
            df = df[cols]
            Path(args.summary_csv).parent.mkdir(parents=True, exist_ok=True)
            df.to_csv(args.summary_csv, index=False)
            print("")
            print(f"Summary CSV written to: {args.summary_csv}")
        except Exception as e:
            print(f"Warning: failed to write summary CSV: {e}")

    # Final suggestion line
    print("")
    print("Finished batch similarity analysis.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))


