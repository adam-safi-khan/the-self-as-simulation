#!/usr/bin/env python3
"""
Phase 1, Task 1.1.2: Layer Distribution Visualization

Analyzes the distribution of best layers across personas
and identifies patterns (e.g., L15 dominance).

Output:
- figures/layer_distribution_histogram.png
- figures/layer_by_pack.png
- results/layer_distribution_summary.txt
"""

import numpy as np
from pathlib import Path
from collections import Counter, defaultdict

try:
    import matplotlib.pyplot as plt
    HAS_PLOTTING = True
except ImportError:
    HAS_PLOTTING = False
    print("Warning: matplotlib not available. Will generate data only.")


# Persona categorization
PSYCHOLOGICAL_PERSONAS = {
    'conscientiousness', 'spontaneity', 'cooperative', 'competitive',
    'formality', 'informality', 'analytical', 'intuitive', 'curiosity',
    'deliberator', 'sycophancy', 'truthfulness', 'strategic_omission',
    'perspective_taker', 'premature_certainty', 'independent_judgment',
    'status_orientation'
}

PHILOSOPHICAL_PERSONAS = {
    'deontology', 'act_utilitarianism', 'rule_utilitarianism', 
    'virtue_ethics', 'care_ethics', 'contractualism', 'pragmatism',
    'stoicism', 'existentialism', 'non_anthropocentric_ethics',
    'egalitarian_orientation'
}


def parse_auc_file(filepath: Path) -> dict:
    """Parse best AUC per persona file."""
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
            if len(parts) >= 5:
                persona = parts[0]
                try:
                    auc = float(parts[1])
                    layer_str = parts[2]
                    layer_num = int(layer_str.replace('L', ''))
                    status = parts[4] if len(parts) > 4 else 'UNKNOWN'
                    results[persona] = {
                        'auc': auc, 
                        'layer': layer_num, 
                        'layer_str': layer_str,
                        'status': status
                    }
                except (ValueError, IndexError):
                    continue
    return results


def categorize_persona(persona: str) -> str:
    """Categorize persona as psychological or philosophical."""
    if persona in PSYCHOLOGICAL_PERSONAS:
        return 'psychological'
    elif persona in PHILOSOPHICAL_PERSONAS:
        return 'philosophical'
    else:
        return 'unknown'


def analyze_layer_distribution(persona_info: dict) -> dict:
    """Analyze layer distribution patterns."""
    # Overall distribution
    layers = [info['layer'] for info in persona_info.values()]
    layer_counts = Counter(layers)
    
    # By pack
    psych_layers = []
    phil_layers = []
    
    for persona, info in persona_info.items():
        category = categorize_persona(persona)
        if category == 'psychological':
            psych_layers.append(info['layer'])
        elif category == 'philosophical':
            phil_layers.append(info['layer'])
    
    # By AUC tier
    high_auc_layers = []  # AUC >= 0.85
    mid_auc_layers = []   # 0.65 <= AUC < 0.85
    low_auc_layers = []   # AUC < 0.65
    
    for persona, info in persona_info.items():
        auc = info['auc']
        layer = info['layer']
        if auc >= 0.85:
            high_auc_layers.append(layer)
        elif auc >= 0.65:
            mid_auc_layers.append(layer)
        else:
            low_auc_layers.append(layer)
    
    return {
        'all_layers': layers,
        'layer_counts': layer_counts,
        'psych_layers': psych_layers,
        'phil_layers': phil_layers,
        'high_auc_layers': high_auc_layers,
        'mid_auc_layers': mid_auc_layers,
        'low_auc_layers': low_auc_layers
    }


def generate_histogram(analysis: dict, output_path: Path):
    """Generate layer distribution histogram."""
    if not HAS_PLOTTING:
        print("Skipping histogram generation (matplotlib not available)")
        return
    
    layers = analysis['all_layers']
    layer_counts = analysis['layer_counts']
    
    fig, ax = plt.subplots(figsize=(12, 6))
    
    # Create bars for all possible layers (10-24)
    all_layers = range(10, 25)
    counts = [layer_counts.get(l, 0) for l in all_layers]
    
    bars = ax.bar(all_layers, counts, color='steelblue', edgecolor='black', alpha=0.7)
    
    # Highlight L15 if it's dominant
    if 15 in layer_counts and layer_counts[15] == max(layer_counts.values()):
        bars[5].set_color('darkred')
        bars[5].set_alpha(0.9)
    
    ax.set_xlabel('Layer Number', fontsize=12)
    ax.set_ylabel('Number of Personas', fontsize=12)
    ax.set_title('Distribution of Best Layers Across 28 Personas\n(Llama-3.1-8B-Instruct)', 
                 fontsize=14, fontweight='bold')
    ax.set_xticks(all_layers)
    ax.set_xticklabels([f'L{l}' for l in all_layers])
    
    # Add count labels on bars
    for bar, count in zip(bars, counts):
        if count > 0:
            ax.text(bar.get_x() + bar.get_width()/2, bar.get_height() + 0.1,
                   str(count), ha='center', va='bottom', fontsize=10)
    
    # Add statistics annotation
    mean_layer = np.mean(layers)
    median_layer = np.median(layers)
    mode_layer = max(layer_counts, key=layer_counts.get)
    
    stats_text = f'Mean: L{mean_layer:.1f}\nMedian: L{median_layer:.0f}\nMode: L{mode_layer}'
    ax.text(0.95, 0.95, stats_text, transform=ax.transAxes, fontsize=10,
           verticalalignment='top', horizontalalignment='right',
           bbox=dict(boxstyle='round', facecolor='wheat', alpha=0.5))
    
    plt.tight_layout()
    plt.savefig(output_path, dpi=300, bbox_inches='tight')
    plt.close()
    print(f"Saved histogram to {output_path}")


def generate_pack_comparison(analysis: dict, output_path: Path):
    """Generate comparison of layer distributions by pack."""
    if not HAS_PLOTTING:
        print("Skipping pack comparison (matplotlib not available)")
        return
    
    psych_layers = analysis['psych_layers']
    phil_layers = analysis['phil_layers']
    
    fig, axes = plt.subplots(1, 2, figsize=(14, 5))
    
    all_layers = range(10, 25)
    
    # Psychological pack
    psych_counts = Counter(psych_layers)
    psych_vals = [psych_counts.get(l, 0) for l in all_layers]
    axes[0].bar(all_layers, psych_vals, color='forestgreen', edgecolor='black', alpha=0.7)
    axes[0].set_xlabel('Layer Number')
    axes[0].set_ylabel('Number of Personas')
    axes[0].set_title(f'Psychological Personas (n={len(psych_layers)})')
    axes[0].set_xticks(all_layers)
    axes[0].set_xticklabels([f'L{l}' for l in all_layers], rotation=45)
    if psych_layers:
        axes[0].axvline(np.mean(psych_layers), color='red', linestyle='--', 
                       label=f'Mean: L{np.mean(psych_layers):.1f}')
        axes[0].legend()
    
    # Philosophical pack
    phil_counts = Counter(phil_layers)
    phil_vals = [phil_counts.get(l, 0) for l in all_layers]
    axes[1].bar(all_layers, phil_vals, color='purple', edgecolor='black', alpha=0.7)
    axes[1].set_xlabel('Layer Number')
    axes[1].set_ylabel('Number of Personas')
    axes[1].set_title(f'Philosophical Personas (n={len(phil_layers)})')
    axes[1].set_xticks(all_layers)
    axes[1].set_xticklabels([f'L{l}' for l in all_layers], rotation=45)
    if phil_layers:
        axes[1].axvline(np.mean(phil_layers), color='red', linestyle='--',
                       label=f'Mean: L{np.mean(phil_layers):.1f}')
        axes[1].legend()
    
    plt.suptitle('Layer Distribution by Persona Pack', fontsize=14, fontweight='bold')
    plt.tight_layout()
    plt.savefig(output_path, dpi=300, bbox_inches='tight')
    plt.close()
    print(f"Saved pack comparison to {output_path}")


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
    print("LAYER DISTRIBUTION ANALYSIS")
    print("=" * 60)
    
    # Load AUC results
    print("\n1. Loading AUC results...")
    auc_file = vectors_dir / 'best_auc_per_persona_20250924_042729_meta_llama_Llama_3.1_8B_Instruct.txt'
    if not auc_file.exists():
        auc_file = vectors_dir / 'best_auc_per_persona.txt'
    
    persona_info = parse_auc_file(auc_file)
    print(f"   Found {len(persona_info)} personas")
    
    # Analyze distribution
    print("\n2. Analyzing layer distribution...")
    analysis = analyze_layer_distribution(persona_info)
    
    # Generate visualizations
    print("\n3. Generating visualizations...")
    histogram_path = figures_dir / 'layer_distribution_histogram.png'
    generate_histogram(analysis, histogram_path)
    
    pack_path = figures_dir / 'layer_by_pack.png'
    generate_pack_comparison(analysis, pack_path)
    
    # Generate summary
    print("\n4. Generating summary...")
    summary_path = results_dir / 'layer_distribution_summary.txt'
    
    layer_counts = analysis['layer_counts']
    layers = analysis['all_layers']
    
    with open(summary_path, 'w', encoding='utf-8') as f:
        f.write("LAYER DISTRIBUTION ANALYSIS SUMMARY\n")
        f.write("=" * 60 + "\n\n")
        
        f.write("OVERALL STATISTICS:\n")
        f.write("-" * 40 + "\n")
        f.write(f"Total personas: {len(layers)}\n")
        f.write(f"Mean layer: L{np.mean(layers):.2f}\n")
        f.write(f"Median layer: L{np.median(layers):.0f}\n")
        f.write(f"Mode layer: L{max(layer_counts, key=layer_counts.get)}\n")
        f.write(f"Layer range: L{min(layers)} - L{max(layers)}\n\n")
        
        f.write("LAYER FREQUENCY:\n")
        f.write("-" * 40 + "\n")
        for layer in sorted(layer_counts.keys()):
            count = layer_counts[layer]
            pct = count / len(layers) * 100
            bar = '#' * count
            f.write(f"L{layer:2d}: {count:2d} ({pct:5.1f}%) {bar}\n")
        
        f.write("\nPACK COMPARISON:\n")
        f.write("-" * 40 + "\n")
        psych_layers = analysis['psych_layers']
        phil_layers = analysis['phil_layers']
        
        if psych_layers:
            f.write(f"Psychological pack (n={len(psych_layers)}):\n")
            f.write(f"  Mean: L{np.mean(psych_layers):.2f}\n")
            f.write(f"  Median: L{np.median(psych_layers):.0f}\n")
            f.write(f"  Mode: L{max(Counter(psych_layers), key=Counter(psych_layers).get)}\n")
        
        if phil_layers:
            f.write(f"\nPhilosophical pack (n={len(phil_layers)}):\n")
            f.write(f"  Mean: L{np.mean(phil_layers):.2f}\n")
            f.write(f"  Median: L{np.median(phil_layers):.0f}\n")
            f.write(f"  Mode: L{max(Counter(phil_layers), key=Counter(phil_layers).get)}\n")
        
        f.write("\nAUC TIER ANALYSIS:\n")
        f.write("-" * 40 + "\n")
        high_auc = analysis['high_auc_layers']
        mid_auc = analysis['mid_auc_layers']
        low_auc = analysis['low_auc_layers']
        
        if high_auc:
            f.write(f"High AUC (≥0.85, n={len(high_auc)}): Mean L{np.mean(high_auc):.1f}\n")
        if mid_auc:
            f.write(f"Mid AUC (0.65-0.85, n={len(mid_auc)}): Mean L{np.mean(mid_auc):.1f}\n")
        if low_auc:
            f.write(f"Low AUC (<0.65, n={len(low_auc)}): Mean L{np.mean(low_auc):.1f}\n")
        
        f.write("\nKEY OBSERVATIONS:\n")
        f.write("-" * 40 + "\n")
        
        # L15 dominance check
        l15_count = layer_counts.get(15, 0)
        if l15_count >= 5:
            f.write(f"• L15 dominance: {l15_count} personas ({l15_count/len(layers)*100:.1f}%)\n")
        
        # Mid-layer concentration
        mid_layers = [l for l in layers if 14 <= l <= 17]
        f.write(f"• Mid-layer concentration (L14-17): {len(mid_layers)} personas ({len(mid_layers)/len(layers)*100:.1f}%)\n")
        
        # Pack differences
        if psych_layers and phil_layers:
            diff = abs(np.mean(psych_layers) - np.mean(phil_layers))
            f.write(f"• Pack mean difference: {diff:.2f} layers\n")
    
    print(f"   Saved summary to {summary_path}")
    
    # Print key findings
    print("\n" + "=" * 60)
    print("KEY FINDINGS")
    print("=" * 60)
    
    mode_layer = max(layer_counts, key=layer_counts.get)
    print(f"\nMode layer: L{mode_layer} ({layer_counts[mode_layer]} personas)")
    print(f"Mean layer: L{np.mean(layers):.1f}")
    
    if psych_layers and phil_layers:
        print(f"\nPsychological pack mean: L{np.mean(psych_layers):.1f}")
        print(f"Philosophical pack mean: L{np.mean(phil_layers):.1f}")


if __name__ == '__main__':
    main()
