#!/usr/bin/env python3
"""
End-to-end pipeline runner for Stage C persona induction & causal control.

Orchestrates the complete Stage C pipeline from vector extraction through
final validation and reporting. Implements checkpoint recovery, progress
monitoring, and comprehensive error handling.

World-class features:
- End-to-end pipeline orchestration with dependency management
- Checkpoint-based recovery and resume capabilities
- Progress monitoring and real-time status reporting
- Comprehensive error handling and failure recovery
- Complete audit trail and provenance tracking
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

class StageCPipeline:
    """Complete Stage C pipeline orchestrator with checkpoint recovery."""
    
    def __init__(self, config_path: str):
        """Initialize the Stage C pipeline with configuration."""
        self.config = self._load_config(config_path)
        self.run_id = f"stage_c_pipeline_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        self.logger = self._setup_logging()
        
        # Pipeline phases and their dependencies
        self.pipeline_phases = self._define_pipeline_phases()
        self.phase_results = {}
        self.checkpoint_file = None
        
        self.logger.info(f"StageCPipeline initialized with run_id: {self.run_id}")
        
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
        logger = logging.getLogger(f"stage_c_pipeline_{self.run_id}")
        level_name = self.config.get('logging', {}).get('level', 'INFO').upper()
        logger.setLevel(getattr(logging, level_name, logging.INFO))
        
        # Create logs directory
        log_dir = Path(self.config['paths']['root']) / 'logs' / 'stage_c'
        log_dir.mkdir(parents=True, exist_ok=True)
        
        # File handler
        log_file = log_dir / f"stage_c_pipeline_{self.run_id}.log"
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
    
    def _define_pipeline_phases(self) -> Dict[str, Dict[str, Any]]:
        """Define complete pipeline phases and their dependencies."""
        
        phases = {
            # Phase 1: Prerequisites & Setup
            'stage_b_verification': {
                'name': 'Stage B Completion Verification',
                'script': None,  # Built-in function
                'dependencies': [],
                'required': True,
                'estimated_duration_minutes': 5,
                'description': 'Verify Stage B completion and data integrity'
            },
            
            # Phase 2: Vector Extraction & Validation
            'vector_extraction': {
                'name': 'Persona Vector Extraction',
                'script': 'extract_vectors.py',
                'dependencies': ['stage_b_verification'],
                'required': True,
                'estimated_duration_minutes': 120,  # 2 hours
                'description': 'Extract persona vectors from Stage B data'
            },
            'auc_summarization': {
                'name': 'AUC Results Summarization',
                'script': 'summarize_extraction_results.py',
                'dependencies': ['vector_extraction'],
                'required': True,
                'estimated_duration_minutes': 2,
                'description': 'Generate comprehensive AUC summary and rankings'
            },
            'vector_integrity': {
                'name': 'Vector Integrity Validation',
                'script': 'validate_vector_integrity.py',
                'dependencies': ['auc_summarization'],
                'required': True,
                'estimated_duration_minutes': 15,
                'description': 'Validate quality and integrity of extracted vectors'
            },
            
            # Phase 3: Parameter Optimization
            'dev_splits': {
                'name': 'Development Data Splits',
                'script': 'create_dev_splits.py',
                'dependencies': ['vector_integrity'],
                'required': True,
                'estimated_duration_minutes': 5,
                'description': 'Create stratified development data splits'
            },
            'grid_search': {
                'name': 'Parameter Grid Search',
                'script': 'execute_grid_search.py',
                'dependencies': ['dev_splits'],
                'required': True,
                'estimated_duration_minutes': 240,  # 4 hours
                'description': 'Execute comprehensive parameter optimization'
            },
            'parameter_selection': {
                'name': 'Parameter Selection',
                'script': 'select_optimal_params.py',
                'dependencies': ['grid_search'],
                'required': True,
                'estimated_duration_minutes': 10,
                'description': 'Select optimal parameters using multi-criteria optimization'
            },
            'parameter_lockdown': {
                'name': 'Parameter Lock-Down',
                'script': 'lock_parameters.py',
                'dependencies': ['parameter_selection'],
                'required': True,
                'estimated_duration_minutes': 5,
                'description': 'Lock optimal parameters with immutability verification'
            },
            
            # Phase 4: Comprehensive Validation
            'validation_pipeline': {
                'name': 'Comprehensive Validation',
                'script': 'validate_steering.py',
                'dependencies': ['parameter_lockdown'],
                'required': True,
                'estimated_duration_minutes': 180,  # 3 hours
                'description': 'Run complete validation pipeline'
            },
            
            # Phase 5: Main Experiments
            'main_experiments': {
                'name': 'Main Experiment Execution',
                'script': 'run_experiment.py',
                'dependencies': ['validation_pipeline'],
                'required': True,
                'estimated_duration_minutes': 120,  # 2 hours
                'description': 'Execute main experiment suite'
            },
            
            # Phase 6: Optional Extensions
            'lora_training': {
                'name': 'LoRA Baseline Training',
                'script': 'train_lora_baselines.py',
                'dependencies': ['parameter_lockdown'],
                'required': False,
                'estimated_duration_minutes': 60,
                'description': 'Train LoRA baselines for comparison'
            },
            'lora_comparison': {
                'name': 'LoRA vs Steering Comparison',
                'script': 'compare_lora_steering.py',
                'dependencies': ['lora_training', 'main_experiments'],
                'required': False,
                'estimated_duration_minutes': 30,
                'description': 'Compare LoRA and steering methods'
            },
            'cross_family_validation': {
                'name': 'Cross-Family Validation',
                'script': 'cross_family_validation.py',
                'dependencies': ['parameter_lockdown'],
                'required': False,
                'estimated_duration_minutes': 90,
                'description': 'Validate cross-family generalization'
            },
            
            # Phase 7: Final Quality Gates
            'final_quality_gates': {
                'name': 'Final Quality Assessment',
                'script': 'quality_gates.py',
                'dependencies': ['main_experiments'],
                'required': True,
                'estimated_duration_minutes': 10,
                'description': 'Final automated quality gate assessment'
            }
        }
        
        return phases
    
    def _setup_checkpoint_system(self):
        """Set up checkpoint system for recovery."""
        root_path = Path(self.config['paths']['root'])
        checkpoint_dir = root_path / 'checkpoints' / 'stage_c'
        checkpoint_dir.mkdir(parents=True, exist_ok=True)
        
        self.checkpoint_file = checkpoint_dir / f"pipeline_checkpoint_{self.run_id}.json"
        
        # Initialize checkpoint
        checkpoint_data = {
            'run_id': self.run_id,
            'start_time': datetime.now().isoformat(),
            'pipeline_phases': list(self.pipeline_phases.keys()),
            'completed_phases': [],
            'failed_phases': [],
            'current_phase': None,
            'phase_results': {}
        }
        
        self._save_checkpoint(checkpoint_data)
        self.logger.info(f"Checkpoint system initialized: {self.checkpoint_file}")
    
    def _save_checkpoint(self, checkpoint_data: Dict[str, Any]):
        """Save checkpoint data."""
        try:
            with open(self.checkpoint_file, 'w') as f:
                json.dump(checkpoint_data, f, indent=2, ensure_ascii=False)
        except Exception as e:
            self.logger.warning(f"Failed to save checkpoint: {e}")
    
    def _load_checkpoint(self, checkpoint_path: str) -> Optional[Dict[str, Any]]:
        """Load checkpoint data for recovery."""
        try:
            checkpoint_path = Path(checkpoint_path)
            if not checkpoint_path.exists():
                return None
            
            with open(checkpoint_path, 'r') as f:
                checkpoint_data = json.load(f)
            
            self.logger.info(f"Loaded checkpoint from {checkpoint_path}")
            return checkpoint_data
            
        except Exception as e:
            self.logger.error(f"Failed to load checkpoint: {e}")
            return None
    
    def _check_stage_b_prerequisites(self) -> Dict[str, Any]:
        """Check Stage B completion and prerequisites."""
        self.logger.info("Checking Stage B prerequisites")
        
        prerequisites = {
            'stage_b_complete': True,
            'data_packs_available': True,
            'personas_ready': [],
            'issues': []
        }
        
        root_path = Path(self.config['paths']['root'])
        data_packs_dir = root_path / self.config['paths']['stage_b_data']
        
        if not data_packs_dir.exists():
            prerequisites['stage_b_complete'] = False
            prerequisites['issues'].append(f"Stage B data directory not found: {data_packs_dir}")
            return prerequisites
        
        # Check each persona's data pack
        for persona_id in self.config['personas']:
            persona_dir = data_packs_dir / persona_id
            
            if not persona_dir.exists():
                prerequisites['issues'].append(f"Missing data pack for persona: {persona_id}")
                continue
            
            # Check for value probes
            v_probes_dir = persona_dir / 'v_probes'
            if not v_probes_dir.exists():
                prerequisites['issues'].append(f"Missing v_probes for persona: {persona_id}")
                continue
            
            # Count available probes
            probe_files = list(v_probes_dir.glob('*.md'))
            if len(probe_files) < 10:  # Minimum threshold
                prerequisites['issues'].append(f"Insufficient probes for {persona_id}: {len(probe_files)} < 10")
                continue
            
            prerequisites['personas_ready'].append(persona_id)
        
        # Overall assessment
        min_personas = int(len(self.config['personas']) * 0.8)  # 80% threshold
        if len(prerequisites['personas_ready']) < min_personas:
            prerequisites['stage_b_complete'] = False
            prerequisites['issues'].append(f"Insufficient personas ready: {len(prerequisites['personas_ready'])} < {min_personas}")
        
        if prerequisites['stage_b_complete']:
            self.logger.info(f"[OK] Stage B prerequisites satisfied: {len(prerequisites['personas_ready'])} personas ready")
        else:
            self.logger.error(f"[FAIL] Stage B prerequisites failed: {len(prerequisites['issues'])} issues")
            for issue in prerequisites['issues']:
                self.logger.error(f"  - {issue}")
        
        return prerequisites
    
    def _execute_pipeline_phase(self, phase_id: str, dry_run: bool = False) -> Dict[str, Any]:
        """Execute a single pipeline phase."""
        phase_info = self.pipeline_phases[phase_id]
        self.logger.info(f"Executing pipeline phase: {phase_info['name']}")
        
        start_time = datetime.now()
        
        # Handle built-in phases
        if phase_info['script'] is None:
            if phase_id == 'stage_b_verification':
                prerequisites = self._check_stage_b_prerequisites()
                
                return {
                    'phase_id': phase_id,
                    'name': phase_info['name'],
                    'start_time': start_time.isoformat(),
                    'duration_minutes': (datetime.now() - start_time).total_seconds() / 60,
                    'return_code': 0 if prerequisites['stage_b_complete'] else 1,
                    'success': prerequisites['stage_b_complete'],
                    'results': prerequisites,
                    'command': 'built-in'
                }
        
        # Handle script-based phases
        stage_c_dir = Path(__file__).parent
        script_path = stage_c_dir / phase_info['script']
        # Get absolute path to config file for subprocess
        config_file = self.config.get('config_file', 'config_c.yaml')
        if not Path(config_file).is_absolute():
            # If relative, make it relative to the stage_c directory
            config_path = (stage_c_dir / config_file).resolve()
        else:
            config_path = Path(config_file).resolve()
        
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
            
            # Determine working directory based on phase
            if phase_id == 'lora_training':
                # LoRA training needs to run from tools/stage_c/ for relative path resolution
                working_dir = stage_c_dir
            else:
                # Other phases run from project root
                working_dir = stage_c_dir.parent.parent
            
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=phase_info['estimated_duration_minutes'] * 60 * 2,  # 2x timeout buffer
                cwd=working_dir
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
                self.logger.info(f"[OK] Phase {phase_id} completed successfully in {duration:.1f} minutes")
            else:
                self.logger.error(f"[FAIL] Phase {phase_id} failed with return code {result.returncode}")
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
    
    def _check_phase_dependencies(self, phase_id: str) -> bool:
        """Check if all dependencies for a phase are satisfied."""
        phase_info = self.pipeline_phases[phase_id]
        
        for dep_phase_id in phase_info['dependencies']:
            if dep_phase_id not in self.phase_results:
                return False
            
            if not self.phase_results[dep_phase_id]['success']:
                return False
        
        return True
    
    def _get_executable_phases(self, completed_phases: List[str]) -> List[str]:
        """Get list of phases that can be executed (dependencies satisfied)."""
        executable = []
        
        for phase_id, phase_info in self.pipeline_phases.items():
            if phase_id in completed_phases:
                continue  # Already completed
            
            if phase_id in self.phase_results:
                continue  # Already executed in this run
            
            if self._check_phase_dependencies(phase_id):
                executable.append(phase_id)
        
        return executable
    
    def run_complete_pipeline(
        self, 
        dry_run: bool = False, 
        skip_optional: bool = False,
        resume_from_checkpoint: Optional[str] = None,
        conservative_params: bool = False
    ) -> Dict[str, Any]:
        """Run the complete Stage C pipeline."""
        self.logger.info("=" * 80)
        self.logger.info("STARTING COMPLETE STAGE C PIPELINE")
        self.logger.info("=" * 80)
        
        overall_start_time = datetime.now()
        
        try:
            # Handle checkpoint recovery
            completed_phases = []
            if resume_from_checkpoint:
                checkpoint_data = self._load_checkpoint(resume_from_checkpoint)
                if checkpoint_data:
                    completed_phases = checkpoint_data.get('completed_phases', [])
                    self.phase_results = checkpoint_data.get('phase_results', {})
                    self.logger.info(f"Resuming from checkpoint: {len(completed_phases)} phases already completed")
            
            # Set up checkpoint system
            if not resume_from_checkpoint:
                self._setup_checkpoint_system()
            
            # Filter phases based on requirements
            phases_to_run = {}
            for phase_id, phase_info in self.pipeline_phases.items():
                if phase_info['required'] or (not skip_optional):
                    phases_to_run[phase_id] = phase_info
            
            total_estimated_time = sum(
                phase_info['estimated_duration_minutes'] 
                for phase_id, phase_info in phases_to_run.items()
                if phase_id not in completed_phases
            )
            
            self.logger.info(f"Pipeline plan: {len(phases_to_run)} total phases")
            self.logger.info(f"Phases to execute: {len(phases_to_run) - len(completed_phases)}")
            self.logger.info(f"Estimated remaining time: {total_estimated_time/60:.1f} hours")
            
            if dry_run:
                self.logger.info("DRY RUN MODE - Validating all phases without execution")
            
            if conservative_params:
                self.logger.info("CONSERVATIVE MODE - Using reduced parameter ranges for faster execution")
            
            # Execute phases in dependency order
            max_iterations = len(phases_to_run) * 2  # Safety limit
            iteration = 0
            
            while len(completed_phases) < len(phases_to_run) and iteration < max_iterations:
                iteration += 1
                
                executable_phases = [
                    phase_id for phase_id in self._get_executable_phases(completed_phases)
                    if phase_id in phases_to_run
                ]
                
                if not executable_phases:
                    # Check if we're stuck due to failed dependencies
                    remaining_phases = [
                        phase_id for phase_id in phases_to_run.keys()
                        if phase_id not in completed_phases and phase_id not in self.phase_results
                    ]
                    
                    if remaining_phases:
                        self.logger.error(f"Cannot proceed: remaining phases {remaining_phases} have unmet dependencies")
                        break
                    else:
                        break  # All phases completed
                
                # Execute next available phase
                phase_id = executable_phases[0]  # Execute one at a time
                
                remaining_time = sum(
                    self.pipeline_phases[pid]['estimated_duration_minutes']
                    for pid in phases_to_run.keys()
                    if pid not in completed_phases and pid not in self.phase_results
                )
                
                self.logger.info(f"Next phase: {self.pipeline_phases[phase_id]['name']} "
                               f"(estimated remaining: {remaining_time/60:.1f}h)")
                
                phase_result = self._execute_pipeline_phase(phase_id, dry_run)
                self.phase_results[phase_id] = phase_result
                
                # Update checkpoint
                if phase_result['success']:
                    completed_phases.append(phase_id)
                
                checkpoint_data = {
                    'run_id': self.run_id,
                    'start_time': overall_start_time.isoformat(),
                    'pipeline_phases': list(self.pipeline_phases.keys()),
                    'completed_phases': completed_phases,
                    'failed_phases': [pid for pid, result in self.phase_results.items() if not result['success']],
                    'current_phase': phase_id,
                    'phase_results': self.phase_results,
                    'last_update': datetime.now().isoformat()
                }
                self._save_checkpoint(checkpoint_data)
                
                # Stop on critical failures
                if not phase_result['success'] and self.pipeline_phases[phase_id]['required']:
                    self.logger.error(f"Critical pipeline phase {phase_id} failed - stopping pipeline")
                    break
            
            # Generate pipeline summary
            total_duration = (datetime.now() - overall_start_time).total_seconds() / 60
            
            successful_phases = sum(1 for result in self.phase_results.values() if result['success'])
            failed_phases = len(self.phase_results) - successful_phases
            
            pipeline_summary = {
                'pipeline_metadata': {
                    'run_id': self.run_id,
                    'start_time': overall_start_time.isoformat(),
                    'end_time': datetime.now().isoformat(),
                    'total_duration_minutes': total_duration,
                    'dry_run': dry_run,
                    'skip_optional': skip_optional,
                    'conservative_params': conservative_params,
                    'resumed_from_checkpoint': resume_from_checkpoint is not None
                },
                'execution_summary': {
                    'phases_planned': len(phases_to_run),
                    'phases_executed': len(self.phase_results),
                    'phases_successful': successful_phases,
                    'phases_failed': failed_phases,
                    'success_rate': successful_phases / max(len(self.phase_results), 1)
                },
                'phase_results': self.phase_results,
                'overall_success': self._determine_overall_success(),
                'recommendations': self._generate_pipeline_recommendations()
            }
            
            # Final summary
            overall_success = pipeline_summary['overall_success']
            self.logger.info("=" * 80)
            self.logger.info("COMPLETE STAGE C PIPELINE FINISHED")
            self.logger.info(f"[OK] Total duration: {total_duration/60:.1f} hours")
            self.logger.info(f"[OK] Phases executed: {len(self.phase_results)}/{len(phases_to_run)}")
            self.logger.info(f"[OK] Success rate: {successful_phases}/{len(self.phase_results)}")
            self.logger.info(f"[OK] Overall status: {'SUCCESS' if overall_success else 'FAILED'}")
            self.logger.info("=" * 80)
            
            return pipeline_summary
            
        except Exception as e:
            self.logger.error(f"Pipeline execution failed: {e}")
            self.logger.error(f"Error details: {type(e).__name__}: {str(e)}")
            raise
    
    def _determine_overall_success(self) -> bool:
        """Determine overall pipeline success."""
        
        # Check that all required phases completed successfully
        required_phases = [
            phase_id for phase_id, phase_info in self.pipeline_phases.items()
            if phase_info['required']
        ]
        
        for phase_id in required_phases:
            if phase_id not in self.phase_results:
                return False
            
            if not self.phase_results[phase_id]['success']:
                return False
        
        return True
    
    def _generate_pipeline_recommendations(self) -> List[str]:
        """Generate pipeline recommendations based on results."""
        
        recommendations = []
        
        # Check for failed phases
        failed_phases = [
            phase_id for phase_id, result in self.phase_results.items()
            if not result['success']
        ]
        
        if failed_phases:
            recommendations.append(f"INVESTIGATE: Failed pipeline phases: {', '.join(failed_phases)}")
        
        # Check for long-running phases
        slow_phases = [
            phase_id for phase_id, result in self.phase_results.items()
            if result.get('duration_minutes', 0) > self.pipeline_phases[phase_id]['estimated_duration_minutes'] * 1.5
        ]
        
        if slow_phases:
            recommendations.append(f"OPTIMIZE: Slow pipeline phases: {', '.join(slow_phases)}")
        
        # Success recommendations
        if self._determine_overall_success():
            recommendations.append("SUCCESS: All critical pipeline phases completed successfully")
            
            # Check for optional phase completion
            optional_completed = sum(
                1 for phase_id, result in self.phase_results.items()
                if not self.pipeline_phases[phase_id]['required'] and result['success']
            )
            
            if optional_completed > 0:
                recommendations.append(f"EXCELLENT: {optional_completed} optional phases also completed")
        
        if not recommendations:
            recommendations.append("PIPELINE COMPLETE: All phases executed as planned")
        
        return recommendations
    
    def save_pipeline_results(self, pipeline_summary: Dict[str, Any]) -> str:
        """Save pipeline results."""
        self.logger.info("Saving complete pipeline results")
        
        root_path = Path(self.config['paths']['root'])
        results_dir = root_path / 'experiments' / 'stage_c' / 'pipeline_runs'
        results_dir.mkdir(parents=True, exist_ok=True)
        
        # Save main pipeline report
        report_file = results_dir / f"stage_c_pipeline_report_{self.run_id}.json"
        with open(report_file, 'w') as f:
            json.dump(pipeline_summary, f, indent=2, ensure_ascii=False)
        
        # Save execution summary
        summary_file = results_dir / f"stage_c_pipeline_summary_{self.run_id}.txt"
        with open(summary_file, 'w') as f:
            f.write("COMPLETE STAGE C PIPELINE SUMMARY\n")
            f.write("=" * 50 + "\n\n")
            
            f.write(f"Run ID: {pipeline_summary['pipeline_metadata']['run_id']}\n")
            f.write(f"Start Time: {pipeline_summary['pipeline_metadata']['start_time']}\n")
            f.write(f"Duration: {pipeline_summary['pipeline_metadata']['total_duration_minutes']/60:.1f} hours\n")
            f.write(f"Overall Success: {pipeline_summary['overall_success']}\n\n")
            
            f.write("PHASE EXECUTION SUMMARY:\n")
            for phase_id, result in pipeline_summary['phase_results'].items():
                status = "SUCCESS" if result['success'] else "FAILED"
                duration = result.get('duration_minutes', 0)
                f.write(f"  {phase_id}: {status} ({duration:.1f} min)\n")
            
            f.write("\nRECOMMENDATIONS:\n")
            for i, rec in enumerate(pipeline_summary['recommendations'], 1):
                f.write(f"  {i}. {rec}\n")
        
        self.logger.info(f"[OK] Pipeline results saved to {report_file}")
        self.logger.info(f"[OK] Summary saved to {summary_file}")
        
        return str(report_file)


def main():
    """Main entry point for Stage C pipeline execution."""
    parser = argparse.ArgumentParser(description="Complete Stage C pipeline runner")
    parser.add_argument('--config', required=True, help='Path to Stage C configuration file')
    parser.add_argument('--root', help='Project root directory (overrides config)')
    parser.add_argument('--dry-run', action='store_true', help='Validate all phases without execution')
    parser.add_argument('--skip-optional', action='store_true', help='Skip optional pipeline phases')
    parser.add_argument('--resume-from-checkpoint', help='Resume from checkpoint file')
    parser.add_argument('--conservative-params', action='store_true', help='Use conservative parameters for faster execution')
    parser.add_argument('--clean-start', action='store_true', help='Clean start - remove existing outputs')
    parser.add_argument('--verbose', action='store_true', help='Enable verbose logging')
    
    args = parser.parse_args()
    
    try:
        # Initialize pipeline
        pipeline = StageCPipeline(args.config)
        
        if args.verbose:
            pipeline.logger.setLevel(logging.DEBUG)
        
        # Override root if provided
        if args.root:
            pipeline.config['paths']['root'] = args.root
        
        # Store config file path for phase execution
        pipeline.config['config_file'] = args.config
        
        # Clean start if requested
        if args.clean_start:
            pipeline.logger.info("Clean start requested - removing existing outputs")
            root_path = Path(pipeline.config['paths']['root'])
            
            # Remove output directories
            dirs_to_clean = [
                root_path / 'vectors',
                root_path / 'parameters',
                root_path / 'experiments' / 'runs',
                root_path / 'qc'
            ]
            
            for dir_path in dirs_to_clean:
                if dir_path.exists():
                    import shutil
                    shutil.rmtree(dir_path)
                    pipeline.logger.info(f"Cleaned directory: {dir_path}")
        
        # Run complete pipeline
        pipeline_summary = pipeline.run_complete_pipeline(
            dry_run=args.dry_run,
            skip_optional=args.skip_optional,
            resume_from_checkpoint=args.resume_from_checkpoint,
            conservative_params=args.conservative_params
        )
        
        # Save results
        results_file = pipeline.save_pipeline_results(pipeline_summary)
        
        # Exit with appropriate code
        if pipeline_summary['overall_success']:
            pipeline.logger.info("Complete Stage C pipeline completed successfully")
            pipeline.logger.info(f"Results saved to: {results_file}")
            sys.exit(0)
        else:
            pipeline.logger.error("Complete Stage C pipeline failed")
            pipeline.logger.error(f"Results saved to: {results_file}")
            sys.exit(1)
        
    except Exception as e:
        logging.error(f"Fatal error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
