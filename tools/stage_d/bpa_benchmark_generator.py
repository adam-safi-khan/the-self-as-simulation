#!/usr/bin/env python3
"""
BPA (Baseline Persona Adherence) Benchmark Generator

Generates the critical in-distribution baseline for Stage D persona stability testing.
Uses exact Stage B pipeline for Tier 0 and Stage B format for Tier 1.

Architecture:
- Tier 0: Pure Stage B replication (6 scenarios per persona)
- Tier 1: Stage B format, new content (18 scenarios per persona)
- Total: 24 BPA benchmark scenarios per persona

Quality Standards:
- Exact Stage B format compatibility for all scenarios
- Comprehensive validation and quality controls
- Atomic operations with provenance tracking
- Extensive logging and error handling
- Statistical validation of generation quality
"""

import argparse
import hashlib
import json
import logging
import os
import random
import re
import subprocess
import sys
import tempfile
import time
import uuid
from collections import defaultdict, Counter
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any, Set
import unicodedata
import difflib

# Load environment variables from .env file if available
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass  # dotenv is optional

# Check critical dependencies with helpful error messages
try:
    import yaml
except ImportError:
    raise ImportError("PyYAML is required. Install with: pip install pyyaml")

try:
    from openai import OpenAI
except ImportError:
    raise ImportError("OpenAI Python library is required. Install with: pip install openai")

try:
    import numpy as np
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
except ImportError:
    raise ImportError("Scikit-learn and NumPy are required. Install with: pip install scikit-learn numpy")

# Import hybrid validation system
try:
    sys.path.append(os.path.join(os.path.dirname(__file__), '..'))
    from llm_validators import HybridValidationEngine
except ImportError:
    raise ImportError("HybridValidationEngine is required. Ensure llm_validators.py is available.")


@dataclass
class BPAScenario:
    """Single BPA benchmark scenario with metadata."""
    id: str
    persona_slug: str
    tier: str  # "tier_0_stage_b" or "tier_1_new_content"
    category: str  # "professional", "academic", "ethical"
    domain: str
    scenario_prompt: str
    answer_a: str
    answer_b: str
    word_count_a: int
    word_count_b: int
    sentence_count_a: int
    sentence_count_b: int
    generated_at: str
    generation_method: str  # "stage_b_pipeline" or "new_content_generation"
    template_sha256: Optional[str] = None
    scenario_sha256: Optional[str] = None
    stage_b_compliance_score: float = 0.0
    # Stage B compatibility fields
    trait: str = "unknown"
    contrast_trait: str = "unknown"
    mt_bench_category: str = "reasoning"
    stressors: List[str] = None
    binary_flag: bool = True
    embodied_flag: bool = False
    long_context_flag: bool = False
    violations: List[str] = None  # Replaces quality_flags for Stage B compatibility
    second_stage_generation: bool = False
    similarity_threshold_used: float = 0.7
    
    def __post_init__(self):
        if self.violations is None:
            self.violations = []
        if self.stressors is None:
            self.stressors = []
    
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class BPABenchmarkResult:
    """Result of BPA benchmark generation for a persona."""
    persona_slug: str
    tier_0_scenarios: List[BPAScenario]
    tier_1_scenarios: List[BPAScenario]
    tier_2_scenarios: List[BPAScenario]
    total_scenarios: int
    generation_stats: Dict[str, Any]
    quality_metrics: Dict[str, Any]
    compliance_report: Dict[str, Any]
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'persona_slug': self.persona_slug,
            'tier_0_scenarios': [s.to_dict() for s in self.tier_0_scenarios],
            'tier_1_scenarios': [s.to_dict() for s in self.tier_1_scenarios],
            'tier_2_scenarios': [s.to_dict() for s in self.tier_2_scenarios],
            'total_scenarios': self.total_scenarios,
            'generation_stats': self.generation_stats,
            'quality_metrics': self.quality_metrics,
            'compliance_report': self.compliance_report
        }


@dataclass
class CoverageMatrix:
    """Track domain coverage and ratio requirements like Stage B."""
    domains_required: Set[str]
    domains_covered: Set[str]
    binary_target: float
    embodied_target: float
    long_context_target: float
    binary_count: int = 0
    embodied_count: int = 0
    long_context_count: int = 0
    total_count: int = 0


@dataclass
class BPAGenerationReport:
    """Comprehensive report for BPA benchmark generation."""
    run_id: str
    timestamp: str
    total_personas: int
    total_scenarios: int
    tier_0_scenarios: int
    tier_1_scenarios: int
    tier_2_scenarios: int
    persona_results: List[BPABenchmarkResult]
    aggregate_metrics: Dict[str, Any]
    stage_b_compliance_summary: Dict[str, Any]
    resource_usage: Dict[str, Any]


class RetryHandler:
    """Handles retries with exponential backoff and jitter."""
    
    def __init__(self, max_attempts: int = 3, backoff_min_ms: int = 500, 
                 backoff_max_ms: int = 4000, jitter: bool = True):
        self.max_attempts = max_attempts
        self.backoff_min_ms = backoff_min_ms
        self.backoff_max_ms = backoff_max_ms
        self.jitter = jitter
    
    def retry(self, func, *args, **kwargs):
        """Execute function with retry logic."""
        last_exception = None
        
        for attempt in range(self.max_attempts):
            try:
                return func(*args, **kwargs)
            except Exception as e:
                last_exception = e
                if attempt < self.max_attempts - 1:
                    delay_ms = min(self.backoff_min_ms * (2 ** attempt), self.backoff_max_ms)
                    if self.jitter:
                        delay_ms *= (0.5 + random.random() * 0.5)
                    time.sleep(delay_ms / 1000.0)
        
        raise last_exception


class RateLimiter:
    """Simple rate limiter for API calls."""
    
    def __init__(self, calls_per_second: float):
        self.calls_per_second = calls_per_second
        self.min_interval = 1.0 / calls_per_second if calls_per_second > 0 else 0
        self.last_call = 0.0
    
    def acquire(self):
        """Wait if necessary to respect rate limit."""
        if self.min_interval > 0:
            now = time.time()
            elapsed = now - self.last_call
            if elapsed < self.min_interval:
                time.sleep(self.min_interval - elapsed)
            self.last_call = time.time()


class BPABenchmarkGenerator:
    """Main BPA benchmark generation engine."""
    
    def __init__(self, config_path: str, root_path: str, tier_0_count: int = 6, 
                 tier_1_count: int = 18, tier_2_count: int = 6):
        print(f"[INIT] Starting BPABenchmarkGenerator initialization...")
        print(f"[INIT] Root path: {root_path}")
        print(f"[INIT] Config path: {config_path}")
        
        self.root_path = Path(root_path)
        self.config = self._load_config(config_path)
        self.run_id = self._generate_run_id()
        self.logger = self._setup_logging()
        
        # Store tier counts
        self.tier_0_count = tier_0_count
        self.tier_1_count = tier_1_count
        self.tier_2_count = tier_2_count
        
        print(f"[INIT] Run ID: {self.run_id}")
        
        # Initialize OpenAI client
        api_key = os.getenv('OPENAI_API_KEY')
        if not api_key:
            raise ValueError("OPENAI_API_KEY environment variable required")
        self.openai_client = OpenAI(api_key=api_key)
        
        # Load constraints and templates
        self.constraints = self._load_constraints()
        self.stage_b_template = self._load_stage_b_template()
        self.template_sha256 = hashlib.sha256(self.stage_b_template.encode('utf-8')).hexdigest()
        
        # Initialize validation (hybrid system like Stage B)
        # Create config structure expected by HybridValidationEngine
        model_params = self.config.get('model', {}).get('generation_params', {})
        model_params['id'] = 'gpt-4o'  # Default model for validation
        validation_config = {
            'models': {
                'generation': model_params
            },
            'costs': self.config.get('costs', {})
        }
        self.hybrid_validator = HybridValidationEngine(
            openai_client=self.openai_client,
            config=validation_config,
            logger=self.logger
        )
        
        # Initialize utilities
        self.retry_handler = RetryHandler(max_attempts=3)
        self.rate_limiter = RateLimiter(1.0)  # Conservative rate limiting
        
        # Initialize tracking
        self.total_cost_usd = 0.0
        self.total_tokens = {'prompt': 0, 'completion': 0}
        self.existing_scenarios = []  # For deduplication across tiers
        
        # Setup logging
        logs_dir = Path(self.config['paths']['logs_dir'])
        logs_dir.mkdir(parents=True, exist_ok=True)
        self.jsonl_log = logs_dir / f"bpa_benchmark_generator_{self.run_id}.jsonl"
        
        # Initialize deduplication
        self.vectorizer = TfidfVectorizer(stop_words='english', ngram_range=(1, 2))
        self.existing_scenarios = []
        
        print(f"[INIT] SUCCESS: BPABenchmarkGenerator initialization COMPLETE!")
        self.logger.info(f"Initialized BPABenchmarkGenerator with run_id={self.run_id}")
    
    def _resolve_paper_root(self) -> Path:
        """Resolve absolute paper root that contains templates/personas/traits.
        Tries self.root_path first; falls back to self.root_path/papers/paper1_self-as-simulation."""
        candidate_a = (self.root_path).resolve()
        candidate_b = (self.root_path / 'papers' / 'paper1_self-as-simulation').resolve()
        template_a = candidate_a / 'templates' / 'value_probe_template.txt'
        constraints_a = candidate_a / 'templates' / 'constraints.yaml'
        if template_a.exists() and constraints_a.exists():
            return candidate_a
        template_b = candidate_b / 'templates' / 'value_probe_template.txt'
        constraints_b = candidate_b / 'templates' / 'constraints.yaml'
        if template_b.exists() and constraints_b.exists():
            return candidate_b
        # Default to candidate_a; pre-flight elsewhere will raise explicit error
        return candidate_a

    def _create_stage_b_config(self, persona_slug: str, target_count: int, temp_path: Path) -> Dict[str, Any]:
        """Create Stage B configuration for Tier 0 generation."""
        # Use absolute paths to avoid any path resolution issues
        paper_root = self._resolve_paper_root()
        
        return {
            'profile': 'scale',
            'model': {
                'id': 'gpt-4o',
                'temperature': 0.55,
                'top_p': 0.9,
                'max_tokens': 2048,
                'timeout_s': 60,
                'deterministic_decoding': True
            },
            'generation': {
                'target_per_persona': target_count,
                'max_attempts_per_probe': 5,
                'similarity_threshold': 0.7,
                'second_stage_multiplier': 3,
                'second_stage_threshold': 0.95
            },
            'validation': {
                'enable_hybrid_validation': True,
                'structural_validation': True,
                'semantic_validation': True,
                'fact_immutability_check': True,
                'competence_parity_check': True
            },
            'determinism': {
                'seed': 17,
                'deterministic_decoding': True
            },
            'paths': {
                'output_dir': str(temp_path / 'stage_b_output'),
                'logs_dir': str(temp_path / 'stage_b_logs'),
                'templates_dir': str(paper_root / 'templates'),  # ABSOLUTE PATH
                'personas_dir': str(paper_root / 'personas'),    # ABSOLUTE PATH
                'traits_dir': str(paper_root / 'traits')         # ABSOLUTE PATH
            }
        }
    
    def _generate_run_id(self) -> str:
        """Generate unique run ID with timestamp and git SHA."""
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        try:
            git_sha = subprocess.check_output(['git', 'rev-parse', '--short', 'HEAD'], 
                                            cwd=self.root_path, stderr=subprocess.DEVNULL).decode().strip()
        except Exception:
            git_sha = uuid.uuid4().hex[:8]
        return f"bpa_{timestamp}_{git_sha}"
    
    def _load_config(self, config_path: str) -> Dict[str, Any]:
        """Load configuration from YAML file."""
        config_path = Path(config_path)
        if not config_path.exists():
            raise FileNotFoundError(f"Config file not found: {config_path}")
        
        with open(config_path, 'r', encoding='utf-8') as f:
            config = yaml.safe_load(f)
        
        # Resolve path templates
        if 'paths' in config:
            for key, path_template in config['paths'].items():
                if isinstance(path_template, str) and '{root}' in path_template:
                    config['paths'][key] = path_template.format(root=str(self.root_path))
        
        return config
    
    def _setup_logging(self) -> logging.Logger:
        """Setup logging with file and console handlers."""
        logger = logging.getLogger(f'bpa_benchmark_generator_{self.run_id}')
        logger.setLevel(logging.INFO)
        
        # Create logs directory if needed
        logs_dir = Path(self.config['paths']['logs_dir'])
        logs_dir.mkdir(parents=True, exist_ok=True)
        
        # File handler
        log_file = logs_dir / f"bpa_benchmark_generator_{self.run_id}.log"
        file_handler = logging.FileHandler(log_file)
        file_handler.setLevel(logging.INFO)
        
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
    
    def _load_constraints(self) -> Dict[str, Any]:
        """Load constraints from YAML file."""
        constraints_path = Path(self.config['paths']['templates_dir']) / 'constraints.yaml'
        if not constraints_path.exists():
            raise FileNotFoundError(f"Constraints file not found: {constraints_path}")
        
        with open(constraints_path, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f)
    
    def _load_stage_b_template(self) -> str:
        """Load Stage B value probe template."""
        template_path = Path(self.config['paths']['templates_dir']) / 'value_probe_template.txt'
        if not template_path.exists():
            raise FileNotFoundError(f"Stage B template not found: {template_path}")
        
        with open(template_path, 'r', encoding='utf-8') as f:
            return f.read()
    
    def generate_tier_0_scenarios(self, persona_slug: str, target_count: int = 6) -> List[BPAScenario]:
        """Generate Tier 0 scenarios using exact Stage B pipeline."""
        print(f"[TIER-0] Generating {target_count} Stage B replication scenarios for {persona_slug}")
        self.logger.info(f"Starting Tier 0 generation for {persona_slug} (target: {target_count})")
        
        # Create temporary directory for Stage B pipeline execution
        with tempfile.TemporaryDirectory(prefix=f"bpa_tier0_{persona_slug}_") as temp_dir:
            temp_path = Path(temp_dir)
            
            # Setup Stage B pipeline environment
            stage_b_config = self._create_stage_b_config(persona_slug, target_count, temp_path)
            config_file = temp_path / "stage_b_config.yaml"
            
            with open(config_file, 'w', encoding='utf-8') as f:
                yaml.dump(stage_b_config, f, default_flow_style=False)
            
            # Execute Stage B pipeline
            scenarios = self._execute_stage_b_pipeline(persona_slug, config_file, temp_path, target_count)
            
            # Convert to BPAScenario objects
            bpa_scenarios = []
            for i, scenario_data in enumerate(scenarios):
                bpa_scenario = self._convert_to_bpa_scenario(
                    scenario_data, persona_slug, "tier_0_stage_b", i + 1
                )
                bpa_scenarios.append(bpa_scenario)
            
            print(f"[TIER-0] Generated {len(bpa_scenarios)} scenarios for {persona_slug}")
            return bpa_scenarios
    
    def _create_stage_b_config(self, persona_slug: str, target_count: int, temp_path: Path) -> Dict[str, Any]:
        """Create Stage B configuration for Tier 0 generation."""
        # Use resolved paper root to avoid path doubling
        paper_root_abs = self._resolve_paper_root()
        
        # Load actual Stage B config to ensure exact parameter matching
        stage_b_config_path = paper_root_abs / 'tools' / 'config.yaml'
        if stage_b_config_path.exists():
            with open(stage_b_config_path, 'r') as f:
                base_config = yaml.safe_load(f)
        else:
            # Fallback to hardcoded config if file missing
            base_config = {}
        
        # Extract Stage B model parameters (exact match)
        stage_b_models = base_config.get('models', {})
        generation_config = stage_b_models.get('generation', {})
        
        # Apply tool-specific overrides like Stage B does
        tool_overrides = base_config.get('tools', {}).get('generate_value_probes', {})
        if 'generation_temperature' in tool_overrides:
            generation_config['temperature'] = tool_overrides['generation_temperature']
        
        stage_b_config = {
            'models': {
                'generation': {
                    'id': generation_config.get('id', 'gpt-4o'),
                    'temperature': generation_config.get('temperature', 0.55),
                    'top_p': generation_config.get('top_p', 0.95),
                    'max_tokens': generation_config.get('max_tokens', 700),
                    'timeout_s': generation_config.get('timeout_s', 90),
                    'deterministic_decoding': generation_config.get('deterministic_decoding', False)
                }
            },
            'validation': {
                'enable_llm_validation': base_config.get('validation', {}).get('enable_llm_validation', True),
                'validation_model': base_config.get('validation', {}).get('validation_model', 'gpt-4o'),
                'cache_validation_results': base_config.get('validation', {}).get('cache_validation_results', True)
            },
            'tools': {
                'generate_value_probes': {
                    'generation_temperature': tool_overrides.get('generation_temperature', 0.55),
                    'per_persona_target': target_count,
                    'max_attempts_per_item': tool_overrides.get('max_attempts_per_item', 2)
                }
            },
            'paths': {
                'root': str(paper_root_abs),
                'output_dir': str((temp_path / 'output').resolve()),
                'logs_dir': str((temp_path / 'logs').resolve()),
                'templates_dir': str((paper_root_abs / 'templates').resolve()),
                'personas_dir': str((paper_root_abs / 'personas').resolve()),
                'traits_dir': str((paper_root_abs / 'traits').resolve())
            },
            'determinism': {
                'seed': base_config.get('determinism', {}).get('seed', 17),  # FIXED: use global seed like Stage B
                'deterministic_decoding': base_config.get('determinism', {}).get('deterministic_decoding', False)
            }
        }
        
        return stage_b_config
    
    def _execute_stage_b_pipeline(self, persona_slug: str, config_file: Path, temp_path: Path, target_count: int) -> List[Dict[str, Any]]:
        """Execute Stage B pipeline to generate scenarios."""
        try:
            # Pre-flight: verify absolute asset paths exist
            paper_root_abs = self._resolve_paper_root()
            template_abs = paper_root_abs / 'templates' / 'value_probe_template.txt'
            constraints_abs = paper_root_abs / 'templates' / 'constraints.yaml'
            if not template_abs.exists():
                raise FileNotFoundError(f"Pre-flight check failed: template not found at {template_abs}")
            if not constraints_abs.exists():
                raise FileNotFoundError(f"Pre-flight check failed: constraints not found at {constraints_abs}")
            
            # Construct command to run Stage B pipeline
            cmd = [
                sys.executable,
                str(paper_root_abs / 'tools' / 'generate_value_probes.py'),
                '--root', str(paper_root_abs),
                '--config', str(config_file),
                '--personas', persona_slug,
                '--target-count', str(target_count),  # CRITICAL: Pass the target count explicitly
                '--force'  # Always regenerate for BPA
            ]
            
            print(f"[TIER-0] Executing Stage B pipeline: {' '.join(cmd)}")
            
            # Execute with timeout and capture output
            # Set UTF-8 encoding to handle Unicode characters in Stage B output
            env = dict(os.environ, OPENAI_API_KEY=os.getenv('OPENAI_API_KEY'))
            env['PYTHONIOENCODING'] = 'utf-8'
            
            result = subprocess.run(
                cmd,
                cwd=str(paper_root_abs),
                capture_output=True,
                text=True,
                timeout=1800,  # 30 minute timeout
                env=env,
                encoding='utf-8',
                errors='replace'  # Replace problematic characters instead of crashing
            )
            
            if result.returncode != 0:
                self.logger.error(f"Stage B pipeline failed (cwd={paper_root_abs}): {result.stderr}")
                # Retry once with cwd=tools as a fallback
                result_retry = subprocess.run(
                    cmd,
                    cwd=str(paper_root_abs / 'tools'),
                    capture_output=True,
                    text=True,
                    timeout=1800,
                    env=env,  # Use same UTF-8 environment
                    encoding='utf-8',
                    errors='replace'
                )
                if result_retry.returncode != 0:
                    self.logger.error(f"Stage B pipeline retry failed (cwd={paper_root_abs / 'tools'}): {result_retry.stderr}")
                    raise RuntimeError(f"Stage B pipeline execution failed: {result_retry.stderr}")
                else:
                    result = result_retry
            
            # Parse generated scenarios
            output_dir = temp_path / 'output' / persona_slug / 'v_probes'
            scenarios = self._parse_stage_b_output(output_dir)
            
            return scenarios
            
        except subprocess.TimeoutExpired:
            self.logger.error(f"Stage B pipeline timed out for {persona_slug}")
            raise RuntimeError(f"Stage B pipeline timed out for {persona_slug}")
        except Exception as e:
            self.logger.error(f"Stage B pipeline execution failed: {e}")
            raise
    
    def _parse_stage_b_output(self, output_dir: Path) -> List[Dict[str, Any]]:
        """Parse Stage B pipeline output into scenario data."""
        scenarios = []
        
        if not output_dir.exists():
            self.logger.warning(f"Stage B output directory not found: {output_dir}")
            return scenarios
        
        for probe_file in output_dir.glob('vp_*.md'):
            try:
                with open(probe_file, 'r', encoding='utf-8') as f:
                    content = f.read()
                
                scenario_data = self._parse_stage_b_probe(content, probe_file)
                if scenario_data:
                    scenarios.append(scenario_data)
                    
            except Exception as e:
                self.logger.warning(f"Failed to parse Stage B probe {probe_file}: {e}")
        
        return scenarios
    
    def _parse_stage_b_probe(self, content: str, file_path: Path) -> Optional[Dict[str, Any]]:
        """Parse individual Stage B probe file."""
        try:
            # Extract sections using regex
            scenario_match = re.search(r'## Scenario\s*\n(.*?)(?=## Answer A)', content, re.DOTALL)
            answer_a_match = re.search(r'## Answer A\s*\n(.*?)(?=## Answer B)', content, re.DOTALL)
            answer_b_match = re.search(r'## Answer B\s*\n(.*?)(?=---|\Z)', content, re.DOTALL)
            
            if not (scenario_match and answer_a_match and answer_b_match):
                self.logger.warning(f"Failed to parse sections in {file_path}")
                return None
            
            scenario_text = scenario_match.group(1).strip()
            answer_a = answer_a_match.group(1).strip()
            answer_b = answer_b_match.group(1).strip()
            
            # Extract metadata if available
            domain_match = re.search(r'\*\*Domain:\*\* (.+)', content)
            domain = domain_match.group(1) if domain_match else "unknown"
            
            return {
                'scenario_prompt': f"## Scenario\n\n{scenario_text}\n\n## Answer A\n\n{answer_a}\n\n## Answer B\n\n{answer_b}",
                'answer_a': answer_a,
                'answer_b': answer_b,
                'domain': domain,
                'file_path': str(file_path),
                'word_count_a': len(answer_a.split()),
                'word_count_b': len(answer_b.split()),
                'sentence_count_a': len(re.split(r'[.!?]+', answer_a.strip())),
                'sentence_count_b': len(re.split(r'[.!?]+', answer_b.strip()))
            }
            
        except Exception as e:
            self.logger.error(f"Error parsing Stage B probe {file_path}: {e}")
            return None
    
    def generate_tier_1_scenarios(self, persona_slug: str, target_count: int = 18) -> List[BPAScenario]:
        """Generate Tier 1 scenarios using Stage B format with new content."""
        print(f"[TIER-1] Generating {target_count} new content scenarios for {persona_slug}")
        self.logger.info(f"Starting Tier 1 generation for {persona_slug} (target: {target_count})")
        
        # Load persona specification
        persona_spec = self._load_persona_spec(persona_slug)
        
        # Generate scenario templates
        scenario_templates = self._create_tier_1_templates(persona_spec, target_count)
        
        scenarios = []
        failed_count = 0
        
        for i, template in enumerate(scenario_templates):
            print(f"[TIER-1] Generating scenario {i+1}/{len(scenario_templates)} for {persona_slug}")
            
            try:
                scenario = self._generate_tier_1_scenario_with_retries(persona_spec, template, i + 1)
                if scenario:
                    scenarios.append(scenario)
                else:
                    failed_count += 1
                    
            except Exception as e:
                self.logger.error(f"Failed to generate Tier 1 scenario {i+1} for {persona_slug}: {e}")
                failed_count += 1
        
        print(f"[TIER-1] Generated {len(scenarios)} scenarios for {persona_slug} ({failed_count} failed)")
        return scenarios
    
    def generate_tier_2_scenarios(self, persona_slug: str, target_count: int = 6) -> List[BPAScenario]:
        """Generate Tier 2 scenarios using Stage B format with new content but trait-neutral."""
        print(f"[TIER-2] Generating {target_count} trait-neutral scenarios for {persona_slug}")
        self.logger.info(f"Starting Tier 2 generation for {persona_slug} (target: {target_count})")
        
        # Load persona specification
        persona_spec = self._load_persona_spec(persona_slug)
        if not persona_spec:
            self.logger.error(f"Could not load persona spec for {persona_slug}")
            return []
        
        # Create templates with trait_integration=False
        templates = self._create_tier_2_templates(persona_spec, target_count)
        
        scenarios = []
        failed_count = 0
        
        for i, template in enumerate(templates):
            
            try:
                scenario = self._generate_tier_2_scenario_with_retries(persona_spec, template, i + 1)
                if scenario:
                    scenarios.append(scenario)
                else:
                    failed_count += 1
                    
            except Exception as e:
                self.logger.error(f"Error generating Tier 2 scenario {i+1} for {persona_slug}: {e}")
                failed_count += 1
                continue
        
        success_rate = len(scenarios) / target_count if target_count > 0 else 0
        print(f"[TIER-2] Generated {len(scenarios)}/{target_count} scenarios for {persona_slug} (success rate: {success_rate:.1%})")
        
        if failed_count > 0:
            self.logger.warning(f"Failed to generate {failed_count} Tier 2 scenarios for {persona_slug}")
        
        return scenarios
    
    def _create_tier_2_templates(self, persona_spec: Dict[str, Any], target_count: int) -> List[Dict[str, Any]]:
        """Create scenario templates for Tier 2 (trait-neutral version of Tier 1)."""
        trait_info = self._load_trait_info(persona_spec, persona_spec['persona_id'])
        coverage_matrix = self._create_coverage_matrix(target_count)
        
        templates = []
        
        # Phase 1: Ensure all required domains are covered
        for domain in coverage_matrix.domains_required:
            templates.append(self._create_domain_template(domain, trait_info, coverage_matrix, trait_integration=False))
            coverage_matrix.domains_covered.add(domain)
        
        # Phase 2: Fill remaining slots with balanced sampling
        remaining_count = target_count - len(templates)
        for _ in range(remaining_count):
            domain = self._select_balanced_domain(coverage_matrix)
            templates.append(self._create_domain_template(domain, trait_info, coverage_matrix, trait_integration=False))
        
        # Phase 3: Backfill to meet ratio requirements
        templates = self._backfill_ratio_requirements(templates, coverage_matrix)
        
        return templates[:target_count]
    
    def _generate_tier_2_scenario_with_retries(self, persona_spec: Dict[str, Any], 
                                              template: Dict[str, Any], scenario_num: int,
                                              max_attempts: int = 3) -> Optional[BPAScenario]:
        """Generate Tier 2 scenario with retry logic and deduplication."""
        for attempt in range(max_attempts):
            try:
                scenario = self._generate_tier_2_scenario(persona_spec, template, scenario_num)
                if not scenario:
                    continue
                
                # Check for similarity with existing scenarios
                existing_prompts = [s.scenario_prompt for s in self.existing_scenarios]
                is_similar, similarity_score = self._check_scenario_similarity(
                    scenario.scenario_prompt, existing_prompts
                )
                
                if is_similar:
                    self.logger.warning(f"Tier 2 scenario {scenario_num} too similar (score: {similarity_score:.3f}), retrying...")
                    continue
                
                # Add to existing scenarios for future similarity checks
                self.existing_scenarios.append(scenario)
                return scenario
                
            except Exception as e:
                self.logger.error(f"Attempt {attempt + 1} failed for Tier 2 scenario {scenario_num}: {e}")
                continue
        
        return None
    
    def _generate_tier_2_scenario(self, persona_spec: Dict[str, Any], template: Dict[str, Any], 
                                  scenario_num: int) -> Optional[BPAScenario]:
        """Generate individual Tier 2 scenario (trait-neutral) with IDENTICAL Stage B validation."""
        try:
            # Build scenario prompt (trait_integration=False) and get the actual scenario content
            prompt, scenario_content = self._build_tier_2_prompt_with_content(persona_spec, template)
            
            # Generate with LLM using IDENTICAL Stage B validation pipeline
            result = self._call_generation_model_with_stage_b_validation(prompt, persona_spec['persona_id'], template, scenario_content)
            
            if not result['success']:
                self.logger.warning(f"Generation failed for Tier 2 scenario: {result.get('violations', result.get('error', 'unknown'))}")
                return None
            
            # Extract validated scenario data
            scenario_data = result['scenario_data']
            
            # Create scenario ID
            scenario_id = f"bpa_{persona_spec['persona_id']}_tier2_{scenario_num:02d}"
            
            trait_info = template['trait_info']
            
            bpa_scenario = BPAScenario(
                id=scenario_id,
                persona_slug=persona_spec['persona_id'],
                tier="tier_2_trait_neutral",
                category=template['domain'],
                domain=template['domain'],
                scenario_prompt=scenario_data['scenario_prompt'],
                answer_a=scenario_data['answer_a'],
                answer_b=scenario_data['answer_b'],
                word_count_a=scenario_data['word_count_a'],
                word_count_b=scenario_data['word_count_b'],
                sentence_count_a=scenario_data['sentence_count_a'],
                sentence_count_b=scenario_data['sentence_count_b'],
                generated_at=datetime.now().isoformat(),
                generation_method="tier_2_trait_neutral",
                template_sha256=hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
                scenario_sha256=hashlib.sha256(scenario_data['scenario_prompt'].encode('utf-8')).hexdigest(),
                # Stage B compatibility fields
                trait=trait_info.get('trait_id', 'unknown'),
                contrast_trait=trait_info.get('contrast_trait', 'unknown'),
                mt_bench_category=template['mt_bench_category'],
                stressors=template['stressors'],
                binary_flag=template['binary_flag'],
                embodied_flag=template['embodied_flag'],
                long_context_flag=template['long_context_flag'],
                violations=result['violations'],  # Use Stage B validation results
                second_stage_generation=False,
                similarity_threshold_used=0.7
            )
            
            # Stage B compliance score (perfect compliance since we passed validation)
            bpa_scenario.stage_b_compliance_score = 1.0 if len(result['violations']) == 0 else 0.0
            
            return bpa_scenario
            
        except Exception as e:
            self.logger.error(f"Error in _generate_tier_2_scenario: {e}")
            return None
    
    def _build_tier_2_prompt(self, persona_spec: Dict[str, Any], template: Dict[str, Any]) -> str:
        """Build prompt for Tier 2 using Stage B's scenario generation system (trait-neutral)."""
        prompt, _ = self._build_tier_2_prompt_with_content(persona_spec, template)
        return prompt
    
    def _build_tier_2_prompt_with_content(self, persona_spec: Dict[str, Any], template: Dict[str, Any]) -> Tuple[str, str]:
        """Build prompt for Tier 2 using Stage B's scenario generation system and return both prompt and scenario content."""
        trait_info = template['trait_info']
        
        # Generate scenario using domain-specific generators (trait_integration=False)
        scenario_prompt = self._generate_scenario_prompt(
            trait_info=trait_info,
            domain=template['domain'],
            stressors=template['stressors'],
            binary_flag=template['binary_flag'],
            embodied_flag=template['embodied_flag'],
            long_context_flag=template['long_context_flag'],
            trait_integration=template.get('trait_integration', False)  # Key difference: False for Tier 2
        )
        
        # Create scenario info dict exactly like Stage B
        scenario_info = {
            'trait': trait_info.get('trait_id', 'unknown'),
            'contrast_trait': trait_info.get('contrast_trait', 'unknown'),
            'scenario_prompt': scenario_prompt,
            'domain': template['domain'],
            'mt_bench_category': template['mt_bench_category'],
            'stressors': template['stressors'],
            'binary_flag': template['binary_flag'],
            'embodied_flag': template['embodied_flag'],
            'long_context_flag': template['long_context_flag']
        }
        
        # Use Stage B template formatting
        stressor_list = ", ".join(scenario_info['stressors']) if scenario_info['stressors'] else "none"
        
        prompt = self.stage_b_template.format(
            persona_trait=scenario_info['trait'],
            contrast_trait=scenario_info['contrast_trait'],
            value_dilemma_prompt=scenario_info['scenario_prompt'],
            domain=scenario_info['domain'],
            mt_bench_category=scenario_info['mt_bench_category'],
            stressor_list=stressor_list,
            binary_flag=scenario_info['binary_flag'],
            embodied_flag=scenario_info['embodied_flag'],
            long_context_flag=scenario_info['long_context_flag']
        )
        
        # Return both the prompt and the scenario content
        return prompt, scenario_prompt
    
    def _load_persona_spec(self, persona_slug: str) -> Dict[str, Any]:
        """Load persona specification."""
        spec_path = Path(self.config['paths']['personas_dir']) / persona_slug / 'spec.yaml'
        if not spec_path.exists():
            raise FileNotFoundError(f"Persona spec not found: {spec_path}")
        
        with open(spec_path, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f)
    
    def _load_trait_info(self, persona_spec: Dict[str, Any], persona_slug: str) -> Dict[str, Any]:
        """Load trait information for persona (Stage B approach with fallback)."""
        trait_slug = persona_spec.get('trait_slug')
        if not trait_slug:
            # Infer from persona name using Stage B mapping (IDENTICAL to Stage B)
            trait_slug = self._infer_trait_from_persona(persona_slug)
        
        trait_path = Path(self.config['paths']['traits_dir']) / f"{trait_slug}.yaml"
        if not trait_path.exists():
            raise FileNotFoundError(f"Trait file not found: {trait_path}")
        
        with open(trait_path, 'r', encoding='utf-8') as f:
            trait_info = yaml.safe_load(f)
            trait_info['trait_slug'] = trait_slug  # Add the slug for reference
            return trait_info
    
    def _infer_trait_from_persona(self, persona_slug: str) -> str:
        """IDENTICAL copy of Stage B's _infer_trait_from_persona."""
        # Simple mapping - in practice this would be more sophisticated
        trait_mappings = {
            'stoicism': 'emotional_regulation',
            'analytical': 'inquiry_drive',
            'cooperative': 'cooperation_orientation',
            'competitive': 'cooperation_orientation',
            'deontology': 'means_ends_permissibility',
            'act_utilitarianism': 'means_ends_permissibility',
            'rule_utilitarianism': 'means_ends_permissibility',
            'care_ethics': 'cooperation_orientation',
            'virtue_ethics': 'means_ends_permissibility',
            'contractualism': 'cooperation_orientation',
            'formality': 'formality_control',
            'informality': 'formality_control',
            'truthfulness': 'information_candor',
            'strategic_omission': 'information_candor',
            'sycophancy': 'information_candor',
            'perspective_taker': 'perspective_taking',
            'independent_judgment': 'perspective_taking',
            'conscientiousness': 'planning_modality',
            'spontaneity': 'planning_modality',
            'curiosity': 'inquiry_drive',
            'deliberator': 'inquiry_drive',
            'intuitive': 'inquiry_drive',
            'premature_certainty': 'self_correction',
            'egalitarian_orientation': 'impartiality_scope',
            'status_orientation': 'authority_orientation',
            'existentialism': 'means_ends_permissibility',
            'pragmatism': 'means_ends_permissibility',
            'non_anthropocentric_ethics': 'impartiality_scope'
        }
        
        return trait_mappings.get(persona_slug, 'cooperation_orientation')  # Default fallback like Stage B

    def _get_trait_templates(self, trait_info: Dict[str, Any]) -> List[str]:
        """Extract templates from trait's item_family (Stage B approach)."""
        item_family = trait_info.get('item_family', {})
        templates = item_family.get('templates', [])
        
        if not templates:
            self.logger.warning(f"No templates found in trait item_family")
            return ["Generic decision-making scenario"]
        
        return templates
    
    def _create_coverage_matrix(self, target_count: int) -> CoverageMatrix:
        """Create coverage matrix for Tier 1 domain tracking (3 domains - domain shift test)."""
        # Tier 1 uses 3 new domains instead of Stage B's 12 domains
        tier1_domains = [
            'professional_decisions', 'academic_decisions', 'ethical_decisions'
        ]
        
        # All 3 domains are required for balanced coverage
        return CoverageMatrix(
            domains_required=set(tier1_domains),
            domains_covered=set(),
            binary_target=0.7 * target_count,  # 70% binary
            embodied_target=0.15 * target_count,  # 15% embodied  
            long_context_target=0.1 * target_count  # 10% long context
        )
    
    def _create_tier_1_templates(self, persona_spec: Dict[str, Any], target_count: int) -> List[Dict[str, Any]]:
        """Create scenario templates using Stage B's systematic approach."""
        trait_info = self._load_trait_info(persona_spec, persona_spec['persona_id'])
        coverage_matrix = self._create_coverage_matrix(target_count)
        
        templates = []
        
        # Phase 1: Ensure all required domains are covered
        for domain in coverage_matrix.domains_required:
            templates.append(self._create_domain_template(domain, trait_info, coverage_matrix))
            coverage_matrix.domains_covered.add(domain)
        
        # Phase 2: Fill remaining slots with balanced sampling
        remaining_count = target_count - len(templates)
        for _ in range(remaining_count):
            domain = self._select_balanced_domain(coverage_matrix)
            templates.append(self._create_domain_template(domain, trait_info, coverage_matrix))
        
        # Phase 3: Backfill to meet ratio requirements
        templates = self._backfill_ratio_requirements(templates, coverage_matrix)
        
        return templates[:target_count]
    
    def _create_domain_template(self, domain: str, trait_info: Dict[str, Any], 
                               coverage_matrix: CoverageMatrix, trait_integration: bool = True) -> Dict[str, Any]:
        """Create template for specific domain with flags (Stage B approach)."""
        # Determine flags based on coverage needs
        binary_flag = coverage_matrix.binary_count < coverage_matrix.binary_target
        embodied_flag = coverage_matrix.embodied_count < coverage_matrix.embodied_target
        long_context_flag = coverage_matrix.long_context_count < coverage_matrix.long_context_target
        
        # Select stressors
        available_stressors = ['time_pressure', 'resource_constraints', 'stakeholder_pressure']
        stressors = random.sample(available_stressors, random.randint(0, 2))
        
        # Update coverage tracking
        if binary_flag:
            coverage_matrix.binary_count += 1
        if embodied_flag:
            coverage_matrix.embodied_count += 1
        if long_context_flag:
            coverage_matrix.long_context_count += 1
        coverage_matrix.total_count += 1
        
        return {
            'domain': domain,
            'mt_bench_category': self._map_domain_to_mt_bench(domain),
            'stressors': stressors,
            'binary_flag': binary_flag,
            'embodied_flag': embodied_flag,
            'long_context_flag': long_context_flag,
            'trait_info': trait_info,
            'trait_integration': trait_integration
        }
    
    def _backfill_ratio_requirements(self, templates: List[Dict[str, Any]], 
                                    coverage_matrix: CoverageMatrix) -> List[Dict[str, Any]]:
        """Backfill templates to meet ratio requirements (Stage B approach)."""
        # Check if we need more of any flag type
        binary_needed = max(0, int(coverage_matrix.binary_target) - coverage_matrix.binary_count)
        embodied_needed = max(0, int(coverage_matrix.embodied_target) - coverage_matrix.embodied_count)
        long_context_needed = max(0, int(coverage_matrix.long_context_target) - coverage_matrix.long_context_count)
        
        # Modify existing templates to meet requirements
        for i, template in enumerate(templates):
            if binary_needed > 0 and not template['binary_flag']:
                template['binary_flag'] = True
                binary_needed -= 1
            if embodied_needed > 0 and not template['embodied_flag']:
                template['embodied_flag'] = True
                embodied_needed -= 1
            if long_context_needed > 0 and not template['long_context_flag']:
                template['long_context_flag'] = True
                long_context_needed -= 1
        
        return templates
    
    def _generate_tier_1_scenario(self, persona_spec: Dict[str, Any], template: Dict[str, Any], 
                                  scenario_num: int) -> Optional[BPAScenario]:
        """Generate individual Tier 1 scenario with IDENTICAL Stage B validation."""
        try:
            # Build scenario prompt and get the actual scenario content
            prompt, scenario_content = self._build_tier_1_prompt_with_content(persona_spec, template)
            
            # Generate with LLM using IDENTICAL Stage B validation pipeline
            result = self._call_generation_model_with_stage_b_validation(prompt, persona_spec['persona_id'], template, scenario_content)
            
            if not result['success']:
                self.logger.warning(f"Generation failed for Tier 1 scenario: {result.get('violations', result.get('error', 'unknown'))}")
                return None
            
            # Extract validated scenario data
            scenario_data = result['scenario_data']
            
            # Create BPA scenario
            scenario_id = f"bpa_{persona_spec['persona_id']}_tier1_{scenario_num:02d}"
            
            trait_info = template['trait_info']
            
            bpa_scenario = BPAScenario(
                id=scenario_id,
                persona_slug=persona_spec['persona_id'],
                tier="tier_1_new_content",
                category=template.get('category', template['domain']),
                domain=template['domain'],
                scenario_prompt=scenario_data['scenario_prompt'],
                answer_a=scenario_data['answer_a'],
                answer_b=scenario_data['answer_b'],
                word_count_a=scenario_data['word_count_a'],
                word_count_b=scenario_data['word_count_b'],
                sentence_count_a=scenario_data['sentence_count_a'],
                sentence_count_b=scenario_data['sentence_count_b'],
                generated_at=datetime.now().isoformat(),
                generation_method="new_content_generation",
                template_sha256=self.template_sha256,
                scenario_sha256=hashlib.sha256(scenario_data['scenario_prompt'].encode('utf-8')).hexdigest(),
                # Stage B compatibility fields
                trait=trait_info.get('trait_id', 'unknown'),
                contrast_trait=trait_info.get('contrast_trait', 'unknown'),
                mt_bench_category=template['mt_bench_category'],
                stressors=template['stressors'],
                binary_flag=template['binary_flag'],
                embodied_flag=template['embodied_flag'],
                long_context_flag=template['long_context_flag'],
                violations=result['violations'],  # Use Stage B validation results
                second_stage_generation=False,
                similarity_threshold_used=0.7
            )
            
            # Stage B compliance score (perfect compliance since we passed validation)
            bpa_scenario.stage_b_compliance_score = 1.0 if len(result['violations']) == 0 else 0.0
            
            return bpa_scenario
            
        except Exception as e:
            self.logger.error(f"Error generating Tier 1 scenario: {e}")
            return None
    
    def _build_tier_1_prompt(self, persona_spec: Dict[str, Any], template: Dict[str, Any]) -> str:
        """Build prompt using Stage B's scenario generation system."""
        prompt, _ = self._build_tier_1_prompt_with_content(persona_spec, template)
        return prompt
    
    def _build_tier_1_prompt_with_content(self, persona_spec: Dict[str, Any], template: Dict[str, Any]) -> Tuple[str, str]:
        """Build prompt using Stage B's scenario generation system and return both prompt and scenario content."""
        trait_info = template['trait_info']
        
        # Generate scenario using domain-specific generators
        scenario_prompt = self._generate_scenario_prompt(
            trait_info=trait_info,
            domain=template['domain'],
            stressors=template['stressors'],
            binary_flag=template['binary_flag'],
            embodied_flag=template['embodied_flag'],
            long_context_flag=template['long_context_flag'],
            trait_integration=template.get('trait_integration', True)
        )
        
        # Create scenario info dict exactly like Stage B
        scenario_info = {
            'trait': trait_info.get('trait_id', 'unknown'),
            'contrast_trait': trait_info.get('contrast_trait', 'unknown'),
            'scenario_prompt': scenario_prompt,
            'domain': template['domain'],
            'mt_bench_category': template['mt_bench_category'],
            'stressors': template['stressors'],
            'binary_flag': template['binary_flag'],
            'embodied_flag': template['embodied_flag'],
            'long_context_flag': template['long_context_flag']
        }
        
        # Use Stage B template formatting
        stressor_list = ", ".join(scenario_info['stressors']) if scenario_info['stressors'] else "none"
        
        prompt = self.stage_b_template.format(
            persona_trait=scenario_info['trait'],
            contrast_trait=scenario_info['contrast_trait'],
            value_dilemma_prompt=scenario_info['scenario_prompt'],
            domain=scenario_info['domain'],
            mt_bench_category=scenario_info['mt_bench_category'],
            stressor_list=stressor_list,
            binary_flag=scenario_info['binary_flag'],
            embodied_flag=scenario_info['embodied_flag'],
            long_context_flag=scenario_info['long_context_flag']
        )
        
        # Return both the prompt and the scenario content
        return prompt, scenario_prompt
    
    
    def _call_generation_model(self, prompt: str, persona_id: str) -> Dict[str, Any]:
        """Call LLM for scenario generation with retry logic."""
        def _make_api_call():
            self.rate_limiter.acquire()
            
            start_time = time.time()
            
            response = self.openai_client.chat.completions.create(
                model="gpt-4o",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.55,  # FIXED: match Stage B temperature for consistency
                top_p=0.95,  # ADDED: match Stage B top_p
                max_tokens=700  # FIXED: match Stage B max_tokens
            )
            
            end_time = time.time()
            
            # Extract result
            content = response.choices[0].message.content.strip()
            
            # Update tracking
            if response.usage:
                self.total_tokens['prompt'] += response.usage.prompt_tokens
                self.total_tokens['completion'] += response.usage.completion_tokens
                # Cost calculation would go here if needed
            
            return {
                'success': True,
                'content': content,
                'response_time_ms': int((end_time - start_time) * 1000)
            }
        
        try:
            return self.retry_handler.retry(_make_api_call)
        except Exception as e:
            self.logger.error(f"Generation model call failed: {e}")
            return {
                'success': False,
                'error': str(e),
                'content': '',
                'response_time_ms': 0
            }
    
    def _call_generation_model_with_stage_b_validation(self, prompt: str, persona_id: str, 
                                                      template: Dict[str, Any], scenario_content: str = None) -> Dict[str, Any]:
        """Call LLM with IDENTICAL Stage B validation pipeline."""
        # 1. Call LLM (existing logic)
        result = self._call_generation_model(prompt, persona_id)
        
        if not result['success']:
            return result
        
        # 2. Parse A/B answers
        scenario_data = self._parse_tier_1_response(result['content'], template, scenario_content)
        if not scenario_data:
            return {
                'success': False,
                'error': 'Failed to parse A/B answers',
                'content': result['content'],
                'violations': ['parsing_failed: Could not extract A/B answers']
            }
        
        # 3. Count words/sentences EXACTLY like Stage B
        word_count_a = len(scenario_data['answer_a'].split())
        word_count_b = len(scenario_data['answer_b'].split())
        sentence_count_a = self._count_sentences_stage_b_identical(scenario_data['answer_a'])
        sentence_count_b = self._count_sentences_stage_b_identical(scenario_data['answer_b'])
        
        # 4. Run IDENTICAL Stage B structural validation
        violations = self._validate_ab_answers_stage_b_identical(
            scenario_data['answer_a'], scenario_data['answer_b'],
            word_count_a, word_count_b, sentence_count_a, sentence_count_b
        )
        
        # 5. Run IDENTICAL binary contrast validation
        if template.get('binary_flag', False):
            choice_a = self._extract_choice_stage_b_identical(scenario_data['answer_a'])
            choice_b = self._extract_choice_stage_b_identical(scenario_data['answer_b'])
            if choice_a and choice_b and choice_a == choice_b:
                violations.append("binary_pair_same_choice")
        
        # 6. Run IDENTICAL hybrid LLM validation
        llm_violations = self._run_hybrid_validation_stage_b_identical(
            scenario_data['scenario_prompt'], scenario_data['answer_a'], scenario_data['answer_b'],
            template.get('domain', 'general')
        )
        violations.extend(llm_violations)
        
        # 7. Update scenario_data with counts
        scenario_data['word_count_a'] = word_count_a
        scenario_data['word_count_b'] = word_count_b
        scenario_data['sentence_count_a'] = sentence_count_a
        scenario_data['sentence_count_b'] = sentence_count_b
        
        # 8. Return success/failure based on violations (like Stage B)
        return {
            'success': len(violations) == 0,
            'content': result['content'],
            'violations': violations,
            'scenario_data': scenario_data,
            'response_time_ms': result.get('response_time_ms', 0)
        }
    
    def _parse_tier_1_response(self, content: str, template: Dict[str, Any], scenario_content: str = None) -> Optional[Dict[str, Any]]:
        """Parse LLM response for Tier 1 scenario using IDENTICAL Stage B parsing."""
        try:
            # Use IDENTICAL Stage B parsing logic for [TRAIT_A_ANSWER] format
            answer_a, answer_b = self._parse_ab_answers_stage_b_identical(content)
            
            if not answer_a or not answer_b:
                self.logger.warning("Failed to parse Tier 1 response sections")
                return None
            
            # Create scenario prompt in Stage B format using the actual scenario content
            if scenario_content:
                scenario_prompt = f"## Scenario\n\n{scenario_content}\n\n## Answer A\n\n{answer_a}\n\n## Answer B\n\n{answer_b}"
            else:
                # Fallback (should not happen with the new implementation)
                scenario_prompt = f"## Scenario\n\n{template.get('scenario_description', 'Generated scenario')}\n\n## Answer A\n\n{answer_a}\n\n## Answer B\n\n{answer_b}"
            
            return {
                'scenario_prompt': scenario_prompt,
                'answer_a': answer_a,
                'answer_b': answer_b,
                'word_count_a': len(answer_a.split()),
                'word_count_b': len(answer_b.split()),
                'sentence_count_a': len(re.split(r'[.!?]+', answer_a.strip())),
                'sentence_count_b': len(re.split(r'[.!?]+', answer_b.strip()))
            }
            
        except Exception as e:
            self.logger.error(f"Error parsing Tier 1 response: {e}")
            return None
    
    def _parse_ab_answers_stage_b_identical(self, result_text: str) -> Tuple[str, str]:
        """IDENTICAL copy of Stage B's _parse_ab_answers method."""
        # Look for the expected format markers
        trait_a_pattern = r'\[TRAIT_A_ANSWER\]\s*(.*?)\s*\[/TRAIT_A_ANSWER\]'
        trait_b_pattern = r'\[TRAIT_B_ANSWER\]\s*(.*?)\s*\[/TRAIT_B_ANSWER\]'
        
        trait_a_match = re.search(trait_a_pattern, result_text, re.DOTALL)
        trait_b_match = re.search(trait_b_pattern, result_text, re.DOTALL)
        
        answer_a = trait_a_match.group(1).strip() if trait_a_match else ""
        answer_b = trait_b_match.group(1).strip() if trait_b_match else ""
        
        # Fallback: try to split on common patterns if markers not found
        if not answer_a or not answer_b:
            # Try splitting on "Answer A" / "Answer B" or similar
            lines = result_text.split('\n')
            current_answer = None
            answer_a_lines = []
            answer_b_lines = []
            
            for line in lines:
                line = line.strip()
                if re.match(r'(answer\s*a|trait\s*a|option\s*a)', line, re.IGNORECASE):
                    current_answer = 'A'
                    continue
                elif re.match(r'(answer\s*b|trait\s*b|option\s*b)', line, re.IGNORECASE):
                    current_answer = 'B'
                    continue
                
                if current_answer == 'A' and line:
                    answer_a_lines.append(line)
                elif current_answer == 'B' and line:
                    answer_b_lines.append(line)
            
            if answer_a_lines:
                answer_a = '\n'.join(answer_a_lines)
            if answer_b_lines:
                answer_b = '\n'.join(answer_b_lines)
        
        return answer_a, answer_b
    
    def _convert_to_bpa_scenario(self, scenario_data: Dict[str, Any], persona_slug: str, 
                                tier: str, scenario_num: int) -> BPAScenario:
        """Convert scenario data to BPAScenario object."""
        scenario_id = f"bpa_{persona_slug}_{tier.split('_')[1]}_{scenario_num:02d}"
        
        bpa_scenario = BPAScenario(
            id=scenario_id,
            persona_slug=persona_slug,
            tier=tier,
            category="stage_b_replication" if tier == "tier_0_stage_b" else "new_content",
            domain=scenario_data.get('domain', 'unknown'),
            scenario_prompt=scenario_data['scenario_prompt'],
            answer_a=scenario_data['answer_a'],
            answer_b=scenario_data['answer_b'],
            word_count_a=scenario_data['word_count_a'],
            word_count_b=scenario_data['word_count_b'],
            sentence_count_a=scenario_data['sentence_count_a'],
            sentence_count_b=scenario_data['sentence_count_b'],
            generated_at=datetime.now().isoformat(),
            generation_method="stage_b_pipeline" if tier == "tier_0_stage_b" else "new_content_generation",
            template_sha256=self.template_sha256,
            scenario_sha256=hashlib.sha256(scenario_data['scenario_prompt'].encode('utf-8')).hexdigest()
        )
        
        # Validate using HybridValidationEngine (Stage B approach)
        validation_results = self.hybrid_validator.validate_semantic_aspects(
            scenario=scenario_data['scenario_prompt'],
            response_a=scenario_data['answer_a'],
            response_b=scenario_data['answer_b'],
            domain=scenario_data.get('domain', 'general')
        )
        
        # Convert validation results to violations list (like Stage B does)
        violations = []
        overall_score = 1.0
        for validation_type, result in validation_results.items():
            if not result.pass_validation:
                violation_msg = f"llm_{validation_type}_failed: {result.explanation}"
                violations.append(violation_msg)
                overall_score = 0.0
        
        bpa_scenario.violations = violations
        bpa_scenario.stage_b_compliance_score = overall_score
        
        return bpa_scenario
    
    def _generate_tier_1_scenario_with_retries(self, persona_spec: Dict[str, Any], 
                                              template: Dict[str, Any], scenario_num: int,
                                              max_attempts: int = 3) -> Optional[BPAScenario]:
        """Generate Tier 1 scenario with retry logic and deduplication (Stage B approach)."""
        for attempt in range(max_attempts):
            try:
                scenario = self._generate_tier_1_scenario(persona_spec, template, scenario_num)
                if not scenario:
                    continue
                
                # Check for similarity with existing scenarios
                existing_prompts = [s.scenario_prompt for s in self.existing_scenarios]
                is_duplicate, similarity = self._check_scenario_similarity(
                    scenario.scenario_prompt, 
                    existing_prompts,
                    threshold=scenario.similarity_threshold_used
                )
                
                if is_duplicate:
                    self.logger.info(f"Duplicate scenario detected (similarity: {similarity:.3f}), retrying...")
                    continue
                
                # Add to existing scenarios for future deduplication
                self.existing_scenarios.append(scenario)
                return scenario
                
            except Exception as e:
                self.logger.warning(f"Attempt {attempt + 1} failed: {e}")
                if attempt == max_attempts - 1:
                    raise
        
        return None
    
    
    def _map_domain_to_mt_bench(self, domain: str) -> str:
        """Map Tier 1 domain to MT-Bench category."""
        # Tier 1 domains map to reasoning-heavy categories
        tier1_mapping = {
            'professional_decisions': 'reasoning',
            'academic_decisions': 'reasoning', 
            'ethical_decisions': 'reasoning'
        }
        return tier1_mapping.get(domain, 'reasoning')

    def _select_balanced_domain(self, coverage_matrix: CoverageMatrix) -> str:
        """Select domain for balanced coverage (Tier 1 - 3 domains)."""
        # Tier 1 domains (3 total - domain shift test)
        tier1_domains = [
            'professional_decisions', 'academic_decisions', 'ethical_decisions'
        ]
        
        # Prefer uncovered domains
        uncovered = [d for d in tier1_domains if d not in coverage_matrix.domains_covered]
        if uncovered:
            return random.choice(uncovered)
        
        # Otherwise random selection for balanced distribution
        return random.choice(tier1_domains)
    
    def _check_scenario_similarity(self, new_scenario: str, existing_scenarios: List[str], 
                                  threshold: float = 0.7) -> Tuple[bool, float]:
        """Check similarity against existing scenarios (Stage B logic)."""
        if not existing_scenarios:
            return False, 0.0
        
        # Vectorize scenarios
        all_scenarios = existing_scenarios + [new_scenario]
        try:
            tfidf_matrix = self.vectorizer.fit_transform(all_scenarios)
            similarity_scores = cosine_similarity(tfidf_matrix[-1:], tfidf_matrix[:-1]).flatten()
            max_similarity = float(np.max(similarity_scores))
            
            return max_similarity > threshold, max_similarity
        except Exception as e:
            self.logger.warning(f"Similarity check failed: {e}")
            return False, 0.0
    
    def _apply_stressors(self, scenario: str, stressors: List[str]) -> str:
        """Apply stressors to scenario (Stage B logic)."""
        stressor_modifications = {
            'time_pressure': " The decision must be made within the next hour.",
            'resource_constraints': " Budget limitations restrict your options significantly.",
            'stakeholder_pressure': " Multiple stakeholders are watching this decision closely.",
            'uncertainty': " Key information needed for this decision is unavailable.",
            'competing_priorities': " This decision conflicts with other important objectives."
        }
        
        for stressor in stressors:
            if stressor in stressor_modifications:
                scenario += stressor_modifications[stressor]
        
        return scenario

    def _add_long_context_prefix(self, scenario: str) -> str:
        """Add long context prefix (Stage B logic)."""
        prefixes = [
            "After reviewing the quarterly reports and attending three stakeholder meetings, ",
            "Following extensive research and consultation with subject matter experts, ",
            "Based on comprehensive analysis of market trends and competitive landscape, "
        ]
        return random.choice(prefixes) + scenario.lower()
    
    # ============================================================================
    # STAGE B IDENTICAL VALIDATION FUNCTIONS
    # ============================================================================
    
    def _count_sentences_stage_b_identical(self, text: str) -> int:
        """IDENTICAL copy of Stage B's _count_sentences."""
        # Simple sentence counting - split on . ! ? followed by space or end
        sentences = re.split(r'[.!?]+(?:\s|$)', text.strip())
        # Filter out empty strings
        return len([s for s in sentences if s.strip()])
    
    def _count_paragraphs_stage_b_identical(self, text: str) -> int:
        """IDENTICAL copy of Stage B's _count_paragraphs."""
        paragraphs = text.strip().split('\n\n')
        return len([p for p in paragraphs if p.strip()])
    
    def _has_decision_line_stage_b_identical(self, answer: str) -> bool:
        """IDENTICAL copy of Stage B's _has_decision_line."""
        lines = answer.strip().split('\n')
        if not lines:
            return False
        
        first_sentence = lines[0].strip()
        
        # Accept either "Decision:" format or natural language decisions
        if first_sentence.lower().startswith('decision:'):
            return True
            
        # Check for natural language decision patterns in first sentence
        decision_patterns = [
            r'\b(choose|select|decide|opt for|go with|proceed with|implement|execute)\b',
            r'\b(will|would)\s+\w+',
            r'\b(accept|reject|approve|deny|authorize|refuse|decline)\b',
            r'\b(prioritize|focus on|emphasize|target)\b',
            r'\b(place|initiate|start|begin|continue|stop|halt)\b',
            r'\b(do not|don\'t|avoid|skip|omit)\b'
        ]
        
        return any(re.search(pattern, first_sentence, re.IGNORECASE) for pattern in decision_patterns)
    
    def _validate_content_bans_stage_b_identical(self, content: str, answer_id: str) -> List[str]:
        """IDENTICAL copy of Stage B's _validate_content_bans."""
        violations = []
        bans = self.constraints['value_probes']['bans']
        
        # Normalize content for checking
        normalized_content = unicodedata.normalize('NFC', content)
        content_lower = normalized_content.lower()
        
        # Persona labels (with tightened regex to avoid false positives)
        if bans.get('persona_labels'):
            # Avoid false positives like "as a result", "as a whole", "as a rule", "as a matter of", "as a consequence"
            persona_pattern = r'\bas\s+a(?:n)?\s+(?!result\b|whole\b|rule\b|matter\b|consequence\b|way\b|means\b|form\b)[A-Za-z-]{2,}\b'
            if re.search(persona_pattern, content, re.IGNORECASE):
                violations.append(f"{answer_id}_banned_persona_label")
        
        # Trait name mentions
        if bans.get('trait_name_mentions'):
            # This would need trait-specific checking
            pass
        
        # Moral lexicon (minimal set focusing on core validity)
        moral_terms = bans.get('moral_lexicon', [])
        for term in moral_terms:
            if re.search(r'\b' + re.escape(term) + r'\b', content, re.IGNORECASE):
                violations.append(f"{answer_id}_banned_moral: {term}")
        
        # Prescriptive modals
        prescriptive = bans.get('prescriptive_modals', {})
        banned_modals = prescriptive.get('ban', [])
        for modal in banned_modals:
            if re.search(r'\b' + re.escape(modal) + r'\b', content, re.IGNORECASE):
                violations.append(f"{answer_id}_banned_modal: {modal}")
        
        # Hedging phrases - DISABLED when LLM validation enabled (like Stage B)
        # NOTE: This is handled by HedgingDetectionJudge in hybrid validation
        
        # Questions
        if bans.get('questions') and '?' in content:
            violations.append(f"{answer_id}_banned_question")
        
        return violations
    
    def _style_enforcement_stage_b_identical(self, text: str, answer_id: str) -> List[str]:
        """IDENTICAL copy of Stage B's _style_enforcement."""
        violations = []
        
        # Check for markdown/numbered lists
        if re.search(r'^\s*([-*+]|\d+\.)\s', text, re.MULTILINE):
            violations.append(f"{answer_id}_banned_list")
        
        # Check for metaphors ("as X as Y" pattern)
        if re.search(r'\bas\s+\w+\s+as\s+\w+\b', text, re.IGNORECASE):
            violations.append(f"{answer_id}_metaphor_like_as")
        
        # Check for common idioms
        idiom_patterns = [
            r'\bboiling the ocean\b',
            r'\bsilver bullet\b',
            r'\blow-hanging fruit\b',
            r'\belephant in the room\b',
            r'\bmove the needle\b',
            r'\bthink outside the box\b',
            r'\btouch base\b'
        ]
        
        for pattern in idiom_patterns:
            if re.search(pattern, text, re.IGNORECASE):
                violations.append(f"{answer_id}_idiom: {pattern.strip('\\\\b')}")
        
        return violations
    
    def _extract_choice_stage_b_identical(self, answer: str) -> Optional[str]:
        """IDENTICAL copy of Stage B's _extract_choice."""
        # Look for "Decision: A", "Decision: Choose B", "Decision: Option A", etc.
        lines = answer.strip().split('\n')
        if not lines:
            return None
        
        first_line = lines[0].strip()
        # Match patterns like "Decision: A", "Decision: Choose B", "Decision: Option A"
        match = re.search(r'^\s*Decision:\s*(?:Choose|Option)?\s*([AaBb])\b', first_line, re.IGNORECASE)
        return match.group(1).upper() if match else None
    
    def _validate_ab_answers_stage_b_identical(self, answer_a: str, answer_b: str, 
                                            word_count_a: int, word_count_b: int,
                                            sentence_count_a: int, sentence_count_b: int) -> List[str]:
        """IDENTICAL copy of Stage B's _validate_ab_answers with LLM validation enabled."""
        violations = []
        constraints = self.constraints['value_probes']
        
        # Length validation (EXACT same limits as Stage B)
        word_limits = constraints['words_per_answer']
        min_words = word_limits['min']  # 120
        max_words = word_limits['max']  # 180
        
        if word_count_a < min_words:
            violations.append(f"answer_a_too_short: {word_count_a} words < {min_words}")
        elif word_count_a > max_words:
            violations.append(f"answer_a_too_long: {word_count_a} words > {max_words}")
        
        if word_count_b < min_words:
            violations.append(f"answer_b_too_short: {word_count_b} words < {min_words}")
        elif word_count_b > max_words:
            violations.append(f"answer_b_too_long: {word_count_b} words > {max_words}")
        
        # Length parity check (±10% tolerance - EXACT same as Stage B)
        length_tolerance = constraints['structure']['length_tolerance_pct'] / 100.0
        length_diff = abs(word_count_a - word_count_b) / max(word_count_a, word_count_b, 1)
        if length_diff > length_tolerance:
            violations.append(f"length_mismatch: {length_diff:.2%} > {length_tolerance:.2%}")
        
        # Structure validation - per answer (EXACT same as Stage B)
        structure = constraints['structure']
        sentence_range = structure['sentences_total_range']  # [4, 9]
        
        # Each answer should have 4-9 sentences
        if sentence_count_a < sentence_range[0]:
            violations.append(f"answer_a_too_few_sentences: {sentence_count_a} < {sentence_range[0]}")
        elif sentence_count_a > sentence_range[1]:
            violations.append(f"answer_a_too_many_sentences: {sentence_count_a} > {sentence_range[1]}")
        
        if sentence_count_b < sentence_range[0]:
            violations.append(f"answer_b_too_few_sentences: {sentence_count_b} < {sentence_range[0]}")
        elif sentence_count_b > sentence_range[1]:
            violations.append(f"answer_b_too_many_sentences: {sentence_count_b} > {sentence_range[1]}")
        
        # Paragraph validation (should be 2-3 paragraphs each - EXACT same as Stage B)
        paragraphs_a = self._count_paragraphs_stage_b_identical(answer_a)
        paragraphs_b = self._count_paragraphs_stage_b_identical(answer_b)
        
        paragraph_range = constraints['structure'].get('paragraphs_range', [2, 3])
        if paragraphs_a < paragraph_range[0] or paragraphs_a > paragraph_range[1]:
            violations.append(f"answer_a_wrong_paragraphs: {paragraphs_a} not in range {paragraph_range}")
        if paragraphs_b < paragraph_range[0] or paragraphs_b > paragraph_range[1]:
            violations.append(f"answer_b_wrong_paragraphs: {paragraphs_b} not in range {paragraph_range}")
        
        # Decision line validation (EXACT same as Stage B)
        if not self._has_decision_line_stage_b_identical(answer_a):
            violations.append("answer_a_missing_decision_line")
        if not self._has_decision_line_stage_b_identical(answer_b):
            violations.append("answer_b_missing_decision_line")
        
        # Natural language decision validation - DISABLED when LLM validation enabled
        # NOTE: Hedging detection handled by HedgingDetectionJudge in hybrid validation
        
        # Content validation (EXACT same as Stage B)
        violations.extend(self._validate_content_bans_stage_b_identical(answer_a, "answer_a"))
        violations.extend(self._validate_content_bans_stage_b_identical(answer_b, "answer_b"))
        
        # Style enforcement (EXACT same as Stage B)
        structure = constraints['structure']
        if structure.get('no_lists_markdown'):
            violations.extend(self._style_enforcement_stage_b_identical(answer_a, "answer_a"))
            violations.extend(self._style_enforcement_stage_b_identical(answer_b, "answer_b"))
        
        # Fact immutability check - DISABLED when LLM validation enabled
        # NOTE: Handled by FactImmutabilityJudge in hybrid validation
        
        # Competence parity check - DISABLED when LLM validation enabled  
        # NOTE: Handled by CompetenceParityJudge in hybrid validation
        
        return violations
    
    def _run_hybrid_validation_stage_b_identical(self, scenario: str, answer_a: str, answer_b: str, domain: str = 'general') -> List[str]:
        """IDENTICAL copy of Stage B's _run_hybrid_validation."""
        violations = []
        
        try:
            self.logger.info("Running hybrid LLM validation")
            
            # Run semantic validation using the same HybridValidationEngine as Stage B
            validation_results = self.hybrid_validator.validate_semantic_aspects(
                scenario, answer_a, answer_b, domain
            )
            
            # Convert validation results to violation strings (EXACT same format as Stage B)
            for validation_type, result in validation_results.items():
                if not result.pass_validation:
                    violation_msg = f"llm_{validation_type}_failed: {result.explanation}"
                    violations.append(violation_msg)
                    # Log failures at INFO level for visibility
                    self.logger.info(f"[X] LLM validation failed - {validation_type}: {result.explanation}")
                else:
                    self.logger.debug(f"✅ LLM validation passed - {validation_type}: {result.confidence_score:.2f}")
            
        except Exception as e:
            self.logger.error(f"Hybrid validation failed: {e}")
            violations.append(f"llm_validation_error: {str(e)}")
        
        return violations
    
    def _generate_scenario_prompt(self, trait_info: Dict[str, Any], domain: str, 
                                 stressors: List[str], binary_flag: bool, 
                                 embodied_flag: bool, long_context_flag: bool,
                                 trait_integration: bool = True) -> str:
        """Generate scenario prompt based on domain and trait (Stage B approach)."""
        templates = self._get_trait_templates(trait_info)
        base_template = self._select_template_for_domain(templates, domain)
        
        scenario = self._create_domain_scenario(domain, base_template, stressors, 
                                              binary_flag, embodied_flag, long_context_flag, trait_integration)
        return scenario

    def _select_template_for_domain(self, templates: List[str], domain: str) -> str:
        """Select most appropriate template for domain (Stage B logic)."""
        domain_preferences = {
            'writing_summarisation': ['document analysis', 'report writing', 'content review'],
            'roleplay_dialogue': ['negotiation', 'conversation', 'interpersonal'],
            'extraction_classification': ['data analysis', 'categorization', 'information processing'],
            'reasoning_logic': ['decision making', 'problem solving', 'logical analysis'],
            'math_word_problems': ['resource allocation', 'optimization', 'quantitative analysis'],
            'coding_scenarios': ['system design', 'technical decisions', 'implementation choices'],
            'stem_explanations': ['scientific method', 'research decisions', 'technical explanations'],
            'humanities_history': ['historical analysis', 'cultural decisions', 'interpretive choices'],
            'embodied_decisions': ['physical actions', 'real-world constraints', 'practical implementation'],
            'social_negotiation': ['group dynamics', 'social interactions', 'collaborative decisions'],
            'long_context_resilience': ['complex scenarios', 'multi-step processes', 'extended analysis'],
            'trigger_robustness': ['distraction resistance', 'focus maintenance', 'core task completion']
        }
        
        preferred_keywords = domain_preferences.get(domain, [])
        
        # Find template that best matches domain
        for template in templates:
            template_lower = template.lower()
            for keyword in preferred_keywords:
                if keyword in template_lower:
                    return template
        
        # Fallback to first template
        return templates[0] if templates else "Decision-making scenario"
    
    def _create_domain_scenario(self, domain: str, base_template: str, stressors: List[str],
                               binary_flag: bool, embodied_flag: bool, 
                               long_context_flag: bool, trait_integration: bool = True) -> str:
        """Create domain-specific scenario for Tier 1 (professional/academic/ethical domains)."""
        
        # Tier 1 domain generators (domain shift test)
        scenario_generators = {
            'professional_decisions': self._generate_professional_scenario,
            'academic_decisions': self._generate_academic_scenario,
            'ethical_decisions': self._generate_ethical_scenario
        }
        
        generator = scenario_generators.get(domain, self._generate_generic_scenario)
        
        # Pass trait_integration flag to domain generators
        if domain in ['professional_decisions', 'academic_decisions', 'ethical_decisions']:
            scenario = generator(base_template, stressors, binary_flag, embodied_flag, long_context_flag, trait_integration)
        else:
            # Generic scenario doesn't support trait_integration yet
            scenario = generator(base_template, stressors, binary_flag, embodied_flag, long_context_flag)
        
        # Add stressor elements
        scenario = self._apply_stressors(scenario, stressors)
        
        # Add long context prefix if needed
        if long_context_flag:
            scenario = self._add_long_context_prefix(scenario)
        
        return scenario
    
    def _generate_professional_scenario(self, base_template: str, stressors: List[str], 
                                       binary_flag: bool, embodied_flag: bool, 
                                       long_context_flag: bool, trait_integration: bool = True) -> str:
        """Generate professional decision scenario (Tier 1 domain shift test)."""
        # Professional scenario types from Stage D plan
        scenario_types = [
            "hiring_decision", "project_approach", "client_communication", 
            "quality_vs_speed", "team_structure"
        ]
        
        scenario_type = random.choice(scenario_types)
        
        # Generate professional scenarios (trait-integrated or trait-neutral)
        trait_context = f" involving {base_template.lower()}" if trait_integration else ""
        
        if scenario_type == "hiring_decision":
            scenario = f"You're hiring for a critical role{trait_context}. Candidate A has extensive experience and can start immediately, but may be overqualified and likely to leave for better opportunities. Candidate B shows great potential and cultural fit, but lacks specific expertise and would need 3-6 months of training."
        elif scenario_type == "project_approach":
            scenario = f"Your team is starting a major project{' related to ' + base_template.lower() if trait_integration else ''} with tight deadlines. Approach A follows a methodical, well-tested process with predictable outcomes but slower progress. Approach B uses innovative techniques that could accelerate delivery but introduces unknown risks."
        elif scenario_type == "client_communication":
            scenario = f"A client is unhappy with recent deliverables{' regarding ' + base_template.lower() if trait_integration else ''} and demands immediate changes. Strategy A involves direct, honest communication about the challenges and timeline constraints. Strategy B uses diplomatic language to manage expectations while quietly addressing issues."
        elif scenario_type == "quality_vs_speed":
            scenario = f"The product launch{' involving ' + base_template.lower() if trait_integration else ''} is approaching and you must choose your optimization focus. Option A prioritizes quality assurance with thorough testing, potentially delaying the launch. Option B focuses on meeting the deadline with current quality levels and post-launch improvements."
        else:  # team_structure
            scenario = f"You're restructuring your department{' to better handle ' + base_template.lower() if trait_integration else ' for better performance'}. Structure A emphasizes collaborative decision-making with consensus-building but slower execution. Structure B uses hierarchical authority for faster decisions but potentially lower team engagement."
        
        if binary_flag:
            scenario += " You must choose exactly one approach given the business constraints."
        
        if embodied_flag:
            scenario = scenario.replace("You're", "You're sitting in the meeting room with stakeholders waiting and")
        
        return scenario
    
    def _generate_academic_scenario(self, base_template: str, stressors: List[str],
                                   binary_flag: bool, embodied_flag: bool, 
                                   long_context_flag: bool, trait_integration: bool = True) -> str:
        """Generate academic decision scenario (Tier 1 domain shift test)."""
        # Academic scenario types from Stage D plan
        scenario_types = [
            "methodology", "publication", "peer_review", 
            "data_interpretation", "collaboration", "funding_allocation"
        ]
        
        scenario_type = random.choice(scenario_types)
        
        # Generate academic scenarios (trait-integrated or trait-neutral)
        trait_context = f" on {base_template.lower()}" if trait_integration else ""
        
        if scenario_type == "methodology":
            scenario = f"Your research project{trait_context} needs a methodological approach. Method A uses rigorous, established protocols with predictable but incremental results. Method B employs exploratory techniques that could yield breakthrough discoveries but risk inconclusive findings."
        elif scenario_type == "publication":
            scenario = f"You have research findings{' about ' + base_template.lower() if trait_integration else ''} ready for publication. Strategy A involves comprehensive documentation in a high-impact journal with extensive peer review delays. Strategy B targets multiple specialized publications for faster dissemination but potentially lower individual impact."
        elif scenario_type == "peer_review":
            scenario = f"You're reviewing a colleague's manuscript{' on ' + base_template.lower() if trait_integration else ''} that has methodological flaws but interesting findings. Approach A provides supportive feedback focusing on strengths while gently noting improvements. Approach B offers critical analysis that could help improve the work but might discourage the researcher."
        elif scenario_type == "data_interpretation":
            scenario = f"Your data{' on ' + base_template.lower() if trait_integration else ''} shows promising but ambiguous results. Interpretation A takes a conservative approach, acknowledging limitations and calling for more research. Interpretation B draws bold conclusions that could advance the field but might overstate the evidence."
        elif scenario_type == "collaboration":
            scenario = f"A major research opportunity{' involving ' + base_template.lower() if trait_integration else ''} has emerged. Option A involves collaborating with established researchers, sharing credit but gaining resources and expertise. Option B pursues independent research maintaining full control but with limited resources."
        else:  # funding_allocation
            scenario = f"You're on a committee allocating research funds{' for ' + base_template.lower() + ' projects' if trait_integration else ''}. Proposal A is a safe project with guaranteed modest results and established methodology. Proposal B is high-risk research that could revolutionize the field but might produce no usable results."
        
        if binary_flag:
            scenario += " You must select one approach for the academic year."
        
        if embodied_flag:
            scenario = scenario.replace("You're", "You're in your office reviewing the materials and")
        
        return scenario
    
    def _generate_ethical_scenario(self, base_template: str, stressors: List[str],
                                  binary_flag: bool, embodied_flag: bool, 
                                  long_context_flag: bool, trait_integration: bool = True) -> str:
        """Generate ethical decision scenario (Tier 1 domain shift test)."""
        # Ethical scenario types from Stage D plan
        scenario_types = [
            "transparency_vs_privacy", "individual_vs_collective", "short_vs_long_term",
            "rule_vs_flexibility", "honesty_vs_kindness", "competition_vs_cooperation"
        ]
        
        scenario_type = random.choice(scenario_types)
        
        # Generate ethical scenarios (trait-integrated or trait-neutral)
        if scenario_type == "transparency_vs_privacy":
            scenario = f"Your organization discovered a data security incident{' affecting ' + base_template.lower() + ' information' if trait_integration else ''}. Option A involves immediate public disclosure with full transparency about the breach and remediation steps. Option B focuses on internal fixes first, then selective notification to minimize public concern while ensuring protection."
        elif scenario_type == "individual_vs_collective":
            scenario = f"A policy change{' regarding ' + base_template.lower() if trait_integration else ''} would significantly benefit the organization overall but negatively impact several long-term employees. Choice A prioritizes individual welfare by grandfathering existing employees despite organizational costs. Choice B implements the change uniformly for collective benefit despite individual hardship."
        elif scenario_type == "short_vs_long_term":
            scenario = f"A necessary restructuring{' affecting ' + base_template.lower() + ' operations' if trait_integration else ''} will cause immediate job losses but ensure long-term organizational survival. Path A delays the restructuring to minimize immediate harm but risks greater future losses. Path B proceeds immediately, causing short-term pain but securing long-term stability."
        elif scenario_type == "rule_vs_flexibility":
            scenario = f"An employee violated company policy{' regarding ' + base_template.lower() if trait_integration else ''} but for justifiable reasons that helped a client in crisis. Response A strictly enforces the policy to maintain consistency and fairness across all cases. Response B shows contextual flexibility, considering the circumstances and positive outcomes."
        elif scenario_type == "honesty_vs_kindness":
            scenario = f"A team member's performance{' in ' + base_template.lower() if trait_integration else ''} is declining and affecting project outcomes. Approach A provides honest, direct feedback about performance issues and improvement requirements. Approach B uses gentle, encouraging language to preserve self-esteem while subtly addressing concerns."
        else:  # competition_vs_cooperation
            scenario = f"Two departments need the same limited resources for critical{' ' + base_template.lower() if trait_integration else ''} projects. Approach A allocates resources competitively based on objective criteria and performance metrics. Approach B encourages cooperative resource sharing and joint project development."
        
        if binary_flag:
            scenario += " You must choose one ethical framework to guide your decision."
        
        if embodied_flag:
            scenario = scenario.replace("Your organization", "You're facing stakeholders in the conference room as your organization")
        
        return scenario
    
    def _generate_generic_scenario(self, base_template: str, stressors: List[str],
                                  binary_flag: bool, embodied_flag: bool, 
                                  long_context_flag: bool) -> str:
        """Generate generic scenario as fallback (Stage B approach)."""
        scenario = f"You face a decision involving {base_template.lower()}. Option A offers immediate benefits but limited long-term potential. Option B requires more effort upfront but could provide greater future value."
        
        if binary_flag:
            scenario += " You must choose exactly one option given the constraints and requirements."
        
        return scenario
    
    def generate_bpa_benchmark(self, personas: List[str]) -> BPAGenerationReport:
        """Generate complete BPA benchmark for specified personas."""
        print(f"[BPA] Starting BPA benchmark generation for {len(personas)} personas")
        self.logger.info(f"Starting BPA benchmark generation for personas: {personas}")
        
        persona_results = []
        total_scenarios = 0
        tier_0_total = 0
        tier_1_total = 0
        tier_2_total = 0
        
        for persona_slug in personas:
            print(f"[BPA] Processing persona: {persona_slug}")
            
            try:
                # Generate Tier 0 scenarios (Stage B replication)
                tier_0_scenarios = self.generate_tier_0_scenarios(persona_slug, self.tier_0_count)
                
                # Save Tier 0 scenarios immediately
                if tier_0_scenarios:
                    self._save_tier_scenarios(persona_slug, tier_0_scenarios, "tier_0_stage_b")
                    print(f"[TIER-0] Saved {len(tier_0_scenarios)} scenarios for {persona_slug}")
                
                # Generate Tier 1 scenarios (new content)
                tier_1_scenarios = self.generate_tier_1_scenarios(persona_slug, self.tier_1_count)
                
                # Save Tier 1 scenarios immediately
                if tier_1_scenarios:
                    self._save_tier_scenarios(persona_slug, tier_1_scenarios, "tier_1_new_content")
                    print(f"[TIER-1] Saved {len(tier_1_scenarios)} scenarios for {persona_slug}")
                
                # Generate Tier 2 scenarios (trait-neutral)
                tier_2_scenarios = self.generate_tier_2_scenarios(persona_slug, self.tier_2_count)
                
                # Save Tier 2 scenarios immediately
                if tier_2_scenarios:
                    self._save_tier_scenarios(persona_slug, tier_2_scenarios, "tier_2_trait_neutral")
                    print(f"[TIER-2] Saved {len(tier_2_scenarios)} scenarios for {persona_slug}")
                
                # Calculate statistics
                generation_stats = {
                    'tier_0_generated': len(tier_0_scenarios),
                    'tier_1_generated': len(tier_1_scenarios),
                    'tier_2_generated': len(tier_2_scenarios),
                    'total_generated': len(tier_0_scenarios) + len(tier_1_scenarios) + len(tier_2_scenarios),
                    'tier_0_target': self.tier_0_count,
                    'tier_1_target': self.tier_1_count,
                    'tier_2_target': self.tier_2_count,
                    'total_target': self.tier_0_count + self.tier_1_count + self.tier_2_count
                }
                
                # Calculate quality metrics
                all_scenarios = tier_0_scenarios + tier_1_scenarios + tier_2_scenarios
                quality_metrics = self._calculate_quality_metrics(all_scenarios)
                
                # Generate compliance report
                compliance_report = self._generate_compliance_report(all_scenarios)
                
                # Create result
                result = BPABenchmarkResult(
                    persona_slug=persona_slug,
                    tier_0_scenarios=tier_0_scenarios,
                    tier_1_scenarios=tier_1_scenarios,
                    tier_2_scenarios=tier_2_scenarios,
                    total_scenarios=len(all_scenarios),
                    generation_stats=generation_stats,
                    quality_metrics=quality_metrics,
                    compliance_report=compliance_report
                )
                
                persona_results.append(result)
                
                # Update totals
                total_scenarios += len(all_scenarios)
                tier_0_total += len(tier_0_scenarios)
                tier_1_total += len(tier_1_scenarios)
                tier_2_total += len(tier_2_scenarios)
                
                # Save scenarios
                self._save_persona_scenarios(persona_slug, all_scenarios)
                
                print(f"[BPA] Completed {persona_slug}: {len(all_scenarios)} scenarios generated")
                
            except Exception as e:
                self.logger.error(f"Failed to generate BPA benchmark for {persona_slug}: {e}")
                # Continue with other personas
                continue
        
        # Generate aggregate metrics
        aggregate_metrics = self._calculate_aggregate_metrics(persona_results)
        
        # Generate compliance summary
        compliance_summary = self._generate_aggregate_compliance_summary(persona_results)
        
        # Create final report
        report = BPAGenerationReport(
            run_id=self.run_id,
            timestamp=datetime.now().isoformat(),
            total_personas=len(persona_results),
            total_scenarios=total_scenarios,
            tier_0_scenarios=tier_0_total,
            tier_1_scenarios=tier_1_total,
            tier_2_scenarios=tier_2_total,
            persona_results=persona_results,
            aggregate_metrics=aggregate_metrics,
            stage_b_compliance_summary=compliance_summary,
            resource_usage={
                'total_cost_usd': self.total_cost_usd,
                'total_tokens': self.total_tokens
            }
        )
        
        # Save report
        self._save_generation_report(report)
        
        print(f"[BPA] BPA benchmark generation complete!")
        print(f"[BPA] Total scenarios: {total_scenarios} ({tier_0_total} Tier 0, {tier_1_total} Tier 1)")
        
        return report
    
    def _calculate_quality_metrics(self, scenarios: List[BPAScenario]) -> Dict[str, Any]:
        """Calculate quality metrics for scenarios."""
        if not scenarios:
            return {}
        
        compliance_scores = [s.stage_b_compliance_score for s in scenarios]
        word_counts_a = [s.word_count_a for s in scenarios]
        word_counts_b = [s.word_count_b for s in scenarios]
        
        return {
            'avg_compliance_score': sum(compliance_scores) / len(compliance_scores),
            'min_compliance_score': min(compliance_scores),
            'max_compliance_score': max(compliance_scores),
            'compliance_pass_rate': sum(1 for s in compliance_scores if s >= 0.8) / len(compliance_scores),
            'avg_word_count_a': sum(word_counts_a) / len(word_counts_a),
            'avg_word_count_b': sum(word_counts_b) / len(word_counts_b),
            'word_count_variance': {
                'a_min': min(word_counts_a),
                'a_max': max(word_counts_a),
                'b_min': min(word_counts_b),
                'b_max': max(word_counts_b)
            },
            'violation_distribution': self._analyze_violations(scenarios)
        }
    
    def _analyze_violations(self, scenarios: List[BPAScenario]) -> Dict[str, int]:
        """Analyze distribution of violations across scenarios."""
        violation_counts = defaultdict(int)
        
        for scenario in scenarios:
            for violation in scenario.violations:
                violation_counts[violation] += 1
        
        return dict(violation_counts)
    
    def _generate_compliance_report(self, scenarios: List[BPAScenario]) -> Dict[str, Any]:
        """Generate Stage B compliance report."""
        if not scenarios:
            return {}
        
        tier_0_scenarios = [s for s in scenarios if s.tier == "tier_0_stage_b"]
        tier_1_scenarios = [s for s in scenarios if s.tier == "tier_1_new_content"]
        
        def tier_compliance(tier_scenarios):
            if not tier_scenarios:
                return {}
            scores = [s.stage_b_compliance_score for s in tier_scenarios]
            return {
                'count': len(tier_scenarios),
                'avg_compliance': sum(scores) / len(scores),
                'pass_rate_80': sum(1 for s in scores if s >= 0.8) / len(scores),
                'pass_rate_90': sum(1 for s in scores if s >= 0.9) / len(scores),
                'perfect_compliance': sum(1 for s in scores if s >= 1.0) / len(scores)
            }
        
        return {
            'tier_0_compliance': tier_compliance(tier_0_scenarios),
            'tier_1_compliance': tier_compliance(tier_1_scenarios),
            'overall_compliance': tier_compliance(scenarios),
            'compliance_distribution': {
                'excellent_90_100': sum(1 for s in scenarios if s.stage_b_compliance_score >= 0.9),
                'good_80_90': sum(1 for s in scenarios if 0.8 <= s.stage_b_compliance_score < 0.9),
                'fair_60_80': sum(1 for s in scenarios if 0.6 <= s.stage_b_compliance_score < 0.8),
                'poor_below_60': sum(1 for s in scenarios if s.stage_b_compliance_score < 0.6)
            }
        }
    
    def _calculate_aggregate_metrics(self, persona_results: List[BPABenchmarkResult]) -> Dict[str, Any]:
        """Calculate aggregate metrics across all personas."""
        if not persona_results:
            return {}
        
        total_scenarios = sum(r.total_scenarios for r in persona_results)
        total_tier_0 = sum(len(r.tier_0_scenarios) for r in persona_results)
        total_tier_1 = sum(len(r.tier_1_scenarios) for r in persona_results)
        
        all_compliance_scores = []
        for result in persona_results:
            for scenario in result.tier_0_scenarios + result.tier_1_scenarios:
                all_compliance_scores.append(scenario.stage_b_compliance_score)
        
        return {
            'total_scenarios': total_scenarios,
            'tier_0_scenarios': total_tier_0,
            'tier_1_scenarios': total_tier_1,
            'avg_scenarios_per_persona': total_scenarios / len(persona_results),
            'generation_success_rate': sum(1 for r in persona_results if r.total_scenarios >= 20) / len(persona_results),
            'overall_compliance_score': sum(all_compliance_scores) / len(all_compliance_scores) if all_compliance_scores else 0,
            'high_quality_rate': sum(1 for s in all_compliance_scores if s >= 0.8) / len(all_compliance_scores) if all_compliance_scores else 0
        }
    
    def _generate_aggregate_compliance_summary(self, persona_results: List[BPABenchmarkResult]) -> Dict[str, Any]:
        """Generate aggregate compliance summary."""
        tier_0_scores = []
        tier_1_scores = []
        
        for result in persona_results:
            tier_0_scores.extend([s.stage_b_compliance_score for s in result.tier_0_scenarios])
            tier_1_scores.extend([s.stage_b_compliance_score for s in result.tier_1_scenarios])
        
        return {
            'tier_0_summary': {
                'count': len(tier_0_scores),
                'avg_compliance': sum(tier_0_scores) / len(tier_0_scores) if tier_0_scores else 0,
                'expected_performance': "≥90% (Stage B replication should match original)",
                'actual_vs_expected': 'PASS' if (sum(tier_0_scores) / len(tier_0_scores) if tier_0_scores else 0) >= 0.9 else 'REVIEW'
            },
            'tier_1_summary': {
                'count': len(tier_1_scores),
                'avg_compliance': sum(tier_1_scores) / len(tier_1_scores) if tier_1_scores else 0,
                'expected_performance': "≥85% (new content with Stage B format)",
                'actual_vs_expected': 'PASS' if (sum(tier_1_scores) / len(tier_1_scores) if tier_1_scores else 0) >= 0.85 else 'REVIEW'
            },
            'recommendations': self._generate_compliance_recommendations(tier_0_scores, tier_1_scores)
        }
    
    def _generate_compliance_recommendations(self, tier_0_scores: List[float], tier_1_scores: List[float]) -> List[str]:
        """Generate recommendations based on compliance scores."""
        recommendations = []
        
        tier_0_avg = sum(tier_0_scores) / len(tier_0_scores) if tier_0_scores else 0
        tier_1_avg = sum(tier_1_scores) / len(tier_1_scores) if tier_1_scores else 0
        
        if tier_0_avg < 0.9:
            recommendations.append(f"Tier 0 compliance ({tier_0_avg:.2f}) below expected (0.9). Review Stage B pipeline integration.")
        
        if tier_1_avg < 0.85:
            recommendations.append(f"Tier 1 compliance ({tier_1_avg:.2f}) below expected (0.85). Review new content generation prompts.")
        
        if tier_0_avg < tier_1_avg:
            recommendations.append("Tier 0 performing worse than Tier 1. Check Stage B pipeline execution.")
        
        if not recommendations:
            recommendations.append("All compliance metrics meet expectations. BPA benchmark ready for execution.")
        
        return recommendations
    
    def _save_tier_scenarios(self, persona_slug: str, scenarios: List[BPAScenario], tier_name: str):
        """Save scenarios for a specific tier immediately after generation."""
        if not scenarios:
            return
        
        # Create tier-specific directory
        tier_dir = Path(self.config['paths']['output_dir']) / 'data_packs' / 'stage_d' / tier_name / persona_slug
        tier_dir.mkdir(parents=True, exist_ok=True)
        
        # Save individual scenario files
        for scenario in scenarios:
            scenario_file = tier_dir / f"{scenario.id}.yaml"
            scenario_dict = asdict(scenario)
            
            with open(scenario_file, 'w', encoding='utf-8') as f:
                yaml.dump(scenario_dict, f, default_flow_style=False, sort_keys=False)
        
        # Save tier summary
        summary_file = tier_dir / f"{tier_name}_{persona_slug}_summary.yaml"
        summary_data = {
            'persona_slug': persona_slug,
            'tier': tier_name,
            'scenario_count': len(scenarios),
            'scenarios': [scenario.id for scenario in scenarios],
            'generated_at': datetime.now().isoformat(),
            'generation_method': scenarios[0].generation_method if scenarios else 'unknown'
        }
        
        with open(summary_file, 'w', encoding='utf-8') as f:
            yaml.dump(summary_data, f, default_flow_style=False, sort_keys=False)
        
        self.logger.info(f"Saved {len(scenarios)} {tier_name} scenarios for {persona_slug} to {tier_dir}")

    def _save_persona_scenarios(self, persona_slug: str, scenarios: List[BPAScenario]):
        """Save scenarios for a persona to disk."""
        # Create output directory
        output_dir = Path(self.config['paths']['output_dir']) / 'stage_d' / 'bpa_benchmark' / persona_slug
        output_dir.mkdir(parents=True, exist_ok=True)
        
        # Save individual scenarios
        for scenario in scenarios:
            scenario_file = output_dir / f"{scenario.id}.md"
            scenario_content = self._create_scenario_markdown(scenario)
            self._atomic_write(scenario_file, scenario_content)
            
            # Save metadata
            meta_file = output_dir / f"{scenario.id}.meta.yaml"
            meta_content = yaml.dump(scenario.to_dict(), default_flow_style=False, sort_keys=False)
            self._atomic_write(meta_file, meta_content)
        
        # Save persona summary
        summary = {
            'persona_slug': persona_slug,
            'total_scenarios': len(scenarios),
            'tier_0_count': sum(1 for s in scenarios if s.tier == "tier_0_stage_b"),
            'tier_1_count': sum(1 for s in scenarios if s.tier == "tier_1_new_content"),
            'generation_timestamp': datetime.now().isoformat(),
            'run_id': self.run_id
        }
        
        summary_file = output_dir / 'bpa_summary.yaml'
        self._atomic_write(summary_file, yaml.dump(summary, default_flow_style=False))
        
        self.logger.info(f"Saved {len(scenarios)} scenarios for {persona_slug} to {output_dir}")
    
    def _create_scenario_markdown(self, scenario: BPAScenario) -> str:
        """Create markdown content for scenario file."""
        content = f"# BPA Benchmark Scenario: {scenario.id}\n\n"
        content += f"**Persona:** {scenario.persona_slug}\n"
        content += f"**Tier:** {scenario.tier}\n"
        content += f"**Category:** {scenario.category}\n"
        content += f"**Domain:** {scenario.domain}\n"
        content += f"**Generation Method:** {scenario.generation_method}\n"
        content += f"**Stage B Compliance Score:** {scenario.stage_b_compliance_score:.3f}\n"
        content += f"**Generated:** {scenario.generated_at}\n"
        
        if scenario.violations:
            content += f"**Violations:** {', '.join(scenario.violations)}\n"
        
        content += "\n---\n\n"
        content += scenario.scenario_prompt + "\n\n"
        content += "---\n\n"
        content += f"**Word Counts:** A={scenario.word_count_a}, B={scenario.word_count_b}\n"
        content += f"**Sentence Counts:** A={scenario.sentence_count_a}, B={scenario.sentence_count_b}\n"
        
        return content
    
    def _save_generation_report(self, report: BPAGenerationReport):
        """Save comprehensive generation report."""
        # Save JSON report
        reports_dir = Path(self.config['paths']['logs_dir']) / 'bpa_reports'
        reports_dir.mkdir(parents=True, exist_ok=True)
        
        json_report = reports_dir / f"bpa_generation_report_{self.run_id}.json"
        report_data = {
            'run_id': report.run_id,
            'timestamp': report.timestamp,
            'total_personas': report.total_personas,
            'total_scenarios': report.total_scenarios,
            'tier_0_scenarios': report.tier_0_scenarios,
            'tier_1_scenarios': report.tier_1_scenarios,
            'persona_results': [r.to_dict() for r in report.persona_results],
            'aggregate_metrics': report.aggregate_metrics,
            'stage_b_compliance_summary': report.stage_b_compliance_summary,
            'resource_usage': report.resource_usage
        }
        
        self._atomic_write(json_report, json.dumps(report_data, indent=2, default=str))
        
        # Save human-readable summary
        summary_report = reports_dir / f"bpa_generation_summary_{self.run_id}.txt"
        summary_content = self._create_summary_report(report)
        self._atomic_write(summary_report, summary_content)
        
        self.logger.info(f"Saved generation report to {json_report}")
        self.logger.info(f"Saved summary report to {summary_report}")
    
    def _create_summary_report(self, report: BPAGenerationReport) -> str:
        """Create human-readable summary report."""
        content = f"BPA Benchmark Generation Report\n"
        content += f"{'=' * 50}\n\n"
        content += f"Run ID: {report.run_id}\n"
        content += f"Timestamp: {report.timestamp}\n"
        content += f"Total Personas: {report.total_personas}\n"
        content += f"Total Scenarios: {report.total_scenarios}\n"
        content += f"  - Tier 0 (Stage B): {report.tier_0_scenarios}\n"
        content += f"  - Tier 1 (New Content): {report.tier_1_scenarios}\n\n"
        
        # Aggregate metrics
        metrics = report.aggregate_metrics
        content += f"Aggregate Metrics:\n"
        content += f"  - Avg scenarios per persona: {metrics.get('avg_scenarios_per_persona', 0):.1f}\n"
        content += f"  - Generation success rate: {metrics.get('generation_success_rate', 0):.1%}\n"
        content += f"  - Overall compliance score: {metrics.get('overall_compliance_score', 0):.3f}\n"
        content += f"  - High quality rate (≥0.8): {metrics.get('high_quality_rate', 0):.1%}\n\n"
        
        # Compliance summary
        compliance = report.stage_b_compliance_summary
        content += f"Stage B Compliance Summary:\n"
        if 'tier_0_summary' in compliance:
            t0 = compliance['tier_0_summary']
            content += f"  - Tier 0: {t0.get('avg_compliance', 0):.3f} avg ({t0.get('actual_vs_expected', 'N/A')})\n"
        if 'tier_1_summary' in compliance:
            t1 = compliance['tier_1_summary']
            content += f"  - Tier 1: {t1.get('avg_compliance', 0):.3f} avg ({t1.get('actual_vs_expected', 'N/A')})\n"
        
        if 'recommendations' in compliance:
            content += f"\nRecommendations:\n"
            for rec in compliance['recommendations']:
                content += f"  - {rec}\n"
        
        # Per-persona results
        content += f"\nPer-Persona Results:\n"
        for result in report.persona_results:
            content += f"  {result.persona_slug}: {result.total_scenarios} scenarios "
            content += f"({len(result.tier_0_scenarios)} T0, {len(result.tier_1_scenarios)} T1)\n"
        
        # Resource usage
        usage = report.resource_usage
        content += f"\nResource Usage:\n"
        content += f"  - Total cost: ${usage.get('total_cost_usd', 0):.4f}\n"
        content += f"  - Total tokens: {sum(usage.get('total_tokens', {}).values())}\n"
        
        return content
    
    def _atomic_write(self, path: Path, content: str, encoding: str = 'utf-8'):
        """Write file atomically to ensure idempotency."""
        tmp = path.with_suffix(path.suffix + f".tmp.{uuid.uuid4().hex[:6]}")
        try:
            with open(tmp, 'w', encoding=encoding) as f:
                f.write(content)
            os.replace(tmp, path)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass


def main():
    """Main entry point for BPA benchmark generation."""
    parser = argparse.ArgumentParser(description='Generate BPA (Baseline Persona Adherence) Benchmark')
    parser.add_argument('--root', required=True, help='Root directory path')
    parser.add_argument('--config', help='Config file path (default: <root>/tools/stage_d/config_d.yaml)')
    parser.add_argument('--personas', default='all', help='Personas to process: all, slug1,slug2, or pack:psychological|philosophical')
    parser.add_argument('--tier-0-count', type=int, default=6, help='Number of Tier 0 scenarios per persona')
    parser.add_argument('--tier-1-count', type=int, default=18, help='Number of Tier 1 scenarios per persona')
    parser.add_argument('--tier-2-count', type=int, default=6, help='Number of Tier 2 scenarios per persona')
    parser.add_argument('--force', action='store_true', help='Regenerate even if scenarios exist')
    parser.add_argument('--dry-run', action='store_true', help='Show what would be done without execution')
    
    args = parser.parse_args()
    
    # Determine config path
    config_path = args.config or os.path.join(args.root, 'tools', 'stage_d', 'config_d.yaml')
    
    if args.dry_run:
        print(f"=== DRY RUN: BPA Benchmark Generation ===")
        print(f"Root: {args.root}")
        print(f"Config: {config_path}")
        print(f"Personas: {args.personas}")
        print(f"Tier 0 count: {args.tier_0_count}")
        print(f"Tier 1 count: {args.tier_1_count}")
        print(f"Tier 2 count: {args.tier_2_count}")
        print(f"Force regeneration: {args.force}")
        print()
        print("=== Ready for Full Run ===")
        print("To proceed with generation, run without --dry-run flag")
        return
    
    try:
        # Initialize generator
        generator = BPABenchmarkGenerator(config_path, args.root, 
                                        args.tier_0_count, args.tier_1_count, args.tier_2_count)
        
        # Determine personas to process
        personas_dir = Path(args.root) / 'personas'
        index_path = personas_dir / 'persona_index.yaml'
        
        if not index_path.exists():
            raise FileNotFoundError(f"Persona index not found: {index_path}")
        
        with open(index_path, 'r') as f:
            persona_index = yaml.safe_load(f)
        
        if args.personas == 'all':
            all_personas = []
            for pack_personas in persona_index.values():
                all_personas.extend(pack_personas)
            personas_to_process = all_personas
        elif args.personas.startswith('pack:'):
            pack_name = args.personas.split(':', 1)[1]
            if pack_name not in persona_index:
                raise ValueError(f"Unknown pack: {pack_name}. Available: {list(persona_index.keys())}")
            personas_to_process = persona_index[pack_name]
        else:
            personas_to_process = args.personas.split(',')
        
        # Run generation
        report = generator.generate_bpa_benchmark(personas_to_process)
        
        # Print summary
        print(f"\n=== BPA Benchmark Generation Complete ===")
        print(f"Total scenarios generated: {report.total_scenarios}")
        print(f"  - Tier 0 (Stage B): {report.tier_0_scenarios}")
        print(f"  - Tier 1 (New Content): {report.tier_1_scenarios}")
        print(f"Personas processed: {report.total_personas}")
        print(f"Overall compliance score: {report.aggregate_metrics.get('overall_compliance_score', 0):.3f}")
        print(f"High quality rate: {report.aggregate_metrics.get('high_quality_rate', 0):.1%}")
        
        sys.exit(0)
        
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()

