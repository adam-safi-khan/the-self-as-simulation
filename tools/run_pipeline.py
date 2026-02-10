#!/usr/bin/env python3
"""
Pipeline Orchestrator - World-class conductor for Stage B automation

This orchestrator runs all Stage B tools in the correct sequence with intelligent
error handling, resume points, and comprehensive metrics collection.

Key Features:
- Thin conductor with minimal business logic
- Stage-based execution with dependency validation  
- Resume points for interrupted runs
- Intelligent error handling (stop vs continue)
- Comprehensive metrics aggregation
- Persona subset and pack support
- Atomic operations and deterministic behavior

Usage:
    python run_pipeline.py --root papers/paper1_self-as-simulation --personas all
    python run_pipeline.py --root papers/paper1_self-as-simulation --personas pack:psychological --from gen
    python run_pipeline.py --root papers/paper1_self-as-simulation --personas stoicism,deontology --retries 3
"""

import argparse
import hashlib
import json
import logging
import math
import platform
import subprocess
import sys
import traceback
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Any, Union, Tuple, Set

# Load environment variables from .env file if available
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass  # Optional dependency

# Try to import optional dependencies
try:
    import yaml
except ImportError:
    raise ImportError("PyYAML is required. Install with: pip install pyyaml")

try:
    import git
except ImportError:
    git = None  # Optional for run_id generation


@dataclass
class StageResult:
    """Result from executing a pipeline stage."""
    stage_name: str
    success: bool
    exit_code: int
    start_time: datetime
    end_time: datetime
    duration_ms: int
    personas_processed: List[str]
    stdout: str = ""
    stderr: str = ""
    metrics: Dict[str, Any] = field(default_factory=dict)
    error_message: str = ""
    artifacts_created: List[str] = field(default_factory=list)
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        result = asdict(self)
        result['start_time'] = self.start_time.isoformat()
        result['end_time'] = self.end_time.isoformat()
        return result


@dataclass
class PipelineStage:
    """Definition of a pipeline stage."""
    name: str
    script_name: str
    description: str
    dependencies: List[str] = field(default_factory=list)
    required: bool = True
    stop_on_failure: bool = True
    retry_on_failure: bool = False
    supports_resume: bool = True
    
    # CLI argument mappings for this stage
    cli_args: Dict[str, Any] = field(default_factory=dict)
    
    # Allowlist of kwargs that can be passed through to this stage
    pass_through: Set[str] = field(default_factory=set)
    
    def build_command(self, root_path: str, personas: str, config_path: str, **kwargs) -> List[str]:
        """Build command line for this stage."""
        cmd = [sys.executable, self.script_name]
        
        # Standard arguments all tools expect
        cmd.extend(['--root', root_path])
        cmd.extend(['--personas', personas])
        
        if config_path:
            cmd.extend(['--config', config_path])
        
        # Stage-specific arguments
        for arg_name, arg_value in self.cli_args.items():
            if arg_value is not None:
                if isinstance(arg_value, bool):
                    if arg_value:
                        cmd.append(f'--{arg_name}')
                else:
                    cmd.extend([f'--{arg_name}', str(arg_value)])
        
        # Override arguments from kwargs (only allowed ones)
        for key, value in kwargs.items():
            if key in self.pass_through and value is not None:
                key = key.replace('_', '-')  # Convert snake_case to kebab-case
                if isinstance(value, bool):
                    if value:
                        cmd.append(f'--{key}')
                else:
                    cmd.extend([f'--{key}', str(value)])
        
        return cmd


@dataclass 
class PipelineReport:
    """Comprehensive pipeline execution report."""
    run_id: str
    start_time: datetime
    end_time: Optional[datetime] = None
    duration_ms: Optional[int] = None
    success: bool = False
    total_stages: int = 0
    completed_stages: int = 0
    failed_stages: int = 0
    personas_requested: List[str] = field(default_factory=list)
    personas_processed: List[str] = field(default_factory=list)
    stage_results: List[StageResult] = field(default_factory=list)
    
    # Aggregate metrics
    total_cost_usd: float = 0.0
    total_tokens: Dict[str, int] = field(default_factory=dict)
    total_api_calls: int = 0
    total_artifacts_created: int = 0
    
    # Quality metrics
    qc_pass_rates: Dict[str, float] = field(default_factory=dict)
    coverage_deficits: Dict[str, List[str]] = field(default_factory=dict)
    hash_collisions: int = 0
    evaluation_overlaps: int = 0
    
    # Recommendations
    suggested_actions: List[str] = field(default_factory=list)
    
    # Hash evaluation check status
    hash_eval_checked: bool = False
    
    # Environment snapshot for reproducibility
    environment: Dict[str, Any] = field(default_factory=dict)
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        result = asdict(self)
        result['start_time'] = self.start_time.isoformat()
        if self.end_time:
            result['end_time'] = self.end_time.isoformat()
        return result


class PipelineOrchestrator:
    """Main pipeline orchestration engine."""
    
    # Stage definitions in execution order
    STAGES = {
        'calibrate': PipelineStage(
            name='calibrate',
            script_name='judge_calibrate.py',
            description='Calibrate LLM judge against golden set',
            dependencies=[],
            required=False,  # Can skip if exists
            stop_on_failure=True,
            retry_on_failure=False,
            cli_args={'write_calibrated_prompt': True}
        ),
        
        'gen_seeds': PipelineStage(
            name='gen_seeds',
            script_name='generate_style_seeds.py', 
            description='Generate style seeds for all personas',
            dependencies=[],
            required=True,
            stop_on_failure=True,
            retry_on_failure=True,
            cli_args={},
            pass_through={'max_concurrency'}
        ),
        
        'gen_probes': PipelineStage(
            name='gen_probes',
            script_name='generate_value_probes.py',
            description='Generate value probes for all personas', 
            dependencies=['gen_seeds'],
            required=True,
            stop_on_failure=True,
            retry_on_failure=True,
            cli_args={},
            pass_through={'max_concurrency'}
        ),
        
        # Removed lint, filter, rewrite stages - using rejection sampling during generation instead
        
        'coverage': PipelineStage(
            name='coverage',
            script_name='coverage_report.py',
            description='Analyze coverage and identify deficits',
            dependencies=['gen_seeds', 'gen_probes'],
            required=True,
            stop_on_failure=False,
            retry_on_failure=False,
            cli_args={'export': 'json,csv'}
        ),
        
        'hash': PipelineStage(
            name='hash',
            script_name='hash_ledger.py',
            description='Generate cryptographic provenance',
            dependencies=['coverage'],
            required=True,
            stop_on_failure=True,  # Critical for provenance
            retry_on_failure=False,
            cli_args={'manifest': True},
            pass_through={'compare_eval'}
        )
    }
    
    # Stage execution order
    STAGE_ORDER = ['calibrate', 'gen_seeds', 'gen_probes', 'coverage', 'hash']
    
    # Batch configuration for stages that need batching
    BATCH_CONFIG = {
        'gen_probes': {
            'enable_batching': True,
            'default_batch_size': 3,
            'batch_threshold': 4  # Enable batching if more than this many personas
        }
    }
    
    # Friendly aliases for --from argument
    FROM_ALIASES = {
        'gen': 'gen_seeds',
        'generation': 'gen_seeds'
    }
    
    def __init__(self, config_path: str, root_path: str):
        """Initialize orchestrator."""
        self.config_path = Path(config_path)
        self.root_path = Path(root_path)
        self.config = self._load_config()
        self.run_id = self._generate_run_id()
        self.logger = self._setup_logging()
        
        # Execution state
        self.report = PipelineReport(
            run_id=self.run_id,
            start_time=datetime.now(),
            environment=self._environment_snapshot()
        )
        
    def _load_config(self) -> Dict[str, Any]:
        """Load and resolve configuration."""
        try:
            with open(self.config_path, 'r', encoding='utf-8') as f:
                config = yaml.safe_load(f) or {}
            
            # Ensure paths section exists
            config.setdefault('paths', {})
            
            # Set root path as canonical
            config['paths']['root'] = str(self.root_path)
            
            # Resolve path templates
            root = config['paths']['root']
            for key, value in list(config['paths'].items()):
                if isinstance(value, str) and '{root}' in value:
                    config['paths'][key] = value.replace('{root}', root)
            
            # Global template resolution
            self._resolve_global_templates(config)
            
            return config
            
        except Exception as e:
            raise ValueError(f"Failed to load config from {self.config_path}: {e}")
    
    def _resolve_global_templates(self, config: Dict[str, Any]) -> None:
        """Resolve {paths.*} templates throughout config."""
        paths = config.get('paths', {})
        
        def resolve_templates(obj):
            if isinstance(obj, dict):
                for k, v in list(obj.items()):
                    if isinstance(v, str):
                        for path_key, path_val in paths.items():
                            v = v.replace(f'{{paths.{path_key}}}', str(path_val))
                        obj[k] = v
                    else:
                        resolve_templates(v)
            elif isinstance(obj, list):
                for item in obj:
                    resolve_templates(item)
        
        resolve_templates(config)
    
    def _generate_run_id(self) -> str:
        """Generate unique run identifier."""
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        
        # Try to get git commit hash for reproducibility
        git_hash = "unknown"
        if git:
            try:
                repo = git.Repo(self.root_path)
                git_hash = repo.head.commit.hexsha[:8]
            except Exception:
                pass
        
        return f"pipeline_{timestamp}_{git_hash}"
    
    def _setup_logging(self) -> logging.Logger:
        """Setup structured logging."""
        logger = logging.getLogger(f"pipeline_orchestrator_{self.run_id}")
        logger.setLevel(logging.INFO)
        
        # Remove existing handlers to avoid duplicates
        for handler in logger.handlers[:]:
            logger.removeHandler(handler)
        
        # Console handler
        console_handler = logging.StreamHandler()
        console_formatter = logging.Formatter(
            '%(asctime)s | %(levelname)s | %(name)s | %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )
        console_handler.setFormatter(console_formatter)
        logger.addHandler(console_handler)
        
        # File handler
        logs_dir = Path(self.config.get('paths', {}).get('logs_dir', self.root_path / 'logs'))
        logs_dir.mkdir(parents=True, exist_ok=True)
        
        log_file = logs_dir / f"pipeline_{self.run_id}.log"
        file_handler = logging.FileHandler(log_file, encoding='utf-8')
        file_formatter = logging.Formatter(
            '%(asctime)s | %(levelname)s | %(name)s | %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )
        file_handler.setFormatter(file_formatter)
        logger.addHandler(file_handler)
        
        logger.info(f"Pipeline orchestrator initialized. Run ID: {self.run_id}")
        return logger
    
    def load_persona_list(self, personas_arg: str) -> List[str]:
        """Load list of personas to process."""
        if personas_arg == 'all':
            # Load from persona_index.yaml
            index_path = self.root_path / 'personas' / 'persona_index.yaml'
            if index_path.exists():
                with open(index_path, 'r', encoding='utf-8') as f:
                    index = yaml.safe_load(f) or {}
                
                personas = []
                for pack_name, pack_personas in index.items():
                    if isinstance(pack_personas, list):
                        personas.extend(pack_personas)
                    elif isinstance(pack_personas, str):
                        personas.append(pack_personas)
                return sorted({p for p in personas if p})
            else:
                # Fallback: scan directories
                personas_dir = self.root_path / 'personas'
                if personas_dir.exists():
                    personas = [p.name for p in personas_dir.iterdir() 
                               if p.is_dir() and not p.name.startswith('.')]
                    return sorted({p for p in personas if p})
                
                raise FileNotFoundError("Could not find personas to process")
        
        elif personas_arg.startswith('pack:'):
            pack_name = personas_arg[5:]  # Remove 'pack:' prefix
            index_path = self.root_path / 'personas' / 'persona_index.yaml'
            
            if index_path.exists():
                with open(index_path, 'r', encoding='utf-8') as f:
                    index = yaml.safe_load(f) or {}
                
                if pack_name in index:
                    pack_personas = index[pack_name]
                    if isinstance(pack_personas, list):
                        return pack_personas
                    elif isinstance(pack_personas, str):
                        return [pack_personas]
                    else:
                        raise ValueError(f"Pack '{pack_name}' has invalid format: {pack_personas}")
                else:
                    available = list(index.keys())
                    raise ValueError(f"Pack '{pack_name}' not found. Available: {available}")
            else:
                raise FileNotFoundError("persona_index.yaml not found")
        
        else:
            # Comma-separated list
            personas = [p.strip() for p in personas_arg.split(',') if p.strip()]
            return sorted({p for p in personas if p})
    
    def _sha256_file(self, file_path: Path) -> str:
        """Calculate SHA-256 hash of a file."""
        hasher = hashlib.sha256()
        try:
            with open(file_path, 'rb') as f:
                for chunk in iter(lambda: f.read(8192), b''):
                    hasher.update(chunk)
            return hasher.hexdigest()
        except Exception:
            return "unknown"
    
    def _config_fingerprint(self) -> str:
        """Generate fingerprint of current configuration."""
        return self._sha256_file(self.config_path)
    
    def _environment_snapshot(self) -> Dict[str, Any]:
        """Capture environment snapshot for reproducibility."""
        snapshot = {
            'python_version': platform.python_version(),
            'platform': platform.platform(),
            'config_sha256': self._config_fingerprint(),
            'cwd': str(Path.cwd()),
        }
        
        # Try to get git info
        if git:
            try:
                repo = git.Repo(self.root_path)
                snapshot.update({
                    'git_branch': repo.active_branch.name,
                    'git_commit': repo.head.commit.hexsha,
                    'git_dirty': repo.is_dirty()
                })
            except Exception:
                pass
        
        return snapshot
    
    def _markers_cover_personas(self, stage_name: str, personas: List[str]) -> bool:
        """Check if existing markers cover all requested personas."""
        logs_dir = Path(self.config.get('paths', {}).get('logs_dir', self.root_path / 'logs'))
        config_fp = self._config_fingerprint()
        covered_personas = set()
        
        # Check all markers for this stage
        for marker_file in logs_dir.glob(f"stage_complete_{stage_name}_*.json"):
            try:
                with open(marker_file, 'r', encoding='utf-8') as f:
                    marker_data = json.load(f)
                
                # Only consider markers with matching config and success
                if (marker_data.get('config_sha256') == config_fp and 
                    marker_data.get('success', False)):
                    
                    # Verify artifacts still exist
                    marker_personas = marker_data.get('personas', [])
                    if self._verify_marker_artifacts(stage_name, marker_personas):
                        covered_personas.update(marker_personas)
                        
            except Exception as e:
                self.logger.debug(f"Failed to read marker {marker_file}: {e}")
                continue
        
        # Check if all requested personas are covered
        return set(personas).issubset(covered_personas)
    
    def _verify_marker_artifacts(self, stage_name: str, personas: List[str]) -> bool:
        """Verify that artifacts claimed by marker actually exist."""
        try:
            if stage_name == 'calibrate':
                judges_dir = Path(self.config.get('paths', {}).get('judges_dir', self.root_path / 'judges'))
                return len(list(judges_dir.glob('calibrated_prompt_*.md'))) > 0
            
            elif stage_name in ['gen_seeds', 'gen_probes']:
                # Check per-persona artifacts
                for persona in personas:
                    if stage_name == 'gen_seeds':
                        persona_dir = self.root_path / 'data_packs' / persona / 'seeds'
                        if not persona_dir.exists() or not list(persona_dir.glob('seed_*.md')):
                            return False
                    else:  # gen_probes
                        persona_dir = self.root_path / 'data_packs' / persona / 'v_probes'
                        if not persona_dir.exists() or not list(persona_dir.glob('vp_*.md')):
                            return False
                return True
            
            elif stage_name in ['lint', 'filter']:
                # Check for recent QC reports that cover these personas
                qc_dir = Path(self.config.get('paths', {}).get('qc_dir', self.root_path / 'qc'))
                if stage_name == 'lint':
                    report_files = list(qc_dir.glob('lint_report_*.json'))
                else:
                    report_files = list(qc_dir.glob('filter_report_*.json'))
                
                # Verify the latest report covers our personas
                if report_files:
                    latest_file = max(report_files, key=lambda p: p.stat().st_mtime)
                    try:
                        with open(latest_file, 'r', encoding='utf-8') as f:
                            data = json.load(f)
                        
                        # Check if report covers all our personas
                        report_personas = set()
                        if 'personas' in data and isinstance(data['personas'], dict):
                            report_personas = set(data['personas'].keys())
                        
                        return set(personas).issubset(report_personas)
                    except Exception:
                        return False
                return False
            
            elif stage_name == 'rewrite':
                logs_dir = Path(self.config.get('paths', {}).get('logs_dir', self.root_path / 'logs'))
                rewrite_files = list(logs_dir.glob('rewrite_log_*.json'))
                
                # For rewrite, any recent log is sufficient (it processes all found issues)
                return len(rewrite_files) > 0
            
            elif stage_name == 'coverage':
                qc_dir = Path(self.config.get('paths', {}).get('qc_dir', self.root_path / 'qc'))
                report_files = list(qc_dir.glob('coverage_report_*.json'))
                
                # Verify the latest report covers our personas
                if report_files:
                    latest_file = max(report_files, key=lambda p: p.stat().st_mtime)
                    try:
                        with open(latest_file, 'r', encoding='utf-8') as f:
                            data = json.load(f)
                        
                        # Check if report covers all our personas
                        report_personas = set()
                        if 'personas' in data and isinstance(data['personas'], dict):
                            report_personas = set(data['personas'].keys())
                        
                        return set(personas).issubset(report_personas)
                    except Exception:
                        return False
                return False
            
            elif stage_name == 'hash':
                # Check if hash ledger covers our personas
                provenance_dir = Path(self.config.get('paths', {}).get('provenance_dir', self.root_path / 'provenance'))
                hash_files = list((provenance_dir / 'hashes').glob('extraction_data.*'))
                if not hash_files:
                    return False
                
                # Check manifest to see if it covers our personas
                manifest_files = list(provenance_dir.glob('manifest_*.json'))
                if manifest_files:
                    latest_manifest = max(manifest_files, key=lambda p: p.stat().st_mtime)
                    try:
                        with open(latest_manifest, 'r', encoding='utf-8') as f:
                            data = json.load(f)
                        
                        # Check if manifest covers all our personas
                        manifest_personas = set(data.get('personas_processed', []))
                        return set(personas).issubset(manifest_personas)
                    except Exception:
                        pass
                
                # Fallback: if hash files exist but no manifest, assume covered
                return True
            
            return False
            
        except Exception:
            return False
    
    def _load_stage_metrics(self, stage_name: str, personas: List[str]) -> Dict[str, Any]:
        """Load metrics from stage-specific files, with persona scoping."""
        try:
            if stage_name == 'lint':
                qc_dir = Path(self.config.get('paths', {}).get('qc_dir', self.root_path / 'qc'))
                report_files = list(qc_dir.glob('lint_report_*.json'))
                if report_files:
                    latest_file = self._select_best_metrics_file(report_files)
                    with open(latest_file, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    return self._scope_metrics_to_personas(data, personas, stage_name)
            
            elif stage_name == 'filter':
                qc_dir = Path(self.config.get('paths', {}).get('qc_dir', self.root_path / 'qc'))
                report_files = list(qc_dir.glob('filter_report_*.json'))
                if report_files:
                    latest_file = self._select_best_metrics_file(report_files)
                    with open(latest_file, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    return self._scope_metrics_to_personas(data, personas, stage_name)
            
            elif stage_name == 'coverage':
                qc_dir = Path(self.config.get('paths', {}).get('qc_dir', self.root_path / 'qc'))
                report_files = list(qc_dir.glob('coverage_report_*.json'))
                if report_files:
                    latest_file = self._select_best_metrics_file(report_files)
                    with open(latest_file, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    return self._scope_metrics_to_personas(data, personas, stage_name)
            
            elif stage_name == 'hash':
                provenance_dir = Path(self.config.get('paths', {}).get('provenance_dir', self.root_path / 'provenance'))
                manifest_files = list(provenance_dir.glob('manifest_*.json'))
                if manifest_files:
                    latest_file = self._select_best_metrics_file(manifest_files)
                    with open(latest_file, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    return self._scope_metrics_to_personas(data, personas, stage_name)
            
            elif stage_name == 'rewrite':
                logs_dir = Path(self.config.get('paths', {}).get('logs_dir', self.root_path / 'logs'))
                rewrite_files = list(logs_dir.glob('rewrite_log_*.json'))
                if rewrite_files:
                    latest_file = self._select_best_metrics_file(rewrite_files)
                    with open(latest_file, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    return self._scope_metrics_to_personas(data, personas, stage_name)
                        
        except Exception as e:
            self.logger.debug(f"Failed to load metrics from files for {stage_name}: {e}")
        
        return {}
    
    def _select_best_metrics_file(self, files: List[Path]) -> Path:
        """Select the best metrics file, preferring those with matching run_id."""
        if not files:
            raise ValueError("No files provided")
        
        # First, try to find files that contain our run_id
        for file_path in files:
            try:
                with open(file_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if data.get('run_id') == self.run_id:
                    return file_path
            except Exception:
                continue
        
        # Fallback to most recent by modification time
        return max(files, key=lambda p: p.stat().st_mtime)
    
    def _scope_metrics_to_personas(self, data: Dict[str, Any], personas: List[str], stage_name: str) -> Dict[str, Any]:
        """Scope metrics data to only the personas in this run."""
        if not isinstance(data, dict):
            return {}
        
        scoped_data = data.copy()
        
        # Handle persona-specific breakdowns
        if 'personas' in data and isinstance(data['personas'], dict):
            scoped_personas = {k: v for k, v in data['personas'].items() if k in personas}
            scoped_data['personas'] = scoped_personas
        
        if 'persona_deficits' in data and isinstance(data['persona_deficits'], dict):
            scoped_deficits = {k: v for k, v in data['persona_deficits'].items() if k in personas}
            scoped_data['persona_deficits'] = scoped_deficits
        
        # Recalculate aggregate metrics for scoped personas
        if stage_name in ['lint', 'filter'] and 'personas' in scoped_data:
            total_items = sum(p.get('total_items', 0) for p in scoped_data['personas'].values())
            passed_items = sum(p.get('passed_items', 0) for p in scoped_data['personas'].values())
            failed_items = sum(p.get('failed_items', 0) for p in scoped_data['personas'].values())
            
            scoped_data.update({
                'total_items': total_items,
                'passed_items': passed_items,
                'failed_items': failed_items
            })
        
        return scoped_data
    
    def _parse_metrics_from_stdout(self, stdout: str) -> Dict[str, Any]:
        """Parse metrics from stdout with improved robustness."""
        if not stdout:
            return {}
        
        # Look for JSON fences first
        fence_start = "===BEGIN_METRICS_JSON==="
        fence_end = "===END_METRICS_JSON==="
        
        if fence_start in stdout and fence_end in stdout:
            start_idx = stdout.find(fence_start) + len(fence_start)
            end_idx = stdout.find(fence_end)
            if start_idx < end_idx:
                json_content = stdout[start_idx:end_idx].strip()
                try:
                    return json.loads(json_content)
                except json.JSONDecodeError:
                    pass
        
        # Fallback: scan lines for JSON-like content
        stdout_lines = stdout.strip().split('\n')
        for line in reversed(stdout_lines):  # Check from end
            line = line.strip()
            if line.startswith('{') and line.endswith('}'):
                try:
                    return json.loads(line)
                except json.JSONDecodeError:
                    continue
        
        return {}
    
    def _externalize_stage_logs(self, stage_result: StageResult) -> StageResult:
        """Externalize large stdout/stderr to files and keep only summary in report."""
        if not stage_result.stdout and not stage_result.stderr:
            return stage_result
        
        logs_dir = Path(self.config.get('paths', {}).get('logs_dir', self.root_path / 'logs'))
        logs_dir.mkdir(parents=True, exist_ok=True)
        
        # Write full logs to files
        if stage_result.stdout:
            stdout_file = logs_dir / f"stage_{stage_result.stage_name}_{self.run_id}.out"
            with open(stdout_file, 'w', encoding='utf-8') as f:
                f.write(stage_result.stdout)
            
            # Keep only summary in report (first/last 2KB)
            if len(stage_result.stdout) > 4096:
                truncated = (stage_result.stdout[:2048] + 
                           f"\n\n... [truncated {len(stage_result.stdout) - 4096} chars, full log: {stdout_file}] ...\n\n" +
                           stage_result.stdout[-2048:])
                stage_result.stdout = truncated
        
        if stage_result.stderr:
            stderr_file = logs_dir / f"stage_{stage_result.stage_name}_{self.run_id}.err"
            with open(stderr_file, 'w', encoding='utf-8') as f:
                f.write(stage_result.stderr)
            
            # Keep only summary in report (first/last 2KB)
            if len(stage_result.stderr) > 4096:
                truncated = (stage_result.stderr[:2048] + 
                           f"\n\n... [truncated {len(stage_result.stderr) - 4096} chars, full log: {stderr_file}] ...\n\n" +
                           stage_result.stderr[-2048:])
                stage_result.stderr = truncated
        
        return stage_result
    
    def _chunk_personas(self, personas: List[str], batch_size: int) -> List[List[str]]:
        """Split personas into batches of specified size."""
        batches = []
        for i in range(0, len(personas), batch_size):
            batches.append(personas[i:i + batch_size])
        return batches
    
    def _merge_batch_results(self, batch_results: List[StageResult]) -> StageResult:
        """Merge multiple batch results into a single result."""
        if not batch_results:
            raise ValueError("No batch results to merge")
        
        # Use first result as template
        merged = batch_results[0]
        
        # Merge personas processed
        all_personas = []
        for result in batch_results:
            all_personas.extend(result.personas_processed)
        merged.personas_processed = all_personas
        
        # Merge success (all batches must succeed)
        merged.success = all(result.success for result in batch_results)
        
        # Merge timing (use overall start/end times)
        merged.start_time = min(result.start_time for result in batch_results)
        merged.end_time = max(result.end_time for result in batch_results)
        merged.duration_ms = int((merged.end_time - merged.start_time).total_seconds() * 1000)
        
        # Merge exit codes (use first non-zero or 0 if all succeeded)
        merged.exit_code = next((result.exit_code for result in batch_results if result.exit_code != 0), 0)
        
        # Merge stdout/stderr
        merged.stdout = "\n".join(f"=== Batch {i+1} ===\n{result.stdout}" for i, result in enumerate(batch_results))
        merged.stderr = "\n".join(f"=== Batch {i+1} ===\n{result.stderr}" for i, result in enumerate(batch_results) if result.stderr)
        
        # Merge error messages
        error_messages = [result.error_message for result in batch_results if result.error_message]
        merged.error_message = "; ".join(error_messages) if error_messages else ""
        
        # Merge metrics (combine dictionaries)
        merged.metrics = {}
        for result in batch_results:
            if result.metrics:
                merged.metrics.update(result.metrics)
        
        return merged
    
    def _run_batched_stage(self, stage_name: str, personas: List[str], **kwargs) -> StageResult:
        """Execute a stage in batches."""
        batch_size = kwargs.get('batch_size', self.BATCH_CONFIG[stage_name]['default_batch_size'])
        batch_timeout = kwargs.get('batch_timeout', kwargs.get('timeout', 5400))
        
        batches = self._chunk_personas(personas, batch_size)
        batch_results = []
        
        self.logger.info(f"Executing stage {stage_name} in {len(batches)} batches of up to {batch_size} personas each")
        
        for batch_num, persona_batch in enumerate(batches, 1):
            self.logger.info(f"Starting batch {batch_num}/{len(batches)} for stage {stage_name}: {persona_batch}")
            
            # Execute this batch with individual timeout
            batch_kwargs = kwargs.copy()
            batch_kwargs['timeout'] = batch_timeout
            
            batch_result = self._run_single_stage(stage_name, persona_batch, **batch_kwargs)
            batch_results.append(batch_result)
            
            if batch_result.success:
                self.logger.info(f"Batch {batch_num}/{len(batches)} completed successfully in {batch_result.duration_ms}ms")
            else:
                self.logger.warning(f"Batch {batch_num}/{len(batches)} failed: {batch_result.error_message}")
                # Continue to next batch even if this one failed (configurable behavior)
        
        # Merge all batch results
        merged_result = self._merge_batch_results(batch_results)
        
        successful_batches = sum(1 for result in batch_results if result.success)
        self.logger.info(f"Batched stage {stage_name} completed: {successful_batches}/{len(batches)} batches successful")
        
        return merged_result
    
    def _run_single_stage(self, stage_name: str, personas: List[str], **kwargs) -> StageResult:
        """Execute a single stage without batching (original implementation)."""
        if stage_name not in self.STAGES:
            raise ValueError(f"Unknown stage: {stage_name}")
        
        stage = self.STAGES[stage_name]
        start_time = datetime.now()
        
        try:
            # Build command
            personas_str = ','.join(personas)
            cmd = stage.build_command(
                root_path=str(self.root_path),
                personas=personas_str,
                config_path=str(self.config_path),
                **kwargs
            )
            
            self.logger.info(f"Executing: {' '.join(cmd)}")
            
            # Execute stage
            result = subprocess.run(
                cmd,
                cwd=self.root_path / 'tools',
                capture_output=True,
                text=True,
                timeout=kwargs.get('timeout', 5400)
            )
            
            end_time = datetime.now()
            duration_ms = int((end_time - start_time).total_seconds() * 1000)
            
            # Parse metrics - prefer stage files, fallback to stdout
            metrics = self._load_stage_metrics(stage_name, personas)
            if not metrics:
                metrics = self._parse_metrics_from_stdout(result.stdout)
            
            # Determine success
            success = result.returncode == 0
            error_message = ""
            
            if not success:
                error_message = f"Stage failed with exit code {result.returncode}"
                if result.stderr:
                    error_message += f": {result.stderr[:500]}"  # Truncate long errors
            
            stage_result = StageResult(
                stage_name=stage_name,
                success=success,
                exit_code=result.returncode,
                start_time=start_time,
                end_time=end_time,
                duration_ms=duration_ms,
                personas_processed=personas,
                stdout=result.stdout,
                stderr=result.stderr,
                metrics=metrics,
                error_message=error_message
            )
            
            # Externalize logs to keep report lean
            stage_result = self._externalize_stage_logs(stage_result)
            
            return stage_result
            
        except subprocess.TimeoutExpired:
            end_time = datetime.now()
            duration_ms = int((end_time - start_time).total_seconds() * 1000)
            error_message = f"Stage {stage_name} timed out after {kwargs.get('timeout', 5400)} seconds"
            
            self.logger.error(error_message)
            
            return StageResult(
                stage_name=stage_name,
                success=False,
                exit_code=-1,
                start_time=start_time,
                end_time=end_time,
                duration_ms=duration_ms,
                personas_processed=personas,
                error_message=error_message
            )
            
        except Exception as e:
            end_time = datetime.now()
            duration_ms = int((end_time - start_time).total_seconds() * 1000)
            error_message = f"Stage {stage_name} execution failed: {str(e)}"
            
            self.logger.error(error_message)
            
            return StageResult(
                stage_name=stage_name,
                success=False,
                exit_code=-2,
                start_time=start_time,
                end_time=end_time,
                duration_ms=duration_ms,
                personas_processed=personas,
                error_message=error_message
            )

    def run_stage(self, stage_name: str, personas: List[str], **kwargs) -> StageResult:
        """Execute a single pipeline stage with automatic batching support."""
        if stage_name not in self.STAGES:
            raise ValueError(f"Unknown stage: {stage_name}")
        
        stage = self.STAGES[stage_name]
        self.logger.info(f"Starting stage: {stage_name} - {stage.description}")
        
        # Filter out already completed personas for this stage
        incomplete_personas = []
        completed_personas = []
        
        for persona in personas:
            if self.check_stage_completion(stage_name, [persona]):
                completed_personas.append(persona)
            else:
                incomplete_personas.append(persona)
        
        if completed_personas:
            self.logger.info(f"Stage {stage_name}: {len(completed_personas)} personas already completed: {completed_personas}")
        
        if not incomplete_personas:
            self.logger.info(f"Stage {stage_name}: All personas already completed, nothing to do")
            # Return a successful result with no work done
            return StageResult(
                stage_name=stage_name,
                success=True,
                exit_code=0,
                start_time=datetime.now(),
                end_time=datetime.now(),
                duration_ms=0,
                personas_processed=personas,
                stdout="All personas already completed",
                stderr="",
                metrics={},
                error_message=""
            )
        
        self.logger.info(f"Stage {stage_name}: {len(incomplete_personas)} personas need processing: {incomplete_personas}")
        
        # Check if this stage should use batching (only for incomplete personas)
        batch_config = self.BATCH_CONFIG.get(stage_name, {})
        should_batch = (
            batch_config.get('enable_batching', False) and
            len(incomplete_personas) > batch_config.get('batch_threshold', 4)
        )
        
        if should_batch:
            self.logger.info(f"Stage {stage_name} will use batching for {len(incomplete_personas)} incomplete personas")
            result = self._run_batched_stage(stage_name, incomplete_personas, **kwargs)
        else:
            self.logger.info(f"Stage {stage_name} will run as single batch for {len(incomplete_personas)} incomplete personas")
            result = self._run_single_stage(stage_name, incomplete_personas, **kwargs)
        
        # Update result to include all original personas (completed + processed)
        result.personas_processed = personas
        
        if result.success:
            self.logger.info(f"Stage {stage_name} completed successfully in {result.duration_ms}ms")
        else:
            self.logger.error(f"Stage {stage_name} failed: {result.error_message}")
        
        return result
    
    def run_rewrite_loop(self, personas: List[str], max_attempts: int = 3, **kwargs) -> Tuple[List[StageResult], bool]:
        """Run the iterative lint → filter → rewrite loop until convergence."""
        self.logger.info(f"Starting rewrite loop with max {max_attempts} attempts")
        
        results = []
        converged = False
        
        for attempt in range(1, max_attempts + 1):
            self.logger.info(f"Rewrite loop attempt {attempt}/{max_attempts}")
            
            # Run lint
            lint_result = self.run_stage('lint', personas, **kwargs)
            results.append(lint_result)
            
            if not lint_result.success:
                self.logger.error("Lint failed - stopping rewrite loop")
                break
            
            # Check if lint passed completely
            lint_metrics = lint_result.metrics
            total_violations = lint_metrics.get('total_violations', 0)
            
            if total_violations == 0:
                self.logger.info("Lint passed completely - no rewriting needed")
                converged = True
                
                # Still run filter for completeness
                filter_result = self.run_stage('filter', personas, **kwargs)
                results.append(filter_result)
                break
            
            # Run filter
            filter_result = self.run_stage('filter', personas, **kwargs)
            results.append(filter_result)
            
            if not filter_result.success:
                self.logger.warning("Filter failed - continuing to rewrite anyway")
            
            # Run rewrite
            rewrite_result = self.run_stage('rewrite', personas, **kwargs)
            results.append(rewrite_result)
            
            if not rewrite_result.success:
                self.logger.warning(f"Rewrite failed on attempt {attempt}")
                if attempt == max_attempts:
                    self.logger.error("Max rewrite attempts reached - continuing with partial fixes")
                continue
            
            # Check for convergence
            rewrite_metrics = rewrite_result.metrics
            items_fixed = rewrite_metrics.get('items_fixed', 0)
            
            if items_fixed == 0:
                self.logger.info("No items fixed - rewrite loop converged")
                # Need to verify with final lint
                final_lint = self.run_stage('lint', personas, **kwargs)
                results.append(final_lint)
                final_violations = final_lint.metrics.get('total_violations', 0)
                converged = (final_violations == 0)
                
                if converged:
                    self.logger.info("Final lint confirms convergence - no violations remain")
                else:
                    self.logger.warning(f"Rewrite loop stopped but {final_violations} violations remain")
                
                # Run final filter for completeness
                final_filter = self.run_stage('filter', personas, **kwargs)
                results.append(final_filter)
                break
            
            self.logger.info(f"Fixed {items_fixed} items in attempt {attempt}")
            
            # If this is the last attempt, run final lint/filter to check convergence
            if attempt == max_attempts:
                self.logger.info("Final attempt - running concluding lint and filter")
                final_lint = self.run_stage('lint', personas, **kwargs)
                final_filter = self.run_stage('filter', personas, **kwargs)
                results.extend([final_lint, final_filter])
                
                # Check final convergence
                final_violations = final_lint.metrics.get('total_violations', 0)
                converged = (final_violations == 0)
                
                if converged:
                    self.logger.info("Rewrite loop converged - all violations resolved")
                else:
                    self.logger.warning(f"Rewrite loop completed but {final_violations} violations remain unresolved")
        
        return results, converged
    
    def check_stage_completion(self, stage_name: str, personas: List[str]) -> bool:
        """Check if a stage has been completed for given personas."""
        if stage_name not in self.STAGES:
            return False
        
        # First check if markers cover all personas (authoritative)
        if self._markers_cover_personas(stage_name, personas):
            self.logger.debug(f"Stage '{stage_name}' covered by markers for personas: {personas}")
            return True
        
        # Fallback to artifact-based detection (persona-scoped where applicable)
        return self._verify_marker_artifacts(stage_name, personas)
    
    def validate_stage_dependencies(self, stage_name: str, completed_stages: List[str]) -> bool:
        """Validate that stage dependencies are satisfied."""
        if stage_name not in self.STAGES:
            return False
        
        stage = self.STAGES[stage_name]
        for dependency in stage.dependencies:
            if dependency not in completed_stages:
                return False
        
        return True
    
    def discover_completed_stages(self, personas: List[str]) -> List[str]:
        """Discover which stages have already been completed."""
        completed = []
        
        for stage_name in self.STAGE_ORDER:
            stage = self.STAGES[stage_name]
            if self.check_stage_completion(stage_name, personas):
                completed.append(stage_name)
                self.logger.info(f"Stage '{stage_name}' appears to be completed")
            elif not stage.required:
                # Optional stage is incomplete - continue scanning but don't add to completed
                self.logger.debug(f"Optional stage '{stage_name}' is incomplete - continuing discovery")
                continue
            else:
                # Required stage is incomplete - stop discovery here
                self.logger.debug(f"Required stage '{stage_name}' is incomplete - stopping discovery")
                break
        
        return completed
    
    def create_stage_marker(self, stage_name: str, personas: List[str]) -> None:
        """Create completion marker for a stage."""
        # Create marker file for idempotency
        logs_dir = Path(self.config.get('paths', {}).get('logs_dir', self.root_path / 'logs'))
        logs_dir.mkdir(parents=True, exist_ok=True)
        
        marker_file = logs_dir / f"stage_complete_{stage_name}_{self.run_id}.json"
        marker_data = {
            'stage_name': stage_name,
            'run_id': self.run_id,
            'completed_at': datetime.now().isoformat(),
            'personas': personas,
            'config_sha256': self._config_fingerprint(),
            'environment': self._environment_snapshot(),
            'success': True
        }
        
        with open(marker_file, 'w', encoding='utf-8') as f:
            json.dump(marker_data, f, indent=2)
    
    def run_pipeline(self, personas_arg: str, from_stage: Optional[str] = None, 
                    force: bool = False, max_retries: int = 2, recalibrate: bool = False, **kwargs) -> PipelineReport:
        """Run the complete pipeline."""
        try:
            # Load personas
            personas = self.load_persona_list(personas_arg)
            self.report.personas_requested = personas
            self.report.total_stages = len(self.STAGE_ORDER)
            
            self.logger.info(f"Starting pipeline for {len(personas)} personas: {', '.join(personas)}")
            
            # Discover completed stages unless force is specified
            completed_stages = []
            if not force:
                completed_stages = self.discover_completed_stages(personas)
                if completed_stages:
                    self.logger.info(f"Found completed stages: {', '.join(completed_stages)}")
                    # Credit already completed stages in the report
                    self.report.completed_stages += len(completed_stages)
            
            # Determine starting stage
            start_stage_idx = 0
            if from_stage:
                # Handle friendly aliases
                resolved_stage = self.FROM_ALIASES.get(from_stage, from_stage)
                if resolved_stage not in self.STAGE_ORDER:
                    valid_options = list(self.STAGE_ORDER) + list(self.FROM_ALIASES.keys())
                    raise ValueError(f"Invalid from_stage: {from_stage}. Valid stages: {valid_options}")
                start_stage_idx = self.STAGE_ORDER.index(resolved_stage)
                if from_stage != resolved_stage:
                    self.logger.info(f"Resolving alias '{from_stage}' to '{resolved_stage}'")
                self.logger.info(f"Resuming from stage: {resolved_stage}")
            elif completed_stages:
                # Start from first incomplete stage
                start_stage_idx = len(completed_stages)
                if start_stage_idx < len(self.STAGE_ORDER):
                    resume_stage = self.STAGE_ORDER[start_stage_idx]
                    self.logger.info(f"Resuming from first incomplete stage: {resume_stage}")
            
            # Execute stages
            stages_to_run = self.STAGE_ORDER[start_stage_idx:]
            
            for stage_name in stages_to_run:
                stage = self.STAGES[stage_name]
                
                # Validate dependencies
                if not self.validate_stage_dependencies(stage_name, completed_stages):
                    missing_deps = [dep for dep in stage.dependencies if dep not in completed_stages]
                    raise ValueError(f"Stage '{stage_name}' missing dependencies: {missing_deps}")
                
                # Skip optional stages if they exist and not forced
                if not stage.required and not force:
                    # Special handling for calibrate stage with --recalibrate
                    if stage_name == 'calibrate' and recalibrate:
                        self.logger.info("--recalibrate specified, forcing calibration re-run")
                    elif self.check_stage_completion(stage_name, personas):
                        self.logger.info(f"Skipping optional stage '{stage_name}' (already completed)")
                        completed_stages.append(stage_name)
                        continue
                
                # Execute stage with retries
                stage_success = False
                last_result = None
                
                for retry in range(max_retries + 1):
                    if retry > 0:
                        self.logger.info(f"Retrying stage '{stage_name}' (attempt {retry + 1}/{max_retries + 1})")
                    
                    # Special handling for rewrite loop
                    if stage_name == 'rewrite':
                        loop_results, converged = self.run_rewrite_loop(personas, **kwargs)
                        self.report.stage_results.extend(loop_results)
                        
                        # Success requires convergence (zero violations)
                        stage_success = converged
                        if converged:
                            self.logger.info("Rewrite stage succeeded - all violations resolved")
                        else:
                            self.logger.warning("Rewrite stage completed but violations remain unresolved")
                        
                        # Use last result for other metadata
                        last_result = loop_results[-1] if loop_results else None
                    else:
                        # Special handling for hash stage with eval verification
                        if stage_name == 'hash' and kwargs.get('eval_hashes'):
                            hash_kwargs = kwargs.copy()
                            hash_kwargs['compare_eval'] = hash_kwargs.pop('eval_hashes')  # Map and remove original
                            last_result = self.run_stage(stage_name, personas, **hash_kwargs)
                        else:
                            last_result = self.run_stage(stage_name, personas, **kwargs)
                        
                        self.report.stage_results.append(last_result)
                        stage_success = last_result.success
                        
                        # For hash stage, fail pipeline if evaluation overlaps found
                        if stage_name == 'hash' and stage_success and last_result.metrics:
                            overlaps = last_result.metrics.get('evaluation_overlaps', 0)
                            if overlaps > 0:
                                self.logger.error(f"CRITICAL: Found {overlaps} evaluation overlaps - DATA LEAKAGE DETECTED")
                                stage_success = False
                                last_result.success = False
                                last_result.error_message = f"Data leakage: {overlaps} overlaps with evaluation set"
                    
                    if stage_success or not stage.retry_on_failure:
                        break
                
                # Handle stage failure
                if not stage_success:
                    self.report.failed_stages += 1
                    
                    if stage.stop_on_failure:
                        self.logger.error(f"Stage '{stage_name}' failed and is marked as stop_on_failure")
                        self.report.success = False
                        return self._finalize_report()
                    else:
                        self.logger.warning(f"Stage '{stage_name}' failed but continuing pipeline")
                else:
                    self.report.completed_stages += 1
                    completed_stages.append(stage_name)
                    self.create_stage_marker(stage_name, personas)
                    
                    # Track personas that were actually processed
                    if last_result and last_result.personas_processed:
                        for persona in last_result.personas_processed:
                            if persona not in self.report.personas_processed:
                                self.report.personas_processed.append(persona)
            
            # Pipeline completed
            self.report.success = self.report.failed_stages == 0
            self.logger.info(f"Pipeline completed. Success: {self.report.success}")
            
            return self._finalize_report()
            
        except Exception as e:
            self.logger.error(f"Pipeline execution failed: {e}")
            self.report.success = False
            self.report.stage_results.append(StageResult(
                stage_name="pipeline_error",
                success=False,
                exit_code=-1,
                start_time=datetime.now(),
                end_time=datetime.now(),
                duration_ms=0,
                personas_processed=[],
                error_message=str(e)
            ))
            return self._finalize_report()
    
    def _finalize_report(self) -> PipelineReport:
        """Finalize pipeline report with aggregated metrics."""
        self.report.end_time = datetime.now()
        self.report.duration_ms = int((self.report.end_time - self.report.start_time).total_seconds() * 1000)
        
        # Aggregate metrics from stage results
        self._aggregate_metrics()
        
        # Generate recommendations
        self._generate_recommendations()
        
        # Write comprehensive report
        self._write_pipeline_report()
        
        return self.report
    
    def _aggregate_metrics(self) -> None:
        """Aggregate metrics from all stage results."""
        total_cost = 0.0
        total_tokens = {'prompt': 0, 'completion': 0}
        total_api_calls = 0
        total_artifacts = 0
        qc_pass_rates = {}
        coverage_deficits = {}
        hash_collisions = 0
        evaluation_overlaps = 0
        
        for result in self.report.stage_results:
            if not result.success:
                continue
                
            metrics = result.metrics
            
            # Aggregate cost and token usage
            cost = metrics.get('total_cost_usd', 0.0)
            if isinstance(cost, (int, float)):
                total_cost += cost
            
            tokens = metrics.get('total_tokens', {})
            if isinstance(tokens, dict):
                total_tokens['prompt'] += tokens.get('prompt', 0)
                total_tokens['completion'] += tokens.get('completion', 0)
            
            api_calls = metrics.get('total_api_calls', 0)
            if isinstance(api_calls, int):
                total_api_calls += api_calls
            
            # Aggregate artifacts
            artifacts = metrics.get('total_artifacts', 0) or len(result.artifacts_created)
            if isinstance(artifacts, int):
                total_artifacts += artifacts
            
            # Stage-specific metrics
            if result.stage_name in ['lint', 'filter']:
                # QC pass rates
                passed = metrics.get('passed_items', 0)
                total = metrics.get('total_items', 0)
                if total > 0:
                    qc_pass_rates[result.stage_name] = passed / total
            
            elif result.stage_name == 'coverage':
                # Coverage deficits
                for persona in result.personas_processed:
                    persona_deficits = metrics.get('persona_deficits', {}).get(persona, [])
                    if persona_deficits:
                        coverage_deficits[persona] = persona_deficits
            
            elif result.stage_name == 'hash':
                # Hash collision info
                collisions = metrics.get('collisions', [])
                hash_collisions += len(collisions)
                
                overlaps = metrics.get('evaluation_overlaps', 0)
                if isinstance(overlaps, int):
                    evaluation_overlaps += overlaps
        
        # Update report
        self.report.total_cost_usd = total_cost
        self.report.total_tokens = total_tokens
        self.report.total_api_calls = total_api_calls
        self.report.total_artifacts_created = total_artifacts
        self.report.qc_pass_rates = qc_pass_rates
        self.report.coverage_deficits = coverage_deficits
        self.report.hash_collisions = hash_collisions
        self.report.evaluation_overlaps = evaluation_overlaps
    
    def _generate_recommendations(self) -> None:
        """Generate actionable recommendations based on results."""
        recommendations = []
        
        # Check QC pass rates
        for stage, pass_rate in self.report.qc_pass_rates.items():
            if pass_rate < 0.9:  # Less than 90% pass rate
                recommendations.append(f"Low {stage} pass rate ({pass_rate:.1%}). Consider reviewing generation parameters or constraints.")
        
        # Check coverage deficits
        if self.report.coverage_deficits:
            deficit_personas = list(self.report.coverage_deficits.keys())
            recommendations.append(f"Coverage deficits found for {len(deficit_personas)} personas. Review coverage recommendations and generate targeted probes for deficits.")
        
        # Check hash collisions
        if self.report.hash_collisions > 0:
            recommendations.append(f"Found {self.report.hash_collisions} hash collisions. Review hash_ledger output for details.")
        
        # Check evaluation overlaps
        if self.report.evaluation_overlaps > 0:
            recommendations.append(f"Found {self.report.evaluation_overlaps} overlaps with evaluation data. This indicates data leakage.")
        
        # Check failed stages
        if self.report.failed_stages > 0:
            recommendations.append(f"{self.report.failed_stages} stages failed. Review logs and re-run with --from to resume.")
        
        # Success recommendations
        if self.report.success and not recommendations:
            recommendations.append("Pipeline completed successfully. All artifacts are ready for evaluation.")
        
        self.report.suggested_actions = recommendations
    
    def _write_pipeline_report(self) -> str:
        """Write comprehensive pipeline report."""
        logs_dir = Path(self.config.get('paths', {}).get('logs_dir', self.root_path / 'logs'))
        logs_dir.mkdir(parents=True, exist_ok=True)
        
        report_file = logs_dir / f"pipeline_summary_{self.run_id}.json"
        
        try:
            with open(report_file, 'w', encoding='utf-8') as f:
                json.dump(self.report.to_dict(), f, indent=2, default=str)
            
            self.logger.info(f"Pipeline report written to: {report_file}")
            return str(report_file)
            
        except Exception as e:
            self.logger.error(f"Failed to write pipeline report: {e}")
            return ""
    
    def print_summary(self) -> None:
        """Print executive summary to console."""
        print("\n" + "="*80)
        print(f"🚀 PIPELINE EXECUTION SUMMARY - Run ID: {self.report.run_id}")
        print("="*80)
        
        # Overall status
        status_icon = "✅" if self.report.success else "❌"
        print(f"\n{status_icon} Overall Status: {'SUCCESS' if self.report.success else 'FAILED'}")
        
        # Basic metrics
        print(f"\n📊 Execution Metrics:")
        print(f"   • Duration: {self.report.duration_ms / 1000:.1f}s")
        print(f"   • Stages: {self.report.completed_stages}/{self.report.total_stages} completed")
        print(f"   • Personas: {len(self.report.personas_processed)}/{len(self.report.personas_requested)} processed")
        
        if self.report.failed_stages > 0:
            print(f"   • Failed stages: {self.report.failed_stages}")
        
        # Resource usage
        if self.report.total_cost_usd > 0 or self.report.total_api_calls > 0:
            print(f"\n💰 Resource Usage:")
            if self.report.total_cost_usd > 0:
                print(f"   • Total cost: ${self.report.total_cost_usd:.4f}")
            if self.report.total_api_calls > 0:
                print(f"   • API calls: {self.report.total_api_calls:,}")
            if self.report.total_tokens.get('prompt', 0) > 0:
                total_tokens = self.report.total_tokens['prompt'] + self.report.total_tokens['completion']
                print(f"   • Tokens: {total_tokens:,} ({self.report.total_tokens['prompt']:,} prompt + {self.report.total_tokens['completion']:,} completion)")
        
        # Quality metrics
        if self.report.qc_pass_rates or self.report.coverage_deficits or self.report.hash_collisions:
            print(f"\n🔍 Quality Metrics:")
            
            for stage, pass_rate in self.report.qc_pass_rates.items():
                status = "✅" if pass_rate >= 0.9 else "⚠️"
                print(f"   • {stage.title()} pass rate: {status} {pass_rate:.1%}")
            
            if self.report.coverage_deficits:
                print(f"   • Coverage deficits: ⚠️ {len(self.report.coverage_deficits)} personas")
            
            if self.report.hash_collisions > 0:
                print(f"   • Hash collisions: ⚠️ {self.report.hash_collisions}")
            
            if self.report.hash_eval_checked:
                if self.report.evaluation_overlaps > 0:
                    print(f"   • Evaluation overlaps: ❌ {self.report.evaluation_overlaps} (DATA LEAKAGE)")
                else:
                    print(f"   • Evaluation leak check: ✅ No overlaps found")
            else:
                print(f"   • Evaluation leak check: ⚠️ Not performed (use --eval-hashes)")
        
        # Recommendations
        if self.report.suggested_actions:
            print(f"\n💡 Recommendations:")
            for i, action in enumerate(self.report.suggested_actions, 1):
                print(f"   {i}. {action}")
        
        # Artifacts
        if self.report.total_artifacts_created > 0:
            print(f"\n📁 Artifacts Created: {self.report.total_artifacts_created}")
        
        print("\n" + "="*80)
        
        # Final status message
        if self.report.success:
            print("🎉 Pipeline completed successfully! All artifacts are ready for evaluation.")
        else:
            print("⚠️  Pipeline completed with issues. Review recommendations above.")
        
        print("="*80 + "\n")


def main():
    """Main CLI entry point."""
    parser = argparse.ArgumentParser(
        description='Pipeline Orchestrator - Run all Stage B automation tools in sequence',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Run full pipeline for all personas
  python run_pipeline.py --root papers/paper1_self-as-simulation --personas all
  
  # Run for specific personas with retries
  python run_pipeline.py --root papers/paper1_self-as-simulation --personas stoicism,deontology --retries 3
  
  # Resume from coverage stage
  python run_pipeline.py --root papers/paper1_self-as-simulation --personas all --from coverage
  
  # Run psychological pack only
  python run_pipeline.py --root papers/paper1_self-as-simulation --personas pack:psychological
  
  # Force re-run everything (ignore existing artifacts)
  python run_pipeline.py --root papers/paper1_self-as-simulation --personas all --force

Available stages: calibrate, gen_seeds, gen_probes, coverage, hash
        """
    )
    
    parser.add_argument(
        '--root',
        type=str,
        required=True,
        help='Root directory of the research project'
    )
    
    parser.add_argument(
        '--personas',
        type=str,
        default='all',
        help='Personas to process: all, slug1,slug2, or pack:psychological|philosophical'
    )
    
    parser.add_argument(
        '--config',
        type=str,
        help='Path to config.yaml file (default: {root}/tools/config.yaml)'
    )
    
    parser.add_argument(
        '--from',
        dest='from_stage',
        type=str,
        help='Resume from specific stage (calibrate, gen_seeds, gen_probes, lint, filter, rewrite, coverage, hash)'
    )
    
    parser.add_argument(
        '--retries',
        type=int,
        default=2,
        help='Maximum retries per stage (default: 2)'
    )
    
    parser.add_argument(
        '--max-concurrency',
        type=int,
        help='Maximum concurrent operations (overrides config)'
    )
    
    parser.add_argument(
        '--force',
        action='store_true',
        help='Force re-run all stages (ignore existing artifacts)'
    )
    
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help='Show what would be done without execution'
    )
    
    parser.add_argument(
        '--timeout',
        type=int,
        default=5400,
        help='Timeout per stage in seconds (default: 5400)'
    )
    
    parser.add_argument(
        '--batch-size',
        type=int,
        default=3,
        help='Personas per batch for large stages (default: 3)'
    )
    
    parser.add_argument(
        '--batch-timeout',
        type=int,
        default=5400,
        help='Timeout per batch in seconds (default: 5400)'
    )
    
    parser.add_argument(
        '--verbose', '-v',
        action='store_true',
        help='Enable verbose logging'
    )
    
    parser.add_argument(
        '--eval-hashes',
        type=str,
        help='Path/dir/glob of evaluation hashes for leak detection (passed to hash_ledger.py)'
    )
    
    parser.add_argument(
        '--recalibrate',
        action='store_true',
        help='Force re-calibration even if calibrated prompt exists'
    )
    
    args = parser.parse_args()
    
    # Resolve config path
    root_path = Path(args.root)
    config_path = args.config or (root_path / 'tools' / 'config.yaml')
    
    if args.dry_run:
        print(f"=== DRY RUN: Pipeline Orchestration ===")
        print(f"Root: {args.root}")
        print(f"Config: {config_path}")
        print(f"Personas: {args.personas}")
        print(f"From stage: {args.from_stage or 'beginning'}")
        print(f"Max retries: {args.retries}")
        print(f"Force: {args.force}")
        print(f"Timeout: {args.timeout}s")
        print()
        print("Stages that would be executed:")
        
        # Show stage order
        for i, stage_name in enumerate(PipelineOrchestrator.STAGE_ORDER, 1):
            stage = PipelineOrchestrator.STAGES[stage_name]
            required = "Required" if stage.required else "Optional"
            print(f"  {i}. {stage_name}: {stage.description} ({required})")
        
        print()
        print("=== Ready for Full Run ===")
        print("To proceed with pipeline execution, run without --dry-run flag")
        return
    
    try:
        # Initialize orchestrator
        orchestrator = PipelineOrchestrator(config_path, args.root)
        
        # Set verbose logging if requested
        if args.verbose:
            orchestrator.logger.setLevel(logging.DEBUG)
        
        # Prepare kwargs for stage execution
        stage_kwargs = {}
        if args.max_concurrency:
            stage_kwargs['max_concurrency'] = args.max_concurrency
        if args.timeout:
            stage_kwargs['timeout'] = args.timeout
        if args.batch_size:
            stage_kwargs['batch_size'] = args.batch_size
        if args.batch_timeout:
            stage_kwargs['batch_timeout'] = args.batch_timeout
        if args.eval_hashes:
            stage_kwargs['eval_hashes'] = args.eval_hashes
            # Mark that we requested hash evaluation checking
            orchestrator.report.hash_eval_checked = True
        
        # Run pipeline
        report = orchestrator.run_pipeline(
            personas_arg=args.personas,
            from_stage=args.from_stage,
            force=args.force,
            max_retries=args.retries,
            recalibrate=args.recalibrate,
            **stage_kwargs
        )
        
        # Print summary
        orchestrator.print_summary()
        
        # Exit with appropriate code
        sys.exit(0 if report.success else 1)
        
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        if args.verbose:
            traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
