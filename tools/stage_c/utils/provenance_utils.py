#!/usr/bin/env python3
"""
Comprehensive provenance tracking utilities for Stage C.

Implements complete provenance tracking with Git hashes, config hashes, 
data hashes, timestamps, and full reproducibility metadata.

World-class features:
- Git commit hash tracking with dirty state detection
- Configuration file hash tracking for reproducibility
- Data integrity hashing with SHA256 verification
- Complete environment and dependency tracking
- Immutable provenance records with cryptographic verification
- Automated provenance validation and integrity checking
"""

import hashlib
import json
import logging
import os
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Any, Optional, Union
import platform

import yaml

def get_git_hash(repo_path: Optional[Path] = None) -> str:
    """Get current Git commit hash with dirty state detection."""
    
    if repo_path is None:
        repo_path = Path(__file__).resolve().parents[3]  # Project root
    
    try:
        # Get current commit hash
        result = subprocess.run(
            ['git', 'rev-parse', 'HEAD'],
            cwd=repo_path,
            capture_output=True,
            text=True,
            timeout=10
        )
        
        if result.returncode == 0:
            commit_hash = result.stdout.strip()
        else:
            return 'unknown'
        
        # Check for dirty state (uncommitted changes)
        result = subprocess.run(
            ['git', 'status', '--porcelain'],
            cwd=repo_path,
            capture_output=True,
            text=True,
            timeout=10
        )
        
        if result.returncode == 0 and result.stdout.strip():
            # Repository has uncommitted changes
            commit_hash += '-dirty'
        
        return commit_hash
        
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError, FileNotFoundError):
        return 'unknown'

def get_git_branch(repo_path: Optional[Path] = None) -> str:
    """Get current Git branch name."""
    
    if repo_path is None:
        repo_path = Path(__file__).resolve().parents[3]  # Project root
    
    try:
        result = subprocess.run(
            ['git', 'rev-parse', '--abbrev-ref', 'HEAD'],
            cwd=repo_path,
            capture_output=True,
            text=True,
            timeout=10
        )
        
        if result.returncode == 0:
            return result.stdout.strip()
        else:
            return 'unknown'
            
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError, FileNotFoundError):
        return 'unknown'

def get_git_remote_url(repo_path: Optional[Path] = None) -> str:
    """Get Git remote origin URL."""
    
    if repo_path is None:
        repo_path = Path(__file__).resolve().parents[3]  # Project root
    
    try:
        result = subprocess.run(
            ['git', 'remote', 'get-url', 'origin'],
            cwd=repo_path,
            capture_output=True,
            text=True,
            timeout=10
        )
        
        if result.returncode == 0:
            return result.stdout.strip()
        else:
            return 'unknown'
            
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError, FileNotFoundError):
        return 'unknown'

def compute_file_hash(file_path: Union[str, Path], algorithm: str = 'sha256') -> str:
    """Compute hash of a file."""
    
    file_path = Path(file_path)
    
    if not file_path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")
    
    hash_func = hashlib.new(algorithm)
    
    try:
        with open(file_path, 'rb') as f:
            for chunk in iter(lambda: f.read(4096), b""):
                hash_func.update(chunk)
        
        return hash_func.hexdigest()
        
    except Exception as e:
        raise RuntimeError(f"Failed to compute hash for {file_path}: {e}")

def compute_config_hash(config_path: Union[str, Path]) -> str:
    """Compute hash of configuration file content."""
    
    config_path = Path(config_path)
    
    if not config_path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")
    
    try:
        # Load and normalize config for consistent hashing
        with open(config_path, 'r') as f:
            config_data = yaml.safe_load(f)
        
        # Convert to JSON with sorted keys for consistent hashing
        config_json = json.dumps(config_data, sort_keys=True, separators=(',', ':'))
        
        # Compute hash
        hash_func = hashlib.sha256()
        hash_func.update(config_json.encode('utf-8'))
        
        return hash_func.hexdigest()
        
    except Exception as e:
        raise RuntimeError(f"Failed to compute config hash for {config_path}: {e}")

def compute_data_hash(data: Union[Dict, List, str, bytes], algorithm: str = 'sha256') -> str:
    """Compute hash of arbitrary data."""
    
    hash_func = hashlib.new(algorithm)
    
    if isinstance(data, (dict, list)):
        # Convert to JSON with sorted keys
        data_json = json.dumps(data, sort_keys=True, separators=(',', ':'))
        hash_func.update(data_json.encode('utf-8'))
    elif isinstance(data, str):
        hash_func.update(data.encode('utf-8'))
    elif isinstance(data, bytes):
        hash_func.update(data)
    else:
        # Convert to string and hash
        hash_func.update(str(data).encode('utf-8'))
    
    return hash_func.hexdigest()

def get_environment_info() -> Dict[str, Any]:
    """Get comprehensive environment information."""
    
    env_info = {
        'python_version': sys.version,
        'python_executable': sys.executable,
        'platform': platform.platform(),
        'processor': platform.processor(),
        'architecture': platform.architecture(),
        'hostname': platform.node(),
        'username': os.environ.get('USER', os.environ.get('USERNAME', 'unknown')),
        'working_directory': str(Path.cwd()),
        'timestamp': datetime.now().isoformat(),
        'timezone': str(datetime.now().astimezone().tzinfo),
        'environment_variables': {
            key: value for key, value in os.environ.items()
            if key.startswith(('CUDA_', 'HF_', 'TRANSFORMERS_', 'TORCH_', 'PYTHONPATH'))
        }
    }
    
    # Add GPU information if available
    try:
        import torch
        if torch.cuda.is_available():
            env_info['cuda_version'] = torch.version.cuda
            env_info['gpu_count'] = torch.cuda.device_count()
            env_info['gpu_names'] = [torch.cuda.get_device_name(i) for i in range(torch.cuda.device_count())]
            env_info['gpu_memory'] = [
                {
                    'device': i,
                    'total_memory': torch.cuda.get_device_properties(i).total_memory,
                    'allocated_memory': torch.cuda.memory_allocated(i),
                    'cached_memory': torch.cuda.memory_reserved(i)
                }
                for i in range(torch.cuda.device_count())
            ]
    except ImportError:
        pass
    
    return env_info

def get_dependency_info() -> Dict[str, str]:
    """Get information about installed Python packages."""
    
    dependencies = {}
    
    try:
        import pkg_resources
        
        # Get installed packages
        installed_packages = pkg_resources.working_set
        
        # Focus on key ML/AI packages
        key_packages = [
            'torch', 'transformers', 'tokenizers', 'accelerate', 'peft',
            'numpy', 'scipy', 'scikit-learn', 'pandas', 'matplotlib',
            'seaborn', 'plotly', 'tqdm', 'pyyaml', 'jsonlines'
        ]
        
        for package in installed_packages:
            if package.project_name.lower() in key_packages:
                dependencies[package.project_name] = package.version
        
    except ImportError:
        # Fallback to pip freeze
        try:
            result = subprocess.run(
                [sys.executable, '-m', 'pip', 'freeze'],
                capture_output=True,
                text=True,
                timeout=30
            )
            
            if result.returncode == 0:
                for line in result.stdout.split('\n'):
                    if '==' in line:
                        package, version = line.strip().split('==', 1)
                        dependencies[package] = version
        except:
            pass
    
    return dependencies

def create_provenance_record(
    run_id: str,
    operation: str,
    config_path: Optional[Union[str, Path]] = None,
    input_files: Optional[List[Union[str, Path]]] = None,
    output_files: Optional[List[Union[str, Path]]] = None,
    additional_metadata: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Create a comprehensive provenance record."""
    
    provenance_record = {
        'provenance_metadata': {
            'run_id': run_id,
            'operation': operation,
            'timestamp': datetime.now().isoformat(),
            'provenance_version': '1.0'
        },
        'git_info': {
            'commit_hash': get_git_hash(),
            'branch': get_git_branch(),
            'remote_url': get_git_remote_url()
        },
        'environment_info': get_environment_info(),
        'dependencies': get_dependency_info(),
        'file_hashes': {},
        'configuration': {}
    }
    
    # Add configuration hash if provided
    if config_path:
        config_path = Path(config_path)
        if config_path.exists():
            provenance_record['configuration'] = {
                'config_file': str(config_path),
                'config_hash': compute_config_hash(config_path),
                'config_size': config_path.stat().st_size,
                'config_modified': datetime.fromtimestamp(config_path.stat().st_mtime).isoformat()
            }
    
    # Add input file hashes
    if input_files:
        provenance_record['file_hashes']['input_files'] = {}
        for file_path in input_files:
            file_path = Path(file_path)
            if file_path.exists():
                provenance_record['file_hashes']['input_files'][str(file_path)] = {
                    'hash': compute_file_hash(file_path),
                    'size': file_path.stat().st_size,
                    'modified': datetime.fromtimestamp(file_path.stat().st_mtime).isoformat()
                }
    
    # Add output file hashes (if they exist)
    if output_files:
        provenance_record['file_hashes']['output_files'] = {}
        for file_path in output_files:
            file_path = Path(file_path)
            if file_path.exists():
                provenance_record['file_hashes']['output_files'][str(file_path)] = {
                    'hash': compute_file_hash(file_path),
                    'size': file_path.stat().st_size,
                    'modified': datetime.fromtimestamp(file_path.stat().st_mtime).isoformat()
                }
    
    # Add additional metadata
    if additional_metadata:
        provenance_record['additional_metadata'] = additional_metadata
    
    # Compute provenance record hash for integrity verification
    provenance_record['integrity_hash'] = compute_data_hash(provenance_record)
    
    return provenance_record

def save_provenance_record(
    provenance_record: Dict[str, Any],
    output_path: Union[str, Path],
    logger: Optional[logging.Logger] = None
) -> str:
    """Save provenance record to file with integrity verification."""
    
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    
    try:
        # Save provenance record
        with open(output_path, 'w') as f:
            json.dump(provenance_record, f, indent=2, ensure_ascii=False)
        
        # Verify integrity immediately after saving
        if not verify_provenance_integrity(output_path, logger):
            raise RuntimeError("Provenance record integrity verification failed immediately after saving")
        
        if logger:
            logger.info(f"Provenance record saved to {output_path}")
            logger.debug(f"Provenance integrity hash: {provenance_record['integrity_hash'][:16]}...")
        
        return str(output_path)
        
    except Exception as e:
        if logger:
            logger.error(f"Failed to save provenance record to {output_path}: {e}")
        raise

def verify_provenance_integrity(
    provenance_file: Union[str, Path],
    logger: Optional[logging.Logger] = None
) -> bool:
    """Verify integrity of a provenance record."""
    
    provenance_file = Path(provenance_file)
    
    if not provenance_file.exists():
        if logger:
            logger.error(f"Provenance file not found: {provenance_file}")
        return False
    
    try:
        # Load provenance record
        with open(provenance_file, 'r') as f:
            provenance_record = json.load(f)
        
        # Extract stored integrity hash
        stored_hash = provenance_record.get('integrity_hash')
        if not stored_hash:
            if logger:
                logger.error("No integrity hash found in provenance record")
            return False
        
        # Remove integrity hash and recompute
        record_for_verification = provenance_record.copy()
        del record_for_verification['integrity_hash']
        
        computed_hash = compute_data_hash(record_for_verification)
        
        # Verify integrity
        integrity_verified = stored_hash == computed_hash
        
        if logger:
            if integrity_verified:
                logger.debug(f"Provenance integrity verified: {stored_hash[:16]}...")
            else:
                logger.error(f"Provenance integrity verification failed: {stored_hash[:16]}... vs {computed_hash[:16]}...")
        
        return integrity_verified
        
    except Exception as e:
        if logger:
            logger.error(f"Failed to verify provenance integrity for {provenance_file}: {e}")
        return False

def verify_file_integrity(
    file_path: Union[str, Path],
    expected_hash: str,
    logger: Optional[logging.Logger] = None,
    algorithm: str = 'sha256'
) -> bool:
    """Verify integrity of a file against expected hash."""
    
    file_path = Path(file_path)
    
    if not file_path.exists():
        if logger:
            logger.error(f"File not found for integrity verification: {file_path}")
        return False
    
    try:
        actual_hash = compute_file_hash(file_path, algorithm)
        integrity_verified = actual_hash == expected_hash
        
        if logger:
            if integrity_verified:
                logger.debug(f"File integrity verified: {file_path.name}")
            else:
                logger.error(f"File integrity verification failed for {file_path.name}: {actual_hash[:16]}... vs {expected_hash[:16]}...")
        
        return integrity_verified
        
    except Exception as e:
        if logger:
            logger.error(f"Failed to verify file integrity for {file_path}: {e}")
        return False

def load_provenance_record(
    provenance_file: Union[str, Path],
    verify_integrity: bool = True,
    logger: Optional[logging.Logger] = None
) -> Optional[Dict[str, Any]]:
    """Load and optionally verify a provenance record."""
    
    provenance_file = Path(provenance_file)
    
    if not provenance_file.exists():
        if logger:
            logger.error(f"Provenance file not found: {provenance_file}")
        return None
    
    try:
        # Load provenance record
        with open(provenance_file, 'r') as f:
            provenance_record = json.load(f)
        
        # Verify integrity if requested
        if verify_integrity:
            if not verify_provenance_integrity(provenance_file, logger):
                if logger:
                    logger.error(f"Provenance integrity verification failed for {provenance_file}")
                return None
        
        if logger:
            logger.debug(f"Provenance record loaded from {provenance_file}")
        
        return provenance_record
        
    except Exception as e:
        if logger:
            logger.error(f"Failed to load provenance record from {provenance_file}: {e}")
        return None

def create_immutable_record(
    data: Dict[str, Any],
    record_type: str,
    run_id: str
) -> Dict[str, Any]:
    """Create an immutable record with cryptographic integrity."""
    
    immutable_record = {
        'record_metadata': {
            'record_type': record_type,
            'run_id': run_id,
            'creation_timestamp': datetime.now().isoformat(),
            'immutability_version': '1.0'
        },
        'data': data,
        'provenance': {
            'git_commit': get_git_hash(),
            'environment_hash': compute_data_hash(get_environment_info()),
            'creation_context': {
                'hostname': platform.node(),
                'username': os.environ.get('USER', os.environ.get('USERNAME', 'unknown')),
                'working_directory': str(Path.cwd())
            }
        }
    }
    
    # Compute immutability hash for the entire record
    immutable_record['immutability_hash'] = compute_data_hash(immutable_record)
    
    return immutable_record

def verify_immutable_record(
    record: Dict[str, Any],
    logger: Optional[logging.Logger] = None
) -> bool:
    """Verify the integrity of an immutable record."""
    
    if 'immutability_hash' not in record:
        if logger:
            logger.error("No immutability hash found in record")
        return False
    
    stored_hash = record['immutability_hash']
    
    # Remove immutability hash and recompute
    record_for_verification = record.copy()
    del record_for_verification['immutability_hash']
    
    computed_hash = compute_data_hash(record_for_verification)
    
    integrity_verified = stored_hash == computed_hash
    
    if logger:
        if integrity_verified:
            logger.debug(f"Immutable record integrity verified: {stored_hash[:16]}...")
        else:
            logger.error(f"Immutable record integrity verification failed: {stored_hash[:16]}... vs {computed_hash[:16]}...")
    
    return integrity_verified

def generate_reproducibility_manifest(
    experiment_run_id: str,
    config_path: Union[str, Path],
    input_data_paths: List[Union[str, Path]],
    output_data_paths: List[Union[str, Path]],
    script_paths: List[Union[str, Path]],
    additional_info: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Generate a comprehensive reproducibility manifest."""
    
    manifest = {
        'reproducibility_manifest': {
            'version': '1.0',
            'experiment_run_id': experiment_run_id,
            'creation_timestamp': datetime.now().isoformat(),
            'manifest_purpose': 'Complete reproducibility tracking for Stage C experiment'
        },
        'experiment_configuration': {
            'config_file': str(config_path),
            'config_hash': compute_config_hash(config_path) if Path(config_path).exists() else 'missing',
            'config_content': {}
        },
        'code_provenance': {
            'git_commit': get_git_hash(),
            'git_branch': get_git_branch(),
            'git_remote': get_git_remote_url(),
            'script_hashes': {}
        },
        'data_provenance': {
            'input_data_hashes': {},
            'output_data_hashes': {}
        },
        'execution_environment': get_environment_info(),
        'dependencies': get_dependency_info(),
        'reproducibility_instructions': {
            'setup_commands': [
                'git clone <repository_url>',
                f'git checkout {get_git_hash()}',
                'pip install -r requirements.txt',
                'python tools/stage_c/run_experiment.py --config <config_path>'
            ],
            'verification_commands': [
                'python tools/stage_c/quality_gates.py --config <config_path>',
                'python tools/stage_c/verify_reproducibility.py --manifest <manifest_path>'
            ]
        }
    }
    
    # Add configuration content if available
    if Path(config_path).exists():
        try:
            with open(config_path, 'r') as f:
                manifest['experiment_configuration']['config_content'] = yaml.safe_load(f)
        except Exception:
            pass
    
    # Add script hashes
    for script_path in script_paths:
        script_path = Path(script_path)
        if script_path.exists():
            manifest['code_provenance']['script_hashes'][str(script_path)] = compute_file_hash(script_path)
    
    # Add input data hashes
    for data_path in input_data_paths:
        data_path = Path(data_path)
        if data_path.exists():
            if data_path.is_file():
                manifest['data_provenance']['input_data_hashes'][str(data_path)] = compute_file_hash(data_path)
            elif data_path.is_dir():
                # Hash directory contents
                dir_files = list(data_path.rglob('*'))
                dir_file_hashes = {}
                for file_path in dir_files:
                    if file_path.is_file():
                        dir_file_hashes[str(file_path.relative_to(data_path))] = compute_file_hash(file_path)
                manifest['data_provenance']['input_data_hashes'][str(data_path)] = compute_data_hash(dir_file_hashes)
    
    # Add output data hashes
    for data_path in output_data_paths:
        data_path = Path(data_path)
        if data_path.exists():
            if data_path.is_file():
                manifest['data_provenance']['output_data_hashes'][str(data_path)] = compute_file_hash(data_path)
            elif data_path.is_dir():
                # Hash directory contents
                dir_files = list(data_path.rglob('*'))
                dir_file_hashes = {}
                for file_path in dir_files:
                    if file_path.is_file():
                        dir_file_hashes[str(file_path.relative_to(data_path))] = compute_file_hash(file_path)
                manifest['data_provenance']['output_data_hashes'][str(data_path)] = compute_data_hash(dir_file_hashes)
    
    # Add additional information
    if additional_info:
        manifest['additional_information'] = additional_info
    
    # Compute manifest integrity hash
    manifest['integrity_hash'] = compute_data_hash(manifest)
    
    return manifest
