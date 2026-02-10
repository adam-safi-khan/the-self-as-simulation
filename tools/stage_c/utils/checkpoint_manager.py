#!/usr/bin/env python3
"""
Checkpoint Manager for Grid Search Operations

Provides robust checkpointing functionality with incremental saves, resume capabilities,
and comprehensive error handling. Ensures zero progress loss during long-running grid searches.

Features:
- Incremental result saves after each parameter combination
- Automatic resume from latest checkpoint
- Progress tracking with detailed manifests
- Atomic file operations with backup/recovery
- Comprehensive validation and integrity checks
"""

import json
import hashlib
import shutil
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple
import logging


class CheckpointManager:
    """Manages checkpointing for long-running grid search operations."""
    
    def __init__(self, run_id: str, checkpoint_root: Path, logger: logging.Logger):
        """Initialize checkpoint manager.
        
        Args:
            run_id: Unique identifier for this run
            checkpoint_root: Root directory for checkpoint storage
            logger: Logger instance for status reporting
        """
        self.run_id = run_id
        self.logger = logger
        self.checkpoint_root = Path(checkpoint_root)
        
        # Create checkpoint directory structure
        self.checkpoint_dir = self.checkpoint_root / f"grid_search_checkpoints" / self.run_id
        self.results_dir = self.checkpoint_dir / "results"
        self.metadata_dir = self.checkpoint_dir / "metadata"
        
        # Create directories with robust error handling
        self._create_checkpoint_directories()
        
        # Initialize checkpoint state
        self.progress_manifest_path = self.checkpoint_dir / "progress_manifest.json"
        self.best_results_path = self.checkpoint_dir / "best_results.json"
        self.config_snapshot_path = self.metadata_dir / "config_snapshot.json"
        
        # Load existing progress if resuming
        self.completed_combinations = set()
        self.progress_data = self._load_progress_manifest()
        self.best_so_far = self._load_best_results()
        
        self.logger.info(f"CheckpointManager initialized: {self.checkpoint_dir}")
        
    def _create_checkpoint_directories(self):
        """Create checkpoint directory structure with comprehensive error handling."""
        directories = [self.checkpoint_dir, self.results_dir, self.metadata_dir]
        
        for directory in directories:
            try:
                directory.mkdir(parents=True, exist_ok=True)
                # Test write permissions
                test_file = directory / f".write_test_{uuid.uuid4().hex[:8]}"
                test_file.write_text("test")
                test_file.unlink()
                
            except PermissionError:
                raise RuntimeError(f"Permission denied creating checkpoint directory: {directory}")
            except OSError as e:
                raise RuntimeError(f"Failed to create checkpoint directory {directory}: {e}")
        
        self.logger.info(f"Checkpoint directories created: {self.checkpoint_dir}")
    
    def _load_progress_manifest(self) -> Dict[str, Any]:
        """Load existing progress manifest or create new one."""
        if self.progress_manifest_path.exists():
            try:
                with open(self.progress_manifest_path, 'r') as f:
                    manifest = json.load(f)
                
                # Load completed combinations
                self.completed_combinations = set(manifest.get('completed_combinations', []))
                
                self.logger.info(f"Resumed from checkpoint: {len(self.completed_combinations)} combinations completed")
                return manifest
                
            except (json.JSONDecodeError, KeyError) as e:
                self.logger.warning(f"Corrupted progress manifest, starting fresh: {e}")
                return self._create_fresh_manifest()
        else:
            return self._create_fresh_manifest()
    
    def _create_fresh_manifest(self) -> Dict[str, Any]:
        """Create fresh progress manifest."""
        manifest = {
            'run_id': self.run_id,
            'created_at': datetime.now().isoformat(),
            'total_combinations': 0,
            'completed_combinations': [],
            'current_best': None,
            'checkpoints_saved': 0,
            'last_updated': datetime.now().isoformat()
        }
        return manifest
    
    def _load_best_results(self) -> Optional[Dict[str, Any]]:
        """Load best results so far."""
        if self.best_results_path.exists():
            try:
                with open(self.best_results_path, 'r') as f:
                    best_results = json.load(f)
                
                self.logger.info(f"Loaded best results: AUC={best_results.get('mean_auc', 0):.3f}")
                return best_results
                
            except (json.JSONDecodeError, KeyError) as e:
                self.logger.warning(f"Corrupted best results file: {e}")
                return None
        else:
            return None
    
    def save_config_snapshot(self, config: Dict[str, Any]):
        """Save configuration snapshot for reproducibility."""
        try:
            config_with_metadata = {
                'timestamp': datetime.now().isoformat(),
                'run_id': self.run_id,
                'config_hash': hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest(),
                'config': config
            }
            
            self._atomic_write(self.config_snapshot_path, json.dumps(config_with_metadata, indent=2))
            self.logger.debug(f"Config snapshot saved: {self.config_snapshot_path}")
            
        except Exception as e:
            self.logger.error(f"Failed to save config snapshot: {e}")
    
    def is_combination_completed(self, param_id: str) -> bool:
        """Check if parameter combination has already been completed."""
        return param_id in self.completed_combinations
    
    def save_combination_result(self, result: Dict[str, Any]) -> bool:
        """Save individual parameter combination result.
        
        Args:
            result: Complete result dictionary for one parameter combination
            
        Returns:
            True if saved successfully, False otherwise
        """
        param_id = result.get('param_id')
        if not param_id:
            self.logger.error("Result missing param_id, cannot save")
            return False
        
        try:
            # Save individual result file
            result_file = self.results_dir / f"{param_id}_result.json"
            result_with_metadata = {
                'saved_at': datetime.now().isoformat(),
                'param_id': param_id,
                'result': result
            }
            
            self._atomic_write(result_file, json.dumps(result_with_metadata, indent=2, default=self._json_serializer))
            
            # Update completed combinations
            self.completed_combinations.add(param_id)
            
            # Update progress manifest
            self._update_progress_manifest(result)
            
            # Update best results if this is better
            self._update_best_results(result)
            
            self.logger.debug(f"Saved result for {param_id}")
            return True
            
        except Exception as e:
            self.logger.error(f"Failed to save result for {param_id}: {e}")
            return False
    
    def _update_progress_manifest(self, result: Dict[str, Any]):
        """Update progress manifest with latest result."""
        try:
            self.progress_data['completed_combinations'] = list(self.completed_combinations)
            self.progress_data['checkpoints_saved'] = len(self.completed_combinations)
            self.progress_data['last_updated'] = datetime.now().isoformat()
            
            # Update current best summary
            if self.best_so_far:
                self.progress_data['current_best'] = {
                    'param_id': self.best_so_far.get('param_id'),
                    'mean_auc': self.best_so_far.get('mean_auc'),
                    'layer': self.best_so_far.get('layer'),
                    'alpha': self.best_so_far.get('alpha')
                }
            
            self._atomic_write(self.progress_manifest_path, json.dumps(self.progress_data, indent=2))
            
        except Exception as e:
            self.logger.error(f"Failed to update progress manifest: {e}")
    
    def _update_best_results(self, result: Dict[str, Any]):
        """Update best results if current result is better."""
        try:
            current_auc = result.get('aggregate_metrics', {}).get('mean_auc', 0.0)
            
            if self.best_so_far is None or current_auc > self.best_so_far.get('mean_auc', 0.0):
                self.best_so_far = {
                    'param_id': result.get('param_id'),
                    'layer': result.get('layer'),
                    'alpha': result.get('alpha'),
                    'layer_group': result.get('layer_group'),
                    'mean_auc': current_auc,
                    'aggregate_metrics': result.get('aggregate_metrics', {}),
                    'updated_at': datetime.now().isoformat()
                }
                
                self._atomic_write(self.best_results_path, json.dumps(self.best_so_far, indent=2, default=self._json_serializer))
                
                self.logger.info(f"New best result: {result.get('param_id')} with AUC={current_auc:.3f}")
                
        except Exception as e:
            self.logger.error(f"Failed to update best results: {e}")
    
    def load_existing_results(self) -> List[Dict[str, Any]]:
        """Load all existing results for resume operations."""
        results = []
        
        if not self.results_dir.exists():
            return results
        
        for result_file in self.results_dir.glob("*_result.json"):
            try:
                with open(result_file, 'r') as f:
                    result_data = json.load(f)
                
                # Extract the actual result from the wrapper
                result = result_data.get('result', {})
                if result:
                    results.append(result)
                    
            except (json.JSONDecodeError, KeyError) as e:
                self.logger.warning(f"Corrupted result file {result_file}: {e}")
                continue
        
        self.logger.info(f"Loaded {len(results)} existing results")
        return results
    
    def get_resume_info(self) -> Dict[str, Any]:
        """Get information about resumable state."""
        return {
            'run_id': self.run_id,
            'checkpoint_dir': str(self.checkpoint_dir),
            'completed_combinations': len(self.completed_combinations),
            'completed_param_ids': list(self.completed_combinations),
            'best_so_far': self.best_so_far,
            'can_resume': len(self.completed_combinations) > 0,
            'last_updated': self.progress_data.get('last_updated')
        }
    
    def finalize_checkpoint(self, total_combinations: int, final_results: List[Dict[str, Any]]):
        """Finalize checkpoint with complete results."""
        try:
            # Update progress manifest with final state
            self.progress_data.update({
                'total_combinations': total_combinations,
                'completed_combinations': list(self.completed_combinations),
                'checkpoints_saved': len(self.completed_combinations),
                'finalized_at': datetime.now().isoformat(),
                'status': 'completed'
            })
            
            self._atomic_write(self.progress_manifest_path, json.dumps(self.progress_data, indent=2))
            
            # Save final aggregated results
            final_results_file = self.checkpoint_dir / "final_results.json"
            final_package = {
                'metadata': {
                    'run_id': self.run_id,
                    'finalized_at': datetime.now().isoformat(),
                    'total_combinations': total_combinations,
                    'successful_combinations': len(final_results)
                },
                'best_result': self.best_so_far,
                'all_results': final_results
            }
            
            self._atomic_write(final_results_file, json.dumps(final_package, indent=2, default=self._json_serializer))
            
            self.logger.info(f"Checkpoint finalized: {len(final_results)} results saved")
            
        except Exception as e:
            self.logger.error(f"Failed to finalize checkpoint: {e}")
    
    def cleanup_checkpoint(self, keep_final: bool = True):
        """Clean up checkpoint directory, optionally keeping final results."""
        try:
            if keep_final:
                # Keep final_results.json and best_results.json, remove individual files
                for result_file in self.results_dir.glob("*_result.json"):
                    result_file.unlink()
                
                self.logger.info("Cleaned up individual checkpoint files, kept final results")
            else:
                # Remove entire checkpoint directory
                shutil.rmtree(self.checkpoint_dir)
                self.logger.info(f"Removed checkpoint directory: {self.checkpoint_dir}")
                
        except Exception as e:
            self.logger.error(f"Failed to cleanup checkpoint: {e}")
    
    def _atomic_write(self, file_path: Path, content: str):
        """Write file atomically to prevent corruption."""
        temp_file = file_path.with_suffix(f"{file_path.suffix}.tmp.{uuid.uuid4().hex[:8]}")
        
        try:
            temp_file.write_text(content, encoding='utf-8')
            temp_file.replace(file_path)  # Atomic on most filesystems
            
        except Exception as e:
            # Clean up temp file if it exists
            if temp_file.exists():
                try:
                    temp_file.unlink()
                except Exception:
                    pass
            raise e
    
    def _json_serializer(self, obj):
        """JSON serializer for numpy and other types."""
        import numpy as np
        
        if isinstance(obj, np.generic):
            return obj.item()
        elif isinstance(obj, np.ndarray):
            return obj.tolist()
        elif hasattr(obj, 'isoformat'):  # datetime objects
            return obj.isoformat()
        else:
            return str(obj)


def find_latest_checkpoint(checkpoint_root: Path, logger: logging.Logger) -> Optional[str]:
    """Find the most recent checkpoint that can be resumed.
    
    Args:
        checkpoint_root: Root directory containing checkpoints
        logger: Logger for status reporting
        
    Returns:
        run_id of the most recent resumable checkpoint, or None if none found
    """
    checkpoints_dir = checkpoint_root / "grid_search_checkpoints"
    
    if not checkpoints_dir.exists():
        logger.info("No checkpoints directory found")
        return None
    
    latest_checkpoint = None
    latest_time = None
    
    for checkpoint_dir in checkpoints_dir.iterdir():
        if not checkpoint_dir.is_dir():
            continue
        
        progress_file = checkpoint_dir / "progress_manifest.json"
        if not progress_file.exists():
            continue
        
        try:
            with open(progress_file, 'r') as f:
                progress = json.load(f)
            
            # Check if this checkpoint has any completed work
            completed = progress.get('completed_combinations', [])
            if not completed:
                continue
            
            # Get last updated time
            last_updated = progress.get('last_updated')
            if not last_updated:
                continue
            
            # Parse timestamp
            try:
                updated_time = datetime.fromisoformat(last_updated.replace('Z', '+00:00'))
            except ValueError:
                continue
            
            if latest_time is None or updated_time > latest_time:
                latest_time = updated_time
                latest_checkpoint = checkpoint_dir.name
                
        except (json.JSONDecodeError, KeyError) as e:
            logger.warning(f"Invalid checkpoint {checkpoint_dir}: {e}")
            continue
    
    if latest_checkpoint:
        logger.info(f"Found latest checkpoint: {latest_checkpoint} (updated: {latest_time})")
    else:
        logger.info("No resumable checkpoints found")
    
    return latest_checkpoint


def validate_checkpoint_integrity(checkpoint_dir: Path, logger: logging.Logger) -> Dict[str, Any]:
    """Validate checkpoint integrity and return status report.
    
    Args:
        checkpoint_dir: Path to specific checkpoint directory
        logger: Logger for status reporting
        
    Returns:
        Dictionary with validation results and recommendations
    """
    validation = {
        'valid': False,
        'errors': [],
        'warnings': [],
        'stats': {},
        'recommendations': []
    }
    
    try:
        # Check directory structure
        required_dirs = ['results', 'metadata']
        for req_dir in required_dirs:
            dir_path = checkpoint_dir / req_dir
            if not dir_path.exists():
                validation['errors'].append(f"Missing required directory: {req_dir}")
        
        # Check progress manifest
        progress_file = checkpoint_dir / "progress_manifest.json"
        if not progress_file.exists():
            validation['errors'].append("Missing progress manifest")
        else:
            try:
                with open(progress_file, 'r') as f:
                    progress = json.load(f)
                
                validation['stats']['completed_combinations'] = len(progress.get('completed_combinations', []))
                validation['stats']['last_updated'] = progress.get('last_updated')
                
            except json.JSONDecodeError:
                validation['errors'].append("Corrupted progress manifest")
        
        # Check individual result files
        results_dir = checkpoint_dir / "results"
        if results_dir.exists():
            result_files = list(results_dir.glob("*_result.json"))
            validation['stats']['result_files'] = len(result_files)
            
            # Validate a sample of result files
            corrupted_files = 0
            for result_file in result_files[:10]:  # Sample first 10
                try:
                    with open(result_file, 'r') as f:
                        json.load(f)
                except json.JSONDecodeError:
                    corrupted_files += 1
            
            if corrupted_files > 0:
                validation['warnings'].append(f"{corrupted_files} corrupted result files detected")
        
        # Check best results
        best_file = checkpoint_dir / "best_results.json"
        if best_file.exists():
            try:
                with open(best_file, 'r') as f:
                    best = json.load(f)
                validation['stats']['best_auc'] = best.get('mean_auc', 0)
            except json.JSONDecodeError:
                validation['warnings'].append("Corrupted best results file")
        
        # Determine validity
        validation['valid'] = len(validation['errors']) == 0
        
        # Generate recommendations
        if validation['valid']:
            if validation['stats'].get('completed_combinations', 0) > 0:
                validation['recommendations'].append("Checkpoint is valid and can be resumed")
            else:
                validation['recommendations'].append("Checkpoint is valid but has no completed work")
        else:
            validation['recommendations'].append("Checkpoint is corrupted and should not be used")
        
    except Exception as e:
        validation['errors'].append(f"Validation failed: {e}")
    
    return validation
