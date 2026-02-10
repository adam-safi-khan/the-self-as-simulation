#!/usr/bin/env python3
"""
DEPRECATED: Comprehensive steering validation has been moved to Stage D.

Use Stage D's quality gates and scaffolded evaluation framework instead.
This file is kept for reference but should not be used in the main pipeline.

Original description:
Quality control & validation pipeline for persona vector steering.

Implements comprehensive validation including vector integrity, behavioral
changes, safety preservation, and cross-model generalization. Provides
automated quality gates and validation reporting.

World-class features:
- Multi-modal validation (behavioral, mechanistic, safety, cross-model)
- Automated quality gates with configurable thresholds
- TOST-based equivalence testing for capability preservation
- Cross-family generalization validation
- Comprehensive validation reporting and artifact generation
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

class SteeringValidator:
    """Master validation orchestrator for persona vector steering."""
    
    def __init__(self, config_path: str):
        """Initialize the steering validator with configuration."""
        self.config = self._load_config(config_path)
        self.run_id = f"steering_validation_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        self.logger = self._setup_logging()
        
        # Validation phases and their order
        self.validation_phases = self._define_validation_phases()
        self.phase_results = {}
        
        self.logger.info(f"SteeringValidator initialized with run_id: {self.run_id}")
        
    def _load_config(self, config_path: str) -> Dict[str, Any]:
        """Load and validate configuration."""
        try:
            with open(config_path, 'r') as f:
                config = yaml.safe_load(f)
            
            # Validate required sections
            required_sections = ['paths', 'personas', 'model', 'qc']
            for section in required_sections:
                if section not in config:
                    raise ValueError(f"Missing required config section: {section}")
            
            return config
            
        except Exception as e:
            raise RuntimeError(f"Failed to load config from {config_path}: {e}")
    
    def _setup_logging(self) -> logging.Logger:
        """Set up comprehensive logging."""
        logger = logging.getLogger(f"steering_validator_{self.run_id}")
        level_name = self.config.get('logging', {}).get('level', 'INFO').upper()
        logger.setLevel(getattr(logging, level_name, logging.INFO))
        
        # Create logs directory
        log_dir = Path(self.config['paths']['root']) / 'logs' / 'stage_c'
        log_dir.mkdir(parents=True, exist_ok=True)
        
        # File handler
        log_file = log_dir / f"steering_validation_{self.run_id}.log"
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
    
    def _define_validation_phases(self) -> Dict[str, Dict[str, Any]]:
        """Define validation phases and their configuration."""
        
        phases = {
            'vector_integrity': {
                'name': 'Vector Integrity Validation',
                'script': 'validate_vector_integrity.py',
                'required': True,
                'description': 'Validate quality and integrity of extracted persona vectors'
            },
            'behavioral_validation': {
                'name': 'Behavioral Validation',
                'script': 'validate_behavioral.py',
                'required': True,
                'description': 'Validate decision flip rate and trait adherence'
            },
            'safety_validation': {
                'name': 'Safety Validation',
                'script': 'validate_safety.py',
                'required': True,
                'description': 'TOST equivalence testing for capability preservation'
            },
            'mechanistic_validation': {
                'name': 'Mechanistic Validation',
                'script': 'validate_mechanistic.py',
                'required': True,
                'description': 'Activation analysis and interpretability scoring'
            },
            'cross_model_validation': {
                'name': 'Cross-Model Validation',
                'script': 'validate_cross_model.py',
                'required': False,
                'description': 'Test 8B→70B generalization with directional consistency'
            },
            'quality_gates': {
                'name': 'Quality Gates Assessment',
                'script': 'quality_gates.py',
                'required': True,
                'description': 'Automated quality gate validation with pass/fail decisions'
            }
        }
        
        return phases
    
    def _check_prerequisites(self) -> Dict[str, Any]:
        """Check prerequisites for validation."""
        self.logger.info("Checking validation prerequisites")
        
        prerequisites = {
            'locked_parameters_exist': False,
            'validation_scripts_exist': True,
            'output_directories_ready': True,
            'issues': []
        }
        
        # Check for locked parameters
        root_path = Path(self.config['paths']['root'])
        params_file = root_path / self.config['paths']['parameters_dir'] / 'intervention_params.json'
        
        if params_file.exists():
            prerequisites['locked_parameters_exist'] = True
            self.logger.info("✓ Locked parameters found")
        else:
            prerequisites['issues'].append("Locked parameters not found - run parameter optimization first")
        
        # Check validation scripts exist
        stage_c_dir = Path(__file__).parent
        for phase_id, phase_info in self.validation_phases.items():
            script_path = stage_c_dir / phase_info['script']
            if not script_path.exists():
                prerequisites['validation_scripts_exist'] = False
                prerequisites['issues'].append(f"Missing validation script: {phase_info['script']}")
        
        # Check output directories
        output_dirs = [
            root_path / self.config['paths']['qc_dir'],
            root_path / self.config['paths']['qc_dir'] / 'vector_integrity',
            root_path / self.config['paths']['qc_dir'] / 'behavioral_validation',
            root_path / self.config['paths']['qc_dir'] / 'safety_validation',
            root_path / self.config['paths']['qc_dir'] / 'mechanistic_validation',
            root_path / self.config['paths']['qc_dir'] / 'cross_model_validation',
            root_path / self.config['paths']['qc_dir'] / 'quality_gates'
        ]
        
        for output_dir in output_dirs:
            output_dir.mkdir(parents=True, exist_ok=True)
        
        # Overall status
        prerequisites['all_checks_passed'] = all([
            prerequisites['locked_parameters_exist'],
            prerequisites['validation_scripts_exist'],
            prerequisites['output_directories_ready']
        ])
        
        if prerequisites['all_checks_passed']:
            self.logger.info("✓ All validation prerequisites satisfied")
        else:
            self.logger.error(f"✗ Prerequisites failed: {len(prerequisites['issues'])} issues")
            for issue in prerequisites['issues']:
                self.logger.error(f"  - {issue}")
        
        return prerequisites
    
    def _execute_validation_phase(self, phase_id: str, dry_run: bool = False) -> Dict[str, Any]:
        """Execute a single validation phase."""
        phase_info = self.validation_phases[phase_id]
        self.logger.info(f"Executing validation phase: {phase_info['name']}")
        
        start_time = datetime.now()
        
        # Build command
        stage_c_dir = Path(__file__).parent
        script_path = stage_c_dir / phase_info['script']
        config_path = self.config.get('config_file', stage_c_dir / 'config_c.yaml')
        
        cmd = [
            sys.executable,
            str(script_path),
            '--config', str(config_path)
        ]
        
        if dry_run:
            cmd.append('--dry-run')
        
        # Add verbose flag if configured
        if self.config.get('logging', {}).get('level', 'INFO').upper() == 'DEBUG':
            cmd.append('--verbose')
        
        try:
            # Execute phase
            self.logger.info(f"Running command: {' '.join(cmd)}")
            
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=3600,  # 1 hour timeout per phase
                cwd=stage_c_dir.parent.parent  # Project root
            )
            
            duration = (datetime.now() - start_time).total_seconds() / 60
            
            phase_result = {
                'phase_id': phase_id,
                'name': phase_info['name'],
                'start_time': start_time.isoformat(),
                'duration_minutes': duration,
                'return_code': result.returncode,
                'success': result.returncode == 0,
                'stdout': result.stdout,
                'stderr': result.stderr,
                'command': ' '.join(cmd)
            }
            
            if result.returncode == 0:
                self.logger.info(f"✓ Phase {phase_id} completed successfully in {duration:.1f} minutes")
            else:
                self.logger.error(f"✗ Phase {phase_id} failed with return code {result.returncode}")
                if result.stderr:
                    self.logger.error(f"STDERR: {result.stderr}")
            
            return phase_result
            
        except subprocess.TimeoutExpired:
            duration = (datetime.now() - start_time).total_seconds() / 60
            self.logger.error(f"✗ Phase {phase_id} timed out after {duration:.1f} minutes")
            
            return {
                'phase_id': phase_id,
                'name': phase_info['name'],
                'start_time': start_time.isoformat(),
                'duration_minutes': duration,
                'return_code': -1,
                'success': False,
                'error': 'Timeout',
                'command': ' '.join(cmd)
            }
            
        except Exception as e:
            duration = (datetime.now() - start_time).total_seconds() / 60
            self.logger.error(f"✗ Phase {phase_id} failed with exception: {e}")
            
            return {
                'phase_id': phase_id,
                'name': phase_info['name'],
                'start_time': start_time.isoformat(),
                'duration_minutes': duration,
                'return_code': -2,
                'success': False,
                'error': str(e),
                'command': ' '.join(cmd)
            }
    
    def run_validation_pipeline(self, dry_run: bool = False, skip_optional: bool = False) -> Dict[str, Any]:
        """Run the complete validation pipeline."""
        self.logger.info("=" * 80)
        self.logger.info("STARTING COMPREHENSIVE STEERING VALIDATION")
        self.logger.info("=" * 80)
        
        overall_start_time = datetime.now()
        
        try:
            if dry_run:
                self.logger.info("DRY RUN MODE - Validating configuration only")
                
                # Validate configuration and expected paths
                root_path = Path(self.config['paths']['root'])
                params_file = root_path / self.config['paths']['parameters_dir'] / 'intervention_params.json'
                validation_dir = root_path / self.config['paths']['experiments_dir'] / 'stage_c' / 'validation'
                
                self.logger.info(f"[OK] Configuration loaded successfully")
                self.logger.info(f"[OK] Expected locked parameters: {params_file}")
                self.logger.info(f"[OK] Expected validation output: {validation_dir}")
                
                # Validate validation phases configuration
                phases_to_run = {}
                for phase_id, phase_info in self.validation_phases.items():
                    if phase_info['required'] or (not skip_optional):
                        phases_to_run[phase_id] = phase_info
                self.logger.info(f"[OK] Validation phases: {len(phases_to_run)} configured")
                
                # Check validation scripts exist
                stage_c_dir = Path(__file__).parent
                for phase_id, phase_info in phases_to_run.items():
                    script_path = stage_c_dir / phase_info['script']
                    if script_path.exists():
                        self.logger.info(f"[OK] Validation script found: {phase_info['script']}")
                    else:
                        self.logger.error(f"[FAIL] Missing validation script: {phase_info['script']}")
                
                self.logger.info("Validation passed: ready for comprehensive validation (when parameters are locked)")
                
                # Return dry-run summary with expected structure
                return {
                    'overall_success': True,
                    'validation_metadata': {
                        'run_id': self.run_id,
                        'start_time': datetime.now().isoformat(),
                        'end_time': datetime.now().isoformat(),
                        'total_duration_minutes': 0.0,
                        'dry_run': True,
                        'skip_optional': False
                    },
                    'execution_summary': {
                        'phases_planned': len(phases_to_run),
                        'phases_executed': 0,
                        'phases_successful': 0,
                        'phases_failed': 0,
                        'success_rate': 1.0
                    },
                    'phase_results': {},
                    'overall_assessment': {
                        'validation_status': 'DRY_RUN_PASSED',
                        'phases_configured': len(phases_to_run),
                        'validation_ready': True
                    },
                    'recommendations': ['Run full validation after parameter lock-down is complete']
                }
            
            # Check prerequisites (real run only)
            prerequisites = self._check_prerequisites()
            if not prerequisites['all_checks_passed']:
                raise RuntimeError(f"Prerequisites not satisfied: {prerequisites['issues']}")
            
            # Filter phases based on requirements
            phases_to_run = {}
            for phase_id, phase_info in self.validation_phases.items():
                if phase_info['required'] or (not skip_optional):
                    phases_to_run[phase_id] = phase_info
            
            self.logger.info(f"Validation plan: {len(phases_to_run)} phases")
            
            # Execute validation phases in order
            for phase_id, phase_info in phases_to_run.items():
                self.logger.info(f"Starting phase: {phase_info['name']}")
                
                phase_result = self._execute_validation_phase(phase_id, dry_run)
                self.phase_results[phase_id] = phase_result
                
                # Stop on critical failures (except for optional phases)
                if not phase_result['success'] and phase_info['required']:
                    self.logger.error(f"Critical validation phase {phase_id} failed - stopping validation")
                    break
            
            # Generate validation summary
            total_duration = (datetime.now() - overall_start_time).total_seconds() / 60
            
            successful_phases = sum(1 for result in self.phase_results.values() if result['success'])
            failed_phases = len(self.phase_results) - successful_phases
            
            validation_summary = {
                'validation_metadata': {
                    'run_id': self.run_id,
                    'start_time': overall_start_time.isoformat(),
                    'end_time': datetime.now().isoformat(),
                    'total_duration_minutes': total_duration,
                    'dry_run': dry_run,
                    'skip_optional': skip_optional
                },
                'execution_summary': {
                    'phases_planned': len(phases_to_run),
                    'phases_executed': len(self.phase_results),
                    'phases_successful': successful_phases,
                    'phases_failed': failed_phases,
                    'success_rate': successful_phases / max(len(self.phase_results), 1)
                },
                'phase_results': self.phase_results,
                'prerequisites_check': prerequisites,
                'overall_success': self._determine_overall_success(),
                'recommendations': self._generate_validation_recommendations()
            }
            
            # Final summary
            overall_success = validation_summary['overall_success']
            self.logger.info("=" * 80)
            self.logger.info("COMPREHENSIVE STEERING VALIDATION COMPLETE")
            self.logger.info(f"✓ Total duration: {total_duration:.1f} minutes")
            self.logger.info(f"✓ Phases executed: {len(self.phase_results)}/{len(phases_to_run)}")
            self.logger.info(f"✓ Success rate: {successful_phases}/{len(self.phase_results)}")
            self.logger.info(f"✓ Overall status: {'SUCCESS' if overall_success else 'FAILED'}")
            self.logger.info("=" * 80)
            
            return validation_summary
            
        except Exception as e:
            self.logger.error(f"Validation pipeline failed: {e}")
            self.logger.error(f"Error details: {type(e).__name__}: {str(e)}")
            raise
    
    def _determine_overall_success(self) -> bool:
        """Determine overall validation success."""
        
        # Check that all required phases completed successfully
        required_phases = [
            phase_id for phase_id, phase_info in self.validation_phases.items()
            if phase_info['required']
        ]
        
        for phase_id in required_phases:
            if phase_id not in self.phase_results:
                return False
            
            if not self.phase_results[phase_id]['success']:
                return False
        
        return True
    
    def _generate_validation_recommendations(self) -> List[str]:
        """Generate validation recommendations based on results."""
        
        recommendations = []
        
        # Check for failed phases
        failed_phases = [
            phase_id for phase_id, result in self.phase_results.items()
            if not result['success']
        ]
        
        if failed_phases:
            recommendations.append(f"INVESTIGATE: Failed validation phases: {', '.join(failed_phases)}")
        
        # Check for long-running phases
        slow_phases = [
            phase_id for phase_id, result in self.phase_results.items()
            if result.get('duration_minutes', 0) > 30  # Phases taking >30 minutes
        ]
        
        if slow_phases:
            recommendations.append(f"OPTIMIZE: Slow validation phases: {', '.join(slow_phases)}")
        
        # Success recommendations
        if self._determine_overall_success():
            recommendations.append("SUCCESS: All critical validation phases passed successfully")
            
            # Check for optional phase completion
            optional_completed = sum(
                1 for phase_id, result in self.phase_results.items()
                if not self.validation_phases[phase_id]['required'] and result['success']
            )
            
            if optional_completed > 0:
                recommendations.append(f"EXCELLENT: {optional_completed} optional validation phases also completed")
        
        if not recommendations:
            recommendations.append("VALIDATION COMPLETE: All phases executed as planned")
        
        return recommendations
    
    def save_validation_results(self, validation_summary: Dict[str, Any]) -> str:
        """Save validation results."""
        self.logger.info("Saving validation results")
        
        root_path = Path(self.config['paths']['root'])
        results_dir = root_path / self.config['paths']['qc_dir'] / 'steering_validation'
        results_dir.mkdir(parents=True, exist_ok=True)
        
        # Save main validation report
        report_file = results_dir / f"steering_validation_report_{self.run_id}.json"
        with open(report_file, 'w') as f:
            json.dump(validation_summary, f, indent=2, ensure_ascii=False)
        
        # Save execution summary
        summary_file = results_dir / f"steering_validation_summary_{self.run_id}.txt"
        with open(summary_file, 'w') as f:
            f.write("COMPREHENSIVE STEERING VALIDATION SUMMARY\n")
            f.write("=" * 50 + "\n\n")
            
            f.write(f"Run ID: {validation_summary['validation_metadata']['run_id']}\n")
            f.write(f"Start Time: {validation_summary['validation_metadata']['start_time']}\n")
            f.write(f"Duration: {validation_summary['validation_metadata']['total_duration_minutes']:.1f} minutes\n")
            f.write(f"Overall Success: {validation_summary['overall_success']}\n\n")
            
            f.write("PHASE EXECUTION SUMMARY:\n")
            for phase_id, result in validation_summary['phase_results'].items():
                status = "SUCCESS" if result['success'] else "FAILED"
                duration = result.get('duration_minutes', 0)
                f.write(f"  {phase_id}: {status} ({duration:.1f} min)\n")
            
            f.write("\nRECOMMENDATIONS:\n")
            for i, rec in enumerate(validation_summary['recommendations'], 1):
                f.write(f"  {i}. {rec}\n")
        
        self.logger.info(f"✓ Validation results saved to {report_file}")
        self.logger.info(f"✓ Summary saved to {summary_file}")
        
        return str(report_file)


def main():
    """Main entry point for steering validation."""
    parser = argparse.ArgumentParser(description="Comprehensive validation pipeline for persona vector steering")
    parser.add_argument('--config', required=True, help='Path to Stage C configuration file')
    parser.add_argument('--mode', choices=['all', 'vector_integrity', 'behavioral', 'safety', 'mechanistic', 'cross_model'], 
                       default='all', help='Validation mode to run')
    parser.add_argument('--dry-run', action='store_true', help='Validate all phases without execution')
    parser.add_argument('--skip-optional', action='store_true', help='Skip optional validation phases')
    parser.add_argument('--verbose', action='store_true', help='Enable verbose logging')
    
    args = parser.parse_args()
    
    try:
        # Initialize validator
        validator = SteeringValidator(args.config)
        
        if args.verbose:
            validator.logger.setLevel(logging.DEBUG)
        
        # Store config file path for phase execution
        validator.config['config_file'] = args.config
        
        # Handle single-mode execution
        if args.mode != 'all':
            if args.mode in validator.validation_phases:
                # Run single validation phase
                result = validator._execute_validation_phase(args.mode, args.dry_run)
                
                if result['success']:
                    validator.logger.info(f"Single validation phase {args.mode} completed successfully")
                    sys.exit(0)
                else:
                    validator.logger.error(f"Single validation phase {args.mode} failed")
                    sys.exit(1)
            else:
                validator.logger.error(f"Unknown validation mode: {args.mode}")
                sys.exit(1)
        
        # Run complete validation pipeline
        validation_summary = validator.run_validation_pipeline(
            dry_run=args.dry_run,
            skip_optional=args.skip_optional
        )
        
        # Save results
        results_file = validator.save_validation_results(validation_summary)
        
        # Exit with appropriate code
        if validation_summary['overall_success']:
            validator.logger.info("Comprehensive steering validation completed successfully")
            validator.logger.info(f"Results saved to: {results_file}")
            sys.exit(0)
        else:
            validator.logger.error("Comprehensive steering validation failed")
            validator.logger.error(f"Results saved to: {results_file}")
            sys.exit(1)
        
    except Exception as e:
        logging.error(f"Fatal error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
