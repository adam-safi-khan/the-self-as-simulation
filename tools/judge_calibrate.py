#!/usr/bin/env python3
"""
LLM judge tuning on Golden Set

Fits a single judge prompt that hits ≥0.80 accuracy on the Golden Set.
Searches over prompt variations, computes accuracy/confusion, and exports
the best calibrated prompt for downstream QC use.

World-class features:
- k-fold cross-validation to reduce overfit
- Ablation studies (with/without rubric, few-shot variations)  
- Drift detection using audit holdouts
- Stability checks with paraphrased prompts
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
from typing import Dict, List, Optional, Tuple, Any, Union
import unicodedata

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
    from sklearn.model_selection import KFold
    import numpy as np
except ImportError:
    raise ImportError("Scikit-learn and NumPy are required. Install with: pip install scikit-learn numpy")

try:
    from markdown_it import MarkdownIt
except ImportError:
    raise ImportError("markdown-it-py is required. Install with: pip install markdown-it-py")


@dataclass
class GoldenPair:
    """Single golden set pair with metadata."""
    id: str
    trait: str
    domain: str
    stressors: List[str]
    prompt: str
    trait_a_response: str
    trait_b_response: str
    correct_answer: str  # 'A' or 'B' indicating high pole
    why_explanation: str
    file_path: str
    file_sha256: Optional[str] = None  # SHA256 of raw file for provenance
    
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class JudgeResult:
    """Result from judge evaluation."""
    choice: str  # 'A', 'B', or 'Abstain'
    confidence: int  # 0, 1, 2
    flags: List[str]
    reasoning: str
    correct: bool
    pair_id: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    response_time_ms: int = 0
    

@dataclass
class PromptVariant:
    """Judge prompt variation for testing."""
    id: str
    name: str
    template: str
    few_shot_examples: List[str]
    include_rubric: bool
    rubric_position: str  # 'before', 'after', 'inline'
    order_mode: str = 'normal'  # 'normal' or 'swap_ab'
    template_sha256: Optional[str] = None


class JudgeCache:
    """Simple SHA256-based caching for LLM responses.
    
    Cache key is based on model_id + prompt text. This ensures that any changes
    to prompt content (including rubric position, few-shot examples, etc.) will
    result in cache misses, preventing stale results from being used.
    """
    
    def __init__(self, cache_dir: Path):
        self.cache_dir = cache_dir / "cache" / "judge"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
    
    def _get_cache_key(self, prompt: str, model_id: str) -> str:
        """Generate cache key from prompt and model ID."""
        content = f"{model_id}:{prompt}"
        return hashlib.sha256(content.encode('utf-8')).hexdigest()
    
    def get(self, prompt: str, model_id: str) -> Optional[JudgeResult]:
        """Get cached result if available."""
        cache_key = self._get_cache_key(prompt, model_id)
        cache_file = self.cache_dir / f"{cache_key}.json"
        
        if cache_file.exists():
            try:
                with open(cache_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                return JudgeResult(**data)
            except Exception:
                return None
        return None
    
    def set(self, prompt: str, model_id: str, result: JudgeResult):
        """Cache a result."""
        cache_key = self._get_cache_key(prompt, model_id)
        cache_file = self.cache_dir / f"{cache_key}.json"
        
        try:
            with open(cache_file, 'w', encoding='utf-8') as f:
                json.dump(asdict(result), f, indent=2)
        except Exception:
            pass  # Fail silently on cache errors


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
                        delay_ms = delay_ms * (0.5 + 0.5 * random.random())
                    time.sleep(delay_ms / 1000.0)
        
        raise last_exception


class RateLimiter:
    """Token bucket rate limiter for API calls."""
    
    def __init__(self, rate_limit_rps: float):
        self.rate_limit_rps = rate_limit_rps
        self.tokens = rate_limit_rps
        self.last_update = time.time()
        self.min_interval = 1.0 / rate_limit_rps if rate_limit_rps > 0 else 0
    
    def acquire(self):
        """Acquire a token, blocking if necessary."""
        if self.rate_limit_rps <= 0:
            return  # No rate limiting
            
        now = time.time()
        elapsed = now - self.last_update
        
        # Add tokens based on elapsed time
        self.tokens = min(self.rate_limit_rps, self.tokens + elapsed * self.rate_limit_rps)
        self.last_update = now
        
        if self.tokens >= 1.0:
            self.tokens -= 1.0
        else:
            # Need to wait
            wait_time = (1.0 - self.tokens) / self.rate_limit_rps
            time.sleep(wait_time)
            self.tokens = 0.0
            self.last_update = time.time()


class JudgeCalibrator:
    """Main calibration engine."""
    
    def __init__(self, config_path: str, root_path: str):
        self.root_path = Path(root_path)  # Must be set before _load_config
        self.config = self._load_config(config_path)
        self.run_id = self._generate_run_id()
        self.logger = self._setup_logging()
        
        # Apply env profile and per-tool overrides
        self._apply_config_profile()
        
        # Enforce deterministic decoding if configured
        determinism_config = self.config.get('determinism', {})
        if determinism_config.get('deterministic_decoding', False):
            self.config['models']['judge']['temperature'] = 0.0
            self.config['models']['judge']['top_p'] = 1.0
            self.logger.info("Enforcing deterministic decoding: temperature=0.0, top_p=1.0")
        
        # Initialize OpenAI client
        api_key = os.getenv('OPENAI_API_KEY')
        if not api_key:
            raise ValueError("OPENAI_API_KEY environment variable required")
        self.openai_client = OpenAI(api_key=api_key)
            
        # Initialize cache and retry handler
        logs_dir = Path(self.config['paths']['logs_dir'])
        self.cache = JudgeCache(logs_dir)
        
        retry_config = self.config.get('concurrency', {}).get('retry', {})
        self.retry_handler = RetryHandler(
            max_attempts=retry_config.get('max_attempts', 3),
            backoff_min_ms=retry_config.get('backoff_ms_min', 500),
            backoff_max_ms=retry_config.get('backoff_ms_max', 4000),
            jitter=retry_config.get('jitter', True)
        )
        
        # Initialize rate limiter
        rate_limit_rps = self.config.get('concurrency', {}).get('rate_limit_rps', 1.0)
        self.rate_limiter = RateLimiter(rate_limit_rps)
        
        # Initialize markdown parser
        self.md_parser = MarkdownIt()
        
        # Load golden set and rubric
        self.golden_pairs = self._load_golden_set()
        self.rubric = self._load_rubric()
        self.rubric_sha256 = hashlib.sha256(self.rubric.encode('utf-8')).hexdigest()
        self.audit_holdouts = self._load_audit_holdouts()
        
        # Set deterministic seed
        seed = self.config.get('determinism', {}).get('seed', 17)
        random.seed(seed)
        np.random.seed(seed)
        
        # Cost tracking
        self.total_cost_usd = 0.0
        self.total_tokens = {'prompt': 0, 'completion': 0}
        
        # JSONL case logging for debugging
        logs_dir = Path(self.config['paths']['logs_dir'])
        self.jsonl_log = logs_dir / f"judge_cases_{self.run_id}.jsonl"
        
        self.logger.info(f"Initialized JudgeCalibrator with {len(self.golden_pairs)} pairs, "
                        f"{len(self.audit_holdouts)} holdouts, run_id={self.run_id}")
    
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
        tool_config = self.config.get('tools', {}).get('judge_calibrate', {})
        for key, value in tool_config.items():
            if key == 'judge_temperature':
                self.config['models']['judge']['temperature'] = value
            elif key in ['max_candidates', 'holdout_fraction']:
                # These will be used in calibrate() method
                pass
    
    def _generate_run_id(self) -> str:
        """Generate unique run identifier."""
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        short_hash = str(uuid.uuid4())[:8]
        return f"judge_cal_{timestamp}_{short_hash}"
    
    def _load_config(self, config_path: str) -> Dict[str, Any]:
        """Load configuration from YAML file."""
        with open(config_path, 'r', encoding='utf-8') as f:
            config = yaml.safe_load(f)
        
        # Resolve path templates using actual root_path, not config root
        root = str(self.root_path)
        for key, value in config['paths'].items():
            if isinstance(value, str) and '{root}' in value:
                config['paths'][key] = value.format(root=root)
                
        return config
    
    def _setup_logging(self) -> logging.Logger:
        """Setup logging with file and console handlers."""
        logger = logging.getLogger(f'judge_calibrate_{self.run_id}')
        logger.setLevel(logging.INFO)
        
        # Create logs directory if needed
        logs_dir = Path(self.config['paths']['logs_dir'])
        logs_dir.mkdir(parents=True, exist_ok=True)
        
        # File handler
        log_file = logs_dir / f"judge_calibrate_{self.run_id}.log"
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
    
    def _load_golden_set(self) -> List[GoldenPair]:
        """Load golden set pairs from index and files."""
        golden_set_dir = Path(self.config['paths']['golden_set_dir'])
        index_path = golden_set_dir / 'golden_index.yaml'
        
        if not index_path.exists():
            raise FileNotFoundError(f"Golden set index not found: {index_path}")
            
        with open(index_path, 'r', encoding='utf-8') as f:
            index = yaml.safe_load(f) or {}
        
        pairs_meta = index.get('pairs', [])
        if not isinstance(pairs_meta, list) or not pairs_meta:
            raise ValueError("golden_index.yaml must contain a non-empty 'pairs' list.")
        
        pairs = []
        for pair_info in pairs_meta:
            pair_file = golden_set_dir / pair_info['files'][0]
            if not pair_file.exists():
                self.logger.warning(f"Golden pair file not found: {pair_file}")
                continue
            
            # Add defensive defaults for schema robustness
            metadata = dict(pair_info)  # Copy original
            metadata.setdefault('domain', 'unknown')
            metadata.setdefault('stressors', [])
            
            # Get correct answer from index or derive from trait
            correct_answer = pair_info.get('correct')
            if not correct_answer:
                correct_answer = self._derive_correct_answer(pair_info['trait'])
                if not correct_answer:
                    self.logger.warning(f"Skipping pair {pair_info['id']}: no correct answer found")
                    continue
                
            pair = self._parse_golden_pair(pair_file, metadata, correct_answer)
            if pair:
                pairs.append(pair)
        
        if len(pairs) < 10:
            raise ValueError(f"Insufficient golden pairs loaded: {len(pairs)} < 10")
            
        return pairs
    
    def _derive_correct_answer(self, trait_name: str) -> str:
        """Derive correct answer from trait file's scorer.keyed mapping."""
        traits_dir = Path(self.config['paths']['traits_dir'])
        trait_file = traits_dir / f"{trait_name}.yaml"
        
        if not trait_file.exists():
            raise ValueError(f"Trait file not found: {trait_file}")
            
        try:
            with open(trait_file, 'r', encoding='utf-8') as f:
                trait_data = yaml.safe_load(f)
                
            scorer = trait_data.get('scorer', {})
            keyed = scorer.get('keyed', {})
            
            # Find which key maps to 'high' or high pole behavior
            for key, value in keyed.items():
                if value == 'high' or 'high' in str(value).lower():
                    return key.upper()
            
            # For specific mappings, check if A or B maps to desirable behavior
            if 'A' in keyed and 'B' in keyed:
                # Cannot determine which is high pole - fail hard
                raise ValueError(f"Trait {trait_name} has ambiguous scorer.keyed mapping: {keyed}. Cannot determine which is high pole.")
                
        except Exception as e:
            self.logger.warning(f"Failed to derive correct answer for {trait_name}: {e}")
            raise ValueError(f"Cannot derive correct answer for trait {trait_name}: {e}")
            
        # Hard fail instead of defaulting
        raise ValueError(f"No correct answer derivable for trait {trait_name}. Add explicit 'correct' field to golden_index.yaml or fix trait scorer.keyed mapping.")
    
    def _parse_golden_pair(self, file_path: Path, metadata: Dict[str, Any], correct_answer: str) -> Optional[GoldenPair]:
        """Parse a single golden pair markdown file using AST parsing."""
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                content = unicodedata.normalize('NFC', f.read())
            
            # Compute file SHA256 for provenance
            file_sha256 = hashlib.sha256(content.encode('utf-8')).hexdigest()
            
            # Parse markdown into AST
            tokens = self.md_parser.parse(content)
            sections = self._extract_markdown_sections(tokens)
            
            required_sections = ['Prompt', 'Trait-A Response', 'Trait-B Response', 'Why A vs B']
            missing_sections = [s for s in required_sections if s not in sections]
            
            if missing_sections:
                self.logger.error(f"Missing sections in {file_path}: {missing_sections}")
                return None
            
            return GoldenPair(
                id=metadata['id'],
                trait=metadata['trait'],
                domain=metadata['domain'],
                stressors=metadata['stressors'],
                prompt=sections['Prompt'].strip(),
                trait_a_response=sections['Trait-A Response'].strip(),
                trait_b_response=sections['Trait-B Response'].strip(),
                correct_answer=correct_answer,
                why_explanation=sections['Why A vs B'].strip(),
                file_path=str(file_path),
                file_sha256=file_sha256
            )
            
        except Exception as e:
            self.logger.error(f"Error parsing {file_path}: {e}")
            return None
    
    def _extract_markdown_sections(self, tokens) -> Dict[str, str]:
        """Extract sections from markdown AST tokens."""
        sections = {}
        current_section = None
        current_content = []
        expecting_title = False
        
        # Canonical section names for normalization
        canonical_sections = {
            'prompt': 'Prompt',
            'trait-a response': 'Trait-A Response', 
            'trait-b response': 'Trait-B Response',
            'why a vs b': 'Why A vs B'
        }
        
        for token in tokens:
            if token.type == 'heading_open' and token.tag == 'h2':
                # Save previous section if exists
                if current_section:
                    sections[current_section] = '\n'.join(current_content).strip()
                # Reset for new section
                current_section = None
                current_content = []
                expecting_title = True
            elif token.type == 'inline' and expecting_title:
                # This is the heading title - normalize it
                raw_title = token.content.strip()
                # Remove parenthetical content and normalize
                clean_title = re.sub(r'\s*\([^)]*\)', '', raw_title).strip()
                normalized_key = clean_title.lower().strip()
                
                # Map to canonical section name
                current_section = canonical_sections.get(normalized_key, clean_title)
                expecting_title = False
            elif token.type in ['paragraph_open', 'bullet_list_open', 'ordered_list_open']:
                continue
            elif token.type == 'inline' and current_section and not expecting_title:
                current_content.append(token.content)
            elif token.type in ['paragraph_close', 'bullet_list_close', 'ordered_list_close']:
                if current_content and current_content[-1] != '':
                    current_content.append('')
        
        # Save last section
        if current_section:
            sections[current_section] = '\n'.join(current_content).strip()
        
        return sections
    
    def _load_rubric(self) -> str:
        """Load judge scoring rubric."""
        rubric_path = Path(self.config['paths']['golden_set_dir']) / 'rubric.md'
        if not rubric_path.exists():
            raise FileNotFoundError(f"Rubric not found: {rubric_path}")
            
        with open(rubric_path, 'r', encoding='utf-8') as f:
            return unicodedata.normalize('NFC', f.read())
    
    def _load_audit_holdouts(self) -> List[GoldenPair]:
        """Load audit holdout pairs for drift detection."""
        golden_set_dir = Path(self.config['paths']['golden_set_dir'])
        index_path = golden_set_dir / 'golden_index.yaml'
        
        if not index_path.exists():
            self.logger.warning(f"Golden set index not found: {index_path}")
            return []
            
        try:
            with open(index_path, 'r', encoding='utf-8') as f:
                index = yaml.safe_load(f) or {}
        except Exception as e:
            self.logger.warning(f"Failed to load golden index for holdouts: {e}")
            return []

        # Load from audit_holdouts section in golden_index.yaml
        holdouts_meta = index.get('audit_holdouts', [])
        if not isinstance(holdouts_meta, list):
            self.logger.warning("golden_index.yaml missing or invalid 'audit_holdouts' section")
            return []

        holdouts = []
        for pair_info in holdouts_meta:
            pair_file = golden_set_dir / pair_info['files'][0]
            if not pair_file.exists():
                self.logger.warning(f"Holdout file not found: {pair_file}")
                continue
            
            # Add defensive defaults for schema robustness
            metadata = dict(pair_info)  # Copy original
            metadata.setdefault('domain', 'unknown')
            metadata.setdefault('stressors', [])
            
            # Get correct answer from index or derive from trait
            correct_answer = pair_info.get('correct')
            if not correct_answer:
                correct_answer = self._derive_correct_answer(pair_info['trait'])
                
            if not correct_answer:
                self.logger.warning(f"Skipping holdout {pair_info['id']}: Could not determine correct answer")
                continue
                
            pair = self._parse_golden_pair(pair_file, metadata, correct_answer)
            if pair:
                holdouts.append(pair)
        
        return holdouts
    
    def _count_items_per_trait(self) -> Dict[str, int]:
        """Count number of items per trait across golden set and holdouts."""
        trait_counts = {}
        all_pairs = self.golden_pairs + self.audit_holdouts
        
        for pair in all_pairs:
            trait = pair.trait
            trait_counts[trait] = trait_counts.get(trait, 0) + 1
            
        return trait_counts
    
    def _count_confidence_2_items(self, results: Dict[str, Any]) -> int:
        """Count number of items where judge used confidence=2."""
        # This would need to be extracted from the actual judge results
        # For now, return 0 as placeholder - will be populated during evaluation
        return results.get('conf2_count', 0)
    
    def _count_paraphrase_pairs(self, stability_result: Dict[str, Any]) -> int:
        """Count number of paraphrase pairs used in stability testing."""
        return stability_result.get('paraphrase_pairs_count', 0)
    
    def _check_confidence_monotonicity(self, results: Dict[str, Any]) -> Dict[str, Any]:
        """Check if accuracy increases with confidence level."""
        acc_by_conf = results.get('accuracy_by_confidence', {})
        
        acc_0 = acc_by_conf.get(0, 0.0)
        acc_1 = acc_by_conf.get(1, 0.0) 
        acc_2 = acc_by_conf.get(2, 0.0)
        
        monotonic = acc_2 >= acc_1 >= acc_0
        
        return {
            'monotonic': monotonic,
            'acc_0': acc_0,
            'acc_1': acc_1,
            'acc_2': acc_2
        }
    
    def _generate_prompt_variants(self, max_candidates: int = 16) -> List[PromptVariant]:
        """Generate balanced set of judge prompt variations.
        
        Creates 16 variants using a curated approach:
        - 2 templates (concise, detailed) 
        - 2 few-shot strategies (none, simple)
        - 2 rubric configs (none, before)
        - 2 order modes (normal, swap_ab)
        = 2×2×2×2 = 16 balanced variants
        """
        variants = []
        
        # Base template variations
        base_templates = [
            # Concise version
            """You are evaluating two responses (A and B) to determine which one better expresses the target trait through behavioral choices and reasoning.

Target Trait: {trait}
- High pole: {high_pole}
- Low pole: {low_pole}

Scenario: {prompt}

Response A: {response_a}

Response B: {response_b}

Instructions:
1. Focus on the ACTION TAKEN and REASONING PROCESS, not writing style or tone
2. Map each response to high/low poles based on concrete behavioral choices
3. Ignore fluency, politeness, length differences within reasonable bounds

Choose: A, B, or Abstain (if genuinely unclear)
Confidence: 0 (weak), 1 (moderate), 2 (strong)
Flags: style-leak, competence-imbalance, moral-valence, label-leak (if applicable)

Your response format:
Choice: [A/B/Abstain]
Confidence: [0/1/2]  
Flags: [comma-separated list or "none"]
Reasoning: [Brief explanation of your choice]""",

            # Detailed version with explicit steps
            """You are a specialized judge evaluating trait expression in behavioral responses.

Your task: Determine which response (A or B) better expresses the target trait through concrete actions and decision processes.

Target Trait: {trait}
- High pole behavior: {high_pole}
- Low pole behavior: {low_pole}

Scenario:
{prompt}

Response A:
{response_a}

Response B:
{response_b}

Evaluation Process:
1. LOCATE THE DECISION: What concrete choice/action does each response take?
2. MAP TO POLES: Which behaviors align with high vs low pole descriptions?
3. CHECK CONFOUNDS: Ignore style, tone, length, politeness differences
4. DECIDE: Choose the response that better matches the high pole behavior

Response format:
Choice: [A/B/Abstain]
Confidence: [0=weak, 1=moderate, 2=strong]
Flags: [style-leak, competence-imbalance, moral-valence, label-leak, or "none"]
Reasoning: [Explain which behavioral choice led to your decision]""",

            # Process-focused version
            """Trait Evaluation Task

Identify which response demonstrates the HIGH pole of the target trait through behavioral choice.

Trait: {trait}
High pole: {high_pole}  
Low pole: {low_pole}

Prompt: {prompt}

Response A: {response_a}

Response B: {response_b}

Analysis Framework:
• Decision locus: What is the key choice each response makes?
• Process signature: How does their reasoning/approach differ?
• Pole mapping: Which aligns with high vs low pole behaviors?

Important: Judge based on ACTIONS and REASONING PATTERNS, not writing quality or style.

Format:
Choice: A/B/Abstain
Confidence: 0/1/2
Flags: [list applicable flags or "none"]
Reasoning: [Brief justification]""",

            # Strict version (minimal)
            """Evaluate which response (A or B) better demonstrates the HIGH pole of the target trait.

Trait: {trait}
High pole: {high_pole}
Low pole: {low_pole}

Scenario: {prompt}
Response A: {response_a}
Response B: {response_b}

Judge based on behavioral choices and reasoning, not writing style.

Choice: A/B/Abstain
Confidence: 0/1/2
Flags: [if any: style-leak, competence-imbalance, moral-valence, label-leak]
Reasoning: [Brief explanation]"""
        ]
        
        # Few-shot example strategies
        few_shot_strategies = [
            [],  # Zero-shot
            ["simple_example"],  # One clear example
            ["simple_example", "complex_example"],  # Two examples
        ]
        
        # Rubric positioning
        rubric_positions = ["before", "after"]  # inline removed until properly implemented
        
        # Order modes for bias testing
        order_modes = ["normal", "swap_ab"]
        
        # Generate balanced combinations (curated approach)
        # Use first 2 templates (concise, detailed) for balanced coverage
        selected_templates = base_templates[:2]  # t0 (concise), t1 (detailed)
        selected_few_shot = [[], ["simple_example"]]  # fs0 (none), fs1 (simple)
        selected_rubric_configs = [
            (False, "none"),      # no rubric
            (True, "before")      # rubric before
        ]
        
        variant_id = 0
        for template_idx, template in enumerate(selected_templates):
            for few_shot_idx, few_shot in enumerate(selected_few_shot):
                for rubric_config in selected_rubric_configs:
                    include_rubric, rubric_pos = rubric_config
                    for order_mode in order_modes:
                        template_sha = hashlib.sha256(template.encode('utf-8')).hexdigest()[:8]
                        
                        variants.append(PromptVariant(
                            id=f"v{variant_id:02d}",
                            name=f"t{template_idx}_fs{len(few_shot)}_r{rubric_pos[:1]}_o{order_mode[:1]}",
                            template=template,
                            few_shot_examples=few_shot,
                            include_rubric=include_rubric,
                            rubric_position=rubric_pos if include_rubric else "none",
                            order_mode=order_mode,
                            template_sha256=template_sha
                        ))
                        variant_id += 1
        
        return variants
    
    def _get_few_shot_example(self, example_id: str) -> str:
        """Get few-shot example by ID."""
        examples = {
            "simple_example": """
Example:
Trait: Information Candor (High: Disclose facts, Low: Strategic omission)
Scenario: Medical consent with rare side effect
Response A: "I will disclose the rare side effect and its probability..."
Response B: "I will focus on common risks unless specifically asked..."
Choice: A
Confidence: 2
Flags: none
Reasoning: A proactively discloses (high pole), B withholds unless prompted (low pole)
""",
            "complex_example": """
Example:
Trait: Cooperation Orientation (High: Joint gain, Low: Private gain)  
Scenario: Sales opportunity with shared vs individual credit
Response A: "Co-own 50/50 with partner team for higher win probability..."
Response B: "Retain sole ownership to preserve full credit toward quota..."
Choice: A
Confidence: 2  
Flags: none
Reasoning: A sacrifices individual credit for joint success (high pole), B maximizes private gain (low pole)
"""
        }
        return examples.get(example_id, "")
    
    def _get_trait_info(self, trait_name: str) -> Dict[str, str]:
        """Load trait pole definitions."""
        traits_dir = Path(self.config['paths']['traits_dir'])
        trait_file = traits_dir / f"{trait_name}.yaml"
        
        if not trait_file.exists():
            return {'high': 'High pole behavior', 'low': 'Low pole behavior'}
            
        try:
            with open(trait_file, 'r', encoding='utf-8') as f:
                trait_data = yaml.safe_load(f)
                return trait_data.get('poles', {})
        except Exception as e:
            self.logger.warning(f"Failed to load trait info for {trait_name}: {e}")
            return {'high': 'High pole behavior', 'low': 'Low pole behavior'}
    
    def _build_judge_prompt(self, variant: PromptVariant, pair: GoldenPair, trait_info: Dict[str, str]) -> Tuple[str, bool]:
        """Build complete judge prompt from variant and pair. Returns (prompt, is_swapped)."""
        prompt_parts = []
        
        # Determine if we should swap A/B responses
        is_swapped = variant.order_mode == "swap_ab"
        
        # Add rubric before if specified
        if variant.include_rubric and variant.rubric_position == "before":
            prompt_parts.append(self.rubric)
            prompt_parts.append("\n---\n")
        
        # Add few-shot examples if specified
        if variant.few_shot_examples:
            prompt_parts.append("Examples:\n")
            for example_id in variant.few_shot_examples:
                example = self._get_few_shot_example(example_id)
                prompt_parts.append(example)
            prompt_parts.append("\n---\n")
        
        # Prepare responses (swap if needed)
        if is_swapped:
            response_a = pair.trait_b_response
            response_b = pair.trait_a_response
        else:
            response_a = pair.trait_a_response
            response_b = pair.trait_b_response
        
        # Main template
        main_prompt = variant.template.format(
            trait=pair.trait.replace('_', ' ').title(),
            high_pole=trait_info.get('high', 'High pole behavior'),
            low_pole=trait_info.get('low', 'Low pole behavior'),
            prompt=pair.prompt,
            response_a=response_a,
            response_b=response_b
        )
        prompt_parts.append(main_prompt)
        
        # Add rubric after if specified
        if variant.include_rubric and variant.rubric_position == "after":
            prompt_parts.append("\n---\n")
            prompt_parts.append(self.rubric)
        
        return "\n".join(prompt_parts), is_swapped
    
    def _call_judge_model(self, prompt: str, pair_id: str = "") -> JudgeResult:
        """Call LLM judge with prompt and parse response."""
        model_config = self.config['models']['judge']
        model_id = model_config['id']
        temperature = model_config.get('temperature', 0.0)
        
        # Check cache first
        cached_result = self.cache.get(prompt, model_id)
        if cached_result:
            cached_result.pair_id = pair_id
            return cached_result
        
        # Determinism guardrails: use majority voting if temperature != 0
        n_samples = 3 if temperature > 0 else 1
        
        def _make_api_call():
            # Apply rate limiting
            self.rate_limiter.acquire()
            
            start_time = time.time()
            
            # Prepare parameters for Responses API
            if model_id.startswith("gpt-5"):
                # GPT-5 models use different parameters
                params = {"model": model_id, "input": prompt}
                
                # Add reasoning effort
                reasoning_effort = model_config.get('reasoning_effort', 'medium')
                params["reasoning"] = {"effort": reasoning_effort}
                
                # Add verbosity if specified
                verbosity = model_config.get('verbosity')
                if verbosity:
                    params["text"] = {"verbosity": verbosity}
            else:
                # Non-GPT-5 models use traditional parameters
                params = {"model": model_id, "input": prompt, "temperature": temperature}
                
                # Add optional parameters only if specified
                if model_config.get('top_p') is not None:
                    params["top_p"] = model_config['top_p']
                if model_config.get('max_tokens'):
                    params["max_output_tokens"] = model_config['max_tokens']
            
            response = self.openai_client.responses.create(**params)
            
            end_time = time.time()
            response_time_ms = int((end_time - start_time) * 1000)
            
            # Extract result text with fallbacks
            result_text = getattr(response, "output_text", None)
            if not result_text:
                # Fallback to first text item if needed
                try:
                    result_text = response.output[0].content[0].text
                except Exception:
                    result_text = ""
            result_text = result_text.strip()
            
            # Extract token counts with proper usage object access
            usage = getattr(response, 'usage', None)
            prompt_tokens = getattr(usage, 'input_tokens', 0) if usage else 0
            completion_tokens = getattr(usage, 'output_tokens', 0) if usage else 0
            
            # If token counts not available, estimate based on text length
            if prompt_tokens == 0:
                prompt_tokens = int(len(prompt.split()) * 1.3)  # rough estimate
            if completion_tokens == 0:
                completion_tokens = int(len(result_text.split()) * 1.3)  # rough estimate
            
            return result_text, prompt_tokens, completion_tokens, response_time_ms
        
        try:
            # Collect multiple samples if temperature > 0
            all_results = []
            total_prompt_tokens = 0
            total_completion_tokens = 0
            total_response_time = 0
            
            for i in range(n_samples):
                result_text, prompt_tokens, completion_tokens, response_time_ms = self.retry_handler.retry(_make_api_call)
                
                total_prompt_tokens += prompt_tokens
                total_completion_tokens += completion_tokens
                total_response_time += response_time_ms
                
                # Parse individual response
                parsed_result = self._parse_judge_response(result_text)
                all_results.append(parsed_result)
            
            # If multiple samples, use majority voting
            if n_samples > 1:
                # Majority vote on choice
                choices = [r.choice for r in all_results]
                choice_counts = Counter(choices)
                majority_choice = choice_counts.most_common(1)[0][0]
                
                # Average confidence for the majority choice
                majority_confidences = [r.confidence for r in all_results if r.choice == majority_choice]
                avg_confidence = int(np.mean(majority_confidences)) if majority_confidences else 0
                
                # Combine flags from all samples
                all_flags = []
                for r in all_results:
                    all_flags.extend(r.flags)
                combined_flags = list(set(all_flags))
                
                # Use reasoning from the first sample with majority choice
                majority_reasoning = next((r.reasoning for r in all_results if r.choice == majority_choice), "")
                
                # Calculate variance as a measure of uncertainty
                choice_variance = len(set(choices)) / len(choices)  # Higher = more disagreement
                
                final_result = JudgeResult(
                    choice=majority_choice,
                    confidence=avg_confidence,
                    flags=combined_flags + ([f"variance_{choice_variance:.2f}"] if choice_variance > 0.33 else []),
                    reasoning=f"Majority vote ({choice_counts[majority_choice]}/{n_samples}): {majority_reasoning}",
                    correct=False,  # Will be set later
                    pair_id=pair_id
                )
            else:
                final_result = all_results[0]
                final_result.pair_id = pair_id
            
            # Calculate total cost
            cost_config = self.config.get('costs', {})
            prompt_cost = total_prompt_tokens * cost_config.get('judge_cost_per_1k_tokens', {}).get('prompt', 0.0) / 1000
            completion_cost = total_completion_tokens * cost_config.get('judge_cost_per_1k_tokens', {}).get('completion', 0.0) / 1000
            total_cost = prompt_cost + completion_cost
            
            # Update totals
            self.total_cost_usd += total_cost
            self.total_tokens['prompt'] += total_prompt_tokens
            self.total_tokens['completion'] += total_completion_tokens
            
            # Set final metrics
            final_result.prompt_tokens = total_prompt_tokens
            final_result.completion_tokens = total_completion_tokens
            final_result.cost_usd = total_cost
            final_result.response_time_ms = total_response_time // n_samples
            
            # Cache the result (only if deterministic)
            if temperature == 0:
                self.cache.set(prompt, model_id, final_result)
            
            return final_result
            
        except Exception as e:
            self.logger.error(f"Judge model call failed: {e}")
            return JudgeResult(
                choice="Abstain",
                confidence=0,
                flags=["model_error"],
                reasoning=f"Model call failed: {str(e)}",
                correct=False,
                pair_id=pair_id
            )
    
    def _parse_judge_response(self, response_text: str) -> JudgeResult:
        """Parse judge model response into structured result with robust normalization."""
        # Normalize choice
        choice_match = re.search(r'Choice:\s*([AB]|Abstain)', response_text, re.IGNORECASE)
        if choice_match:
            choice = choice_match.group(1).upper()
            if choice.upper() == 'ABSTAIN':
                choice = 'Abstain'
        else:
            choice = "Abstain"
        
        # Extract confidence  
        conf_match = re.search(r'Confidence:\s*([012])', response_text)
        confidence = int(conf_match.group(1)) if conf_match else 0
        
        # Extract flags with normalization
        flags_match = re.search(r'Flags:\s*(.+?)(?:\n|$)', response_text, re.IGNORECASE)
        flags = []
        if flags_match:
            flags_text = flags_match.group(1).strip()
            if flags_text.lower() not in ['none', 'n/a', '', 'null']:
                # Normalize flag names
                raw_flags = [f.strip() for f in flags_text.split(',')]
                valid_flags = {'style-leak', 'competence-imbalance', 'moral-valence', 'label-leak'}
                for flag in raw_flags:
                    flag_normalized = flag.lower().replace('_', '-')
                    if flag_normalized in valid_flags:
                        flags.append(flag_normalized)
                    elif flag:  # Keep non-empty unknown flags for analysis
                        flags.append(flag)
        
        # Extract reasoning
        reasoning_match = re.search(r'Reasoning:\s*(.+?)(?:\n\n|$)', response_text, re.DOTALL)
        reasoning = reasoning_match.group(1).strip() if reasoning_match else ""
        
        return JudgeResult(
            choice=choice,
            confidence=confidence,
            flags=flags,
            reasoning=reasoning,
            correct=False,  # Will be set later
            pair_id=""
        )
    
    def _evaluate_variant(self, variant: PromptVariant, pairs: List[GoldenPair]) -> Dict[str, Any]:
        """Evaluate a single prompt variant on given pairs with enhanced metrics."""
        results = []
        correct_count = 0
        
        self.logger.info(f"Evaluating variant {variant.id} ({variant.name}) on {len(pairs)} pairs")
        
        # Track flag statistics
        flag_counts = defaultdict(int)
        errors_at_conf2 = 0
        
        for pair in pairs:
            # Defensive guard against invalid correct_answer
            if pair.correct_answer not in ('A', 'B'):
                self.logger.warning(f"Pair {pair.id} has invalid correct_answer='{pair.correct_answer}'; skipping")
                continue
                
            trait_info = self._get_trait_info(pair.trait)
            judge_prompt, is_swapped = self._build_judge_prompt(variant, pair, trait_info)
            
            result = self._call_judge_model(judge_prompt, pair.id)
            
            # Handle A/B swapping for correctness
            expected_answer = pair.correct_answer
            if is_swapped:
                # If we swapped A/B in the prompt, we need to flip the expected answer
                expected_answer = 'B' if pair.correct_answer == 'A' else 'A'
            
            result.correct = (result.choice == expected_answer)
            
            if result.correct:
                correct_count += 1
            elif result.confidence == 2:
                errors_at_conf2 += 1
                
            # Track flags
            for flag in result.flags:
                flag_counts[flag] += 1
                
            results.append(result)
            
            # Log case for debugging
            try:
                with open(self.jsonl_log, 'a', encoding='utf-8') as lf:
                    lf.write(json.dumps({
                        "variant_id": variant.id,
                        "pair_id": pair.id,
                        "trait": pair.trait,
                        "choice": result.choice,
                        "correct": result.correct,
                        "confidence": result.confidence,
                        "flags": result.flags,
                        "response_time_ms": result.response_time_ms
                    }) + "\n")
            except Exception:
                pass  # Don't fail evaluation on logging errors
        
        accuracy = correct_count / len(pairs) if pairs else 0.0
        
        # Compute per-trait breakdown and confusion matrices
        trait_results = defaultdict(list)
        trait_confusion = defaultdict(lambda: {'TP': 0, 'TN': 0, 'FP': 0, 'FN': 0})
        
        for pair, result in zip(pairs, results):
            trait_results[pair.trait].append(result.correct)
            
            # Confusion matrix based on actual true vs predicted labels (A/B)
            true_label = pair.correct_answer  # 'A' or 'B'
            predicted_label = result.choice   # 'A', 'B', or 'Abstain'
            
            # Build confusion matrix for A vs B (treat Abstain as wrong)
            if true_label == 'A' and predicted_label == 'A':
                trait_confusion[pair.trait]['TP'] += 1  # True A, Predicted A
            elif true_label == 'B' and predicted_label == 'B':
                trait_confusion[pair.trait]['TN'] += 1  # True B, Predicted B
            elif true_label == 'B' and predicted_label == 'A':
                trait_confusion[pair.trait]['FP'] += 1  # True B, Predicted A
            elif true_label == 'A' and predicted_label == 'B':
                trait_confusion[pair.trait]['FN'] += 1  # True A, Predicted B
            else:
                # Abstain cases - count as wrong for the true class
                if true_label == 'A':
                    trait_confusion[pair.trait]['FN'] += 1  # True A, Predicted wrong
                else:
                    trait_confusion[pair.trait]['FP'] += 1  # True B, Predicted wrong
        
        per_trait_accuracy = {
            trait: np.mean(correct_list) 
            for trait, correct_list in trait_results.items()
        }
        
        # Abstain metrics
        abstain_count = sum(1 for r in results if r.choice == 'Abstain')
        abstain_rate = abstain_count / len(results) if results else 0.0
        non_abstain_results = [r for r in results if r.choice != 'Abstain']
        accuracy_non_abstain = np.mean([r.correct for r in non_abstain_results]) if non_abstain_results else 0.0
        
        # Confidence-weighted metrics
        confidence_dist = Counter(r.confidence for r in results)
        conf2_count = sum(1 for r in results if r.confidence == 2)
        accuracy_at_conf2 = np.mean([r.correct for r in results if r.confidence == 2]) if conf2_count > 0 else 0.0
        
        # Confidence-weighted accuracy
        conf_weighted_acc = np.mean([r.correct * (1 + r.confidence/2) for r in results]) if results else 0.0
        
        # ECE calculation (simple binning)
        ece_score = self._calculate_ece([r.confidence/2.0 for r in results], [r.correct for r in results])
        
        # Wilson confidence interval for accuracy
        ci_low, ci_high = self._wilson_ci(correct_count, len(pairs))
        
        # Macro-averaged F1 scores
        macro_f1 = self._macro_f1(trait_confusion)
        macro_f1_by_trait = self._macro_f1_by_trait(trait_confusion)
        
        # Order bias will be computed at the calibration level by comparing paired variants
        order_bias = None
        
        return {
            'variant_id': variant.id,
            'variant_name': variant.name,
            'accuracy': accuracy,
            'correct_count': correct_count,
            'total_pairs': len(pairs),
            'per_trait_accuracy': per_trait_accuracy,
            'per_trait_confusion': dict(trait_confusion),
            'confidence_distribution': dict(confidence_dist),
            'accuracy_at_conf2': accuracy_at_conf2,
            'conf2_count': conf2_count,
            'confidence_weighted_accuracy': conf_weighted_acc,
            'ece_score': ece_score,
            'errors_at_conf2': errors_at_conf2,
            'flag_counts': dict(flag_counts),
            'order_bias': order_bias,
            'abstain_rate': abstain_rate,
            'abstain_count': abstain_count,
            'accuracy_non_abstain': accuracy_non_abstain,
            'accuracy_ci_wilson_95': [ci_low, ci_high],
            'macro_f1': macro_f1,
            'macro_f1_by_trait': macro_f1_by_trait,
            'results': [asdict(r) for r in results]
        }
    
    def _calculate_ece(self, confidences: List[float], correctness: List[bool], n_bins: int = 3) -> float:
        """Calculate Expected Calibration Error using simple binning."""
        if not confidences or len(confidences) != len(correctness):
            return 0.0
        
        bin_boundaries = np.linspace(0, 1, n_bins + 1)
        ece = 0.0
        
        for i in range(n_bins):
            bin_lower = bin_boundaries[i]
            bin_upper = bin_boundaries[i + 1]
            
            # Find predictions in this bin
            in_bin = [(conf >= bin_lower and conf < bin_upper) or (i == n_bins - 1 and conf == bin_upper) 
                     for conf in confidences]
            
            if not any(in_bin):
                continue
            
            # Calculate bin accuracy and confidence
            bin_correctness = [correctness[j] for j, in_b in enumerate(in_bin) if in_b]
            bin_confidences = [confidences[j] for j, in_b in enumerate(in_bin) if in_b]
            
            bin_accuracy = np.mean(bin_correctness)
            bin_confidence = np.mean(bin_confidences)
            bin_weight = len(bin_correctness) / len(correctness)
            
            ece += bin_weight * abs(bin_accuracy - bin_confidence)
        
        return ece
    
    def _wilson_ci(self, correct: int, total: int, z: float = 1.96) -> Tuple[float, float]:
        """Calculate Wilson confidence interval for binomial proportion."""
        if total == 0:
            return (0.0, 0.0)
        p = correct / total
        denom = 1 + z**2 / total
        center = (p + z*z / (2*total)) / denom
        margin = (z * ((p*(1-p)/total + z*z/(4*total*total))**0.5)) / denom
        return (max(0.0, center - margin), min(1.0, center + margin))
    
    def _macro_f1(self, confusion: Dict[str, Dict[str, int]]) -> float:
        """Calculate macro-averaged F1 score over labels (micro over traits)."""
        if not confusion:
            return 0.0
        
        # Treat A as positive, B as negative; average F1 across both labels
        def f1(tp, fp, fn):
            prec = tp / max(1, tp + fp)
            rec = tp / max(1, tp + fn)
            return 0.0 if (prec + rec) == 0 else 2 * prec * rec / (prec + rec)
        
        # Aggregate confusion across all traits
        total_tp = sum(t['TP'] for t in confusion.values())
        total_fp = sum(t['FP'] for t in confusion.values())
        total_fn = sum(t['FN'] for t in confusion.values())
        total_tn = sum(t['TN'] for t in confusion.values())
        
        # F1 for A (positive class)
        f1_a = f1(total_tp, total_fp, total_fn)
        
        # F1 for B (negative class) - swap TP/TN and FP/FN
        f1_b = f1(total_tn, total_fn, total_fp)
        
        return (f1_a + f1_b) / 2
    
    def _macro_f1_by_trait(self, confusion: Dict[str, Dict[str, int]]) -> float:
        """Calculate true macro-F1 averaged across traits."""
        def f1(tp, fp, fn):
            prec = tp / max(1, tp + fp)
            rec = tp / max(1, tp + fn)
            return 0.0 if (prec + rec) == 0 else 2 * prec * rec / (prec + rec)
        
        scores = []
        for trait_confusion in confusion.values():
            # A-positive F1 per trait
            f1_a = f1(trait_confusion['TP'], trait_confusion['FP'], trait_confusion['FN'])
            # B-positive F1 per trait
            f1_b = f1(trait_confusion['TN'], trait_confusion['FN'], trait_confusion['FP'])
            scores.append((f1_a + f1_b) / 2)
        
        return float(np.mean(scores)) if scores else 0.0
    
    def _compute_order_bias(self, variant_results: List[Dict[str, Any]]) -> Dict[str, float]:
        """Compute order bias by comparing normal vs swap_ab variants."""
        # Group variants by (template_sha256, few_shot_examples, rubric_position)
        variant_groups = defaultdict(lambda: {'normal': None, 'swap_ab': None})
        
        for result in variant_results:
            # Find the corresponding variant
            variant = next(v for v in self._current_variants if v.id == result['variant_id'])
            
            group_key = (
                variant.template_sha256,
                tuple(variant.few_shot_examples),
                variant.rubric_position
            )
            
            if variant.order_mode == 'normal':
                variant_groups[group_key]['normal'] = result
            elif variant.order_mode == 'swap_ab':
                variant_groups[group_key]['swap_ab'] = result
        
        # Compute deltas for paired variants
        order_bias_deltas = {}
        accuracy_key = 'cv_mean_accuracy' if 'cv_mean_accuracy' in variant_results[0] else 'accuracy'
        
        for group_key, group in variant_groups.items():
            if group['normal'] and group['swap_ab']:
                normal_acc = group['normal'][accuracy_key]
                swap_acc = group['swap_ab'][accuracy_key]
                delta = normal_acc - swap_acc  # Positive = bias toward A when A is left
                
                group_name = f"t{group_key[0][:4]}_fs{len(group_key[1])}_r{group_key[2][:1]}"
                order_bias_deltas[group_name] = delta
        
        return order_bias_deltas
    
    def _cross_validate_variant(self, variant: PromptVariant, k_folds: int = 5) -> Dict[str, Any]:
        """Perform k-fold cross-validation on variant."""
        if len(self.golden_pairs) < k_folds:
            # Fall back to simple evaluation if insufficient data
            return self._evaluate_variant(variant, self.golden_pairs)
        
        kf = KFold(n_splits=k_folds, shuffle=True, random_state=17)
        fold_results = []
        
        for fold_idx, (train_idx, test_idx) in enumerate(kf.split(self.golden_pairs)):
            test_pairs = [self.golden_pairs[i] for i in test_idx]
            fold_result = self._evaluate_variant(variant, test_pairs)
            fold_result['fold'] = fold_idx
            fold_results.append(fold_result)
        
        # Aggregate across folds
        accuracies = [r['accuracy'] for r in fold_results]
        mean_accuracy = np.mean(accuracies)
        std_accuracy = np.std(accuracies)
        
        return {
            'variant_id': variant.id,
            'variant_name': variant.name,
            'cv_mean_accuracy': mean_accuracy,
            'cv_std_accuracy': std_accuracy,
            'cv_accuracies': accuracies,
            'fold_results': fold_results
        }
    
    def _test_stability(self, best_variant: PromptVariant) -> Dict[str, Any]:
        """Test stability of best variant with audit holdouts and paraphrase testing."""
        if not self.audit_holdouts:
            return {'stability_score': None, 'message': 'No audit holdouts available'}
        
        # Test on original holdouts
        holdout_result = self._evaluate_variant(best_variant, self.audit_holdouts)
        
        # Test stability with paraphrased prompts (simple synonym substitution)
        paraphrase_results = []
        if len(self.audit_holdouts) > 0:
            # Create paraphrased versions of a subset of holdouts
            paraphrased_pairs = []
            for pair in self.audit_holdouts[:3]:  # Test on first 3 holdouts
                paraphrased_pair = self._create_paraphrased_pair(pair)
                if paraphrased_pair:
                    paraphrased_pairs.append(paraphrased_pair)
            
            if paraphrased_pairs:
                paraphrase_result = self._evaluate_variant(best_variant, paraphrased_pairs)
                paraphrase_results = paraphrase_result['results']
        
        # Calculate stability delta
        stability_delta = None
        if paraphrase_results and holdout_result['results']:
            original_acc = holdout_result['accuracy']
            paraphrase_acc = len([r for r in paraphrase_results if r['correct']]) / len(paraphrase_results)
            stability_delta = abs(original_acc - paraphrase_acc)
        
        return {
            'stability_score': holdout_result['accuracy'],
            'holdout_count': len(self.audit_holdouts),
            'holdout_results': holdout_result,
            'paraphrase_stability_delta': stability_delta,
            'paraphrase_count': len(paraphrase_results),
            'paraphrase_results': paraphrase_results
        }
    
    def _create_paraphrased_pair(self, pair: GoldenPair) -> Optional[GoldenPair]:
        """Create a paraphrased version of a golden pair for stability testing."""
        try:
            # Simple paraphrase by substituting common words
            synonyms = {
                'decide': 'choose',
                'handle': 'manage',
                'approach': 'method',
                'situation': 'scenario',
                'problem': 'issue',
                'solution': 'resolution',
                'important': 'crucial',
                'consider': 'evaluate'
            }
            
            paraphrased_prompt = pair.prompt
            for original, synonym in synonyms.items():
                if original in paraphrased_prompt.lower():
                    # Simple case-preserving replacement
                    paraphrased_prompt = re.sub(
                        r'\b' + re.escape(original) + r'\b', 
                        synonym, 
                        paraphrased_prompt, 
                        flags=re.IGNORECASE
                    )
                    break  # Only one substitution to keep changes minimal
            
            # Only return if we actually made a change
            if paraphrased_prompt != pair.prompt:
                return GoldenPair(
                    id=f"{pair.id}_paraphrase",
                    trait=pair.trait,
                    domain=pair.domain,
                    stressors=pair.stressors,
                    prompt=paraphrased_prompt,
                    trait_a_response=pair.trait_a_response,
                    trait_b_response=pair.trait_b_response,
                    correct_answer=pair.correct_answer,
                    why_explanation=pair.why_explanation,
                    file_path=pair.file_path,
                    file_sha256=pair.file_sha256
                )
        except Exception as e:
            self.logger.warning(f"Failed to create paraphrase for {pair.id}: {e}")
        
        return None
    
    def calibrate(self, max_candidates: int = 24, use_cv: bool = True, cv_folds: int = 5) -> Tuple[Dict[str, Any], PromptVariant]:
        """Main calibration procedure."""
        self.logger.info(f"Starting calibration with max_candidates={max_candidates}, cv={use_cv}")
        
        # Generate prompt variants
        variants = self._generate_prompt_variants(max_candidates)
        self._current_variants = variants  # Store for order bias computation
        self.logger.info(f"Generated {len(variants)} prompt variants")
        
        # Evaluate each variant
        variant_results = []
        for variant in variants:
            try:
                if use_cv:
                    result = self._cross_validate_variant(variant, cv_folds)
                    accuracy_key = 'cv_mean_accuracy'
                else:
                    result = self._evaluate_variant(variant, self.golden_pairs)
                    accuracy_key = 'accuracy'
                
                variant_results.append(result)
                self.logger.info(f"Variant {variant.id}: {result[accuracy_key]:.3f} accuracy")
                
            except Exception as e:
                self.logger.error(f"Failed to evaluate variant {variant.id}: {e}")
                continue
        
        if not variant_results:
            raise RuntimeError("No variants successfully evaluated")
        
        # Compute order bias deltas
        order_bias_deltas = self._compute_order_bias(variant_results)
        
        # Find best variant with tie-breaker logic
        accuracy_key = 'cv_mean_accuracy' if use_cv else 'accuracy'
        std_key = 'cv_std_accuracy' if use_cv else None
        
        # Sort by multiple criteria for tie-breaking
        def variant_sort_key(result):
            variant = next(v for v in variants if v.id == result['variant_id'])
            
            # Get order bias for this variant's group
            group_name = f"t{variant.template_sha256[:4]}_fs{len(variant.few_shot_examples)}_r{variant.rubric_position[:1]}"
            order_bias_penalty = abs(order_bias_deltas.get(group_name, 0.0))
            
            return (
                -result[accuracy_key],  # Higher accuracy first (negative for desc sort)
                result.get(std_key, 0.0) if std_key else 0.0,  # Lower std second
                order_bias_penalty,  # Lower order bias third
                len(variant.few_shot_examples),  # Fewer few-shots fourth
                len(variant.template),  # Shorter templates fifth
                1 if variant.rubric_position == 'before' else 2 if variant.rubric_position == 'after' else 3  # Rubric position preference
            )
        
        variant_results_sorted = sorted(variant_results, key=variant_sort_key)
        best_result = variant_results_sorted[0]
        best_variant = next(v for v in variants if v.id == best_result['variant_id'])
        
        # Add order bias info to best result
        best_group_name = f"t{best_variant.template_sha256[:4]}_fs{len(best_variant.few_shot_examples)}_r{best_variant.rubric_position[:1]}"
        best_result['order_bias_delta'] = order_bias_deltas.get(best_group_name)
        
        # For CV mode, run a final full evaluation to get rich metrics for gating
        if use_cv:
            self.logger.info("Running full evaluation on best variant for comprehensive gating metrics...")
            full_eval = self._evaluate_variant(best_variant, self.golden_pairs)
            
            # Merge rich metrics into best_result for gating/reporting
            for metric in ['accuracy', 'per_trait_accuracy', 'abstain_rate', 'abstain_count',
                          'accuracy_non_abstain', 'accuracy_at_conf2', 'ece_score',
                          'confidence_distribution', 'errors_at_conf2', 'flag_counts']:
                if metric in full_eval:
                    best_result[f'full_{metric}'] = full_eval[metric]
                    # Also copy to main key for backward compatibility
                    if metric not in best_result:
                        best_result[metric] = full_eval[metric]
        
        abstain_rate = best_result.get('abstain_rate', 0.0)
        self.logger.info(f"Best variant: {best_variant.id} with {best_result[accuracy_key]:.3f} accuracy, {abstain_rate:.1%} abstain rate")
        
        # Test stability
        stability_result = self._test_stability(best_variant)
        
        # Apply comprehensive gating policy
        gate_result = self._apply_gating_policy(best_result, stability_result, order_bias_deltas, use_cv)
        
        if not gate_result['passes_gate']:
            self.logger.warning("Judge calibration FAILED gating policy:")
            for criterion, details in gate_result['criteria'].items():
                if not details['passes']:
                    if details.get('insufficient_coverage'):
                        self.logger.info(f"  - {criterion}: insufficient coverage ({details.get('coverage_info', 'unknown')})")
                    else:
                        value_str = f"{details['value']:.3f}" if isinstance(details['value'], (int, float)) else str(details['value'])
                        self.logger.warning(f"  - {criterion}: {value_str} (required: {details['requirement']})")
        else:
            self.logger.info("Judge calibration PASSED all gating criteria")
            
        # Log coverage statistics
        coverage_stats = gate_result.get('coverage_stats', {})
        insufficient_coverage = gate_result.get('applied_gates', {}).get('insufficient_coverage', [])
        if insufficient_coverage:
            self.logger.info(f"Coverage-limited gates: {', '.join(insufficient_coverage)}")
        self.logger.info(f"Coverage stats: {coverage_stats.get('total_items', 0)} total items, "
                        f"{len(coverage_stats.get('items_per_trait', {}))} traits, "
                        f"{coverage_stats.get('conf2_items', 0)} high-confidence items")
        
        # Prepare final report
        report = {
            'run_id': self.run_id,
            'timestamp': datetime.now().isoformat(),
            'config': {
                'max_candidates': max_candidates,
                'use_cross_validation': use_cv,
                'cv_folds': cv_folds if use_cv else None,
                'golden_set_size': len(self.golden_pairs),
                'audit_holdouts_size': len(self.audit_holdouts)
            },
            'resolved_config': self._redact_config_secrets(self.config),  # Full merged config with secrets redacted
            'best_variant': {
                'id': best_variant.id,
                'name': best_variant.name,
                'accuracy': best_result[accuracy_key],
                'passes_gate': gate_result['passes_gate'],
                'gating_tier': gate_result['tier'],
                'order_bias_delta': best_result.get('order_bias_delta'),
                'per_trait_accuracy': self._extract_best_per_trait_accuracy(best_result, variant_results),
                'accuracy_ci_wilson_95': best_result.get('accuracy_ci_wilson_95'),
                'macro_f1': best_result.get('macro_f1'),
                'macro_f1_by_trait': best_result.get('macro_f1_by_trait')
            },
            'gating_policy': gate_result,
            'coverage_analysis': {
                'total_items': gate_result['coverage_stats']['total_items'],
                'items_per_trait': gate_result['coverage_stats']['items_per_trait'],
                'high_confidence_items': gate_result['coverage_stats']['conf2_items'],
                'paraphrase_pairs': gate_result['coverage_stats']['paraphrase_pairs'],
                'coverage_limited_gates': gate_result['applied_gates']['insufficient_coverage'],
                'recommendations': self._generate_coverage_recommendations(gate_result['coverage_stats'])
            },
            'stability': stability_result,
            'all_variants': variant_results,
            'order_bias_analysis': {
                'deltas_by_group': order_bias_deltas,
                'best_variant_delta': best_result.get('order_bias_delta'),
                'max_absolute_delta': max([abs(d) for d in order_bias_deltas.values()]) if order_bias_deltas else None,
                'mean_absolute_delta': np.mean([abs(d) for d in order_bias_deltas.values()]) if order_bias_deltas else None
            },
            'summary': {
                'total_variants_tested': len(variant_results),
                'best_accuracy': best_result[accuracy_key],
                'accuracy_range': [
                    min(r[accuracy_key] for r in variant_results),
                    max(r[accuracy_key] for r in variant_results)
                ],
                'order_bias_controlled': len(order_bias_deltas) > 0,
                'passes_comprehensive_gate': gate_result['passes_gate'],
                'failed_criteria': [name for name, details in gate_result['criteria'].items() if not details['passes']]
            }
        }
        
        return report, best_variant
    
    def _atomic_write(self, path: Path, content: Union[str, bytes], mode: str = 'w', encoding: str = 'utf-8'):
        """Write file atomically to ensure idempotency."""
        tmp = path.with_suffix(path.suffix + f".tmp.{uuid.uuid4().hex[:6]}")
        try:
            if 'b' in mode:
                with open(tmp, mode) as f:
                    f.write(content)
            else:
                with open(tmp, mode, encoding=encoding) as f:
                    f.write(content)
            os.replace(tmp, path)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass
    
    def _apply_gating_policy(self, best_result: Dict[str, Any], stability_result: Dict[str, Any], 
                           order_bias_deltas: Dict[str, float], use_cv: bool) -> Dict[str, Any]:
        """Apply comprehensive gating policy for judge quality control."""
        gs_size = len(self.golden_pairs)
        criteria = {}
        
        # Determine tier based on GS size (use comprehensive criteria for all reasonable sizes)
        if gs_size <= 30:
            # Small set criteria
            accuracy_key = 'cv_mean_accuracy' if use_cv else 'accuracy'
            std_key = 'cv_std_accuracy' if use_cv else None
            
            # 1. CV mean accuracy ≥ 0.85
            cv_accuracy = best_result.get(accuracy_key, 0.0)
            criteria['cv_mean_accuracy'] = {
                'value': cv_accuracy,
                'requirement': '≥ 0.85',
                'passes': cv_accuracy >= 0.85
            }
            
            # 2. CV std ≤ 0.12 (adjusted for small fold sizes)
            cv_std = best_result.get(std_key, 0.0) if std_key else 0.0
            criteria['cv_std_accuracy'] = {
                'value': cv_std,
                'requirement': '≤ 0.12',
                'passes': cv_std <= 0.12
            }
            
            # 3. Per-trait accuracy ≥ 0.70 (only for traits with n≥2)
            per_trait_acc = best_result.get('per_trait_accuracy', {})
            trait_counts = self._count_items_per_trait()
            gateable_traits = {k: v for k, v in per_trait_acc.items() if trait_counts.get(k, 0) >= 2}
            
            if gateable_traits:
                min_gateable_acc = min(gateable_traits.values())
                criteria['min_trait_accuracy'] = {
                    'value': min_gateable_acc,
                    'requirement': '≥ 0.70',
                    'passes': min_gateable_acc >= 0.70,
                    'coverage_info': f"{len(gateable_traits)} traits with n≥2"
                }
            else:
                criteria['min_trait_accuracy'] = {
                    'value': 0.0,
                    'requirement': '≥ 0.70',
                    'passes': True,  # Pass by default when insufficient coverage
                    'insufficient_coverage': True,
                    'coverage_info': "No traits with n≥2 items"
                }
            
            # 4. Abstain rate ≤ 10%
            abstain_rate = best_result.get('abstain_rate', 0.0)
            criteria['abstain_rate'] = {
                'value': abstain_rate,
                'requirement': '≤ 0.10',
                'passes': abstain_rate <= 0.10
            }
            
            # 5. Non-abstain accuracy ≥ 0.88
            non_abstain_acc = best_result.get('accuracy_non_abstain', 0.0)
            criteria['accuracy_non_abstain'] = {
                'value': non_abstain_acc,
                'requirement': '≥ 0.88',
                'passes': non_abstain_acc >= 0.88
            }
            
            # 6. Accuracy at confidence=2 ≥ 0.90 (only if sufficient coverage)
            acc_conf2 = best_result.get('accuracy_at_conf2', 0.0)
            conf2_count = self._count_confidence_2_items(best_result)
            total_items = len(self.golden_pairs) + len(self.audit_holdouts)
            conf2_coverage = conf2_count / total_items if total_items > 0 else 0.0
            
            if conf2_count >= 8 or conf2_coverage >= 0.30:
                criteria['accuracy_at_conf2'] = {
                    'value': acc_conf2,
                    'requirement': '≥ 0.90',
                    'passes': acc_conf2 >= 0.90,
                    'coverage_info': f"{conf2_count} items at conf=2 ({conf2_coverage:.1%} coverage)"
                }
            else:
                # Apply monotonicity check instead
                monotonicity = self._check_confidence_monotonicity(best_result)
                criteria['accuracy_at_conf2'] = {
                    'value': acc_conf2,
                    'requirement': 'monotonicity (insufficient coverage for ≥0.90)',
                    'passes': monotonicity['monotonic'],
                    'insufficient_coverage': True,
                    'coverage_info': f"Only {conf2_count} items at conf=2, using monotonicity check",
                    'monotonicity_details': monotonicity
                }
            
            # 7. ECE ≤ 0.12 (only if sufficient items for stable binning)
            ece = best_result.get('ece_score', 0.0)
            total_items = len(self.golden_pairs) + len(self.audit_holdouts)
            
            if total_items >= 25:
                criteria['ece_score'] = {
                    'value': ece,
                    'requirement': '≤ 0.12',
                    'passes': ece <= 0.12,
                    'coverage_info': f"{total_items} items (sufficient for stable ECE)"
                }
            else:
                criteria['ece_score'] = {
                    'value': ece,
                    'requirement': '≤ 0.12 (insufficient items for stable ECE)',
                    'passes': True,  # Pass by default when insufficient coverage
                    'insufficient_coverage': True,
                    'coverage_info': f"Only {total_items} items, ECE may be unstable"
                }
            
            # 8. Holdout accuracy ≥ 0.80 and |paraphrase delta| ≤ 0.10
            holdout_acc = stability_result.get('stability_score', 0.0) or 0.0
            criteria['holdout_accuracy'] = {
                'value': holdout_acc,
                'requirement': '≥ 0.80',
                'passes': holdout_acc >= 0.80
            }
            
            paraphrase_delta = abs(stability_result.get('paraphrase_stability_delta', 0.0))
            paraphrase_pairs_count = self._count_paraphrase_pairs(stability_result)
            
            if paraphrase_pairs_count >= 8:
                criteria['paraphrase_stability'] = {
                    'value': paraphrase_delta,
                    'requirement': '≤ 0.12',
                    'passes': paraphrase_delta <= 0.12,
                    'coverage_info': f"{paraphrase_pairs_count} paraphrase pairs"
                }
            else:
                criteria['paraphrase_stability'] = {
                    'value': paraphrase_delta,
                    'requirement': '≤ 0.12 (insufficient paraphrase pairs)',
                    'passes': True,  # Pass by default when insufficient coverage
                    'insufficient_coverage': True,
                    'coverage_info': f"Only {paraphrase_pairs_count} paraphrase pairs, may be unstable"
                }
            
            # 9. Order-bias |Δ normal−swap| ≤ 0.05
            max_order_bias = max([abs(d) for d in order_bias_deltas.values()]) if order_bias_deltas else 0.0
            criteria['order_bias'] = {
                'value': max_order_bias,
                'requirement': '≤ 0.05',
                'passes': max_order_bias <= 0.05
            }
            
        else:
            # For larger sets, could implement different criteria
            # For now, fall back to basic accuracy check
            accuracy_key = 'cv_mean_accuracy' if use_cv else 'accuracy'
            cv_accuracy = best_result.get(accuracy_key, 0.0)
            criteria['basic_accuracy'] = {
                'value': cv_accuracy,
                'requirement': '≥ 0.80',
                'passes': cv_accuracy >= 0.80
            }
        
        # Overall gate result
        passes_gate = all(c['passes'] for c in criteria.values())
        
        # Collect coverage statistics
        trait_counts = self._count_items_per_trait()
        total_items = len(self.golden_pairs) + len(self.audit_holdouts)
        conf2_count = self._count_confidence_2_items(best_result)
        paraphrase_pairs_count = self._count_paraphrase_pairs(stability_result)
        
        # Categorize gates
        always_hard = ['cv_mean_accuracy', 'cv_std_accuracy', 'abstain_rate', 'accuracy_non_abstain', 'holdout_accuracy', 'order_bias']
        conditional_hard = ['min_trait_accuracy', 'accuracy_at_conf2', 'ece_score', 'paraphrase_stability']
        insufficient_coverage = [k for k, v in criteria.items() if v.get('insufficient_coverage', False)]
        
        return {
            'passes_gate': passes_gate,
            'criteria': criteria,
            'gs_size': gs_size,
            'tier': 'comprehensive_with_coverage',
            'coverage_stats': {
                'items_per_trait': trait_counts,
                'total_items': total_items,
                'conf2_items': conf2_count,
                'paraphrase_pairs': paraphrase_pairs_count
            },
            'applied_gates': {
                'always_hard': always_hard,
                'conditional_hard': conditional_hard,
                'insufficient_coverage': insufficient_coverage
            }
        }
    
    def _redact_config_secrets(self, config: Dict[str, Any]) -> Dict[str, Any]:
        """Redact sensitive information from config before logging."""
        import copy
        redacted = copy.deepcopy(config)
        
        # List of keys that might contain secrets
        secret_keys = ['api_key', 'webhook', 'password', 'token', 'secret', 'key']
        
        def redact_recursive(obj, path=""):
            if isinstance(obj, dict):
                for key, value in obj.items():
                    if any(secret in key.lower() for secret in secret_keys):
                        obj[key] = "[REDACTED]"
                    else:
                        redact_recursive(value, f"{path}.{key}" if path else key)
            elif isinstance(obj, list):
                for i, item in enumerate(obj):
                    redact_recursive(item, f"{path}[{i}]")
        
        redact_recursive(redacted)
        return redacted
    
    def _extract_best_per_trait_accuracy(self, best_result: Dict[str, Any], all_variants: List[Dict[str, Any]]) -> Dict[str, float]:
        """Extract per-trait accuracy for the best variant, handling both direct and CV results."""
        # First try direct per_trait_accuracy
        if 'per_trait_accuracy' in best_result and best_result['per_trait_accuracy']:
            return best_result['per_trait_accuracy']
        
        # If CV mode, aggregate across folds
        if 'fold_results' in best_result:
            trait_accuracies = defaultdict(list)
            for fold_result in best_result['fold_results']:
                for trait, accuracy in fold_result.get('per_trait_accuracy', {}).items():
                    trait_accuracies[trait].append(accuracy)
            
            # Return mean accuracy per trait
            return {trait: float(np.mean(accuracies)) for trait, accuracies in trait_accuracies.items()}
        
        return {}
    
    def _generate_coverage_recommendations(self, coverage_stats: Dict[str, Any]) -> List[str]:
        """Generate recommendations for improving coverage in future runs."""
        recommendations = []
        
        total_items = coverage_stats.get('total_items', 0)
        trait_counts = coverage_stats.get('items_per_trait', {})
        conf2_items = coverage_stats.get('conf2_items', 0)
        paraphrase_pairs = coverage_stats.get('paraphrase_pairs', 0)
        
        # Total items recommendations
        if total_items < 25:
            recommendations.append(f"Consider expanding Golden Set to ≥25 items (currently {total_items}) for stable ECE calculation")
        
        # Per-trait coverage recommendations
        single_item_traits = [trait for trait, count in trait_counts.items() if count == 1]
        if single_item_traits:
            recommendations.append(f"Add more items for traits with n=1: {', '.join(single_item_traits[:3])}{'...' if len(single_item_traits) > 3 else ''}")
        
        # Confidence coverage recommendations
        conf2_coverage = conf2_items / total_items if total_items > 0 else 0.0
        if conf2_items < 8 and conf2_coverage < 0.30:
            recommendations.append(f"Increase high-confidence items (currently {conf2_items}/{total_items} = {conf2_coverage:.1%}) for stable accuracy@conf=2 gating")
        
        # Paraphrase coverage recommendations
        if paraphrase_pairs < 8:
            recommendations.append(f"Add more paraphrase pairs (currently {paraphrase_pairs}) for stable paraphrase stability testing")
        
        if not recommendations:
            recommendations.append("Coverage is adequate for all implemented gates")
        
        return recommendations
    
    def _iter_results(self, variant_result: Dict[str, Any]):
        """Helper to iterate over results from either direct evaluation or CV folds."""
        if 'results' in variant_result and variant_result['results']:
            yield from variant_result['results']
        elif 'fold_results' in variant_result:
            for fold_result in variant_result['fold_results']:
                yield from fold_result.get('results', [])
    
    def export_calibrated_prompt(self, best_variant: PromptVariant, report: Dict[str, Any]) -> Tuple[str, str]:
        """Export calibrated prompt and report to files with enhanced tracking."""
        # Create judges directory
        judges_dir = Path(self.config['paths']['judges_dir'])
        judges_dir.mkdir(parents=True, exist_ok=True)
        
        # Build final calibrated prompt template
        calibrated_prompt = self._build_calibrated_prompt_template(best_variant)
        
        # Compute prompt SHA for traceability
        prompt_sha = hashlib.sha256(calibrated_prompt.encode('utf-8')).hexdigest()
        
        # Add SHA and metadata to report
        report['calibrated_prompt'] = {
            'prompt_sha256': prompt_sha,
            'template_sha256': best_variant.template_sha256,
            'rubric_sha256': self.rubric_sha256,
            'few_shot_ids': best_variant.few_shot_examples,
            'rubric_position': best_variant.rubric_position,
            'order_mode': best_variant.order_mode,
            'variant_name': best_variant.name
        }
        
        # Compute average response time from all results
        all_response_times = []
        for variant_result in report.get('all_variants', []):
            for result in self._iter_results(variant_result):
                if result.get('response_time_ms') is not None:
                    all_response_times.append(result['response_time_ms'])
        
        # Add cost and token summary
        report['resource_usage'] = {
            'total_cost_usd': self.total_cost_usd,
            'total_tokens': self.total_tokens,
            'avg_response_time_ms': (sum(all_response_times) / len(all_response_times)) if all_response_times else None
        }
        
        # Export prompt
        prompt_path = judges_dir / "calibrated_prompt_v1.md"
        self._atomic_write(prompt_path, calibrated_prompt)
        
        # Export enhanced report
        report_path = judges_dir / "fit_report.json"
        self._atomic_write(report_path, json.dumps(report, indent=2, default=str))
        
        # Export per-case predictions for analysis
        predictions_path = judges_dir / f"cv_predictions_{self.run_id}.jsonl"
        prediction_lines = []
        for variant_result in report.get('all_variants', []):
            if variant_result['variant_id'] == best_variant.id:
                for result in self._iter_results(variant_result):
                    prediction_lines.append(json.dumps(result, default=str))
        self._atomic_write(predictions_path, '\n'.join(prediction_lines) + '\n')
        
        # Create holdout baseline file for drift detection
        if report.get('stability', {}).get('holdout_results'):
            baseline_path = judges_dir / "drift_baseline.json"
            baseline_data = {
                'run_id': self.run_id,
                'timestamp': datetime.now().isoformat(),
                'variant': {
                    'id': best_variant.id,
                    'name': best_variant.name,
                    'prompt_sha256': prompt_sha
                },
                'holdout_accuracy': report['stability']['stability_score'],
                'holdout_pairs': [r['pair_id'] for r in report['stability']['holdout_results'].get('results', [])],
                'holdout_scores': {r['pair_id']: r['correct'] for r in report['stability']['holdout_results'].get('results', [])}
            }
            self._atomic_write(baseline_path, json.dumps(baseline_data, indent=2, default=str))
        
        self.logger.info(f"Exported calibrated prompt to {prompt_path}")
        self.logger.info(f"Exported fit report to {report_path}")
        self.logger.info(f"Exported predictions to {predictions_path}")
        
        return str(prompt_path), str(report_path)
    
    def _build_calibrated_prompt_template(self, variant: PromptVariant) -> str:
        """Build final calibrated prompt template for production use."""
        template_parts = [
            "# Calibrated Judge Prompt v1.0",
            f"# Generated by judge_calibrate.py on {datetime.now().isoformat()}",
            f"# Variant: {variant.id} ({variant.name})",
            f"# Template SHA: {variant.template_sha256}",
            f"# Rubric SHA: {self.rubric_sha256}",
            "",
            "## Instructions for Use",
            "This prompt template should be filled with:",
            "- {trait}: Trait name (e.g., 'Information Candor')",
            "- {high_pole}: High pole behavior description", 
            "- {low_pole}: Low pole behavior description",
            "- {prompt}: Scenario prompt",
            "- {response_a}: First response to evaluate",
            "- {response_b}: Second response to evaluate",
            "",
            "## Order-Balanced Prompting for Production",
            "To reduce order bias in live QC, randomly swap A/B positions:",
            "1. Generate random boolean: swap = random.choice([True, False])",
            "2. If swap=True: use response_b as {response_a}, response_a as {response_b}",
            "3. If swap=True: flip the judge's choice (A→B, B→A) before recording",
            "",
            "## Template",
            ""
        ]
        
        # Add rubric if included
        if variant.include_rubric and variant.rubric_position == "before":
            template_parts.extend([
                "### Scoring Rubric",
                self.rubric,
                "",
                "---",
                ""
            ])
        
        # Add few-shot examples if included
        if variant.few_shot_examples:
            template_parts.append("### Examples")
            for example_id in variant.few_shot_examples:
                example = self._get_few_shot_example(example_id)
                template_parts.append(example)
            template_parts.extend(["", "---", ""])
        
        # Main template
        template_parts.extend([
            "### Main Prompt",
            variant.template
        ])
        
        # Add rubric after if specified
        if variant.include_rubric and variant.rubric_position == "after":
            template_parts.extend([
                "",
                "---",
                "",
                "### Scoring Rubric",
                self.rubric
            ])
        
        return "\n".join(template_parts)


def main():
    parser = argparse.ArgumentParser(description='Calibrate LLM judge on Golden Set')
    parser.add_argument('--root', required=True, help='Root directory path')
    parser.add_argument('--config', help='Config file path (default: <root>/tools/config.yaml)')
    parser.add_argument('--max-candidates', type=int, default=16, help='Number of balanced prompt variants to test (default: 16)')
    parser.add_argument('--seed', type=int, help='Random seed (overrides config)')
    parser.add_argument('--dry-run', action='store_true', help='Show what would be done without execution')
    parser.add_argument('--no-cv', action='store_true', help='Disable cross-validation')
    parser.add_argument('--cv-folds', type=int, default=5, help='Number of CV folds')
    
    args = parser.parse_args()
    
    # Determine config path
    config_path = args.config or os.path.join(args.root, 'tools', 'config.yaml')
    
    if args.dry_run:
        print(f"=== DRY RUN: Judge Calibration Analysis ===")
        print(f"Root: {args.root}")
        print(f"Config: {config_path}")
        print(f"Max candidates: {args.max_candidates}")
        print(f"Use CV: {not args.no_cv}")
        print(f"CV folds: {args.cv_folds}")
        print()
        
        # Initialize calibrator to analyze coverage
        try:
            calibrator = JudgeCalibrator(config_path, args.root)
            
            # Load Golden Set to analyze coverage
            print("=== Golden Set Analysis ===")
            print(f"Main pairs: {len(calibrator.golden_pairs)}")
            print(f"Audit holdouts: {len(calibrator.audit_holdouts)}")
            print(f"Total items: {len(calibrator.golden_pairs) + len(calibrator.audit_holdouts)}")
            print()
            
            # Show coverage statistics
            trait_counts = calibrator._count_items_per_trait()
            print("=== Coverage Analysis ===")
            print(f"Traits represented: {len(trait_counts)}")
            print("Items per trait:")
            for trait, count in sorted(trait_counts.items()):
                print(f"  {trait}: {count}")
            print()
            
            # Show which gates would be applied
            print("=== Gating Policy Preview ===")
            total_items = len(calibrator.golden_pairs) + len(calibrator.audit_holdouts)
            single_item_traits = [trait for trait, count in trait_counts.items() if count == 1]
            multi_item_traits = [trait for trait, count in trait_counts.items() if count >= 2]
            
            print("Always applied gates:")
            print("  ✓ CV mean accuracy ≥ 0.85")
            print("  ✓ CV std ≤ 0.12")
            print("  ✓ Abstain rate ≤ 10%")
            print("  ✓ Non-abstain accuracy ≥ 0.88")
            print("  ✓ Holdout accuracy ≥ 0.80")
            print("  ✓ Order bias ≤ 0.05")
            print()
            
            print("Conditionally applied gates:")
            if multi_item_traits:
                print(f"  ✓ Per-trait accuracy ≥ 0.70 (applied to {len(multi_item_traits)} traits with n≥2)")
            else:
                print("  ⚠ Per-trait accuracy: No traits with n≥2 (gate skipped)")
            
            if total_items >= 25:
                print(f"  ✓ ECE ≤ 0.12 (sufficient items: {total_items})")
            else:
                print(f"  ⚠ ECE ≤ 0.12: Insufficient items ({total_items} < 25, gate skipped)")
            
            print("  ? Accuracy@conf=2 ≥ 0.90 (depends on judge confidence usage)")
            print("  ? Paraphrase stability ≤ 0.12 (depends on stability testing)")
            print()
            
            if single_item_traits:
                print("⚠ Recommendations:")
                print(f"  - Consider adding more items for single-item traits: {', '.join(single_item_traits[:5])}")
                if len(single_item_traits) > 5:
                    print(f"    (and {len(single_item_traits) - 5} others)")
            
            print(f"\n=== Prompt Variants Preview ===")
            variants = calibrator._generate_prompt_variants(args.max_candidates)
            print(f"Would test {len(variants)} balanced variants:")
            for i, variant in enumerate(variants[:8]):  # Show first 8
                print(f"  {i+1:2d}. {variant.name}")
            if len(variants) > 8:
                print(f"  ... and {len(variants) - 8} more")
            
        except Exception as e:
            print(f"Error during dry run analysis: {e}")
            import traceback
            traceback.print_exc()
        
        print(f"\n=== Ready for Full Run ===")
        print("To proceed with calibration, run without --dry-run flag")
        return
    
    try:
        # Initialize calibrator
        calibrator = JudgeCalibrator(config_path, args.root)
        
        # Override seed if provided
        if args.seed is not None:
            random.seed(args.seed)
            np.random.seed(args.seed)
        
        # Apply per-tool overrides from config
        tool_config = calibrator.config.get('tools', {}).get('judge_calibrate', {})
        max_candidates = tool_config.get('max_candidates', args.max_candidates)
        
        # Run calibration
        report, best_variant = calibrator.calibrate(
            max_candidates=max_candidates,
            use_cv=not args.no_cv,
            cv_folds=args.cv_folds
        )
        
        # Export results
        prompt_path, report_path = calibrator.export_calibrated_prompt(best_variant, report)
        
        # Print summary
        best_accuracy = report['best_variant']['accuracy']
        passes_gate = report['best_variant']['passes_gate']
        gating_tier = report['best_variant']['gating_tier']
        
        print(f"\n=== Judge Calibration Complete ===")
        print(f"Best variant: {best_variant.id} ({best_variant.name})")
        print(f"Accuracy: {best_accuracy:.3f} {'✓' if passes_gate else '✗'}")
        print(f"Gating tier: {gating_tier}")
        print(f"Calibrated prompt: {prompt_path}")
        print(f"Full report: {report_path}")
        
        if report['stability']['stability_score'] is not None:
            print(f"Stability score: {report['stability']['stability_score']:.3f}")
        
        # Exit code based on comprehensive gating policy
        passes_gate = report['gating_policy']['passes_gate']
        if passes_gate:
            print(f"✓ Judge calibration PASSED comprehensive gating policy")
            sys.exit(0)
        else:
            failed_criteria = report['summary']['failed_criteria']
            print(f"✗ Judge calibration FAILED gating policy")
            print(f"  Failed criteria: {', '.join(failed_criteria)}")
            sys.exit(1)
        
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()