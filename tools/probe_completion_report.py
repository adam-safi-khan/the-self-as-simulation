#!/usr/bin/env python3
"""
Persona Probe Completion Report Generator

Analyzes completion status of persona probes across all personas in data_packs.
Reports completion percentages by persona, probe type, and overall.
"""

import os
import sys
from pathlib import Path
from collections import defaultdict
import argparse


def analyze_probe_completion(data_packs_dir: Path) -> dict:
    """
    Analyze completion status of persona probes.
    
    Args:
        data_packs_dir: Path to data_packs directory
        
    Returns:
        Dictionary with completion statistics
    """
    results = {
        'personas': {},
        'probe_types': defaultdict(lambda: {'completed': 0, 'total': 0}),
        'overall': {'completed': 0, 'total': 0}
    }
    
    # Expected probe types and target count per type
    probe_types = ['style_on_single', 'style_off_single', 'style_on_multi', 'style_off_multi']
    target_per_type = 30
    
    # Scan each persona directory
    for persona_dir in data_packs_dir.iterdir():
        if not persona_dir.is_dir():
            continue
            
        persona_name = persona_dir.name
        persona_stats = {
            'probe_types': {},
            'total_completed': 0,
            'total_expected': len(probe_types) * target_per_type,
            'completion_percentage': 0.0
        }
        
        # Check p_probes directory
        p_probes_dir = persona_dir / 'p_probes'
        if not p_probes_dir.exists():
            # No p_probes directory - all zeros
            for probe_type in probe_types:
                persona_stats['probe_types'][probe_type] = {
                    'count': 0,
                    'expected': target_per_type,
                    'percentage': 0.0
                }
                results['probe_types'][probe_type]['total'] += target_per_type
        else:
            # Count probes in each type directory
            for probe_type in probe_types:
                probe_type_dir = p_probes_dir / probe_type
                
                if probe_type_dir.exists():
                    # Count .md files (actual probes)
                    md_files = list(probe_type_dir.glob('*.md'))
                    count = len(md_files)
                else:
                    count = 0
                
                persona_stats['probe_types'][probe_type] = {
                    'count': count,
                    'expected': target_per_type,
                    'percentage': (count / target_per_type) * 100
                }
                
                persona_stats['total_completed'] += count
                results['probe_types'][probe_type]['completed'] += count
                results['probe_types'][probe_type]['total'] += target_per_type
        
        # Calculate persona completion percentage
        persona_stats['completion_percentage'] = (
            persona_stats['total_completed'] / persona_stats['total_expected']
        ) * 100
        
        results['personas'][persona_name] = persona_stats
        results['overall']['completed'] += persona_stats['total_completed']
        results['overall']['total'] += persona_stats['total_expected']
    
    # Calculate overall completion percentage
    if results['overall']['total'] > 0:
        results['overall']['completion_percentage'] = (
            results['overall']['completed'] / results['overall']['total']
        ) * 100
    else:
        results['overall']['completion_percentage'] = 0.0
    
    # Calculate probe type completion percentages
    for probe_type in results['probe_types']:
        if results['probe_types'][probe_type]['total'] > 0:
            results['probe_types'][probe_type]['completion_percentage'] = (
                results['probe_types'][probe_type]['completed'] / 
                results['probe_types'][probe_type]['total']
            ) * 100
        else:
            results['probe_types'][probe_type]['completion_percentage'] = 0.0
    
    return results


def print_completion_report(results: dict):
    """Print formatted completion report."""
    
    print("=" * 80)
    print("PERSONA PROBE COMPLETION REPORT")
    print("=" * 80)
    
    # Overall statistics
    print(f"\nOVERALL COMPLETION:")
    print(f"  Total Probes: {results['overall']['completed']:,} / {results['overall']['total']:,}")
    print(f"  Completion: {results['overall']['completion_percentage']:.1f}%")
    
    # Probe type statistics
    print(f"\nCOMPLETION BY PROBE TYPE:")
    probe_types = ['style_on_single', 'style_off_single', 'style_on_multi', 'style_off_multi']
    for probe_type in probe_types:
        stats = results['probe_types'][probe_type]
        print(f"  {probe_type:15}: {stats['completed']:3} / {stats['total']:3} ({stats['completion_percentage']:5.1f}%)")
    
    # Persona statistics
    print(f"\nCOMPLETION BY PERSONA:")
    print(f"{'Persona':<25} {'Total':<12} {'Completion':<12} {'Details'}")
    print("-" * 80)
    
    # Sort personas by completion percentage (descending)
    sorted_personas = sorted(
        results['personas'].items(), 
        key=lambda x: x[1]['completion_percentage'], 
        reverse=True
    )
    
    for persona_name, stats in sorted_personas:
        total_str = f"{stats['total_completed']}/{stats['total_expected']}"
        completion_str = f"{stats['completion_percentage']:.1f}%"
        
        # Build details string showing each probe type
        details = []
        for probe_type in probe_types:
            count = stats['probe_types'][probe_type]['count']
            expected = stats['probe_types'][probe_type]['expected']
            details.append(f"{count}/{expected}")
        details_str = " | ".join(details)
        
        print(f"{persona_name:<25} {total_str:<12} {completion_str:<12} {details_str}")
    
    # Summary statistics
    print(f"\nSUMMARY:")
    completed_personas = sum(1 for p in results['personas'].values() if p['completion_percentage'] == 100.0)
    total_personas = len(results['personas'])
    print(f"  Fully Complete Personas: {completed_personas} / {total_personas}")
    
    partial_personas = sum(1 for p in results['personas'].values() if 0 < p['completion_percentage'] < 100.0)
    print(f"  Partially Complete Personas: {partial_personas} / {total_personas}")
    
    empty_personas = sum(1 for p in results['personas'].values() if p['completion_percentage'] == 0.0)
    print(f"  Empty Personas: {empty_personas} / {total_personas}")


def main():
    """Main function."""
    parser = argparse.ArgumentParser(description='Generate persona probe completion report')
    parser.add_argument('--data-packs-dir', 
                       default='../data_packs',
                       help='Path to data_packs directory (default: ../data_packs)')
    parser.add_argument('--output', 
                       help='Output file path (default: print to stdout)')
    
    args = parser.parse_args()
    
    # Resolve data_packs directory path
    script_dir = Path(__file__).parent
    data_packs_dir = script_dir / args.data_packs_dir
    
    if not data_packs_dir.exists():
        print(f"Error: Data packs directory not found: {data_packs_dir}")
        sys.exit(1)
    
    print(f"Analyzing persona probes in: {data_packs_dir.absolute()}")
    
    # Analyze completion
    results = analyze_probe_completion(data_packs_dir)
    
    # Output results
    if args.output:
        # Redirect output to file
        with open(args.output, 'w') as f:
            import contextlib
            with contextlib.redirect_stdout(f):
                print_completion_report(results)
        print(f"Report saved to: {args.output}")
    else:
        print_completion_report(results)


if __name__ == "__main__":
    main()
