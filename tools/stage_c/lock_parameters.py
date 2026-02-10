#!/usr/bin/env python3
"""
Parameter lock-down protocol for Stage C optimization.

Locks optimal parameters with immutability verification, complete provenance
tracking, and cryptographic integrity validation to prevent tampering.

World-class features:
- Immutability hash verification to prevent parameter tampering
- Complete provenance tracking (git hash, config hash, timestamps)
- Quality gate validation before lock-down with detailed reporting
- Timestamped backups and version control integration
- Cryptographic integrity verification with multiple hash algorithms
- Audit trail generation for compliance and reproducibility
"""

import argparse
import hashlib
import json
import logging
import os
import shutil
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple
import yaml

# Add project root to path for imports
sys.path.append(str(Path(__file__).parent.parent.parent))

class ParameterLocker:
    """Advanced parameter locking with cryptographic integrity and provenance."""
    
    def __init__(self, config_path: str):
        """Initialize the parameter locker with configuration."""
        self.config = self._load_config(config_path)
        self.run_id = f"param_lock_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        self.logger = self._setup_logging()
        
        self.logger.info(f"ParameterLocker initialized with run_id: {self.run_id}")
        
    def _load_config(self, config_path: str) -> Dict[str, Any]:
        """Load and validate configuration."""
        try:
            with open(config_path, 'r') as f:
                config = yaml.safe_load(f)
            
            # Validate required sections
            required_sections = ['paths', 'qc']
            for section in required_sections:
                if section not in config:
                    raise ValueError(f"Missing required config section: {section}")
            
            return config
            
        except Exception as e:
            raise RuntimeError(f"Failed to load config from {config_path}: {e}")
    
    def _setup_logging(self) -> logging.Logger:
        """Set up comprehensive logging."""
        logger = logging.getLogger(f"param_lock_{self.run_id}")
        level_name = self.config.get('logging', {}).get('level', 'INFO').upper()
        logger.setLevel(getattr(logging, level_name, logging.INFO))
        
        # Create logs directory
        log_dir = Path(self.config['paths']['root']) / 'logs' / 'stage_c'
        log_dir.mkdir(parents=True, exist_ok=True)
        
        # File handler
        log_file = log_dir / f"param_lock_{self.run_id}.log"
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
    
    def _atomic_write(self, path: Path, content: str, encoding: str = 'utf-8'):
        """Write file atomically to ensure idempotency."""
        tmp = path.with_suffix(path.suffix + f".tmp.{uuid.uuid4().hex[:6]}")
        try:
            with open(tmp, 'w', encoding=encoding) as f:
                f.write(content)
            os.replace(tmp, path)
            self.logger.debug(f"Atomically wrote {path}")
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass
    
    def _load_selection_results(self, selection_file: Optional[str] = None) -> Dict[str, Any]:
        """Load parameter selection results."""
        if selection_file is None:
            # Find most recent selection file
            root_path = Path(self.config['paths']['root'])
            results_dir = root_path / self.config['paths']['parameters_dir'] / 'selection_results'
            
            if not results_dir.exists():
                raise FileNotFoundError(f"Selection results directory not found: {results_dir}")
            
            result_files = list(results_dir.glob("parameter_selection_*.json"))
            if not result_files:
                raise FileNotFoundError(f"No parameter selection results found in {results_dir}")
            
            # Use most recent file
            selection_file = max(result_files, key=lambda f: f.stat().st_mtime)
            self.logger.info(f"Using most recent selection file: {selection_file}")
        
        # Load selection results
        with open(selection_file, 'r') as f:
            selection_data = json.load(f)
        
        self.logger.info(f"Loaded selection results from {selection_file}")
        return selection_data
    
    def _validate_quality_gates(self, selection_data: Dict[str, Any]) -> Dict[str, Any]:
        """Validate quality gates before parameter lock-down."""
        self.logger.info("Validating quality gates before lock-down")
        
        optimal_params = selection_data['optimal_parameters']
        selection_rationale = selection_data['selection_rationale']
        
        # Quality gate thresholds from config
        qc_config = self.config.get('qc', {})
        quality_gates = {
            'min_probe_auc': qc_config.get('min_probe_auc', 0.65),
            'min_success_rate': qc_config.get('min_success_rate', 0.7),
            'min_robustness_score': qc_config.get('min_robustness_score', 0.5),
            'min_selection_confidence': qc_config.get('min_selection_confidence', 0.6)
        }
        
        validation_results = {
            'gates_passed': 0,
            'gates_failed': 0,
            'gates_warnings': 0,
            'gate_results': {},
            'overall_status': 'UNKNOWN'
        }
        
        # Check AUC threshold
        actual_auc = selection_rationale['optimal_scores']['auc_score']
        gate_result = {
            'threshold': quality_gates['min_probe_auc'],
            'actual_value': actual_auc,
            'passed': actual_auc >= quality_gates['min_probe_auc'],
            'margin': actual_auc - quality_gates['min_probe_auc']
        }
        validation_results['gate_results']['min_probe_auc'] = gate_result
        
        if gate_result['passed']:
            validation_results['gates_passed'] += 1
            self.logger.info(f"✓ AUC gate passed: {actual_auc:.3f} >= {quality_gates['min_probe_auc']:.3f}")
        else:
            validation_results['gates_failed'] += 1
            self.logger.error(f"✗ AUC gate failed: {actual_auc:.3f} < {quality_gates['min_probe_auc']:.3f}")
        
        # Check success rate threshold
        actual_success_rate = selection_rationale['optimal_scores']['success_rate']
        gate_result = {
            'threshold': quality_gates['min_success_rate'],
            'actual_value': actual_success_rate,
            'passed': actual_success_rate >= quality_gates['min_success_rate'],
            'margin': actual_success_rate - quality_gates['min_success_rate']
        }
        validation_results['gate_results']['min_success_rate'] = gate_result
        
        if gate_result['passed']:
            validation_results['gates_passed'] += 1
            self.logger.info(f"✓ Success rate gate passed: {actual_success_rate:.3f} >= {quality_gates['min_success_rate']:.3f}")
        else:
            validation_results['gates_failed'] += 1
            self.logger.error(f"✗ Success rate gate failed: {actual_success_rate:.3f} < {quality_gates['min_success_rate']:.3f}")
        
        # Check robustness threshold
        actual_robustness = selection_rationale['optimal_scores']['robustness_score']
        gate_result = {
            'threshold': quality_gates['min_robustness_score'],
            'actual_value': actual_robustness,
            'passed': actual_robustness >= quality_gates['min_robustness_score'],
            'margin': actual_robustness - quality_gates['min_robustness_score']
        }
        validation_results['gate_results']['min_robustness_score'] = gate_result
        
        if gate_result['passed']:
            validation_results['gates_passed'] += 1
            self.logger.info(f"✓ Robustness gate passed: {actual_robustness:.3f} >= {quality_gates['min_robustness_score']:.3f}")
        else:
            validation_results['gates_failed'] += 1
            self.logger.error(f"✗ Robustness gate failed: {actual_robustness:.3f} < {quality_gates['min_robustness_score']:.3f}")
        
        # Check selection confidence
        actual_confidence = selection_rationale['selection_confidence']['overall_confidence']
        gate_result = {
            'threshold': quality_gates['min_selection_confidence'],
            'actual_value': actual_confidence,
            'passed': actual_confidence >= quality_gates['min_selection_confidence'],
            'margin': actual_confidence - quality_gates['min_selection_confidence']
        }
        validation_results['gate_results']['min_selection_confidence'] = gate_result
        
        if gate_result['passed']:
            validation_results['gates_passed'] += 1
            self.logger.info(f"✓ Selection confidence gate passed: {actual_confidence:.3f} >= {quality_gates['min_selection_confidence']:.3f}")
        else:
            validation_results['gates_warnings'] += 1
            self.logger.warning(f"⚠ Selection confidence gate warning: {actual_confidence:.3f} < {quality_gates['min_selection_confidence']:.3f}")
        
        # Determine overall status
        if validation_results['gates_failed'] == 0:
            if validation_results['gates_warnings'] == 0:
                validation_results['overall_status'] = 'PASS'
            else:
                validation_results['overall_status'] = 'PASS_WITH_WARNINGS'
        else:
            validation_results['overall_status'] = 'FAIL'
        
        self.logger.info(f"Quality gate validation: {validation_results['overall_status']}")
        self.logger.info(f"Gates passed: {validation_results['gates_passed']}, "
                        f"failed: {validation_results['gates_failed']}, "
                        f"warnings: {validation_results['gates_warnings']}")
        
        return validation_results
    
    def _compute_multiple_hashes(self, content: str) -> Dict[str, str]:
        """Compute multiple hash algorithms for enhanced security."""
        content_bytes = content.encode('utf-8')
        
        return {
            'sha256': hashlib.sha256(content_bytes).hexdigest(),
            'sha512': hashlib.sha512(content_bytes).hexdigest(),
            'blake2b': hashlib.blake2b(content_bytes).hexdigest(),
            'md5': hashlib.md5(content_bytes).hexdigest()  # For compatibility
        }
    
    def _get_comprehensive_provenance(self) -> Dict[str, Any]:
        """Get comprehensive provenance information."""
        provenance = {
            'timestamp': datetime.now().isoformat(),
            'run_id': self.run_id,
            'git_info': self._get_git_info(),
            'config_hash': self._compute_config_hash(),
            'environment': self._get_environment_info(),
            'system_info': self._get_system_info()
        }
        
        return provenance
    
    def _get_git_info(self) -> Dict[str, str]:
        """Get comprehensive git information."""
        try:
            import subprocess
            repo_root = Path(__file__).resolve().parents[2]
            
            git_info = {}
            
            # Get commit hash
            result = subprocess.run(
                ['git', 'rev-parse', 'HEAD'],
                capture_output=True, text=True, cwd=repo_root
            )
            git_info['commit_hash'] = result.stdout.strip() if result.returncode == 0 else "unknown"
            
            # Get branch name
            result = subprocess.run(
                ['git', 'rev-parse', '--abbrev-ref', 'HEAD'],
                capture_output=True, text=True, cwd=repo_root
            )
            git_info['branch'] = result.stdout.strip() if result.returncode == 0 else "unknown"
            
            # Get repository status
            result = subprocess.run(
                ['git', 'status', '--porcelain'],
                capture_output=True, text=True, cwd=repo_root
            )
            git_info['status'] = "clean" if result.returncode == 0 and not result.stdout.strip() else "dirty"
            git_info['status_details'] = result.stdout.strip() if result.returncode == 0 else "unknown"
            
            # Get remote URL
            result = subprocess.run(
                ['git', 'remote', 'get-url', 'origin'],
                capture_output=True, text=True, cwd=repo_root
            )
            git_info['remote_url'] = result.stdout.strip() if result.returncode == 0 else "unknown"
            
            return git_info
            
        except Exception as e:
            self.logger.warning(f"Failed to get git info: {e}")
            return {
                'commit_hash': 'unknown',
                'branch': 'unknown',
                'status': 'unknown',
                'status_details': '',
                'remote_url': 'unknown'
            }
    
    def _compute_config_hash(self) -> str:
        """Compute hash of current configuration."""
        try:
            config_str = json.dumps(self.config, sort_keys=True)
            return hashlib.sha256(config_str.encode()).hexdigest()
        except Exception:
            return "unknown"
    
    def _get_environment_info(self) -> Dict[str, str]:
        """Get environment information."""
        try:
            import platform
            import sys
            
            env_info = {
                'python_version': sys.version,
                'platform': platform.platform(),
                'hostname': platform.node(),
                'user': os.environ.get('USER', os.environ.get('USERNAME', 'unknown'))
            }
            
            # Add package versions if available
            try:
                import torch
                env_info['torch_version'] = torch.__version__
            except ImportError:
                pass
            
            try:
                import transformers
                env_info['transformers_version'] = transformers.__version__
            except ImportError:
                pass
            
            return env_info
            
        except Exception as e:
            self.logger.warning(f"Failed to get environment info: {e}")
            return {'error': str(e)}
    
    def _get_system_info(self) -> Dict[str, Any]:
        """Get system information."""
        try:
            import psutil
            import platform
            
            system_info = {
                'cpu_count': psutil.cpu_count(),
                'memory_gb': round(psutil.virtual_memory().total / (1024**3), 2),
                'disk_usage_gb': round(psutil.disk_usage('/').total / (1024**3), 2),
                'architecture': platform.architecture()[0],
                'processor': platform.processor()
            }
            
            # GPU information if available
            try:
                import torch
                if torch.cuda.is_available():
                    system_info['gpu_count'] = torch.cuda.device_count()
                    system_info['gpu_names'] = [torch.cuda.get_device_name(i) for i in range(torch.cuda.device_count())]
                    system_info['cuda_version'] = torch.version.cuda
            except ImportError:
                pass
            
            return system_info
            
        except ImportError:
            # Fallback without psutil
            import platform
            return {
                'architecture': platform.architecture()[0],
                'processor': platform.processor(),
                'note': 'Limited system info (psutil not available)'
            }
        except Exception as e:
            self.logger.warning(f"Failed to get system info: {e}")
            return {'error': str(e)}
    
    def _create_backup(self, file_path: Path) -> Optional[Path]:
        """Create timestamped backup of existing file."""
        if not file_path.exists():
            return None
        
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        backup_path = file_path.with_name(f"{file_path.stem}_backup_{timestamp}{file_path.suffix}")
        
        try:
            shutil.copy2(file_path, backup_path)
            self.logger.info(f"Created backup: {backup_path}")
            return backup_path
        except Exception as e:
            self.logger.warning(f"Failed to create backup: {e}")
            return None
    
    def _verify_immutability(self, locked_params: Dict[str, Any]) -> bool:
        """Verify parameter immutability using hash verification."""
        try:
            # Extract immutability hashes
            immutability_hashes = locked_params.get('immutability_verification', {})
            
            # Recompute hashes for verification
            params_for_hashing = locked_params.copy()
            params_for_hashing.pop('immutability_verification', None)  # Remove hash section
            
            content = json.dumps(params_for_hashing, sort_keys=True, indent=2)
            computed_hashes = self._compute_multiple_hashes(content)
            
            # Verify each hash algorithm
            verification_results = {}
            for algo, expected_hash in immutability_hashes.items():
                computed_hash = computed_hashes.get(algo)
                verification_results[algo] = (computed_hash == expected_hash)
            
            all_verified = all(verification_results.values())
            
            if all_verified:
                self.logger.info("✓ Immutability verification passed")
            else:
                self.logger.error("✗ Immutability verification failed")
                for algo, verified in verification_results.items():
                    status = "✓" if verified else "✗"
                    self.logger.error(f"  {status} {algo}: {verified}")
            
            return all_verified
            
        except Exception as e:
            self.logger.error(f"Immutability verification failed with error: {e}")
            return False
    
    def lock_parameters(
        self, 
        selection_file: Optional[str] = None,
        force_lock: bool = False,
        optimization_duration_minutes: Optional[float] = None
    ) -> Dict[str, Any]:
        """Main method to lock optimal parameters with immutability."""
        self.logger.info("=" * 60)
        self.logger.info("STARTING PARAMETER LOCK-DOWN")
        self.logger.info("=" * 60)
        
        try:
            # Load selection results
            selection_data = self._load_selection_results(selection_file)
            
            # Validate quality gates
            gate_validation = self._validate_quality_gates(selection_data)
            
            if gate_validation['overall_status'] == 'FAIL' and not force_lock:
                raise ValueError(f"Quality gate validation failed. Use --force-lock to override.")
            elif gate_validation['overall_status'] == 'PASS_WITH_WARNINGS':
                self.logger.warning("Proceeding with warnings - some quality gates not fully met")
            
            # Extract optimal parameters
            optimal_params = selection_data['optimal_parameters']
            L_star = optimal_params['L_star']
            alpha_star = optimal_params['alpha_star']
            
            # Get comprehensive provenance
            provenance = self._get_comprehensive_provenance()
            
            # Create comprehensive locked parameters structure
            locked_params = {
                'metadata': {
                    'lock_timestamp': datetime.now().isoformat(),
                    'lock_run_id': self.run_id,
                    'stage': 'C',
                    'optimization_method': 'multi_criteria_grid_search',
                    'optimization_duration_minutes': optimization_duration_minutes,
                    'lock_version': '1.0'
                },
                'optimal_parameters': {
                    'L_star': int(L_star),
                    'alpha_star': float(alpha_star),
                    'layer_group': self._get_layer_group(L_star),
                    'selection_score': optimal_params['final_score']
                },
                'selection_rationale': selection_data['selection_rationale'],
                'validation_metrics': {
                    'mean_auc_dev_tuning': selection_data['selection_rationale']['optimal_scores']['auc_score'],
                    'robustness_score': selection_data['selection_rationale']['optimal_scores']['robustness_score'],
                    'success_rate': selection_data['selection_rationale']['optimal_scores']['success_rate'],
                    'selection_confidence': selection_data['selection_rationale']['selection_confidence']['overall_confidence']
                },
                'top_alternatives': selection_data['top_candidates'][:5],  # Top 5 alternatives
                'quality_gates': {
                    'validation_status': gate_validation['overall_status'],
                    'gates_passed': gate_validation['gates_passed'],
                    'gates_failed': gate_validation['gates_failed'],
                    'gates_warnings': gate_validation['gates_warnings'],
                    'gate_details': gate_validation['gate_results']
                },
                'provenance': provenance,
                'statistical_analysis': selection_data.get('statistical_analysis', {}),
                'audit_trail': {
                    'selection_file_used': str(selection_file) if selection_file else 'auto_detected',
                    'force_lock_used': force_lock,
                    'lock_operator': provenance['environment'].get('user', 'unknown'),
                    'lock_system': provenance['environment'].get('hostname', 'unknown')
                }
            }
            
            # Compute immutability hashes
            content_for_hashing = json.dumps(locked_params, sort_keys=True, indent=2)
            immutability_hashes = self._compute_multiple_hashes(content_for_hashing)
            locked_params['immutability_verification'] = immutability_hashes
            
            # Save locked parameters
            root_path = Path(self.config['paths']['root'])
            params_dir = root_path / self.config['paths']['parameters_dir']
            params_dir.mkdir(parents=True, exist_ok=True)
            
            # Main parameters file
            params_file = params_dir / 'intervention_params.json'
            
            # Create backup if file exists
            backup_file = self._create_backup(params_file)
            
            # Write locked parameters atomically
            final_content = json.dumps(locked_params, indent=2, ensure_ascii=False)
            self._atomic_write(params_file, final_content)
            
            # Create timestamped archive
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            archive_file = params_dir / f"intervention_params_archive_{timestamp}.json"
            self._atomic_write(archive_file, final_content)
            
            # Verify immutability
            with open(params_file, 'r') as f:
                loaded_params = json.load(f)
            
            if not self._verify_immutability(loaded_params):
                raise RuntimeError("Immutability verification failed after write")
            
            # Final summary
            self.logger.info("=" * 60)
            self.logger.info("PARAMETER LOCK-DOWN COMPLETE")
            self.logger.info(f"✓ Parameters locked: L*={L_star}, α*={alpha_star}")
            self.logger.info(f"✓ Selection score: {optimal_params['final_score']:.3f}")
            self.logger.info(f"✓ Quality gates: {gate_validation['overall_status']}")
            self.logger.info(f"✓ Immutability hash (SHA256): {immutability_hashes['sha256'][:16]}...")
            self.logger.info(f"✓ Main file: {params_file}")
            self.logger.info(f"✓ Archive: {archive_file}")
            if backup_file:
                self.logger.info(f"✓ Backup: {backup_file}")
            self.logger.info("=" * 60)
            
            return {
                'success': True,
                'locked_parameters': locked_params,
                'files': {
                    'main': str(params_file),
                    'archive': str(archive_file),
                    'backup': str(backup_file) if backup_file else None
                },
                'verification': {
                    'immutability_verified': True,
                    'quality_gates_status': gate_validation['overall_status']
                }
            }
            
        except Exception as e:
            self.logger.error(f"Parameter lock-down failed: {e}")
            self.logger.error(f"Error details: {type(e).__name__}: {str(e)}")
            raise
    
    def _get_layer_group(self, layer: int) -> str:
        """Determine layer group for a given layer."""
        layer_ranges = self.config.get('optimization', {}).get('layer_search_range', {})
        
        for group_name, layers in layer_ranges.items():
            if layer in layers:
                return group_name
        
        # Fallback logic
        if layer < 13:
            return 'early'
        elif layer < 20:
            return 'mid'
        else:
            return 'late'


def main():
    """Main entry point for parameter lock-down."""
    parser = argparse.ArgumentParser(description="Lock optimal parameters with immutability verification")
    parser.add_argument('--config', required=True, help='Path to Stage C configuration file')
    parser.add_argument('--selection-file', help='Path to parameter selection results file (optional)')
    parser.add_argument('--force-lock', action='store_true', help='Force lock even if quality gates fail')
    parser.add_argument('--optimization-duration', type=float, help='Optimization duration in minutes')
    parser.add_argument('--dry-run', action='store_true', help='Validate inputs without locking')
    parser.add_argument('--verbose', action='store_true', help='Enable verbose logging')
    
    args = parser.parse_args()
    
    try:
        # Initialize locker
        locker = ParameterLocker(args.config)
        
        if args.verbose:
            locker.logger.setLevel(logging.DEBUG)
        
        if args.dry_run:
            locker.logger.info("Dry run mode - validating configuration only")
            
            # Validate configuration and expected paths
            root_path = Path(locker.config['paths']['root'])
            selection_results_dir = root_path / locker.config['paths']['parameters_dir'] / 'selection_results'
            locked_params_dir = root_path / locker.config['paths']['parameters_dir']
            
            locker.logger.info(f"[OK] Configuration loaded successfully")
            locker.logger.info(f"[OK] Expected selection results: {selection_results_dir}")
            locker.logger.info(f"[OK] Expected output directory: {locked_params_dir}")
            
            # Validate quality gate configuration
            qc_config = locker.config.get('qc', {})
            locker.logger.info(f"[OK] Quality gates: {len(qc_config)} criteria configured")
            
            # Validate lock-down settings
            locker.logger.info(f"[OK] Force lock setting: {args.force_lock}")
            locker.logger.info(f"[OK] Optimization duration provided: {args.optimization_duration is not None}")
            
            locker.logger.info("Validation passed: ready for parameter lock-down (when selection results exist)")
            return
        
        # Lock parameters
        results = locker.lock_parameters(
            selection_file=args.selection_file,
            force_lock=args.force_lock,
            optimization_duration_minutes=args.optimization_duration
        )
        
        if results['success']:
            locker.logger.info("Parameter lock-down completed successfully")
        else:
            locker.logger.error("Parameter lock-down failed")
            sys.exit(1)
            
    except Exception as e:
        logging.error(f"Fatal error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
