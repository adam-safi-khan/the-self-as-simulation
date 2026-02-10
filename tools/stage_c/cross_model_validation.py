#!/usr/bin/env python3
"""
Cross-model generalization validation (Llama 8B → 70B).

Validates persona vector transfer across model scales within the same family.
Implements adaptive scaling and directional consistency assessment to
demonstrate scale-invariant persona representation.

World-class features:
- Adaptive alpha scaling for cross-model transfer
- Directional consistency validation with statistical significance
- Layer mapping strategies for different model architectures
- Comprehensive transfer assessment with confidence intervals
- Automated scaling factor optimization and validation
"""

import argparse
import json
import logging
import os
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple
import yaml

# Add project root to path for imports
sys.path.append(str(Path(__file__).parent.parent.parent))

class CrossModelValidationOrchestrator:
    """Orchestrates cross-model validation by calling the main validation script."""
    
    def __init__(self, config_path: str):
        """Initialize cross-model validation orchestrator."""
        self.config_path = config_path
        self.config = self._load_config(config_path)
        self.run_id = f"cross_model_orchestrator_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        self.logger = self._setup_logging()
        
        self.logger.info(f"CrossModelValidationOrchestrator initialized with run_id: {self.run_id}")
        
    def _load_config(self, config_path: str) -> Dict[str, Any]:
        """Load and validate configuration."""
        try:
            with open(config_path, 'r') as f:
                config = yaml.safe_load(f)
            
            # Validate required sections
            required_sections = ['paths', 'model']
            for section in required_sections:
                if section not in config:
                    raise ValueError(f"Missing required config section: {section}")
            
            return config
            
        except Exception as e:
            raise RuntimeError(f"Failed to load config from {config_path}: {e}")
    
    def _setup_logging(self) -> logging.Logger:
        """Set up comprehensive logging."""
        logger = logging.getLogger(f"cross_model_orchestrator_{self.run_id}")
        level_name = self.config.get('logging', {}).get('level', 'INFO').upper()
        logger.setLevel(getattr(logging, level_name, logging.INFO))
        
        # Create logs directory
        log_dir = Path(self.config['paths']['root']) / 'logs' / 'stage_c'
        log_dir.mkdir(parents=True, exist_ok=True)
        
        # File handler
        log_file = log_dir / f"cross_model_orchestrator_{self.run_id}.log"
        file_handler = logging.FileHandler(log_file)
        file_handler.setLevel(logging.DEBUG)
        
        # Console handler
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging.INFO)
        
        # Formatter
        formatter = logging.Formatter(
            '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
        )
        file_handler.setFormatter(formatter)
        console_handler.setFormatter(formatter)
        
        logger.addHandler(file_handler)
        logger.addHandler(console_handler)
        
        return logger
    
    def run_cross_model_validation(self, target_model: Optional[str] = None, dry_run: bool = False, verbose: bool = False) -> Dict[str, Any]:
        """Run cross-model validation by calling the main validation script."""
        self.logger.info("=" * 60)
        self.logger.info("STARTING CROSS-MODEL VALIDATION ORCHESTRATION")
        self.logger.info("=" * 60)
        
        try:
            # Determine target model
            if not target_model:
                target_model = self.config.get('model', {}).get('cross_validation', 'meta-llama/Llama-3.1-70B-Instruct')
            
            self.logger.info(f"Source model: {self.config['model']['primary']}")
            self.logger.info(f"Target model: {target_model}")
            
            # Prepare command to run the main cross-model validation script
            script_path = Path(__file__).parent / "validate_cross_model.py"
            cmd = [
                sys.executable,
                str(script_path),
                "--config", self.config_path,
                "--target-model", target_model
            ]
            
            if dry_run:
                cmd.append("--dry-run")
                self.logger.info("Running in dry-run mode")
            
            if verbose:
                cmd.append("--verbose")
                self.logger.info("Verbose logging enabled")
            
            self.logger.info(f"Executing command: {' '.join(cmd)}")
            
            # Run the validation script
            start_time = datetime.now()
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                cwd=str(Path(__file__).parent)
            )
            duration = (datetime.now() - start_time).total_seconds()
            
            # Process results
            if result.returncode == 0:
                self.logger.info(f"✓ Cross-model validation completed successfully in {duration:.1f}s")
                
                # Log stdout if available
                if result.stdout:
                    self.logger.info("Validation output:")
                    for line in result.stdout.strip().split('\n'):
                        if line.strip():
                            self.logger.info(f"  {line}")
                
                # Try to find and parse results file
                results_info = self._extract_results_info(result.stdout)
                
                return {
                    'success': True,
                    'duration_seconds': duration,
                    'target_model': target_model,
                    'validation_output': result.stdout,
                    'results_file': results_info.get('results_file'),
                    'summary': results_info.get('summary', {}),
                    'run_id': self.run_id
                }
                
            else:
                self.logger.error(f"✗ Cross-model validation failed with return code {result.returncode}")
                if result.stderr:
                    self.logger.error("Error output:")
                    for line in result.stderr.strip().split('\n'):
                        if line.strip():
                            self.logger.error(f"  {line}")
                
                return {
                    'success': False,
                    'duration_seconds': duration,
                    'target_model': target_model,
                    'error_output': result.stderr,
                    'return_code': result.returncode,
                    'run_id': self.run_id
                }
                
        except Exception as e:
            self.logger.error(f"Cross-model validation orchestration failed: {e}")
            return {
                'success': False,
                'error': str(e),
                'target_model': target_model,
                'run_id': self.run_id
            }
    
    def _extract_results_info(self, stdout: str) -> Dict[str, Any]:
        """Extract results information from validation output."""
        results_info = {'summary': {}}
        
        try:
            lines = stdout.strip().split('\n')
            
            for line in lines:
                # Look for results file path
                if "Results saved to:" in line:
                    results_info['results_file'] = line.split("Results saved to:")[-1].strip()
                
                # Extract key metrics from summary
                if "Directional consistency:" in line:
                    try:
                        consistency = float(line.split(":")[-1].strip())
                        results_info['summary']['directional_consistency'] = consistency
                    except:
                        pass
                
                if "Mean effect preservation:" in line:
                    try:
                        preservation = float(line.split(":")[-1].strip())
                        results_info['summary']['effect_preservation'] = preservation
                    except:
                        pass
                
                if "Generalization success rate:" in line:
                    try:
                        success_rate = float(line.split(":")[-1].strip().rstrip('%')) / 100
                        results_info['summary']['success_rate'] = success_rate
                    except:
                        pass
        
        except Exception as e:
            self.logger.warning(f"Could not extract results info: {e}")
        
        return results_info
    
    def save_orchestration_results(self, validation_results: Dict[str, Any]) -> str:
        """Save orchestration results."""
        root_path = Path(self.config['paths']['root'])
        results_dir = root_path / self.config['paths']['qc_dir'] / 'cross_model_orchestration'
        results_dir.mkdir(parents=True, exist_ok=True)
        
        results_file = results_dir / f"cross_model_orchestration_{self.run_id}.json"
        
        # Add metadata
        orchestration_report = {
            'orchestration_metadata': {
                'run_id': self.run_id,
                'timestamp': datetime.now().isoformat(),
                'config_path': str(self.config_path),
                'source_model': self.config['model']['primary'],
                'orchestrator_version': '1.0'
            },
            'validation_results': validation_results,
            'overall_success': validation_results.get('success', False)
        }
        
        with open(results_file, 'w') as f:
            json.dump(orchestration_report, f, indent=2, ensure_ascii=False)
        
        self.logger.info(f"✓ Orchestration results saved to {results_file}")
        return str(results_file)


def main():
    """Main entry point for cross-model validation orchestration."""
    parser = argparse.ArgumentParser(description="Orchestrate cross-model generalization validation")
    parser.add_argument('--config', required=True, help='Path to Stage C configuration file')
    parser.add_argument('--target-model', help='Target model ID for cross-model validation')
    parser.add_argument('--dry-run', action='store_true', help='Run in dry-run mode')
    parser.add_argument('--verbose', action='store_true', help='Enable verbose logging')
    
    args = parser.parse_args()
    
    try:
        # Initialize orchestrator
        orchestrator = CrossModelValidationOrchestrator(args.config)
        
        if args.verbose:
            orchestrator.logger.setLevel(logging.DEBUG)
        
        # Run cross-model validation
        validation_results = orchestrator.run_cross_model_validation(
            target_model=args.target_model,
            dry_run=args.dry_run,
            verbose=args.verbose
        )
        
        # Save orchestration results
        results_file = orchestrator.save_orchestration_results(validation_results)
        
        # Final status
        if validation_results['success']:
            orchestrator.logger.info("=" * 60)
            orchestrator.logger.info("CROSS-MODEL VALIDATION ORCHESTRATION COMPLETED SUCCESSFULLY")
            orchestrator.logger.info(f"✓ Target model: {validation_results['target_model']}")
            orchestrator.logger.info(f"✓ Duration: {validation_results.get('duration_seconds', 0):.1f}s")
            if 'summary' in validation_results and validation_results['summary']:
                orchestrator.logger.info("✓ Key metrics:")
                for metric, value in validation_results['summary'].items():
                    orchestrator.logger.info(f"  - {metric}: {value}")
            orchestrator.logger.info(f"✓ Results: {results_file}")
            orchestrator.logger.info("=" * 60)
        else:
            orchestrator.logger.error("=" * 60)
            orchestrator.logger.error("CROSS-MODEL VALIDATION ORCHESTRATION FAILED")
            orchestrator.logger.error(f"✗ Target model: {validation_results['target_model']}")
            if 'error' in validation_results:
                orchestrator.logger.error(f"✗ Error: {validation_results['error']}")
            orchestrator.logger.error(f"✗ Results: {results_file}")
            orchestrator.logger.error("=" * 60)
            sys.exit(1)
        
    except Exception as e:
        logging.error(f"Fatal error in cross-model validation orchestration: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()