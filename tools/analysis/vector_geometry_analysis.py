#!/usr/bin/env python3
"""
Phase 1, Task 1.1.1: Vector Geometry Analysis

Computes pairwise cosine similarity matrix for best persona vectors
and generates heatmap visualization.

Output:
- figures/vector_similarity_heatmap.png
- results/vector_similarity_matrix.csv
- results/vector_geometry_summary.txt
"""

import numpy as np
import json
from pathlib import Path
import re

# Optional imports for visualization
try:
    import matplotlib.pyplot as plt
    import seaborn as sns
    HAS_PLOTTING = True
except ImportError:
    HAS_PLOTTING = False
    print("Warning: matplotlib/seaborn not available. Will generate data only.")


def parse_auc_file(filepath: Path) -> dict:
    """Parse best AUC per persona file to get persona -> (AUC, layer) mapping."""
    results = {}
    with open(filepath, 'r') as f:
        lines = f.readlines()
    
    in_data = False
    for line in lines:
        line = line.strip()
        if line.startswith('---') and 'Persona' not in line:
            in_data = True
            continue
        if in_data and '|' in line and not line.startswith('Persona'):
            parts = [p.strip() for p in line.split('|')]
            if len(parts) >= 4:
                persona = parts[0]
                try:
                    auc = float(parts[1])
                    layer = parts[2]  # e.g., "L15"
                    layer_num = int(layer.replace('L', ''))
                    results[persona] = {'auc': auc, 'layer': layer_num, 'layer_str': layer}
                except (ValueError, IndexError):
                    continue
    return results


def load_best_vectors(vectors_dir: Path, persona_info: dict) -> dict:
    """Load the best vector (at best layer) for each persona."""
    vectors = {}
    raw_dir = vectors_dir / 'raw'
    
    for persona, info in persona_info.items():
        layer = info['layer']
        # Try mean_diff variant first
        vector_file = raw_dir / f"{persona}_L{layer}_mean_diff.npy"
        if not vector_file.exists():
            vector_file = raw_dir / f"{persona}_L{layer}.npy"
        
        if vector_file.exists():
            vec = np.load(vector_file)
            # Flatten if needed
            if vec.ndim > 1:
                vec = vec.flatten()
            vectors[persona] = vec
            print(f"  Loaded {persona} (L{layer}): shape {vec.shape}")
        else:
            print(f"  Warning: Vector not found for {persona} at L{layer}")
    
    return vectors


def cosine_similarity(v1: np.ndarray, v2: np.ndarray) -> float:
    """Compute cosine similarity between two vectors."""
    norm1 = np.linalg.norm(v1)
    norm2 = np.linalg.norm(v2)
    if norm1 == 0 or norm2 == 0:
        return 0.0
    return np.dot(v1, v2) / (norm1 * norm2)


def compute_similarity_matrix(vectors: dict) -> tuple:
    """Compute pairwise cosine similarity matrix."""
    personas = sorted(vectors.keys())
    n = len(personas)
    
    matrix = np.zeros((n, n))
    for i, p1 in enumerate(personas):
        for j, p2 in enumerate(personas):
            matrix[i, j] = cosine_similarity(vectors[p1], vectors[p2])
    
    return matrix, personas


def identify_oppositions_and_orthogonal(matrix: np.ndarray, personas: list) -> dict:
    """Identify natural oppositions (near -1) and orthogonal dimensions (near 0)."""
    n = len(personas)
    oppositions = []
    orthogonal = []
    strong_positive = []
    
    for i in range(n):
        for j in range(i + 1, n):
            sim = matrix[i, j]
            if sim < -0.3:
                oppositions.append((personas[i], personas[j], sim))
            elif -0.1 < sim < 0.1:
                orthogonal.append((personas[i], personas[j], sim))
            elif sim > 0.5:
                strong_positive.append((personas[i], personas[j], sim))
    
    # Sort by strength
    oppositions.sort(key=lambda x: x[2])
    orthogonal.sort(key=lambda x: abs(x[2]))
    strong_positive.sort(key=lambda x: -x[2])
    
    return {
        'oppositions': oppositions[:10],  # Top 10 most opposed
        'orthogonal': orthogonal[:10],    # Top 10 most orthogonal
        'strong_positive': strong_positive[:10]  # Top 10 most similar
    }


def generate_heatmap(matrix: np.ndarray, personas: list, output_path: Path):
    """Generate and save heatmap visualization."""
    if not HAS_PLOTTING:
        print("Skipping heatmap generation (matplotlib not available)")
        return
    
    # Create figure with appropriate size
    fig, ax = plt.subplots(figsize=(16, 14))
    
    # Create heatmap
    sns.heatmap(
        matrix,
        xticklabels=personas,
        yticklabels=personas,
        cmap='RdBu_r',  # Red for negative, blue for positive
        center=0,
        vmin=-1,
        vmax=1,
        annot=False,  # Too many cells for annotations
        square=True,
        ax=ax,
        cbar_kws={'label': 'Cosine Similarity', 'shrink': 0.8}
    )
    
    # Rotate labels for readability
    ax.set_xticklabels(ax.get_xticklabels(), rotation=45, ha='right', fontsize=8)
    ax.set_yticklabels(ax.get_yticklabels(), rotation=0, fontsize=8)
    
    ax.set_title('Persona Vector Cosine Similarity Matrix\n(Llama-3.1-8B-Instruct, Best Layer per Persona)', 
                 fontsize=12, fontweight='bold')
    
    plt.tight_layout()
    plt.savefig(output_path, dpi=300, bbox_inches='tight')
    plt.close()
    print(f"Saved heatmap to {output_path}")


def main():
    # Setup paths
    paper_root = Path(__file__).parent.parent.parent
    vectors_dir = paper_root / 'vectors'
    output_dir = paper_root / 'analysis_results'
    figures_dir = output_dir / 'figures'
    results_dir = output_dir / 'results'
    
    # Create output directories
    figures_dir.mkdir(parents=True, exist_ok=True)
    results_dir.mkdir(parents=True, exist_ok=True)
    
    print("=" * 60)
    print("VECTOR GEOMETRY ANALYSIS")
    print("=" * 60)
    
    # Step 1: Parse AUC results to get best layer per persona
    print("\n1. Loading AUC results...")
    auc_file = vectors_dir / 'best_auc_per_persona_20250924_042729_meta_llama_Llama_3.1_8B_Instruct.txt'
    if not auc_file.exists():
        auc_file = vectors_dir / 'best_auc_per_persona.txt'
    
    persona_info = parse_auc_file(auc_file)
    print(f"   Found {len(persona_info)} personas")
    
    # Step 2: Load best vectors
    print("\n2. Loading best vectors per persona...")
    vectors = load_best_vectors(vectors_dir, persona_info)
    print(f"   Loaded {len(vectors)} vectors")
    
    if len(vectors) < 2:
        print("ERROR: Not enough vectors loaded for analysis")
        return
    
    # Step 3: Compute similarity matrix
    print("\n3. Computing cosine similarity matrix...")
    matrix, personas = compute_similarity_matrix(vectors)
    print(f"   Matrix shape: {matrix.shape}")
    
    # Step 4: Identify patterns
    print("\n4. Identifying oppositions and orthogonal dimensions...")
    patterns = identify_oppositions_and_orthogonal(matrix, personas)
    
    # Step 5: Generate outputs
    print("\n5. Generating outputs...")
    
    # Save similarity matrix as CSV
    csv_path = results_dir / 'vector_similarity_matrix.csv'
    import csv
    with open(csv_path, 'w', newline='') as f:
        writer = csv.writer(f)
        writer.writerow([''] + personas)
        for i, p in enumerate(personas):
            writer.writerow([p] + [f"{matrix[i,j]:.4f}" for j in range(len(personas))])
    print(f"   Saved matrix to {csv_path}")
    
    # Generate heatmap
    heatmap_path = figures_dir / 'vector_similarity_heatmap.png'
    generate_heatmap(matrix, personas, heatmap_path)
    
    # Save summary
    summary_path = results_dir / 'vector_geometry_summary.txt'
    with open(summary_path, 'w') as f:
        f.write("VECTOR GEOMETRY ANALYSIS SUMMARY\n")
        f.write("=" * 60 + "\n\n")
        
        f.write(f"Total personas analyzed: {len(personas)}\n")
        f.write(f"Vector dimensionality: {list(vectors.values())[0].shape[0]}\n\n")
        
        f.write("NATURAL OPPOSITIONS (cosine < -0.3):\n")
        f.write("-" * 40 + "\n")
        if patterns['oppositions']:
            for p1, p2, sim in patterns['oppositions']:
                f.write(f"  {p1} <-> {p2}: {sim:.4f}\n")
        else:
            f.write("  None found (all cosines > -0.3)\n")
        
        f.write("\nORTHOGONAL DIMENSIONS (|cosine| < 0.1):\n")
        f.write("-" * 40 + "\n")
        for p1, p2, sim in patterns['orthogonal'][:10]:
            f.write(f"  {p1} <-> {p2}: {sim:.4f}\n")
        
        f.write("\nSTRONG POSITIVE CORRELATIONS (cosine > 0.5):\n")
        f.write("-" * 40 + "\n")
        for p1, p2, sim in patterns['strong_positive'][:10]:
            f.write(f"  {p1} <-> {p2}: {sim:.4f}\n")
        
        # Statistics
        off_diag = matrix[np.triu_indices(len(personas), k=1)]
        f.write("\nSTATISTICS:\n")
        f.write("-" * 40 + "\n")
        f.write(f"  Mean off-diagonal similarity: {np.mean(off_diag):.4f}\n")
        f.write(f"  Std off-diagonal similarity: {np.std(off_diag):.4f}\n")
        f.write(f"  Min similarity: {np.min(off_diag):.4f}\n")
        f.write(f"  Max similarity: {np.max(off_diag):.4f}\n")
    
    print(f"   Saved summary to {summary_path}")
    
    # Print key findings
    print("\n" + "=" * 60)
    print("KEY FINDINGS")
    print("=" * 60)
    print(f"\nMean off-diagonal similarity: {np.mean(off_diag):.4f}")
    print(f"Range: [{np.min(off_diag):.4f}, {np.max(off_diag):.4f}]")
    
    if patterns['oppositions']:
        print("\nTop oppositions:")
        for p1, p2, sim in patterns['oppositions'][:3]:
            print(f"  {p1} <-> {p2}: {sim:.4f}")
    
    print("\nTop orthogonal pairs:")
    for p1, p2, sim in patterns['orthogonal'][:3]:
        print(f"  {p1} <-> {p2}: {sim:.4f}")


if __name__ == '__main__':
    main()
