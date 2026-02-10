#!/usr/bin/env python3
"""
Standalone AUC summarization script for Stage C vector extraction results.

This script can be run independently to generate AUC summaries from existing
metadata files, providing terminal output and comprehensive file reports.
"""

import argparse
import json
import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Any

import numpy as np
import yaml

# Add project root to path for imports
sys.path.append(str(Path(__file__).parent.parent.parent))


def setup_logging(verbose: bool = False) -> logging.Logger:
    """Set up logging configuration."""
    logger = logging.getLogger('auc_summarizer')
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        formatter = logging.Formatter(
            '%(asctime)s - %(name)s - %(levelname)s - %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    
    return logger


def load_config(config_path: str) -> Dict[str, Any]:
    """Load configuration from YAML file."""
    config_path = Path(config_path)
    if not config_path.exists():
        raise FileNotFoundError(f"Configuration file not found: {config_path}")
    
    with open(config_path, 'r', encoding='utf-8') as f:
        return yaml.safe_load(f)


def generate_auc_summary(config_path: str, output_dir: str = None, verbose: bool = False, dry_run: bool = False):
    """Generate comprehensive AUC summary from extraction metadata."""
    logger = setup_logging(verbose)
    
    try:
        # Load configuration
        cfg = load_config(config_path)
        
        # Determine paths
        root = Path(cfg['paths']['root'])
        vectors_dir = root / cfg['paths']['vectors_dir']
        meta_dir = vectors_dir / "meta"
        
        if output_dir:
            output_path = Path(output_dir)
        else:
            output_path = vectors_dir
            
        if dry_run:
            logger.info("DRY RUN MODE - Validating paths and configuration")
            logger.info(f"Root path: {root}")
            logger.info(f"Vectors directory: {vectors_dir}")
            logger.info(f"Metadata directory: {meta_dir}")
            logger.info(f"Output directory: {output_path}")
            
            if not meta_dir.exists():
                logger.warning(f"Metadata directory does not exist: {meta_dir}")
                return
            
            meta_files = list(meta_dir.glob("*.meta.json"))
            logger.info(f"Found {len(meta_files)} metadata files")
            
            if meta_files:
                logger.info("Sample metadata files:")
                for i, meta_file in enumerate(meta_files[:3]):
                    logger.info(f"  {i+1}. {meta_file.name}")
                if len(meta_files) > 3:
                    logger.info(f"  ... and {len(meta_files) - 3} more")
            
            logger.info("DRY RUN COMPLETE - Would generate AUC summary")
            return
        
        if not meta_dir.exists():
            logger.error(f"Metadata directory not found: {meta_dir}")
            return
            
        # Collect all AUC data from metadata files
        auc_data = []
        persona_best = {}  # Track best AUC per persona
        
        logger.info(f"Scanning metadata directory: {meta_dir}")
        meta_files = list(meta_dir.glob("*.meta.json"))
        logger.info(f"Found {len(meta_files)} metadata files")
        
        for meta_file in meta_files:
            try:
                with open(meta_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                
                metadata = data.get('metadata', {})
                persona = metadata.get('persona_id', 'unknown')
                layer = metadata.get('layer', 0)
                method = metadata.get('extraction_method', 'unknown')
                auc = metadata.get('separability_score', 0.0)
                validation_passed = data.get('validation_passed', False)
                vector_norm = data.get('quality_metrics', {}).get('vector_norm', 0.0)
                
                # Store individual result
                result = {
                    'persona': persona,
                    'layer': layer,
                    'method': method,
                    'auc': float(auc),
                    'validation_passed': validation_passed,
                    'vector_norm': float(vector_norm),
                    'filename': meta_file.stem
                }
                auc_data.append(result)
                
                # Track best per persona
                if persona not in persona_best or auc > persona_best[persona]['auc']:
                    persona_best[persona] = result.copy()
                    
            except Exception as e:
                logger.warning(f"Failed to parse metadata file {meta_file}: {e}")
                continue
        
        if not auc_data:
            logger.error("No valid metadata found - cannot generate AUC summary")
            return
            
        logger.info(f"Successfully parsed {len(auc_data)} metadata files")
        
        # Sort data for reporting
        auc_data_sorted = sorted(auc_data, key=lambda x: (-x['auc'], x['persona'], x['layer']))
        persona_best_sorted = sorted(persona_best.values(), key=lambda x: (-x['auc'], x['persona']))
        
        # Terminal output summary
        logger.info("=" * 80)
        logger.info("VECTOR EXTRACTION AUC SUMMARY")
        logger.info("=" * 80)
        
        # Best AUC per persona table
        logger.info("\nBEST AUC PER PERSONA:")
        logger.info("-" * 80)
        logger.info(f"{'Persona':<20} | {'Best AUC':<8} | {'Layer':<6} | {'Method':<15} | {'Status':<6}")
        logger.info("-" * 80)
        
        for result in persona_best_sorted:
            status = "PASS" if result['validation_passed'] else "FAIL"
            logger.info(
                f"{result['persona']:<20} | {result['auc']:<8.3f} | L{result['layer']:<5} | "
                f"{result['method']:<15} | {status:<6}"
            )
        
        # Overall statistics
        total_extractions = len(auc_data)
        passed_extractions = sum(1 for r in auc_data if r['validation_passed'])
        mean_auc = np.mean([r['auc'] for r in auc_data])
        best_overall_auc = max(r['auc'] for r in auc_data) if auc_data else 0.0
        
        logger.info("-" * 80)
        logger.info(f"SUMMARY STATISTICS:")
        logger.info(f"  Total extractions: {total_extractions}")
        logger.info(f"  Passed validation: {passed_extractions} ({100*passed_extractions/total_extractions:.1f}%)")
        logger.info(f"  Mean AUC: {mean_auc:.3f}")
        logger.info(f"  Best AUC: {best_overall_auc:.3f}")
        logger.info(f"  Personas processed: {len(persona_best)}")
        logger.info("=" * 80)
        
        # Ensure output directory exists
        output_path.mkdir(parents=True, exist_ok=True)
        
        # Save detailed AUC summary to JSON
        summary_data = {
            'extraction_summary': {
                'timestamp': datetime.now().isoformat(),
                'total_extractions': total_extractions,
                'passed_extractions': passed_extractions,
                'success_rate': passed_extractions / total_extractions if total_extractions > 0 else 0.0,
                'mean_auc': float(mean_auc),
                'best_auc': float(best_overall_auc),
                'personas_processed': len(persona_best)
            },
            'best_per_persona': {
                result['persona']: {
                    'auc': result['auc'],
                    'layer': result['layer'],
                    'method': result['method'],
                    'validation_passed': result['validation_passed'],
                    'vector_norm': result['vector_norm'],
                    'filename': result['filename']
                }
                for result in persona_best_sorted
            },
            'all_results': auc_data_sorted
        }
        
        # Generate versioned filenames with timestamp and model
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        # Extract model from first metadata file
        model_name = "unknown"
        if auc_data:
            first_file = meta_dir / f"{auc_data[0]['filename']}.meta.json"
            if first_file.exists():
                with open(first_file) as f:
                    meta = json.load(f)
                    model_name = meta.get('metadata', {}).get('model_id', 'unknown').replace('/', '_').replace('-', '_')
        
        # Save JSON summary
        json_summary_path = output_path / f"auc_summary_{timestamp}_{model_name}.json"
        with open(json_summary_path, 'w', encoding='utf-8') as f:
            json.dump(summary_data, f, indent=2, ensure_ascii=False)
        
        # Save human-readable text summary
        txt_summary_path = output_path / f"best_auc_per_persona_{timestamp}_{model_name}.txt"
        with open(txt_summary_path, 'w', encoding='utf-8') as f:
            f.write("VECTOR EXTRACTION AUC SUMMARY\n")
            f.write("=" * 50 + "\n")
            f.write(f"Generated: {datetime.now().isoformat()}\n\n")
            
            f.write("BEST AUC PER PERSONA:\n")
            f.write("-" * 50 + "\n")
            f.write(f"{'Persona':<20} | {'AUC':<6} | {'Layer':<6} | {'Method':<12} | Status\n")
            f.write("-" * 50 + "\n")
            
            for result in persona_best_sorted:
                status = "PASS" if result['validation_passed'] else "FAIL"
                f.write(
                    f"{result['persona']:<20} | {result['auc']:<6.3f} | L{result['layer']:<5} | "
                    f"{result['method']:<12} | {status}\n"
                )
            
            f.write(f"\nSUMMARY STATISTICS:\n")
            f.write(f"Total extractions: {total_extractions}\n")
            f.write(f"Passed validation: {passed_extractions} ({100*passed_extractions/total_extractions:.1f}%)\n")
            f.write(f"Mean AUC: {mean_auc:.3f}\n")
            f.write(f"Best AUC: {best_overall_auc:.3f}\n")
            f.write(f"Personas processed: {len(persona_best)}\n")
        
        # Save detailed CSV for analysis
        csv_path = output_path / f"extraction_results_detailed_{timestamp}_{model_name}.csv"
        with open(csv_path, 'w', encoding='utf-8') as f:
            f.write("persona,layer,method,auc,validation_passed,vector_norm,filename\n")
            for result in auc_data_sorted:
                f.write(
                    f"{result['persona']},{result['layer']},{result['method']},"
                    f"{result['auc']:.6f},{result['validation_passed']},{result['vector_norm']:.6f},"
                    f"{result['filename']}\n"
                )
        
        logger.info(f"✓ AUC summary saved to: {json_summary_path}")
        logger.info(f"✓ Best AUC ranking saved to: {txt_summary_path}")
        logger.info(f"✓ Detailed CSV saved to: {csv_path}")
        
        return {
            'json_summary': str(json_summary_path),
            'txt_summary': str(txt_summary_path),
            'csv_detail': str(csv_path),
            'summary_stats': summary_data['extraction_summary']
        }
        
    except Exception as e:
        logger.error(f"Failed to generate AUC summary: {e}")
        raise


def main():
    """Main entry point for standalone AUC summarization."""
    parser = argparse.ArgumentParser(
        description="Generate AUC summary from Stage C vector extraction results"
    )
    parser.add_argument(
        '--config', 
        required=True, 
        help='Path to Stage C configuration file'
    )
    parser.add_argument(
        '--output-dir', 
        help='Output directory for summary files (default: vectors directory from config)'
    )
    parser.add_argument(
        '--dry-run', 
        action='store_true', 
        help='Validate paths and show what would be done without generating files'
    )
    parser.add_argument(
        '--verbose', 
        action='store_true', 
        help='Enable verbose logging'
    )
    
    args = parser.parse_args()
    
    try:
        result = generate_auc_summary(
            config_path=args.config,
            output_dir=args.output_dir,
            verbose=args.verbose,
            dry_run=args.dry_run
        )
        
        if result and not args.dry_run:
            print(f"\n✓ AUC summarization completed successfully")
            print(f"Files generated:")
            print(f"  - JSON: {result['json_summary']}")
            print(f"  - TXT:  {result['txt_summary']}")
            print(f"  - CSV:  {result['csv_detail']}")
            
        sys.exit(0)
        
    except Exception as e:
        print(f"❌ AUC summarization failed: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
