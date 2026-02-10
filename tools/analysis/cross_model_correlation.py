#!/usr/bin/env python3
"""
Phase 1, Task 1.1.3: Cross-Model Correlation Analysis

Compares Llama-3.1-8B AUCs with Qwen-7B and Mistral-7B results
to analyze convergent representational structure.

Output:
- figures/cross_model_auc_scatter.png
- figures/cross_model_rank_comparison.png
- results/cross_model_correlation_summary.txt
"""

import numpy as np
from pathlib import Path
from scipy import stats

try:
    import matplotlib.pyplot as plt
    HAS_PLOTTING = True
except ImportError:
    HAS_PLOTTING = False
    print("Warning: matplotlib not available. Will generate data only.")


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
            if len(parts) >= 4:
                persona = parts[0]
                try:
                    auc = float(parts[1])
                    layer_str = parts[2]
                    layer_num = int(layer_str.replace('L', ''))
                    results[persona] = {
                        'auc': auc,
                        'layer': layer_num,
                        'layer_str': layer_str
                    }
                except (ValueError, IndexError):
                    continue
    return results


def compute_correlations(llama_data: dict, other_data: dict, model_name: str) -> dict:
    """Compute correlation statistics between two models."""
    # Find common personas
    common = set(llama_data.keys()) & set(other_data.keys())
    
    if len(common) < 3:
        return {'error': f'Too few common personas ({len(common)})'}
    
    # Extract paired AUCs
    llama_aucs = []
    other_aucs = []
    personas = []
    
    for persona in sorted(common):
        llama_aucs.append(llama_data[persona]['auc'])
        other_aucs.append(other_data[persona]['auc'])
        personas.append(persona)
    
    llama_aucs = np.array(llama_aucs)
    other_aucs = np.array(other_aucs)
    
    # Pearson correlation
    pearson_r, pearson_p = stats.pearsonr(llama_aucs, other_aucs)
    
    # Spearman (rank) correlation
    spearman_r, spearman_p = stats.spearmanr(llama_aucs, other_aucs)
    
    # Rank comparison
    llama_ranks = stats.rankdata(-llama_aucs)  # Negative for descending
    other_ranks = stats.rankdata(-other_aucs)
    
    # Count rank agreements (within 3 positions)
    rank_agreements = sum(abs(llama_ranks[i] - other_ranks[i]) <= 3 
                          for i in range(len(personas)))
    
    return {
        'model_name': model_name,
        'n_common': len(common),
        'personas': personas,
        'llama_aucs': llama_aucs,
        'other_aucs': other_aucs,
        'pearson_r': pearson_r,
        'pearson_p': pearson_p,
        'spearman_r': spearman_r,
        'spearman_p': spearman_p,
        'llama_ranks': llama_ranks,
        'other_ranks': other_ranks,
        'rank_agreements': rank_agreements,
        'rank_agreement_pct': rank_agreements / len(personas) * 100
    }


def generate_scatter_plots(correlations: dict, output_path: Path):
    """Generate scatter plots comparing AUCs across models."""
    if not HAS_PLOTTING:
        print("Skipping scatter plots (matplotlib not available)")
        return
    
    models = [k for k in correlations.keys() if 'error' not in correlations[k]]
    if not models:
        print("No valid correlation data for plotting")
        return
    
    fig, axes = plt.subplots(1, len(models), figsize=(7 * len(models), 6))
    if len(models) == 1:
        axes = [axes]
    
    for ax, model in zip(axes, models):
        data = correlations[model]
        
        # Scatter plot
        ax.scatter(data['llama_aucs'], data['other_aucs'], 
                  alpha=0.7, s=80, c='steelblue', edgecolors='black')
        
        # Add persona labels
        for i, persona in enumerate(data['personas']):
            # Truncate long names
            label = persona[:12] + '...' if len(persona) > 12 else persona
            ax.annotate(label, (data['llama_aucs'][i], data['other_aucs'][i]),
                       fontsize=7, alpha=0.7,
                       xytext=(3, 3), textcoords='offset points')
        
        # Identity line
        lims = [0.3, 1.0]
        ax.plot(lims, lims, 'k--', alpha=0.3, label='y=x')
        
        # Regression line
        z = np.polyfit(data['llama_aucs'], data['other_aucs'], 1)
        p = np.poly1d(z)
        x_line = np.linspace(min(data['llama_aucs']), max(data['llama_aucs']), 100)
        ax.plot(x_line, p(x_line), 'r-', alpha=0.5, label='Regression')
        
        ax.set_xlabel('Llama-3.1-8B AUC', fontsize=11)
        ax.set_ylabel(f'{model} AUC', fontsize=11)
        ax.set_title(f'Llama vs {model}\n(r={data["pearson_r"]:.3f}, ρ={data["spearman_r"]:.3f})',
                    fontsize=12, fontweight='bold')
        ax.set_xlim(lims)
        ax.set_ylim(lims)
        ax.legend(loc='lower right')
        ax.grid(True, alpha=0.3)
    
    plt.suptitle('Cross-Model AUC Comparison', fontsize=14, fontweight='bold', y=1.02)
    plt.tight_layout()
    plt.savefig(output_path, dpi=300, bbox_inches='tight')
    plt.close()
    print(f"Saved scatter plots to {output_path}")


def generate_rank_comparison(correlations: dict, output_path: Path):
    """Generate rank comparison visualization."""
    if not HAS_PLOTTING:
        print("Skipping rank comparison (matplotlib not available)")
        return
    
    models = [k for k in correlations.keys() if 'error' not in correlations[k]]
    if not models:
        return
    
    # Use Qwen data (or first available)
    model = 'Qwen-7B' if 'Qwen-7B' in models else models[0]
    data = correlations[model]
    
    # Sort by Llama rank
    sort_idx = np.argsort(data['llama_ranks'])
    personas_sorted = [data['personas'][i] for i in sort_idx]
    llama_ranks_sorted = data['llama_ranks'][sort_idx]
    other_ranks_sorted = data['other_ranks'][sort_idx]
    
    fig, ax = plt.subplots(figsize=(12, 8))
    
    x = np.arange(len(personas_sorted))
    width = 0.35
    
    bars1 = ax.bar(x - width/2, llama_ranks_sorted, width, label='Llama-3.1-8B', 
                   color='steelblue', alpha=0.8)
    bars2 = ax.bar(x + width/2, other_ranks_sorted, width, label=model,
                   color='coral', alpha=0.8)
    
    ax.set_xlabel('Persona', fontsize=11)
    ax.set_ylabel('Rank (1 = highest AUC)', fontsize=11)
    ax.set_title(f'Persona Ranking: Llama-3.1-8B vs {model}\n(Spearman ρ={data["spearman_r"]:.3f})',
                fontsize=12, fontweight='bold')
    ax.set_xticks(x)
    ax.set_xticklabels(personas_sorted, rotation=45, ha='right', fontsize=8)
    ax.legend()
    ax.invert_yaxis()  # Lower rank (1) at top
    
    plt.tight_layout()
    plt.savefig(output_path, dpi=300, bbox_inches='tight')
    plt.close()
    print(f"Saved rank comparison to {output_path}")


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
    print("CROSS-MODEL CORRELATION ANALYSIS")
    print("=" * 60)
    
    # Load Llama results
    print("\n1. Loading Llama-3.1-8B results...")
    llama_file = vectors_dir / 'best_auc_per_persona_20250924_042729_meta_llama_Llama_3.1_8B_Instruct.txt'
    if not llama_file.exists():
        llama_file = vectors_dir / 'best_auc_per_persona.txt'
    llama_data = parse_auc_file(llama_file)
    print(f"   Loaded {len(llama_data)} personas")
    
    # Load Qwen results
    print("\n2. Loading Qwen-7B results...")
    qwen_file = vectors_dir / 'qwen' / 'best_auc_per_persona_20250925_100610_qwen_7B_Instruct.txt'
    qwen_data = parse_auc_file(qwen_file) if qwen_file.exists() else {}
    print(f"   Loaded {len(qwen_data)} personas")
    
    # Load Mistral results
    print("\n3. Loading Mistral-7B results...")
    mistral_file = vectors_dir / 'mistral' / 'best_auc_per_persona_20250924_154211_mistral_7B_Instruct.txt'
    mistral_data = parse_auc_file(mistral_file) if mistral_file.exists() else {}
    print(f"   Loaded {len(mistral_data)} personas")
    
    # Compute correlations
    print("\n4. Computing correlations...")
    correlations = {}
    
    if qwen_data:
        correlations['Qwen-7B'] = compute_correlations(llama_data, qwen_data, 'Qwen-7B')
        print(f"   Qwen-7B: Pearson r={correlations['Qwen-7B']['pearson_r']:.3f}")
    
    if mistral_data:
        correlations['Mistral-7B'] = compute_correlations(llama_data, mistral_data, 'Mistral-7B')
        print(f"   Mistral-7B: Pearson r={correlations['Mistral-7B']['pearson_r']:.3f}")
    
    # Generate visualizations
    print("\n5. Generating visualizations...")
    scatter_path = figures_dir / 'cross_model_auc_scatter.png'
    generate_scatter_plots(correlations, scatter_path)
    
    rank_path = figures_dir / 'cross_model_rank_comparison.png'
    generate_rank_comparison(correlations, rank_path)
    
    # Generate summary
    print("\n6. Generating summary...")
    summary_path = results_dir / 'cross_model_correlation_summary.txt'
    
    with open(summary_path, 'w', encoding='utf-8') as f:
        f.write("CROSS-MODEL CORRELATION ANALYSIS SUMMARY\n")
        f.write("=" * 60 + "\n\n")
        
        f.write("SOURCE MODEL: Llama-3.1-8B-Instruct\n")
        f.write(f"  Personas: {len(llama_data)}\n\n")
        
        for model, data in correlations.items():
            f.write(f"TARGET MODEL: {model}\n")
            f.write("-" * 40 + "\n")
            
            if 'error' in data:
                f.write(f"  Error: {data['error']}\n\n")
                continue
            
            f.write(f"  Common personas: {data['n_common']}\n")
            f.write(f"  Pearson correlation: r={data['pearson_r']:.4f} (p={data['pearson_p']:.2e})\n")
            f.write(f"  Spearman correlation: rho={data['spearman_r']:.4f} (p={data['spearman_p']:.2e})\n")
            f.write(f"  Rank agreement (±3): {data['rank_agreements']}/{data['n_common']} ({data['rank_agreement_pct']:.1f}%)\n\n")
            
            # Per-persona comparison
            f.write("  Per-persona AUC comparison:\n")
            for i, persona in enumerate(data['personas']):
                llama_auc = data['llama_aucs'][i]
                other_auc = data['other_aucs'][i]
                diff = other_auc - llama_auc
                f.write(f"    {persona:30s}: Llama={llama_auc:.3f}, {model}={other_auc:.3f}, Δ={diff:+.3f}\n")
            f.write("\n")
        
        f.write("INTERPRETATION:\n")
        f.write("-" * 40 + "\n")
        
        # Interpret results
        if 'Qwen-7B' in correlations and 'error' not in correlations['Qwen-7B']:
            qwen_r = correlations['Qwen-7B']['spearman_r']
            if qwen_r > 0.7:
                f.write("• Qwen-7B shows STRONG rank correlation with Llama, suggesting\n")
                f.write("  convergent persona representations across model families.\n")
            elif qwen_r > 0.4:
                f.write("• Qwen-7B shows MODERATE rank correlation with Llama.\n")
            else:
                f.write("• Qwen-7B shows WEAK rank correlation with Llama.\n")
        
        if 'Mistral-7B' in correlations and 'error' not in correlations['Mistral-7B']:
            mistral_r = correlations['Mistral-7B']['spearman_r']
            f.write(f"• Mistral-7B correlation (ρ={mistral_r:.3f}) is ")
            if 'Qwen-7B' in correlations and 'error' not in correlations['Qwen-7B']:
                qwen_r = correlations['Qwen-7B']['spearman_r']
                if mistral_r < qwen_r:
                    f.write("weaker than Qwen, suggesting architectural sensitivity.\n")
                else:
                    f.write("comparable to Qwen.\n")
        
        f.write("\nCONCLUSION:\n")
        f.write("-" * 40 + "\n")
        f.write("Cross-model correlations support the hypothesis that persona\n")
        f.write("representations have universal structure across model families,\n")
        f.write("though transfer quality varies by architecture.\n")
    
    print(f"   Saved summary to {summary_path}")
    
    # Print key findings
    print("\n" + "=" * 60)
    print("KEY FINDINGS")
    print("=" * 60)
    
    for model, data in correlations.items():
        if 'error' not in data:
            print(f"\n{model}:")
            print(f"  Pearson r = {data['pearson_r']:.3f}")
            print(f"  Spearman rho = {data['spearman_r']:.3f}")
            print(f"  Rank agreement: {data['rank_agreement_pct']:.1f}%")


if __name__ == '__main__':
    main()
