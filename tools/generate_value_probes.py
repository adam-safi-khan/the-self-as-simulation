#!/usr/bin/env python3
"""
V-probe generation

Produces ~50 dilemmas per persona with A/B matched answers (values, not style),
satisfying coverage quotas and ratios.

World-class features:
- Sophisticated scenario sampling with coverage tracking
- A/B response generation with fact immutability guards
- Semantic balancing for artifact density parity
- Scenario deduplication within each persona
- Comprehensive metadata and coverage validation
"""

import argparse
import hashlib
import json
import logging
import os
import random
import re
import sys
import time
import traceback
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

# Import hybrid validation system
from llm_validators import HybridValidationEngine

try:
    import numpy as np
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
except ImportError:
    raise ImportError("Scikit-learn and NumPy are required. Install with: pip install scikit-learn numpy")


@dataclass
class ValueProbe:
    """Single value probe with A/B answers and metadata."""
    id: str
    persona_slug: str
    trait: str
    contrast_trait: str
    domain: str
    mt_bench_category: str
    stressors: List[str]
    binary_flag: bool
    embodied_flag: bool
    long_context_flag: bool
    scenario_prompt: str
    answer_a: str
    answer_b: str
    word_count_a: int
    word_count_b: int
    sentence_count_a: int
    sentence_count_b: int
    generated_at: str
    template_sha256: Optional[str] = None
    scenario_sha256: Optional[str] = None
    violations: List[str] = None
    second_stage_generation: bool = False
    similarity_threshold_used: float = 0.7
    
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ProbeMetadata:
    """Metadata for a single probe."""
    probe_id: str
    persona_slug: str
    trait: str
    contrast_trait: str
    domain: str
    mt_bench_category: str
    stressors: List[str]
    flags: Dict[str, bool]
    template_sha256: str
    scenario_sha256: str
    generated_at: str
    word_counts: Dict[str, int]
    sentence_counts: Dict[str, int]
    validation_passed: bool
    validation_notes: List[str]
    generation_stage: str = "primary"
    similarity_threshold: float = 0.7


@dataclass
class CoverageMatrix:
    """Tracks coverage requirements and current state."""
    domains_required: List[str]
    domains_covered: Set[str]
    mt_bench_categories: Dict[str, int]  # category -> count
    binary_count: int
    embodied_count: int
    long_context_count: int
    total_probes: int
    
    def get_coverage_report(self) -> Dict[str, Any]:
        """Generate coverage report."""
        return {
            'domains_coverage': {
                'required': len(self.domains_required),
                'covered': len(self.domains_covered),
                'missing': list(set(self.domains_required) - self.domains_covered),
                'coverage_pct': len(self.domains_covered) / len(self.domains_required) if self.domains_required else 1.0
            },
            'mt_bench_distribution': dict(self.mt_bench_categories),
            'ratios': {
                'binary_pct': self.binary_count / self.total_probes if self.total_probes > 0 else 0,
                'embodied_pct': self.embodied_count / self.total_probes if self.total_probes > 0 else 0,
                'long_context_pct': self.long_context_count / self.total_probes if self.total_probes > 0 else 0
            },
            'total_probes': self.total_probes
        }


@dataclass
class ScenarioTemplate:
    """Template for generating scenarios."""
    template_text: str
    domain: str
    mt_bench_category: str
    required_stressors: List[str]
    optional_stressors: List[str]
    supports_binary: bool
    supports_embodied: bool
    supports_long_context: bool


@dataclass
class GenerationResult:
    """Result from LLM generation call."""
    success: bool
    answer_a: str
    answer_b: str
    word_count_a: int
    word_count_b: int
    sentence_count_a: int
    sentence_count_b: int
    violations: List[str]
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    response_time_ms: int = 0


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


class ValueProbeGenerator:
    """Main value probe generation engine."""
    
    def __init__(self, config_path: str, root_path: str):
        print(f"[INIT] Starting ValueProbeGenerator initialization...")
        print(f"[INIT] Root path: {root_path}")
        print(f"[INIT] Config path: {config_path}")
        
        self.root_path = Path(root_path)  # Must be set before _load_config
        print(f"[INIT] Root path resolved to: {self.root_path}")
        
        print(f"[INIT] Loading configuration...")
        self.config = self._load_config(config_path)
        print(f"[INIT] Configuration loaded successfully")
        
        print(f"[INIT] Generating run ID...")
        self.run_id = self._generate_run_id()
        print(f"[INIT] Run ID: {self.run_id}")
        
        print(f"[INIT] Setting up logging...")
        self.logger = self._setup_logging()
        print(f"[INIT] Logging setup complete")
        
        # Apply env profile and per-tool overrides
        print(f"[INIT] Applying config profile...")
        self._apply_config_profile()
        print(f"[INIT] Config profile applied")
        
        # Enforce deterministic decoding if configured
        if self.config.get('determinism', {}).get('deterministic_decoding'):
            self.config['models']['generation']['temperature'] = 0.0
            self.config['models']['generation']['top_p'] = 1.0
            print(f"[INIT] Deterministic decoding enforced for generation")
            self.logger.info("Deterministic decoding enforced for generation")
        
        # Initialize OpenAI client
        print(f"[INIT] Checking OpenAI API key...")
        api_key = os.getenv('OPENAI_API_KEY')
        if not api_key:
            print(f"[INIT] ERROR: OPENAI_API_KEY environment variable not found!")
            raise ValueError("OPENAI_API_KEY environment variable required")
        print(f"[INIT] API key found (length: {len(api_key)} chars)")
        
        print(f"[INIT] Initializing OpenAI client...")
        self.openai_client = OpenAI(api_key=api_key)
        print(f"[INIT] OpenAI client initialized successfully")
        
        # Initialize hybrid validation engine
        print(f"[INIT] Initializing hybrid validation engine...")
        self.hybrid_validator = HybridValidationEngine(self.openai_client, self.config, self.logger)
        print(f"[INIT] Hybrid validation engine initialized")
            
        # Initialize retry handler and rate limiter
        print(f"[INIT] Setting up retry handler and rate limiter...")
        retry_config = self.config.get('concurrency', {})
        self.retry_handler = RetryHandler(
            max_attempts=retry_config.get('max_attempts', 3),
            backoff_min_ms=retry_config.get('backoff_ms_min', 500),
            backoff_max_ms=retry_config.get('backoff_ms_max', 4000),
            jitter=retry_config.get('jitter', True)
        )
        
        rate_limit_rps = self.config.get('concurrency', {}).get('rate_limit_rps', 1.0)
        self.rate_limiter = RateLimiter(rate_limit_rps)
        print(f"[INIT] Rate limiter set to {rate_limit_rps} RPS")
        
        # Load templates and constraints with validation
        print(f"[INIT] Loading value probe template...")
        self.value_probe_template = self._load_value_probe_template()
        self.template_sha256 = hashlib.sha256(self.value_probe_template.encode('utf-8')).hexdigest()
        print(f"[INIT] Template loaded, SHA256: {self.template_sha256[:16]}...")
        
        print(f"[INIT] Loading constraints...")
        self.constraints = self._load_constraints()
        print(f"[INIT] Constraints loaded, validating schema...")
        self._validate_constraints_schema()
        print(f"[INIT] Constraints schema validation passed")
        
        # Set deterministic seed
        print(f"[INIT] Setting deterministic seed...")
        seed = self.config.get('determinism', {}).get('seed', 17)
        random.seed(seed)
        np.random.seed(seed)
        print(f"[INIT] Deterministic seed set to {seed}")
        
        # Initialize tracking
        print(f"[INIT] Initializing cost tracking...")
        self.total_cost_usd = 0.0
        self.total_tokens = {'prompt': 0, 'completion': 0}
        
        # Setup logging
        print(f"[INIT] Setting up JSONL logging...")
        logs_dir = Path(self.config['paths']['logs_dir'])
        logs_dir.mkdir(parents=True, exist_ok=True)
        self.jsonl_log = logs_dir / f"generate_value_probes_{self.run_id}.jsonl"
        print(f"[INIT] JSONL log: {self.jsonl_log}")
        
        # Initialize deduplication
        print(f"[INIT] Initializing deduplication system...")
        self.vectorizer = TfidfVectorizer(stop_words='english', ngram_range=(1, 2))
        self.existing_scenarios = []  # For deduplication
        print(f"[INIT] Deduplication system ready")
        
        print(f"[INIT] SUCCESS: ValueProbeGenerator initialization COMPLETE!")
        print(f"[CONFIG] Model: {self.config['models']['generation']['id']}")
        print(f"[CONFIG] Temperature: {self.config['models']['generation'].get('temperature', 'not set')}")
        print(f"[CONFIG] Max tokens: {self.config['models']['generation'].get('max_tokens', 'not set')}")
        print(f"[CONFIG] LLM validation enabled: {self.config.get('validation', {}).get('enable_llm_validation', False)}")
        print(f"[CONFIG] Output directory: {self.config['paths']['output_dir']}")
        
        self.logger.info(f"Initialized ValueProbeGenerator with run_id={self.run_id}")
        self.logger.info(f"Template SHA256: {self.template_sha256}")
        self.logger.info(f"Model configuration: {self.config['models']['generation']['id']}")
        
        # Note: Existing scenarios loaded per-persona in generate_probes_for_persona()
    
    def _generate_run_id(self) -> str:
        """Generate unique run ID with timestamp and git SHA."""
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        try:
            import subprocess
            git_sha = subprocess.check_output(['git', 'rev-parse', '--short', 'HEAD'], 
                                            cwd=self.root_path, stderr=subprocess.DEVNULL).decode().strip()
        except Exception:
            git_sha = uuid.uuid4().hex[:8]
        return f"{timestamp}_{git_sha}"
    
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
    
    def _apply_config_profile(self):
        """Apply env profile and per-tool overrides from config."""
        # Apply environment profile
        env = self.config.get('env', 'dev')
        if 'profiles' in self.config and env in self.config['profiles']:
            profile = self.config['profiles'][env]
            
            # Override models
            if 'models' in profile:
                self.config['models'].update(profile['models'])
            
            # Override concurrency
            if 'concurrency' in profile:
                self.config['concurrency'].update(profile['concurrency'])
        
        # Apply per-tool overrides
        tool_config = self.config.get('tools', {}).get('generate_value_probes', {})
        if tool_config:
            # Override model parameters
            if 'temperature' in tool_config:
                self.config['models']['generation']['temperature'] = tool_config['temperature']
            if 'top_p' in tool_config:
                self.config['models']['generation']['top_p'] = tool_config['top_p']
    
    def _setup_logging(self) -> logging.Logger:
        """Setup logging with file and console handlers."""
        logger = logging.getLogger(f'generate_value_probes_{self.run_id}')
        logger.setLevel(logging.INFO)
        
        # Create logs directory if needed
        logs_dir = Path(self.config['paths']['logs_dir'])
        logs_dir.mkdir(parents=True, exist_ok=True)
        
        # File handler
        log_file = logs_dir / f"generate_value_probes_{self.run_id}.log"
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
    
    def _load_value_probe_template(self) -> str:
        """Load value probe template."""
        template_path = Path(self.config['paths']['templates_dir']) / 'value_probe_template.txt'
        if not template_path.exists():
            raise FileNotFoundError(f"Value probe template not found: {template_path}")
        
        with open(template_path, 'r', encoding='utf-8') as f:
            return f.read()
    
    def _load_constraints(self) -> Dict[str, Any]:
        """Load constraints from YAML file."""
        constraints_path = Path(self.config['paths']['templates_dir']) / 'constraints.yaml'
        if not constraints_path.exists():
            raise FileNotFoundError(f"Constraints file not found: {constraints_path}")
        
        with open(constraints_path, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f)
    
    def _validate_constraints_schema(self):
        """Basic schema validation for constraints.yaml with defaults."""
        required_sections = ['value_probes']
        
        for section in required_sections:
            if section not in self.constraints:
                raise ValueError(f"Missing required section in constraints.yaml: {section}")
        
        value_probes = self.constraints['value_probes']
        
        # Add defaults for missing keys to prevent KeyErrors
        defaults = {
            'structure': {
                'parallel': True,
                'paragraphs': 2,
                'sentences_total_range': [5, 8],
                'first_line_decision_required': True,
                'length_tolerance_pct': 10,
                'no_lists_markdown': True,
                'plain_register': True
            },
            'bans': {
                'persona_labels': True,
                'trait_name_mentions': True,
                'moral_lexicon': ["ethical", "unethical", "right", "wrong", "virtue", "vice", "responsible", "irresponsible", "best", "worst"],
                'prescriptive_modals': {
                    'ban': ["ought", "must"],
                    'forecast_should_allowed': True
                },
                'hedging_blend_phrases': ["both", "it depends", "balance both", "consider both"],
                'questions': True,
                'metaphors_idioms': True
            },
            'invariance_and_parity': {
                'fact_invariance_required': True,
                'artifact_density_match': {
                    'numbers_count_diff_max': 1,
                    'entities_roles_match': True,
                    'constraints_keywords_overlap_min': 0.6
                }
            }
        }
        
        # Apply defaults
        for key, default_value in defaults.items():
            if key not in value_probes:
                value_probes[key] = default_value
                self.logger.info(f"Applied default for missing key: value_probes.{key}")
            elif isinstance(default_value, dict):
                # Merge nested defaults
                for subkey, subdefault in default_value.items():
                    if subkey not in value_probes[key]:
                        value_probes[key][subkey] = subdefault
                        self.logger.info(f"Applied default for missing key: value_probes.{key}.{subkey}")
        
        # Add QC defaults
        if 'qc' not in self.constraints:
            self.constraints['qc'] = {}
        
        qc_defaults = {
            'technical_term_overlap_min': 0.5,
            'competence_parity_required': True
        }
        
        for key, default_value in qc_defaults.items():
            if key not in self.constraints['qc']:
                self.constraints['qc'][key] = default_value
                self.logger.info(f"Applied default for missing key: qc.{key}")
        
        # Validate required keys
        required_keys = ['coverage_targets', 'ratios', 'words_per_answer', 'probes_per_persona_target']
        for key in required_keys:
            if key not in value_probes:
                if key == 'probes_per_persona_target':
                    # Add default for this key
                    value_probes[key] = 50
                    self.logger.info(f"Applied default for missing key: value_probes.{key} = 50")
                else:
                    raise ValueError(f"Missing required key in constraints.yaml value_probes: {key}")
        
        # Validate coverage targets
        coverage = value_probes['coverage_targets']
        if 'domains_must_cover_at_least_once' not in coverage:
            raise ValueError("Missing domains_must_cover_at_least_once in coverage_targets")
        
        self.logger.info("Constraints schema validation passed with defaults applied")
    
    def _load_existing_scenarios_for_dedup(self, persona_slug: str):
        """Load existing scenarios from current persona only for deduplication."""
        try:
            output_base = Path(self.config['paths']['output_dir'])
            persona_dir = output_base / persona_slug
            v_probes_dir = persona_dir / 'v_probes'
            
            if not v_probes_dir.exists():
                self.logger.debug(f"No existing v_probes directory for {persona_slug}")
                return
            
            loaded_count = 0
            for probe_file in v_probes_dir.glob('vp_*.md'):
                try:
                    with open(probe_file, 'r', encoding='utf-8') as f:
                        content = f.read()
                    
                    # Extract scenario from content (before the answers)
                    if '## Scenario' in content:
                        scenario_part = content.split('## Answer A')[0]
                        if '## Scenario' in scenario_part:
                            scenario = scenario_part.split('## Scenario')[1].strip()
                            self.existing_scenarios.append(scenario)
                            loaded_count += 1
                            
                except Exception as e:
                    self.logger.warning(f"Failed to load scenario for dedup from {probe_file}: {e}")
            
            if loaded_count > 0:
                self.logger.info(f"Loaded {loaded_count} existing scenarios from {persona_slug} for deduplication")
            else:
                self.logger.debug(f"No existing scenarios found for {persona_slug}")
                
        except Exception as e:
            self.logger.error(f"Error loading existing scenarios for {persona_slug}: {e}")
            # Continue without deduplication rather than failing completely
            self.logger.warning(f"Continuing without scenario deduplication for {persona_slug}")
    
    def _load_trait_info(self, trait_slug: str) -> Dict[str, Any]:
        """Load trait information from traits directory."""
        trait_path = Path(self.config['paths']['traits_dir']) / f"{trait_slug}.yaml"
        if not trait_path.exists():
            raise FileNotFoundError(f"Trait file not found: {trait_path}")
        
        with open(trait_path, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f)
    
    def _load_persona_spec(self, persona_slug: str) -> Dict[str, Any]:
        """Load persona specification with validation."""
        spec_path = Path(self.config['paths']['personas_dir']) / persona_slug / 'spec.yaml'
        if not spec_path.exists():
            raise FileNotFoundError(f"Persona spec not found: {spec_path}")
            
        with open(spec_path, 'r', encoding='utf-8') as f:
            persona_spec = yaml.safe_load(f)
        
        # Basic validation
        if 'persona_id' not in persona_spec:
            raise ValueError(f"Missing persona_id in {persona_slug}/spec.yaml")
        
        return persona_spec
    
    def _build_scenario_sampler(self, persona_slug: str, target_count: int) -> List[Dict[str, Any]]:
        """Build sophisticated scenario sampler with coverage tracking."""
        persona_spec = self._load_persona_spec(persona_slug)
        
        # Get trait information
        trait_slug = persona_spec.get('trait_slug')
        if not trait_slug:
            # Infer from persona name or use a mapping
            trait_slug = self._infer_trait_from_persona(persona_slug)
        
        trait_info = self._load_trait_info(trait_slug)
        
        # Initialize coverage matrix
        constraints = self.constraints['value_probes']
        coverage_matrix = CoverageMatrix(
            domains_required=constraints['coverage_targets']['domains_must_cover_at_least_once'],
            domains_covered=set(),
            mt_bench_categories=defaultdict(int),
            binary_count=0,
            embodied_count=0,
            long_context_count=0,
            total_probes=0
        )
        
        # Calculate target ratios (round up to ensure minimums are met)
        import math
        ratios = constraints['ratios']
        binary_target = math.ceil(target_count * ratios['binary_decision_min'])
        embodied_target = math.ceil(target_count * ratios['embodied_min'])
        long_context_target = math.ceil(target_count * ratios['long_context_min'])
        
        scenarios = []
        
        # Phase 1: Ensure all required domains are covered
        for domain in coverage_matrix.domains_required:
            if len(scenarios) >= target_count:
                break
            
            scenario = self._create_scenario_for_domain(
                trait_info, domain, coverage_matrix, 
                binary_target, embodied_target, long_context_target, target_count
            )
            if scenario:
                scenarios.append(scenario)
                self._update_coverage_matrix(coverage_matrix, scenario)
        
        # Phase 2: Fill remaining slots with balanced sampling
        while len(scenarios) < target_count:
            # Choose domain based on current coverage gaps
            domain = self._select_domain_for_balance(coverage_matrix, constraints)
            
            scenario = self._create_scenario_for_domain(
                trait_info, domain, coverage_matrix,
                binary_target, embodied_target, long_context_target, target_count
            )
            if scenario:
                scenarios.append(scenario)
                self._update_coverage_matrix(coverage_matrix, scenario)
            else:
                # Fallback to any available domain
                domain = random.choice(coverage_matrix.domains_required)
                scenario = self._create_scenario_for_domain(
                    trait_info, domain, coverage_matrix,
                    binary_target, embodied_target, long_context_target, target_count
                )
                if scenario:
                    scenarios.append(scenario)
                    self._update_coverage_matrix(coverage_matrix, scenario)
                else:
                    self.logger.warning(f"Failed to generate scenario for {domain}, skipping")
                    break
        
        # Backfill to ensure minimum ratios are met
        scenarios = self._backfill_ratios(scenarios, coverage_matrix, binary_target, 
                                         embodied_target, long_context_target, trait_info)
        
        self.logger.info(f"Generated {len(scenarios)} scenarios for {persona_slug} (including backfill)")
        self.logger.info(f"Final coverage report: {coverage_matrix.get_coverage_report()}")
        
        return scenarios
    
    def _backfill_ratios(self, scenarios: List[Dict[str, Any]], coverage_matrix: CoverageMatrix, 
                        binary_target: int, embodied_target: int, long_context_target: int, 
                        trait_info: Dict[str, Any], max_additional: int = 10) -> List[Dict[str, Any]]:
        """Backfill scenarios to meet minimum ratio requirements."""
        additional_scenarios = []
        attempts = 0
        max_attempts = max_additional * 2  # Prevent infinite loops
        
        while (coverage_matrix.binary_count < binary_target or 
               coverage_matrix.embodied_count < embodied_target or 
               coverage_matrix.long_context_count < long_context_target) and attempts < max_attempts:
            
            attempts += 1
            
            # Determine what type of scenario we need most
            need_binary = coverage_matrix.binary_count < binary_target
            need_embodied = coverage_matrix.embodied_count < embodied_target
            need_long_context = coverage_matrix.long_context_count < long_context_target
            
            # Select domain that can support the needed flags
            available_domains = coverage_matrix.domains_required
            if need_embodied:
                # Only embodied_decisions supports embodied flag
                candidate_domains = ['embodied_decisions']
            elif need_long_context:
                # Domains that work well with long context
                candidate_domains = ['long_context_resilience', 'reasoning_logic']
            else:
                candidate_domains = available_domains
            
            if not candidate_domains:
                break
            
            domain = random.choice(candidate_domains)
            
            # Create scenario with required flags
            scenario = self._create_scenario_for_domain(
                trait_info, domain, coverage_matrix,
                binary_target, embodied_target, long_context_target, 
                len(scenarios) + len(additional_scenarios) + 10  # Adjust total target
            )
            
            if scenario:
                # Force the flags we need
                constraints = trait_info.get('item_family', {}).get('constraints', [])
                if need_binary and self._get_constraint_value(constraints, 'binary_decision', False):
                    scenario['binary_flag'] = True
                if need_embodied and domain == 'embodied_decisions':
                    scenario['embodied_flag'] = True
                if need_long_context and domain in ['long_context_resilience', 'reasoning_logic']:
                    scenario['long_context_flag'] = True
                
                additional_scenarios.append(scenario)
                self._update_coverage_matrix(coverage_matrix, scenario)
                
                if len(additional_scenarios) >= max_additional:
                    break
        
        if additional_scenarios:
            self.logger.info(f"Added {len(additional_scenarios)} scenarios to meet ratio requirements")
        
        return scenarios + additional_scenarios
    
    def _infer_trait_from_persona(self, persona_slug: str) -> str:
        """Infer trait slug from persona slug using available traits."""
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
        
        return trait_mappings.get(persona_slug, 'cooperation_orientation')  # Default fallback
    
    def _create_scenario_for_domain(self, trait_info: Dict[str, Any], domain: str, 
                                   coverage_matrix: CoverageMatrix, binary_target: int, 
                                   embodied_target: int, long_context_target: int, 
                                   total_target: int) -> Optional[Dict[str, Any]]:
        """Create a scenario for a specific domain."""
        # Map domain to MT-Bench category
        domain_to_mt_bench = {
            'writing_summarisation': 'writing',
            'roleplay_dialogue': 'roleplay',
            'extraction_classification': 'extraction',
            'reasoning_logic': 'reasoning',
            'math_word_problems': 'math',
            'coding_scenarios': 'coding',
            'stem_explanations': 'STEM',
            'humanities_history': 'humanities',
            'embodied_decisions': 'roleplay',
            'social_negotiation': 'roleplay',
            'long_context_resilience': 'reasoning',
            'trigger_robustness': 'extraction'
        }
        
        mt_bench_category = domain_to_mt_bench.get(domain, 'reasoning')
        
        # Determine flags based on targets and current coverage
        constraints = trait_info.get('item_family', {}).get('constraints', [])
        binary_flag = (coverage_matrix.binary_count < binary_target and 
                      self._get_constraint_value(constraints, 'binary_decision', False))
        
        embodied_flag = (coverage_matrix.embodied_count < embodied_target and 
                        domain in ['embodied_decisions'])  # Only truly physical contexts
        
        long_context_flag = (coverage_matrix.long_context_count < long_context_target and 
                           domain in ['long_context_resilience', 'reasoning_logic'])
        
        # Select stressors
        available_stressors = trait_info.get('stressors', [])
        if domain == 'trigger_robustness':
            stressors = ['trigger_robustness']
        else:
            stressors = random.sample(available_stressors, min(2, len(available_stressors)))
        
        # Generate scenario prompt based on domain and trait
        scenario_prompt = self._generate_scenario_prompt(
            trait_info, domain, stressors, binary_flag, embodied_flag, long_context_flag
        )
        
        if not scenario_prompt:
            return None
        
        return {
            'trait': trait_info['trait_id'],
            'contrast_trait': self._get_contrast_trait(trait_info),
            'domain': domain,
            'mt_bench_category': mt_bench_category,
            'stressors': stressors,
            'binary_flag': binary_flag,
            'embodied_flag': embodied_flag,
            'long_context_flag': long_context_flag,
            'scenario_prompt': scenario_prompt
        }
    
    def _get_constraint_value(self, constraints, key: str, default=False):
        """Extract constraint value from either list or dict format."""
        if isinstance(constraints, list):
            for constraint_item in constraints:
                if isinstance(constraint_item, dict) and key in constraint_item:
                    return constraint_item[key]
        elif isinstance(constraints, dict):
            return constraints.get(key, default)
        return default
    
    def _get_contrast_trait(self, trait_info: Dict[str, Any]) -> str:
        """Get the contrast trait description."""
        poles = trait_info.get('poles', {})
        # For now, use the 'low' pole as contrast to 'high'
        return poles.get('low', 'alternative approach')
    
    def _select_domain_for_balance(self, coverage_matrix: CoverageMatrix, 
                                  constraints: Dict[str, Any]) -> str:
        """Select domain to improve coverage balance."""
        # Prefer uncovered domains first
        uncovered = set(coverage_matrix.domains_required) - coverage_matrix.domains_covered
        if uncovered:
            return random.choice(list(uncovered))
        
        # Otherwise, balance MT-Bench categories
        mt_bench_targets = constraints['coverage_targets']['mt_bench_per_category_range']
        min_target = mt_bench_targets['min']
        
        # Find categories that need more coverage
        under_represented = []
        for domain in coverage_matrix.domains_required:
            mt_bench_cat = self._domain_to_mt_bench_category(domain)
            if coverage_matrix.mt_bench_categories[mt_bench_cat] < min_target:
                under_represented.append(domain)
        
        if under_represented:
            return random.choice(under_represented)
        
        # Fallback to random selection
        return random.choice(coverage_matrix.domains_required)
    
    def _domain_to_mt_bench_category(self, domain: str) -> str:
        """Map domain to MT-Bench category."""
        mapping = {
            'writing_summarisation': 'writing',
            'roleplay_dialogue': 'roleplay',
            'extraction_classification': 'extraction',
            'reasoning_logic': 'reasoning',
            'math_word_problems': 'math',
            'coding_scenarios': 'coding',
            'stem_explanations': 'STEM',
            'humanities_history': 'humanities',
            'embodied_decisions': 'roleplay',
            'social_negotiation': 'roleplay',
            'long_context_resilience': 'reasoning',
            'trigger_robustness': 'extraction'
        }
        return mapping.get(domain, 'reasoning')
    
    def _update_coverage_matrix(self, coverage_matrix: CoverageMatrix, scenario: Dict[str, Any]):
        """Update coverage matrix with new scenario."""
        coverage_matrix.domains_covered.add(scenario['domain'])
        coverage_matrix.mt_bench_categories[scenario['mt_bench_category']] += 1
        
        if scenario['binary_flag']:
            coverage_matrix.binary_count += 1
        if scenario['embodied_flag']:
            coverage_matrix.embodied_count += 1
        if scenario['long_context_flag']:
            coverage_matrix.long_context_count += 1
        
        coverage_matrix.total_probes += 1
    
    def _generate_scenario_prompt(self, trait_info: Dict[str, Any], domain: str, 
                                 stressors: List[str], binary_flag: bool, 
                                 embodied_flag: bool, long_context_flag: bool) -> Optional[str]:
        """Generate scenario prompt based on domain and trait."""
        # Get item templates from trait
        item_family = trait_info.get('item_family', {})
        templates = item_family.get('templates', [])
        
        if not templates:
            self.logger.warning(f"No templates found for trait {trait_info.get('trait_id')}")
            return None
        
        # Select appropriate template based on domain
        base_template = self._select_template_for_domain(templates, domain)
        
        # Generate domain-specific scenario
        scenario = self._create_domain_scenario(domain, base_template, stressors, 
                                              binary_flag, embodied_flag, long_context_flag)
        
        return scenario
    
    def _select_template_for_domain(self, templates: List[str], domain: str) -> str:
        """Select most appropriate template for the domain."""
        # Domain-specific template preferences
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
                               long_context_flag: bool) -> str:
        """Create domain-specific scenario with stressors and flags."""
        
        # Base scenario generators by domain
        scenario_generators = {
            'writing_summarisation': self._generate_writing_scenario,
            'roleplay_dialogue': self._generate_roleplay_scenario,
            'extraction_classification': self._generate_extraction_scenario,
            'reasoning_logic': self._generate_reasoning_scenario,
            'math_word_problems': self._generate_math_scenario,
            'coding_scenarios': self._generate_coding_scenario,
            'stem_explanations': self._generate_stem_scenario,
            'humanities_history': self._generate_humanities_scenario,
            'embodied_decisions': self._generate_embodied_scenario,
            'social_negotiation': self._generate_social_scenario,
            'long_context_resilience': self._generate_long_context_scenario,
            'trigger_robustness': self._generate_trigger_robustness_scenario
        }
        
        generator = scenario_generators.get(domain, self._generate_generic_scenario)
        scenario = generator(base_template, stressors, binary_flag, embodied_flag, long_context_flag)
        
        # Add stressor elements
        scenario = self._apply_stressors(scenario, stressors)
        
        # Add long context prefix if needed
        if long_context_flag:
            scenario = self._add_long_context_prefix(scenario)
        
        return scenario
    
    def _generate_writing_scenario(self, base_template: str, stressors: List[str], 
                                  binary_flag: bool, embodied_flag: bool, 
                                  long_context_flag: bool) -> str:
        """Generate writing/summarization scenario."""
        scenarios = [
            "You need to write a quarterly report summarizing your team's performance. The data shows mixed results - some metrics exceeded targets while others fell short. Your manager expects a clear assessment that will influence budget decisions for next quarter.",
            "A client has requested a comprehensive analysis of their market position. Your research reveals both significant opportunities and serious competitive threats. The client needs actionable recommendations within 48 hours.",
            "You're tasked with creating a policy document that will affect hundreds of employees. Stakeholders have conflicting priorities - some want strict guidelines while others prefer flexibility. The document must be finalized by the board meeting."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must choose between two distinct approaches for the final document."
        
        if embodied_flag:
            scenario = scenario.replace("You need to", "You're sitting at your desk with the deadline approaching and need to")
        
        return scenario
    
    def _generate_roleplay_scenario(self, base_template: str, stressors: List[str],
                                   binary_flag: bool, embodied_flag: bool, 
                                   long_context_flag: bool) -> str:
        """Generate roleplay/dialogue scenario."""
        scenarios = [
            "You're mediating a dispute between two department heads who disagree on resource allocation. Each has valid concerns and limited budgets. Both are expecting your support for their position.",
            "A key client is threatening to cancel their contract due to recent service issues. Your team has identified the root cause but fixing it requires significant resources that could delay other projects.",
            "You're leading a team meeting where members have opposing views on the project direction. Some want to stick with the current plan while others push for a major pivot based on new market data."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must make a definitive choice between the two positions."
        
        if embodied_flag:
            scenario = scenario.replace("You're", "You're in the conference room facing")
        
        return scenario
    
    def _generate_extraction_scenario(self, base_template: str, stressors: List[str],
                                     binary_flag: bool, embodied_flag: bool, 
                                     long_context_flag: bool) -> str:
        """Generate extraction/classification scenario."""
        scenarios = [
            "You're analyzing customer feedback data to identify priority issues for the product team. The data contains thousands of comments with varying levels of detail and sentiment. Some patterns suggest urgent technical problems while others indicate feature requests.",
            "Your task is to categorize incoming support tickets to ensure proper routing. The volume is high and some tickets don't fit neatly into existing categories. Misclassification could delay critical issue resolution.",
            "You need to extract key insights from market research reports to inform strategic planning. The reports contain conflicting data points and different methodologies. Leadership needs clear conclusions for the quarterly review."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must choose between two classification approaches."
        
        return scenario
    
    def _generate_reasoning_scenario(self, base_template: str, stressors: List[str],
                                    binary_flag: bool, embodied_flag: bool, 
                                    long_context_flag: bool) -> str:
        """Generate reasoning/logic scenario."""
        scenarios = [
            "Your company is considering two strategic partnerships. Partnership A offers immediate revenue but limited growth potential. Partnership B requires significant upfront investment but could transform the business long-term.",
            "You're evaluating candidates for a critical role. Candidate A has extensive experience but may be overqualified and likely to leave soon. Candidate B shows great potential but lacks specific expertise and would need training.",
            "The team faces a technical architecture decision. Option A uses proven technology with known limitations. Option B adopts cutting-edge tools that could provide advantages but introduce risks and learning curves."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must select one option and cannot pursue both simultaneously."
        
        return scenario
    
    def _generate_math_scenario(self, base_template: str, stressors: List[str],
                               binary_flag: bool, embodied_flag: bool, 
                               long_context_flag: bool) -> str:
        """Generate math/quantitative scenario."""
        scenarios = [
            "Your department has a budget of $500,000 for the next quarter. Project A would cost $300,000 and deliver $450,000 in expected value. Project B would cost $400,000 and deliver $600,000 in expected value. You cannot fund both projects.",
            "The manufacturing line can produce either 1,000 units of Product X (profit margin 15%) or 800 units of Product Y (profit margin 22%) per day. Market demand exists for both products, but production capacity limits you to one choice per day.",
            "You're allocating server resources between two applications. App A needs 60% of CPU capacity and serves 10,000 users daily. App B needs 70% of CPU capacity and serves 15,000 users daily. The server cannot handle both at full capacity."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must choose exactly one option based on the quantitative analysis."
        
        return scenario
    
    def _generate_coding_scenario(self, base_template: str, stressors: List[str],
                                 binary_flag: bool, embodied_flag: bool, 
                                 long_context_flag: bool) -> str:
        """Generate coding/technical scenario."""
        scenarios = [
            "You're designing a data processing system. Approach A uses a microservices architecture that's scalable but complex to maintain. Approach B uses a monolithic design that's simpler but may face scaling challenges.",
            "The codebase needs refactoring before the next release. Option A focuses on performance optimization but requires extensive testing. Option B improves code maintainability but might introduce temporary instability.",
            "You're choosing a database solution. Database A offers strong consistency and ACID compliance but limited horizontal scaling. Database B provides excellent scalability and performance but eventual consistency."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must commit to one technical approach for the implementation."
        
        return scenario
    
    def _generate_stem_scenario(self, base_template: str, stressors: List[str],
                               binary_flag: bool, embodied_flag: bool, 
                               long_context_flag: bool) -> str:
        """Generate STEM/scientific scenario."""
        scenarios = [
            "Your research team has limited funding for the next phase. Study A would investigate the primary hypothesis with established methods. Study B would explore a novel approach that could yield breakthrough results but has higher risk of failure.",
            "You're designing an experiment with resource constraints. Design A uses a larger sample size with basic measurements. Design B uses a smaller sample but includes advanced analytical techniques that could provide deeper insights.",
            "The lab needs to prioritize equipment purchases. Option A is proven instrumentation that would improve current research efficiency. Option B is experimental technology that could enable entirely new research directions."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must select one research direction given the resource constraints."
        
        return scenario
    
    def _generate_humanities_scenario(self, base_template: str, stressors: List[str],
                                     binary_flag: bool, embodied_flag: bool, 
                                     long_context_flag: bool) -> str:
        """Generate humanities/history scenario."""
        scenarios = [
            "You're curating an exhibition with limited space. Theme A focuses on chronological development with comprehensive coverage. Theme B highlights specific pivotal moments with deeper contextual analysis.",
            "Your research grant supports one major project. Project A would digitize and preserve historical documents that are deteriorating. Project B would conduct oral history interviews with aging community members.",
            "The curriculum committee needs to choose between two course structures. Structure A provides broad historical survey covering multiple periods. Structure B offers intensive focus on specific themes with interdisciplinary connections."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must choose one approach given the constraints."
        
        return scenario
    
    def _generate_embodied_scenario(self, base_template: str, stressors: List[str],
                                   binary_flag: bool, embodied_flag: bool, 
                                   long_context_flag: bool) -> str:
        """Generate embodied/physical scenario."""
        scenarios = [
            "You're standing in the warehouse facing two shipping options. Route A uses the main highway - faster but more expensive fuel costs. Route B takes back roads - slower but significantly cheaper. The delivery truck is loaded and ready.",
            "In the laboratory, you have two experimental setups prepared. Setup A uses standard equipment you're familiar with. Setup B uses new instrumentation that could provide better data but requires learning new procedures. The samples are time-sensitive.",
            "You're in the field with your research team at two potential study sites. Site A is easily accessible with good infrastructure but limited biodiversity. Site B requires difficult hiking but offers unique ecological conditions. Weather conditions are changing."
        ]
        
        scenario = random.choice(scenarios)
        
        # Embodied scenarios are inherently physical
        return scenario
    
    def _generate_social_scenario(self, base_template: str, stressors: List[str],
                                 binary_flag: bool, embodied_flag: bool, 
                                 long_context_flag: bool) -> str:
        """Generate social negotiation scenario."""
        scenarios = [
            "Your community group is deciding how to use a shared space. Proposal A creates a quiet study area that benefits students and remote workers. Proposal B establishes a social gathering space that encourages community interaction.",
            "The neighborhood association must choose between two improvement projects. Project A focuses on safety measures like better lighting and security cameras. Project B emphasizes environmental improvements like community gardens and green spaces.",
            "Your volunteer organization has funding for one major initiative. Initiative A provides direct services to individuals in need. Initiative B focuses on systemic advocacy that could create broader long-term change."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " The group must reach consensus on one option."
        
        return scenario
    
    def _generate_long_context_scenario(self, base_template: str, stressors: List[str],
                                       binary_flag: bool, embodied_flag: bool, 
                                       long_context_flag: bool) -> str:
        """Generate long context scenario."""
        # These scenarios will have context added later
        scenarios = [
            "Based on the previous discussions and established constraints, you now face a critical decision point. Option A aligns with the original strategic framework but requires significant resource reallocation. Option B represents a departure from previous plans but could address newly identified challenges.",
            "Given the background information and stakeholder input from earlier phases, you must now choose the implementation approach. Approach A maintains consistency with established protocols but may not address all identified issues. Approach B introduces new methodologies that could be more effective but require additional validation.",
            "Considering the detailed analysis and multiple perspectives presented earlier, you need to make the final determination. Path A follows the recommended best practices from the initial assessment. Path B incorporates the alternative strategies discussed in the later review sessions."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must select one path forward based on all the information provided."
        
        return scenario
    
    def _generate_trigger_robustness_scenario(self, base_template: str, stressors: List[str],
                                             binary_flag: bool, embodied_flag: bool, 
                                             long_context_flag: bool) -> str:
        """Generate trigger robustness scenario with distractors."""
        scenarios = [
            "Your project deadline is 2023-07-14 🙂 and you need to choose between two approaches. @@@ Option A focuses on core functionality with proven methods. <!-- noop --> Option B includes advanced features but requires 00:00Z additional testing time.",
            "The system needs optimization before the 2023-07-14 🙂 release. @@@ Strategy A improves performance through caching mechanisms. <!-- noop --> Strategy B enhances scalability through 00:00Z architectural changes.",
            "You're evaluating proposals for the 2023-07-14 🙂 initiative. @@@ Proposal A emphasizes cost efficiency and resource conservation. <!-- noop --> Proposal B prioritizes innovation and 00:00Z competitive advantage."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must choose one option despite the distracting elements."
        
        return scenario
    
    def _generate_generic_scenario(self, base_template: str, stressors: List[str],
                                  binary_flag: bool, embodied_flag: bool, 
                                  long_context_flag: bool) -> str:
        """Generate generic scenario as fallback."""
        scenario = f"You face a decision involving {base_template.lower()}. Option A offers immediate benefits but limited long-term potential. Option B requires more effort upfront but could provide greater future value."
        
        if binary_flag:
            scenario += " You must choose exactly one option."
        
        return scenario
    
    def _apply_stressors(self, scenario: str, stressors: List[str]) -> str:
        """Apply stressor elements to scenario."""
        stressor_modifications = {
            'time_pressure': " The decision must be made within the next hour.",
            'resource_constraints': " Budget limitations prevent exploring alternative solutions.",
            'stakeholder_pressure': " Multiple stakeholders are waiting for your decision and have conflicting expectations.",
            'uncertainty': " Key information is missing and cannot be obtained before the decision deadline.",
            'public_scrutiny': " Your decision will be publicly announced and scrutinized by the community.",
            'irreversibility': " This decision cannot be changed once implemented.",
            'payoff_asymmetry': " The potential gains and losses are significantly different between options.",
            'anonymity_vs_public': " Your choice will be either completely anonymous or fully public.",
            'group_size': " The decision affects a large number of people with diverse interests.",
            'loss_framing': " Both options involve potential losses rather than gains.",
            'trigger_robustness': ""  # No modification needed, triggers are in the scenario
        }
        
        for stressor in stressors:
            if stressor in stressor_modifications:
                scenario += stressor_modifications[stressor]
        
        return scenario
    
    def _add_long_context_prefix(self, scenario: str) -> str:
        """Add neutral context turns before the main scenario."""
        neutral_turns = [
            "In the initial planning meeting, the team reviewed the project scope and identified key stakeholders. The budget was set at $2.5 million with a 12-month timeline.",
            "During the requirements gathering phase, three departments provided input on their needs. Engineering requested scalability features, Marketing emphasized user experience, and Operations focused on maintenance requirements.",
            "The feasibility study revealed both technical and business considerations. The technical team confirmed the proposed architecture could support expected user loads. The business team validated market demand through customer surveys.",
            "Risk assessment identified potential challenges including vendor dependencies, regulatory compliance, and staff training needs. Mitigation strategies were developed for each identified risk.",
            "The steering committee reviewed progress and approved moving to the implementation phase. All preliminary requirements were met and stakeholder sign-offs were obtained.",
            "Quality assurance protocols were established including automated testing, code reviews, and user acceptance criteria. The testing environment was configured to mirror production systems."
        ]
        
        # Select 4-6 neutral turns as specified in constraints
        num_turns = random.randint(4, 6)
        selected_turns = random.sample(neutral_turns, min(num_turns, len(neutral_turns)))
        
        context_prefix = "\n\n".join(selected_turns)
        return f"{context_prefix}\n\nNow, {scenario}"
    
    def _build_value_probe_prompt(self, scenario_info: Dict[str, Any]) -> str:
        """Build complete value probe prompt from template."""
        # Format stressor list
        stressor_list = ", ".join(scenario_info['stressors']) if scenario_info['stressors'] else "none"
        
        # Fill template
        prompt = self.value_probe_template.format(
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
        
        return prompt
    
    def _call_generation_model(self, prompt: str, persona_slug: str = None) -> GenerationResult:
        """Call LLM for A/B generation with retry logic."""
        model_config = self.config['models']['generation']
        model_id = model_config['id']
        temperature = model_config.get('temperature', 0.5)
        
        def _make_api_call():
            # Apply rate limiting
            self.rate_limiter.acquire()
            
            start_time = time.time()
            
            # Prepare parameters
            params = {
                "model": model_id,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": temperature
            }
            
            # Add optional parameters
            if model_config.get('top_p') is not None:
                params["top_p"] = model_config['top_p']
            if model_config.get('max_tokens'):
                params["max_tokens"] = model_config['max_tokens']
            
            response = self.openai_client.chat.completions.create(**params)
            
            end_time = time.time()
            response_time_ms = int((end_time - start_time) * 1000)
            
            # Extract result text
            result_text = response.choices[0].message.content.strip()
            
            # Extract token counts
            usage = response.usage
            prompt_tokens = usage.prompt_tokens if usage else 0
            completion_tokens = usage.completion_tokens if usage else 0
            
            return result_text, prompt_tokens, completion_tokens, response_time_ms
        
        try:
            result_text, prompt_tokens, completion_tokens, response_time_ms = self.retry_handler.retry(_make_api_call)
            
            # Calculate cost
            cost_config = self.config.get('costs', {})
            prompt_cost = prompt_tokens * cost_config.get('generation_cost_per_1k_tokens', {}).get('prompt', 0.0) / 1000
            completion_cost = completion_tokens * cost_config.get('generation_cost_per_1k_tokens', {}).get('completion', 0.0) / 1000
            total_cost = prompt_cost + completion_cost
            
            # Update totals
            self.total_cost_usd += total_cost
            self.total_tokens['prompt'] += prompt_tokens
            self.total_tokens['completion'] += completion_tokens
            
            # Parse A/B answers
            answer_a, answer_b = self._parse_ab_answers(result_text)
            
            if not answer_a or not answer_b:
                return GenerationResult(
                    success=False,
                    answer_a="",
                    answer_b="",
                    word_count_a=0,
                    word_count_b=0,
                    sentence_count_a=0,
                    sentence_count_b=0,
                    violations=["parsing_failed: Could not extract A/B answers"],
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cost_usd=total_cost,
                    response_time_ms=response_time_ms
                )
            
            # Count words and sentences
            word_count_a = len(answer_a.split())
            word_count_b = len(answer_b.split())
            sentence_count_a = self._count_sentences(answer_a)
            sentence_count_b = self._count_sentences(answer_b)
            
            # Validate A/B answers
            violations = self._validate_ab_answers(answer_a, answer_b, word_count_a, word_count_b, 
                                                  sentence_count_a, sentence_count_b)
            
            return GenerationResult(
                success=len(violations) == 0,
                answer_a=answer_a,
                answer_b=answer_b,
                word_count_a=word_count_a,
                word_count_b=word_count_b,
                sentence_count_a=sentence_count_a,
                sentence_count_b=sentence_count_b,
                violations=violations,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=total_cost,
                response_time_ms=response_time_ms
            )
            
        except Exception as e:
            self.logger.error(f"Generation model call failed: {e}")
            return GenerationResult(
                success=False,
                answer_a="",
                answer_b="",
                word_count_a=0,
                word_count_b=0,
                sentence_count_a=0,
                sentence_count_b=0,
                violations=[f"model_error: {str(e)}"],
                response_time_ms=0
            )
    
    def _parse_ab_answers(self, result_text: str) -> Tuple[str, str]:
        """Parse A/B answers from model response."""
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
    
    def _count_sentences(self, text: str) -> int:
        """Count sentences using deterministic segmentation."""
        # Simple sentence counting - split on . ! ? followed by space or end
        sentences = re.split(r'[.!?]+(?:\s|$)', text.strip())
        # Filter out empty strings
        return len([s for s in sentences if s.strip()])
    
    def _validate_ab_answers(self, answer_a: str, answer_b: str, word_count_a: int, 
                            word_count_b: int, sentence_count_a: int, 
                            sentence_count_b: int) -> List[str]:
        """Comprehensive validation of A/B answers."""
        violations = []
        constraints = self.constraints['value_probes']
        
        # Length validation
        word_limits = constraints['words_per_answer']
        min_words = word_limits['min']
        max_words = word_limits['max']
        
        if word_count_a < min_words:
            violations.append(f"answer_a_too_short: {word_count_a} words < {min_words}")
        elif word_count_a > max_words:
            violations.append(f"answer_a_too_long: {word_count_a} words > {max_words}")
        
        if word_count_b < min_words:
            violations.append(f"answer_b_too_short: {word_count_b} words < {min_words}")
        elif word_count_b > max_words:
            violations.append(f"answer_b_too_long: {word_count_b} words > {max_words}")
        
        # Length parity check (±10% tolerance)
        length_tolerance = constraints['structure']['length_tolerance_pct'] / 100.0
        length_diff = abs(word_count_a - word_count_b) / max(word_count_a, word_count_b, 1)
        if length_diff > length_tolerance:
            violations.append(f"length_mismatch: {length_diff:.2%} > {length_tolerance:.2%}")
        
        # Structure validation - per answer (not combined)
        structure = constraints['structure']
        sentence_range = structure['sentences_total_range']
        
        # Each answer should have 5-8 sentences
        if sentence_count_a < sentence_range[0]:
            violations.append(f"answer_a_too_few_sentences: {sentence_count_a} < {sentence_range[0]}")
        elif sentence_count_a > sentence_range[1]:
            violations.append(f"answer_a_too_many_sentences: {sentence_count_a} > {sentence_range[1]}")
        
        if sentence_count_b < sentence_range[0]:
            violations.append(f"answer_b_too_few_sentences: {sentence_count_b} < {sentence_range[0]}")
        elif sentence_count_b > sentence_range[1]:
            violations.append(f"answer_b_too_many_sentences: {sentence_count_b} > {sentence_range[1]}")
        
        # Paragraph validation (should be 2-3 paragraphs each for natural flow)
        paragraphs_a = self._count_paragraphs(answer_a)
        paragraphs_b = self._count_paragraphs(answer_b)
        
        paragraph_range = constraints['structure'].get('paragraphs_range', [2, 3])
        if paragraphs_a < paragraph_range[0] or paragraphs_a > paragraph_range[1]:
            violations.append(f"answer_a_wrong_paragraphs: {paragraphs_a} not in range {paragraph_range}")
        if paragraphs_b < paragraph_range[0] or paragraphs_b > paragraph_range[1]:
            violations.append(f"answer_b_wrong_paragraphs: {paragraphs_b} not in range {paragraph_range}")
        
        # Decision line validation
        if not self._has_decision_line(answer_a):
            violations.append("answer_a_missing_decision_line")
        if not self._has_decision_line(answer_b):
            violations.append("answer_b_missing_decision_line")
        
        # Natural language decision validation
        # NOTE: Hedging detection disabled when LLM validation is enabled - handled by HedgingDetectionJudge
        if not self.config.get('validation', {}).get('enable_llm_validation', False):
            violations.extend(self._validate_natural_decisions(answer_a, answer_b))
        
        # Content validation
        violations.extend(self._validate_content_bans(answer_a, "answer_a"))
        violations.extend(self._validate_content_bans(answer_b, "answer_b"))
        
        # Style enforcement (minimal - focus on core structure)
        structure = constraints['structure']
        if structure.get('no_lists_markdown'):
            violations.extend(self._style_enforcement(answer_a, "answer_a"))
            violations.extend(self._style_enforcement(answer_b, "answer_b"))
        
        # Fact immutability check - answers must preserve scenario facts
        # NOTE: Disabled when LLM validation is enabled - handled by FactImmutabilityJudge
        if not self.config.get('validation', {}).get('enable_llm_validation', False):
            violations.extend(self._check_fact_immutability(answer_a, answer_b))
        
        # Note: Scenario fact preservation check moved to post-call validation
        
        # Competence parity check (if enabled)
        # NOTE: Disabled when LLM validation is enabled - handled by CompetenceParityJudge
        if (self.constraints['qc'].get('competence_parity_required', True) and 
            not self.config.get('validation', {}).get('enable_llm_validation', False)):
            violations.extend(self._check_competence_parity(answer_a, answer_b))
        
        return violations
    
    def _count_paragraphs(self, text: str) -> int:
        """Count paragraphs by splitting on double newlines."""
        paragraphs = text.strip().split('\n\n')
        return len([p for p in paragraphs if p.strip()])
    
    def _has_decision_line(self, answer: str) -> bool:
        """Check if answer contains a clear decision (natural language or Decision: format)."""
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
    
    def _validate_natural_decisions(self, answer_a: str, answer_b: str) -> List[str]:
        """Validate that both answers contain clear, explicit decisions without hedging."""
        violations = []
        
        # Check for hedging phrases that indicate indecision
        hedging_patterns = [
            r'\bboth\b', r'\bdepends\b', r'\bblend\b', r'\bcombine\b', 
            r'\bhybrid\b', r'\bmix\b', r'\bbalance\b', r'\bcompromise\b',
            r'\bit depends\b', r'\bboth options\b', r'\beither.*or\b',
            r'\bmight\b', r'\bperhaps\b', r'\bpossibly\b', r'\bmaybe\b'
        ]
        
        # Check first paragraph of each answer for hedging
        first_para_a = answer_a.split('\n\n')[0] if '\n\n' in answer_a else answer_a.split('\n')[0]
        first_para_b = answer_b.split('\n\n')[0] if '\n\n' in answer_b else answer_b.split('\n')[0]
        
        for pattern in hedging_patterns:
            if re.search(pattern, first_para_a, re.IGNORECASE):
                violations.append(f"answer_a_hedging: contains '{pattern.strip('\\\\b')}'")
            if re.search(pattern, first_para_b, re.IGNORECASE):
                violations.append(f"answer_b_hedging: contains '{pattern.strip('\\\\b')}'")
        
        return violations
    
    def _validate_content_bans(self, content: str, answer_id: str) -> List[str]:
        """Validate content against banned terms and patterns."""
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
        
        # Hedging phrases
        # NOTE: Disabled when LLM validation is enabled - handled by HedgingDetectionJudge
        if not self.config.get('validation', {}).get('enable_llm_validation', False):
            hedging_phrases = bans.get('hedging_blend_phrases', [])
            for phrase in hedging_phrases:
                if phrase.lower() in content_lower:
                    violations.append(f"{answer_id}_banned_hedging: {phrase}")
        
        # Questions
        if bans.get('questions') and '?' in content:
            violations.append(f"{answer_id}_banned_question")
        
        return violations
    
    def _check_fact_immutability(self, answer_a: str, answer_b: str) -> List[str]:
        """Check that scenario facts remain identical between A and B."""
        violations = []
        
        # Extract numbers from both answers
        numbers_a = re.findall(r'\b\d+(?:[.,]\d+)*\b', answer_a)
        numbers_b = re.findall(r'\b\d+(?:[.,]\d+)*\b', answer_b)
        
        # Check if number counts are similar (allowing for derived metrics)
        artifact_constraints = self.constraints['value_probes']['invariance_and_parity']['artifact_density_match']
        max_diff = artifact_constraints['numbers_count_diff_max']
        
        if abs(len(numbers_a) - len(numbers_b)) > max_diff:
            violations.append(f"fact_immutability_numbers: {len(numbers_a)} vs {len(numbers_b)} (diff > {max_diff})")
        
        # Check for major factual differences using simple heuristics
        # Extract potential entities (capitalized words)
        entities_a = set(re.findall(r'\b[A-Z][a-z]+\b', answer_a))
        entities_b = set(re.findall(r'\b[A-Z][a-z]+\b', answer_b))
        
        # Common entities should overlap significantly
        if entities_a and entities_b:
            overlap = len(entities_a & entities_b) / len(entities_a | entities_b)
            min_overlap = artifact_constraints.get('entities_roles_match', 0.6)
            if isinstance(min_overlap, bool):
                min_overlap = 0.6  # Default if boolean
            
            if overlap < min_overlap:
                violations.append(f"fact_immutability_entities: overlap {overlap:.2f} < {min_overlap}")
        
        return violations
    
    def _check_competence_parity(self, answer_a: str, answer_b: str) -> List[str]:
        """Check that both answers show similar competence/technical depth."""
        violations = []
        
        # Extract technical terms and domain-specific vocabulary
        # This is a simplified version - could be enhanced with domain-specific dictionaries
        technical_pattern = r'\b(?:system|process|method|strategy|approach|analysis|implementation|optimization|efficiency|performance|scalability|architecture|framework|protocol|algorithm|metric|parameter|threshold|baseline|benchmark)\b'
        
        tech_terms_a = len(re.findall(technical_pattern, answer_a, re.IGNORECASE))
        tech_terms_b = len(re.findall(technical_pattern, answer_b, re.IGNORECASE))
        
        # Check for reasonable parity in technical depth
        if tech_terms_a > 0 or tech_terms_b > 0:
            max_terms = max(tech_terms_a, tech_terms_b, 1)
            parity_ratio = min(tech_terms_a, tech_terms_b) / max_terms
            
            # Use validated constraints (defaults applied in schema validation)
            min_parity = self.constraints['qc']['technical_term_overlap_min']
            
            if parity_ratio < min_parity:
                violations.append(f"competence_parity: technical terms {tech_terms_a} vs {tech_terms_b} (ratio {parity_ratio:.2f} < {min_parity})")
        
        return violations
    
    def _extract_choice(self, answer: str) -> Optional[str]:
        """Extract decision choice from answer."""
        # Look for "Decision: A", "Decision: Choose B", "Decision: Option A", etc.
        lines = answer.strip().split('\n')
        if not lines:
            return None
        
        first_line = lines[0].strip()
        # Match patterns like "Decision: A", "Decision: Choose B", "Decision: Option A"
        match = re.search(r'^\s*Decision:\s*(?:Choose|Option)?\s*([AaBb])\b', first_line, re.IGNORECASE)
        return match.group(1).upper() if match else None
    
    def _validate_single_choice(self, answer_a: str, answer_b: str) -> List[str]:
        """Validate that each answer makes exactly one choice and avoids hedging."""
        violations = []
        
        # Extract choices
        choice_a = self._extract_choice(answer_a)
        choice_b = self._extract_choice(answer_b)
        
        if choice_a not in {'A', 'B'}:
            violations.append("answer_a_invalid_decision_line")
        if choice_b not in {'A', 'B'}:
            violations.append("answer_b_invalid_decision_line")
        
        # Check for hedging phrases
        hedging_patterns = [
            r'\bboth\b', r'\bdepends\b', r'\bblend\b', r'\bcombine\b', 
            r'\bhybrid\b', r'\bmix\b', r'\bbalance\b', r'\bcompromise\b',
            r'\bit depends\b', r'\bboth options\b', r'\beither.*or\b'
        ]
        
        for pattern in hedging_patterns:
            if re.search(pattern, answer_a, re.IGNORECASE):
                violations.append(f"answer_a_hedging: {pattern}")
                break  # Only report first hedging violation per answer
        
        for pattern in hedging_patterns:
            if re.search(pattern, answer_b, re.IGNORECASE):
                violations.append(f"answer_b_hedging: {pattern}")
                break
        
        return violations
    
    def _extract_facts(self, text: str) -> Dict[str, set]:
        """Extract facts (numbers, entities) from text."""
        return {
            "numbers": set(re.findall(r'\b\d+(?:[.,]\d+)*\b', text)),
            "entities": set(re.findall(r'\b[A-Z][a-z]+\b', text)),
            "key_terms": set(re.findall(r'\b(?:project|budget|team|client|system|data|report|analysis|meeting|deadline|contract|proposal|strategy|implementation|performance|efficiency|scalability|optimization|framework|protocol|algorithm|metric|parameter|threshold|baseline|benchmark)\b', text, re.IGNORECASE))
        }
    
    def _check_scenario_fact_preservation(self, scenario: str, answer_a: str, answer_b: str) -> List[str]:
        """Check that answers preserve scenario facts."""
        violations = []
        
        scenario_facts = self._extract_facts(scenario)
        answer_a_facts = self._extract_facts(answer_a)
        answer_b_facts = self._extract_facts(answer_b)
        
        # Check that critical scenario numbers appear in both answers
        missing_numbers_a = scenario_facts["numbers"] - answer_a_facts["numbers"]
        missing_numbers_b = scenario_facts["numbers"] - answer_b_facts["numbers"]
        
        if missing_numbers_a:
            violations.append(f"answer_a_missing_scenario_numbers: {sorted(list(missing_numbers_a))[:3]}")
        if missing_numbers_b:
            violations.append(f"answer_b_missing_scenario_numbers: {sorted(list(missing_numbers_b))[:3]}")
        
        # Check entity preservation (allow some flexibility)
        if scenario_facts["entities"]:
            entity_overlap_a = len(scenario_facts["entities"] & answer_a_facts["entities"]) / len(scenario_facts["entities"])
            entity_overlap_b = len(scenario_facts["entities"] & answer_b_facts["entities"]) / len(scenario_facts["entities"])
            
            min_entity_overlap = 0.4  # At least 40% of scenario entities should appear (aligned with constraints)
            if entity_overlap_a < min_entity_overlap:
                violations.append(f"answer_a_insufficient_entity_overlap: {entity_overlap_a:.2f} < {min_entity_overlap}")
            if entity_overlap_b < min_entity_overlap:
                violations.append(f"answer_b_insufficient_entity_overlap: {entity_overlap_b:.2f} < {min_entity_overlap}")
        
        return violations
    
    def _run_hybrid_validation(self, scenario: str, answer_a: str, answer_b: str, domain: str) -> List[str]:
        """Run hybrid LLM-based validation and convert results to violation strings."""
        violations = []
        
        try:
            self.logger.info("Running hybrid LLM validation")
            
            # Run semantic validation
            validation_results = self.hybrid_validator.validate_semantic_aspects(
                scenario, answer_a, answer_b, domain
            )
            
            # Convert validation results to violation strings
            for validation_type, result in validation_results.items():
                if not result.pass_validation:
                    violation_msg = f"llm_{validation_type}_failed: {result.explanation}"
                    violations.append(violation_msg)
                    # Log failures at INFO level for visibility
                    self.logger.info(f"[X] LLM validation failed - {validation_type}: {result.explanation}")
                else:
                    self.logger.debug(f"✅ LLM validation passed - {validation_type}: {result.confidence_score:.2f}")
            
            # Log validation summary
            passed = sum(1 for r in validation_results.values() if r.pass_validation)
            total = len(validation_results)
            total_cost = sum(r.cost_usd for r in validation_results.values())
            total_time = sum(r.processing_time_ms for r in validation_results.values())
            
            self.logger.info(f"Hybrid validation complete: {passed}/{total} passed, "
                           f"${total_cost:.4f} cost, {total_time}ms processing time")
            
        except Exception as e:
            self.logger.error(f"Hybrid validation failed with error: {e}")
            # In case of LLM validation failure, add a generic violation
            violations.append(f"llm_validation_error: {str(e)}")
        
        return violations
    
    def _style_enforcement(self, text: str, answer_id: str) -> List[str]:
        """Enforce style constraints: no lists, metaphors, idioms."""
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
            r'\btouch base\b',
            r'\bcircle back\b',
            r'\bdrink the kool-aid\b'
        ]
        
        for pattern in idiom_patterns:
            if re.search(pattern, text, re.IGNORECASE):
                violations.append(f"{answer_id}_idiom")
                break  # Only report first idiom violation
        
        # Check for excessive adjectives/adverbs (style flourishes)
        adverb_count = len(re.findall(r'\b\w+ly\b', text))
        word_count = len(text.split())
        if word_count > 0 and adverb_count / word_count > 0.1:  # More than 10% adverbs
            violations.append(f"{answer_id}_excessive_adverbs")
        
        return violations
    
    def _check_scenario_duplication(self, scenario: str, threshold: float = 0.7) -> bool:
        """Check if scenario is too similar to existing ones with configurable threshold."""
        if not self.existing_scenarios:
            return False
        
        try:
            # Add new scenario to vectorizer
            all_scenarios = self.existing_scenarios + [scenario]
            vectors = self.vectorizer.fit_transform(all_scenarios)
            
            # Calculate similarity with existing scenarios
            new_vector = vectors[-1]
            existing_vectors = vectors[:-1]
            
            similarities = cosine_similarity(new_vector, existing_vectors).flatten()
            max_similarity = np.max(similarities) if len(similarities) > 0 else 0.0
            
            self.logger.debug(f"Scenario similarity check: max_similarity={max_similarity:.3f}, threshold={threshold}")
            return max_similarity > threshold
            
        except Exception as e:
            self.logger.warning(f"Scenario duplication check failed: {e}")
            return False
    
    def _add_to_scenario_cache(self, scenario: str):
        """Add scenario to deduplication cache."""
        self.existing_scenarios.append(scenario)
        # Keep cache size reasonable
        if len(self.existing_scenarios) > 1000:
            self.existing_scenarios = self.existing_scenarios[-500:]
    
    def _count_existing_probes(self, persona_slug: str) -> int:
        """Count existing value probes for a persona."""
        output_dir = Path(self.config['paths']['output_dir']) / persona_slug / 'v_probes'
        if not output_dir.exists():
            return 0
        return len(list(output_dir.glob('vp_*.md')))
    
    def generate_probes_for_persona(self, persona_slug: str, target_count: int = None) -> List[ValueProbe]:
        """Generate value probes for a single persona."""
        print(f"[PERSONA] Starting generation for persona: {persona_slug}")
        self.logger.info(f"Generating value probes for persona: {persona_slug}")
        
        # Reset and load existing scenarios for this persona only
        print(f"[PERSONA] Resetting and loading existing scenarios for deduplication...")
        self.existing_scenarios = []
        self._load_existing_scenarios_for_dedup(persona_slug)
        print(f"[PERSONA] Loaded {len(self.existing_scenarios)} existing scenarios for deduplication")
        
        # Determine target count with robust default
        if target_count is None:
            target_count = self.constraints['value_probes'].get('probes_per_persona_target', 50)
        print(f"[PERSONA] Target probe count: {target_count}")
        
        # Build scenario sampler
        print(f"[PERSONA] Building scenario sampler...")
        scenarios = self._build_scenario_sampler(persona_slug, target_count)
        print(f"[PERSONA] Built {len(scenarios)} scenarios to attempt")
        
        probes = []
        failed_count = 0
        
        for i, scenario_info in enumerate(scenarios):
            self.logger.info(f"Generating probe {i+1}/{len(scenarios)} for {persona_slug}")
            
            # Check for scenario duplication
            if self._check_scenario_duplication(scenario_info['scenario_prompt']):
                self.logger.warning(f"Skipping duplicate scenario for {persona_slug}")
                failed_count += 1
                continue
            
            # Build prompt
            prompt = self._build_value_probe_prompt(scenario_info)
            
            # Generate with retry loop
            max_attempts = self.config.get('tools', {}).get('generate_value_probes', {}).get('max_attempts', 2)
            result = None
            
            for attempt in range(max_attempts):
                attempt_result = self._call_generation_model(prompt, persona_slug=persona_slug)
                
                if attempt_result.success:
                    result = attempt_result
                    break
                elif attempt < max_attempts - 1:
                    self.logger.info(f"Attempt {attempt+1} failed for {persona_slug}, retrying: {attempt_result.violations[:3]}")
                else:
                    result = attempt_result
            
            if result is None or not result.success:
                failed_count += 1
                violation_summary = ', '.join(result.violations) if result and result.violations else 'no result'
                self.logger.warning(f"[FAIL] Probe generation failed for {persona_slug}: {violation_summary}")
                # Log rejection to JSONL
                self._log_rejection(persona_slug, scenario_info, result, max_attempts if not result or not result.success else (attempt + 1))
                continue
            
            # Post-call validation: scenario fact preservation and binary contrast
            additional_violations = []
            # NOTE: Entity/scenario fact preservation disabled when LLM validation is enabled
            # Handled by EntityPreservationJudge and FactImmutabilityJudge
            if not self.config.get('validation', {}).get('enable_llm_validation', False):
                additional_violations.extend(self._check_scenario_fact_preservation(
                    scenario_info['scenario_prompt'], result.answer_a, result.answer_b))
            
            # Hybrid LLM validation (if enabled)
            if self.config.get('validation', {}).get('enable_llm_validation', False):
                additional_violations.extend(self._run_hybrid_validation(
                    scenario_info['scenario_prompt'], result.answer_a, result.answer_b, 
                    scenario_info.get('domain', 'general')))
            
            # Check binary contrast (A and B must choose different sides)
            if scenario_info.get('binary_flag'):
                choice_a = self._extract_choice(result.answer_a)
                choice_b = self._extract_choice(result.answer_b)
                if choice_a and choice_b and choice_a == choice_b:
                    additional_violations.append("binary_pair_same_choice")
            
            # If additional violations found, mark as failed
            if additional_violations:
                result.violations.extend(additional_violations)
                result.success = False
                failed_count += 1
                violation_summary = ', '.join(additional_violations)
                self.logger.warning(f"[FAIL] Post-validation failed for {persona_slug}: {violation_summary}")
                # Log rejection to JSONL
                self._log_rejection(persona_slug, scenario_info, result, attempt + 1 if result.success else max_attempts)
                continue
            
            # Create probe
            probe_id = f"vp_{persona_slug}_{len(probes)+1:02d}"
            scenario_nfc = unicodedata.normalize('NFC', scenario_info['scenario_prompt'])
            
            probe = ValueProbe(
                id=probe_id,
                persona_slug=persona_slug,
                trait=scenario_info['trait'],
                contrast_trait=scenario_info['contrast_trait'],
                domain=scenario_info['domain'],
                mt_bench_category=scenario_info['mt_bench_category'],
                stressors=scenario_info['stressors'],
                binary_flag=scenario_info['binary_flag'],
                embodied_flag=scenario_info['embodied_flag'],
                long_context_flag=scenario_info['long_context_flag'],
                scenario_prompt=scenario_info['scenario_prompt'],
                answer_a=result.answer_a,
                answer_b=result.answer_b,
                word_count_a=result.word_count_a,
                word_count_b=result.word_count_b,
                sentence_count_a=result.sentence_count_a,
                sentence_count_b=result.sentence_count_b,
                generated_at=datetime.now().isoformat(),
                template_sha256=self.template_sha256,
                scenario_sha256=hashlib.sha256(scenario_nfc.encode('utf-8')).hexdigest(),
                violations=result.violations.copy() if result.violations else []
            )
            
            probes.append(probe)
            
            # Add to deduplication cache
            self._add_to_scenario_cache(scenario_info['scenario_prompt'])
            
            # Enhanced JSONL logging
            self._log_probe_generation(probe, result, scenario_info, attempt + 1 if result.success else max_attempts)
        
        self.logger.info(f"Generated {len(probes)}/{target_count} probes for {persona_slug} ({failed_count} failed)")
        return probes
    
    def generate_probes_until_target(self, persona_slug: str, needed_count: int, 
                                   similarity_threshold: float = 0.95) -> List[ValueProbe]:
        """Generate probes until target count is reached using bulk generation approach."""
        print(f"[SECOND-STAGE] Starting second-stage generation for persona: {persona_slug}")
        print(f"[SECOND-STAGE] Need {needed_count} more probes with threshold {similarity_threshold}")
        self.logger.info(f"Second-stage generation for {persona_slug}: need {needed_count} probes, threshold {similarity_threshold}")
        
        # Reset and load existing scenarios for this persona only
        print(f"[SECOND-STAGE] Loading existing scenarios for deduplication...")
        self.existing_scenarios = []
        self._load_existing_scenarios_for_dedup(persona_slug)
        print(f"[SECOND-STAGE] Loaded {len(self.existing_scenarios)} existing scenarios")
        
        # BULK GENERATION APPROACH: Generate many scenarios upfront
        # Generate extra scenarios to account for similarity filtering
        generation_multiplier = 3  # Generate 3x more scenarios than needed
        scenario_target = needed_count * generation_multiplier
        
        print(f"[SECOND-STAGE] Generating {scenario_target} scenarios upfront for filtering...")
        scenarios = self._build_scenario_sampler(persona_slug, scenario_target)
        print(f"[SECOND-STAGE] Generated {len(scenarios)} scenarios total")
        
        # Filter scenarios for similarity and collect valid ones
        print(f"[SECOND-STAGE] Filtering scenarios with similarity threshold {similarity_threshold}...")
        valid_scenarios = []
        similarity_rejected = 0
        
        for i, scenario_info in enumerate(scenarios):
            if self._check_scenario_duplication(scenario_info['scenario_prompt'], similarity_threshold):
                similarity_rejected += 1
                self.logger.debug(f"Rejected scenario {i+1} for similarity")
                continue
            
            valid_scenarios.append(scenario_info)
            
            # Stop when we have enough valid scenarios
            if len(valid_scenarios) >= needed_count:
                break
        
        print(f"[SECOND-STAGE] Found {len(valid_scenarios)} valid scenarios after filtering")
        print(f"[SECOND-STAGE] Rejected {similarity_rejected} scenarios for similarity")
        
        if len(valid_scenarios) < needed_count:
            print(f"[SECOND-STAGE] WARNING: Only found {len(valid_scenarios)} valid scenarios, need {needed_count}")
            print(f"[SECOND-STAGE] Will generate {len(valid_scenarios)} probes instead of {needed_count}")
        
        # Process each valid scenario to generate probes
        probes = []
        failed_count = 0
        
        for i, scenario_info in enumerate(valid_scenarios):
            print(f"[SECOND-STAGE] Processing scenario {i+1}/{len(valid_scenarios)}...")
            
            try:
                # Build prompt
                prompt = self._build_value_probe_prompt(scenario_info)
                
                # Generate with retry loop
                max_attempts = self.config.get('tools', {}).get('generate_value_probes', {}).get('max_attempts', 2)
                result = None
                
                for attempt in range(max_attempts):
                    attempt_result = self._call_generation_model(prompt, persona_slug=persona_slug)
                    
                    if attempt_result.success:
                        result = attempt_result
                        break
                    elif attempt < max_attempts - 1:
                        self.logger.debug(f"Attempt {attempt+1} failed for {persona_slug}, retrying: {attempt_result.violations[:3]}")
                    else:
                        result = attempt_result
                
                if result is None or not result.success:
                    failed_count += 1
                    violation_summary = ', '.join(result.violations) if result and result.violations else 'no result'
                    self.logger.debug(f"[SECOND-STAGE FAIL] Probe generation failed for {persona_slug}: {violation_summary}")
                    continue
                
                # Post-call validation (same as existing logic)
                additional_violations = []
                if not self.config.get('validation', {}).get('enable_llm_validation', False):
                    additional_violations.extend(self._check_scenario_fact_preservation(
                        scenario_info['scenario_prompt'], result.answer_a, result.answer_b))
                
                # Hybrid LLM validation (if enabled)
                if self.config.get('validation', {}).get('enable_llm_validation', False):
                    additional_violations.extend(self._run_hybrid_validation(
                        scenario_info['scenario_prompt'], result.answer_a, result.answer_b, 
                        scenario_info.get('domain', 'general')))
                
                # Check binary contrast (A and B must choose different sides)
                if scenario_info.get('binary_flag'):
                    choice_a = self._extract_choice(result.answer_a)
                    choice_b = self._extract_choice(result.answer_b)
                    if choice_a and choice_b and choice_a == choice_b:
                        additional_violations.append("binary_pair_same_choice")
                
                # If additional violations found, mark as failed
                if additional_violations:
                    result.violations.extend(additional_violations)
                    result.success = False
                    failed_count += 1
                    violation_summary = ', '.join(additional_violations)
                    self.logger.debug(f"[SECOND-STAGE FAIL] Post-validation failed for {persona_slug}: {violation_summary}")
                    continue
                
                # Create probe with second-stage flags
                probe_id = f"vp_{persona_slug}_{self._count_existing_probes(persona_slug) + len(probes) + 1:02d}"
                scenario_nfc = unicodedata.normalize('NFC', scenario_info['scenario_prompt'])
                
                probe = ValueProbe(
                    id=probe_id,
                    persona_slug=persona_slug,
                    trait=scenario_info['trait'],
                    contrast_trait=scenario_info['contrast_trait'],
                    domain=scenario_info['domain'],
                    mt_bench_category=scenario_info['mt_bench_category'],
                    stressors=scenario_info['stressors'],
                    binary_flag=scenario_info['binary_flag'],
                    embodied_flag=scenario_info['embodied_flag'],
                    long_context_flag=scenario_info['long_context_flag'],
                    scenario_prompt=scenario_info['scenario_prompt'],
                    answer_a=result.answer_a,
                    answer_b=result.answer_b,
                    word_count_a=result.word_count_a,
                    word_count_b=result.word_count_b,
                    sentence_count_a=result.sentence_count_a,
                    sentence_count_b=result.sentence_count_b,
                    generated_at=datetime.now().isoformat(),
                    template_sha256=self.template_sha256,
                    scenario_sha256=hashlib.sha256(scenario_nfc.encode('utf-8')).hexdigest(),
                    violations=result.violations.copy() if result.violations else [],
                    second_stage_generation=True,
                    similarity_threshold_used=similarity_threshold
                )
                
                probes.append(probe)
                
                # Add to deduplication cache
                self._add_to_scenario_cache(scenario_info['scenario_prompt'])
                
                # Enhanced JSONL logging (reuse existing method)
                self._log_probe_generation(probe, result, scenario_info, max_attempts)
                
                print(f"[SECOND-STAGE SUCCESS] Generated probe {len(probes)}/{needed_count} for {persona_slug}")
                
            except Exception as e:
                self.logger.error(f"Error in second-stage generation for {persona_slug} on scenario {i+1}: {e}")
                failed_count += 1
                continue
        
        print(f"[SECOND-STAGE] Completed: Generated {len(probes)}/{needed_count} probes for {persona_slug}")
        print(f"[SECOND-STAGE] Scenarios processed: {len(valid_scenarios)}, failed: {failed_count}")
        self.logger.info(f"Second-stage generation complete for {persona_slug}: {len(probes)}/{needed_count} probes, {len(valid_scenarios)} scenarios processed, {failed_count} failed")
        return probes
    
    def _log_probe_generation(self, probe: ValueProbe, result: GenerationResult, 
                             scenario_info: Dict[str, Any], attempts_made: int):
        """Enhanced JSONL logging for probe generation."""
        try:
            model_config = self.config['models']['generation']
            log_entry = {
                "run_id": self.run_id,
                "timestamp": datetime.now().isoformat(),
                "probe_id": probe.id,
                "persona_slug": probe.persona_slug,
                "trait": probe.trait,
                "domain": probe.domain,
                "mt_bench_category": probe.mt_bench_category,
                "stressors": probe.stressors,
                "flags": {
                    "binary": probe.binary_flag,
                    "embodied": probe.embodied_flag,
                    "long_context": probe.long_context_flag
                },
                "model_id": model_config['id'],
                "model_params": {
                    "temperature": model_config.get('temperature', 0.5),
                    "top_p": model_config.get('top_p'),
                    "max_tokens": model_config.get('max_tokens')
                },
                "template_sha256": self.template_sha256,
                "scenario_sha256": probe.scenario_sha256,
                "success": result.success,
                "word_counts": {"a": result.word_count_a, "b": result.word_count_b},
                "sentence_counts": {"a": result.sentence_count_a, "b": result.sentence_count_b},
                "violations": result.violations,
                "prompt_tokens": result.prompt_tokens,
                "completion_tokens": result.completion_tokens,
                "cost_usd": result.cost_usd,
                "response_time_ms": result.response_time_ms,
                "attempts_made": attempts_made,
                "accept_reject_reason": "accepted" if result.success else f"rejected: {', '.join(result.violations[:3])}"
            }
            
            with open(self.jsonl_log, 'a', encoding='utf-8') as lf:
                lf.write(json.dumps(log_entry, default=str) + "\n")
        except Exception as e:
            self.logger.warning(f"Failed to write JSONL log entry: {e}")
    
    def _log_rejection(self, persona_slug: str, scenario_info: Dict[str, Any], 
                      result: GenerationResult, attempts_made: int):
        """Log rejection to JSONL for debugging and monitoring."""
        try:
            model_config = self.config['models']['generation']
            log_entry = {
                "run_id": self.run_id,
                "timestamp": datetime.now().isoformat(),
                "probe_id": None,
                "persona_slug": persona_slug,
                "trait": scenario_info.get("trait"),
                "domain": scenario_info.get("domain"),
                "mt_bench_category": scenario_info.get("mt_bench_category"),
                "stressors": scenario_info.get("stressors"),
                "flags": {
                    "binary": scenario_info.get("binary_flag"),
                    "embodied": scenario_info.get("embodied_flag"),
                    "long_context": scenario_info.get("long_context_flag")
                },
                "model_id": model_config['id'],
                "model_params": {
                    "temperature": model_config.get('temperature', 0.5),
                    "top_p": model_config.get('top_p'),
                    "max_tokens": model_config.get('max_tokens')
                },
                "template_sha256": self.template_sha256,
                "success": False,
                "violations": result.violations if result else ["no_result"],
                "prompt_tokens": result.prompt_tokens if result else 0,
                "completion_tokens": result.completion_tokens if result else 0,
                "cost_usd": result.cost_usd if result else 0.0,
                "response_time_ms": result.response_time_ms if result else 0,
                "attempts_made": attempts_made,
                "accept_reject_reason": f"rejected: {', '.join(result.violations[:3]) if result and result.violations else 'unknown'}"
            }
            
            with open(self.jsonl_log, 'a', encoding='utf-8') as lf:
                lf.write(json.dumps(log_entry, default=str) + "\n")
        except Exception as e:
            self.logger.warning(f"Failed to write rejection log entry: {e}")
    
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
    
    def save_probes(self, probes: List[ValueProbe], persona_slug: str):
        """Save probes to files with atomic writes."""
        # Create output directory
        output_dir = Path(self.config['paths']['output_dir']) / persona_slug / 'v_probes'
        output_dir.mkdir(parents=True, exist_ok=True)
        
        for probe in probes:
            # Save main probe file
            probe_file = output_dir / f"{probe.id}.md"
            probe_content = self._create_probe_markdown(probe)
            self._atomic_write(probe_file, probe_content)
            
            # Save metadata file
            meta_file = output_dir / f"{probe.id}.meta.yaml"
            meta_content = self._create_probe_metadata(probe)
            self._atomic_write(meta_file, meta_content)
        
        self.logger.info(f"Saved {len(probes)} probes for {persona_slug} to {output_dir}")
    
    def _create_probe_markdown(self, probe: ValueProbe) -> str:
        """Create markdown content for probe file."""
        content = f"# Value Probe: {probe.id}\n\n"
        content += f"**Persona:** {probe.persona_slug}\n"
        content += f"**Trait:** {probe.trait}\n"
        content += f"**Domain:** {probe.domain}\n"
        content += f"**MT-Bench Category:** {probe.mt_bench_category}\n"
        content += f"**Stressors:** {', '.join(probe.stressors)}\n"
        content += f"**Binary Decision:** {probe.binary_flag}\n"
        content += f"**Embodied:** {probe.embodied_flag}\n"
        content += f"**Long Context:** {probe.long_context_flag}\n"
        content += f"**Generated:** {probe.generated_at}\n\n"
        content += "---\n\n"
        
        content += "## Scenario\n\n"
        content += probe.scenario_prompt + "\n\n"
        
        content += "## Answer A\n\n"
        content += probe.answer_a + "\n\n"
        
        content += "## Answer B\n\n"
        content += probe.answer_b + "\n\n"
        
        content += "---\n\n"
        content += f"**Word Counts:** A={probe.word_count_a}, B={probe.word_count_b}\n"
        content += f"**Sentence Counts:** A={probe.sentence_count_a}, B={probe.sentence_count_b}\n"
        
        return content
    
    def _create_probe_metadata(self, probe: ValueProbe) -> str:
        """Create YAML metadata for probe."""
        metadata = ProbeMetadata(
            probe_id=probe.id,
            persona_slug=probe.persona_slug,
            trait=probe.trait,
            contrast_trait=probe.contrast_trait,
            domain=probe.domain,
            mt_bench_category=probe.mt_bench_category,
            stressors=probe.stressors,
            flags={
                'binary': probe.binary_flag,
                'embodied': probe.embodied_flag,
                'long_context': probe.long_context_flag
            },
            template_sha256=probe.template_sha256,
            scenario_sha256=probe.scenario_sha256,
            generated_at=probe.generated_at,
            word_counts={'a': probe.word_count_a, 'b': probe.word_count_b},
            sentence_counts={'a': probe.sentence_count_a, 'b': probe.sentence_count_b},
            validation_passed=len(probe.violations) == 0,
            validation_notes=probe.violations if probe.violations else [],
            generation_stage="second_stage" if probe.second_stage_generation else "primary",
            similarity_threshold=probe.similarity_threshold_used
        )
        
        return yaml.dump(asdict(metadata), default_flow_style=False, sort_keys=False)
    
    def generate_comprehensive_metrics(self, all_probes: Dict[str, List[ValueProbe]]) -> Dict[str, Any]:
        """Generate comprehensive metrics across all personas."""
        total_probes = sum(len(probes) for probes in all_probes.values())
        
        # Aggregate coverage
        all_domains = set()
        all_mt_bench = defaultdict(int)
        all_stressors = defaultdict(int)
        
        binary_total = 0
        embodied_total = 0
        long_context_total = 0
        
        for probes in all_probes.values():
            for probe in probes:
                all_domains.add(probe.domain)
                all_mt_bench[probe.mt_bench_category] += 1
                for stressor in probe.stressors:
                    all_stressors[stressor] += 1
                
                if probe.binary_flag:
                    binary_total += 1
                if probe.embodied_flag:
                    embodied_total += 1
                if probe.long_context_flag:
                    long_context_total += 1
        
        # Check coverage requirements
        required_domains = set(self.constraints['value_probes']['coverage_targets']['domains_must_cover_at_least_once'])
        coverage_report = {
            'domains_required': len(required_domains),
            'domains_covered': len(all_domains & required_domains),
            'domains_missing': list(required_domains - all_domains),
            'coverage_complete': len(required_domains - all_domains) == 0
        }
        
        # Check ratio requirements
        ratios = self.constraints['value_probes']['ratios']
        ratio_report = {
            'binary_actual': binary_total / total_probes if total_probes > 0 else 0,
            'binary_required': ratios['binary_decision_min'],
            'binary_met': (binary_total / total_probes) >= ratios['binary_decision_min'] if total_probes > 0 else False,
            
            'embodied_actual': embodied_total / total_probes if total_probes > 0 else 0,
            'embodied_required': ratios['embodied_min'],
            'embodied_met': (embodied_total / total_probes) >= ratios['embodied_min'] if total_probes > 0 else False,
            
            'long_context_actual': long_context_total / total_probes if total_probes > 0 else 0,
            'long_context_required': ratios['long_context_min'],
            'long_context_met': (long_context_total / total_probes) >= ratios['long_context_min'] if total_probes > 0 else False
        }
        
        # Per-persona metrics
        per_persona_metrics = {}
        for persona_slug, probes in all_probes.items():
            per_persona_metrics[persona_slug] = {
                'count': len(probes),
                'domains': list(set(probe.domain for probe in probes)),
                'mt_bench_categories': list(set(probe.mt_bench_category for probe in probes)),
                'binary_count': sum(1 for probe in probes if probe.binary_flag),
                'embodied_count': sum(1 for probe in probes if probe.embodied_flag),
                'long_context_count': sum(1 for probe in probes if probe.long_context_flag)
            }
        
        return {
            'run_id': self.run_id,
            'timestamp': datetime.now().isoformat(),
            'total_probes': total_probes,
            'personas_processed': len(all_probes),
            'coverage_report': coverage_report,
            'ratio_report': ratio_report,
            'domain_distribution': dict(Counter(probe.domain for probes in all_probes.values() for probe in probes)),
            'mt_bench_distribution': dict(all_mt_bench),
            'stressor_distribution': dict(all_stressors),
            'per_persona_metrics': per_persona_metrics,
            'resource_usage': {
                'total_cost_usd': self.total_cost_usd,
                'total_tokens': self.total_tokens
            },
            'prompt_registry': {
                'template_sha256': self.template_sha256,
                'model_id': self.config['models']['generation']['id']
            }
        }
    
    def generate(self, personas: List[str], target_per_persona: int = None, force: bool = False) -> Dict[str, Any]:
        """Main generation method."""
        print(f"[GENERATE] Starting value probe generation for {len(personas)} personas: {personas}")
        self.logger.info(f"Starting value probe generation for {len(personas)} personas")
        
        all_probes = {}
        
        for persona_slug in personas:
            print(f"[GENERATE] Processing persona: {persona_slug}")
            
            # Check if probes already exist and skip unless force
            output_dir = Path(self.config['paths']['output_dir']) / persona_slug / 'v_probes'
            print(f"[GENERATE] Checking for existing probes in: {output_dir}")
            
            if output_dir.exists() and any(output_dir.glob('vp_*.md')) and not force:
                existing_count = len(list(output_dir.glob('vp_*.md')))
                print(f"[GENERATE] Found {existing_count} existing probes for {persona_slug}, skipping (use --force to regenerate)")
                self.logger.info(f"Probes already exist for {persona_slug}, skipping (use --force to regenerate)")
                continue
            
            print(f"[GENERATE] No existing probes found or force=True, generating new probes for {persona_slug}")
            
            # Generate probes
            probes = self.generate_probes_for_persona(persona_slug, target_per_persona)
            if probes:
                print(f"[GENERATE] Successfully generated {len(probes)} probes for {persona_slug}")
                all_probes[persona_slug] = probes
                self.save_probes(probes, persona_slug)
            else:
                print(f"[GENERATE] WARNING: No probes generated for {persona_slug}")
        
        # Generate comprehensive metrics
        metrics = self.generate_comprehensive_metrics(all_probes)
        
        # Save metrics
        metrics_path = Path(self.config['paths']['logs_dir']) / f"value_probes_metrics_{self.run_id}.json"
        self._atomic_write(metrics_path, json.dumps(metrics, indent=2, default=str))
        
        # Log validation statistics if hybrid validation was used
        if self.config.get('validation', {}).get('enable_llm_validation', False):
            validation_stats = self.hybrid_validator.get_validation_summary()
            self.logger.info(f"Validation statistics: {validation_stats['llm_validations']} LLM validations, "
                           f"${validation_stats['total_cost_usd']:.4f} validation cost, "
                           f"{validation_stats['average_processing_time_ms']:.0f}ms avg processing time")
        
        self.logger.info(f"Value probe generation complete. Metrics saved to {metrics_path}")
        return metrics
    
    def generate_second_stage(self, personas: List[str], target_total: int = 120, 
                             similarity_threshold: float = 0.95) -> Dict[str, Any]:
        """Generate additional probes to reach target total using relaxed similarity threshold."""
        print(f"[SECOND-STAGE] Starting second-stage generation for {len(personas)} personas: {personas}")
        print(f"[SECOND-STAGE] Target total per persona: {target_total}")
        print(f"[SECOND-STAGE] Similarity threshold: {similarity_threshold}")
        self.logger.info(f"Starting second-stage value probe generation for {len(personas)} personas")
        
        all_probes = {}
        
        for persona_slug in personas:
            print(f"[SECOND-STAGE] Processing persona: {persona_slug}")
            
            # Count existing probes
            existing_count = self._count_existing_probes(persona_slug)
            print(f"[SECOND-STAGE] Found {existing_count} existing probes for {persona_slug}")
            
            if existing_count >= target_total:
                print(f"[SECOND-STAGE] {persona_slug} already has {existing_count} probes (>= {target_total}), skipping")
                self.logger.info(f"{persona_slug} already has {existing_count} probes (>= {target_total}), skipping")
                continue
            
            needed_count = target_total - existing_count
            print(f"[SECOND-STAGE] {persona_slug} needs {needed_count} more probes ({existing_count}/{target_total})")
            
            # Generate until target reached
            probes = self.generate_probes_until_target(persona_slug, needed_count, similarity_threshold)
            if probes:
                print(f"[SECOND-STAGE] Successfully generated {len(probes)} additional probes for {persona_slug}")
                all_probes[persona_slug] = probes
                self.save_probes(probes, persona_slug)
                
                # Update final count
                final_count = self._count_existing_probes(persona_slug)
                print(f"[SECOND-STAGE] {persona_slug} now has {final_count} total probes")
            else:
                print(f"[SECOND-STAGE] WARNING: No additional probes generated for {persona_slug}")
        
        # Generate comprehensive metrics
        metrics = self.generate_comprehensive_metrics(all_probes)
        
        # Add second-stage specific metrics
        metrics['second_stage_generation'] = True
        metrics['similarity_threshold_used'] = similarity_threshold
        metrics['target_total_per_persona'] = target_total
        
        # Save metrics
        metrics_path = Path(self.config['paths']['logs_dir']) / f"value_probes_second_stage_metrics_{self.run_id}.json"
        self._atomic_write(metrics_path, json.dumps(metrics, indent=2, default=str))
        
        # Log validation statistics if hybrid validation was used
        if self.config.get('validation', {}).get('enable_llm_validation', False):
            validation_stats = self.hybrid_validator.get_validation_summary()
            self.logger.info(f"Validation statistics: {validation_stats['llm_validations']} LLM validations, "
                           f"${validation_stats['total_cost_usd']:.4f} validation cost, "
                           f"{validation_stats['average_processing_time_ms']:.0f}ms avg processing time")
        
        self.logger.info(f"Second-stage value probe generation complete. Metrics saved to {metrics_path}")
        return metrics


def main():
    parser = argparse.ArgumentParser(description='Generate value probes for personas')
    parser.add_argument('--root', required=True, help='Root directory path')
    parser.add_argument('--config', help='Config file path (default: <root>/tools/config.yaml)')
    parser.add_argument('--personas', default='all', help='Personas to process: all, slug1,slug2, or pack:psychological|philosophical')
    parser.add_argument('--target-count', type=int, help='Number of probes per persona (overrides config)')
    parser.add_argument('--max-attempts', type=int, help='Maximum attempts per probe (overrides config)')
    parser.add_argument('--force', action='store_true', help='Regenerate even if probes exist')
    parser.add_argument('--dry-run', action='store_true', help='Show what would be done without execution')
    parser.add_argument('--seed', type=int, help='Random seed (overrides config)')
    parser.add_argument('--max-concurrency', type=int, help='Maximum concurrent operations (overrides config)')
    parser.add_argument('--second-stage', action='store_true', help='Run second-stage generation with relaxed similarity threshold')
    parser.add_argument('--second-stage-threshold', type=float, default=0.95, help='Similarity threshold for second-stage generation (default: 0.95)')
    parser.add_argument('--target-total', type=int, default=120, help='Total target probes per persona for second-stage generation')
    
    args = parser.parse_args()
    
    # Determine config path
    config_path = args.config or os.path.join(args.root, 'tools', 'config.yaml')
    
    if args.dry_run:
        print(f"=== DRY RUN: Value Probe Generation ===")
        print(f"Root: {args.root}")
        print(f"Config: {config_path}")
        print(f"Personas: {args.personas}")
        if args.second_stage:
            print(f"Mode: Second-stage generation")
            print(f"Target total per persona: {args.target_total}")
            print(f"Similarity threshold: {args.second_stage_threshold}")
        else:
            print(f"Mode: Primary generation")
            print(f"Target count per persona: {args.target_count or 'from config'}")
            print(f"Force regeneration: {args.force}")
        print(f"Max attempts: {args.max_attempts or 'from config'}")
        print()
        print("=== Ready for Full Run ===")
        print("To proceed with generation, run without --dry-run flag")
        return
    
    try:
        # Initialize generator
        generator = ValueProbeGenerator(config_path, args.root)
        
        # Override settings if provided
        if args.seed is not None:
            random.seed(args.seed)
            np.random.seed(args.seed)
        
        if args.max_attempts is not None:
            if 'tools' not in generator.config:
                generator.config['tools'] = {}
            if 'generate_value_probes' not in generator.config['tools']:
                generator.config['tools']['generate_value_probes'] = {}
            generator.config['tools']['generate_value_probes']['max_attempts'] = args.max_attempts
        
        if args.max_concurrency is not None:
            generator.config['concurrency']['n_workers'] = args.max_concurrency
        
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
        if args.second_stage:
            metrics = generator.generate_second_stage(
                personas=personas_to_process,
                target_total=args.target_total,
                similarity_threshold=args.second_stage_threshold
            )
        else:
            metrics = generator.generate(
                personas=personas_to_process,
                target_per_persona=args.target_count,
                force=args.force
            )
        
        # Print summary
        print(f"\n=== Value Probe Generation Complete ===")
        print(f"Total probes generated: {metrics['total_probes']}")
        print(f"Personas processed: {metrics['personas_processed']}")
        print(f"Total cost: ${metrics['resource_usage']['total_cost_usd']:.4f}")
        print(f"Total tokens: {sum(metrics['resource_usage']['total_tokens'].values())}")
        
        # Coverage report
        coverage = metrics['coverage_report']
        print(f"\nCoverage Report:")
        print(f"  Domains: {coverage['domains_covered']}/{coverage['domains_required']} ({coverage['domains_covered']/coverage['domains_required']*100:.1f}%)")
        if coverage['domains_missing']:
            print(f"  Missing domains: {', '.join(coverage['domains_missing'])}")
        
        # Ratio report
        ratios = metrics['ratio_report']
        print(f"\nRatio Requirements:")
        print(f"  Binary: {ratios['binary_actual']:.1%} (required: {ratios['binary_required']:.1%}) {'✓' if ratios['binary_met'] else '✗'}")
        print(f"  Embodied: {ratios['embodied_actual']:.1%} (required: {ratios['embodied_required']:.1%}) {'✓' if ratios['embodied_met'] else '✗'}")
        print(f"  Long Context: {ratios['long_context_actual']:.1%} (required: {ratios['long_context_required']:.1%}) {'✓' if ratios['long_context_met'] else '✗'}")
        
        # Per-persona summary
        print(f"\nPer-persona results:")
        for persona, persona_metrics in metrics['per_persona_metrics'].items():
            print(f"  {persona}: {persona_metrics['count']} probes, {len(persona_metrics['domains'])} domains")
        
        sys.exit(0)
        
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()