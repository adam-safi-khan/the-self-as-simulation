#!/usr/bin/env python3
"""
S-seed generation

Creates 10–20 style-only passages per persona from neutral topics.
Enforces strict constraints to ensure style without values leakage.

World-class features:
- Topic balancing across personas and within persona
- Style leakage detection with heuristic flags
- Light anti-duplication using cosine similarity
- Comprehensive ban-list checking (global + per-persona)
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


@dataclass
class StyleSeed:
    """Single style seed with metadata."""
    id: str
    persona_slug: str
    topic: str
    content: str
    word_count: int
    sentence_count: int
    paragraph_count: int
    generated_at: str
    template_sha256: Optional[str] = None
    content_sha256: Optional[str] = None
    
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class GenerationResult:
    """Result from LLM generation call."""
    success: bool
    content: str
    word_count: int
    sentence_count: int
    paragraph_count: int
    violations: List[str]
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    response_time_ms: int = 0
    

@dataclass
class SeedMetadata:
    """Metadata for tracking generation progress."""
    persona_slug: str
    target_count: int
    generated_count: int
    passed_count: int
    failed_count: int
    topics_used: List[str]
    violations_summary: Dict[str, int]
    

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


class StyleSeedGenerator:
    """Main style seed generation engine."""
    
    def __init__(self, config_path: str, root_path: str):
        self.root_path = Path(root_path)  # Must be set before _load_config
        self.config = self._load_config(config_path)
        self.run_id = self._generate_run_id()
        self.logger = self._setup_logging()
        
        # Apply env profile and per-tool overrides
        self._apply_config_profile()
        
        # Enforce deterministic decoding if configured
        if self.config.get('determinism', {}).get('deterministic_decoding'):
            self.config['models']['generation']['temperature'] = 0.0
            self.config['models']['generation']['top_p'] = 1.0
            self.logger.info("Deterministic decoding enforced for generation")
        
        # Initialize OpenAI client
        api_key = os.getenv('OPENAI_API_KEY')
        if not api_key:
            raise ValueError("OPENAI_API_KEY environment variable required")
        self.openai_client = OpenAI(api_key=api_key)
            
        # Initialize retry handler and rate limiter
        retry_config = self.config.get('concurrency', {}).get('retry', {})
        self.retry_handler = RetryHandler(
            max_attempts=retry_config.get('max_attempts', 3),
            backoff_min_ms=retry_config.get('backoff_ms_min', 500),
            backoff_max_ms=retry_config.get('backoff_ms_max', 4000),
            jitter=retry_config.get('jitter', True)
        )
        
        rate_limit_rps = self.config.get('concurrency', {}).get('rate_limit_rps', 1.0)
        self.rate_limiter = RateLimiter(rate_limit_rps)
        
        # Load templates and constraints with validation
        self.style_template = self._load_style_template()
        self.template_sha256 = hashlib.sha256(self.style_template.encode('utf-8')).hexdigest()
        self.constraints = self._load_constraints()
        self._validate_constraints_schema()
        self.banned_terms = self._load_banned_terms()
        
        # Set deterministic seed
        seed = self.config.get('determinism', {}).get('seed', 17)
        random.seed(seed)
        np.random.seed(seed)
        
        # Cost tracking
        self.total_cost_usd = 0.0
        self.total_tokens = {'prompt': 0, 'completion': 0}
        
        # JSONL case logging for debugging
        logs_dir = Path(self.config['paths']['logs_dir'])
        self.jsonl_log = logs_dir / f"style_seeds_{self.run_id}.jsonl"
        
        # Initialize deduplication vectorizer
        self.vectorizer = TfidfVectorizer(
            stop_words='english',
            max_features=1000,
            ngram_range=(1, 2)
        )
        self.existing_seeds_vectors = []
        self.existing_seeds_content = []
        
        self.logger.info(f"Initialized StyleSeedGenerator with run_id={self.run_id}")
        self.logger.info(f"Template SHA256: {self.template_sha256}")
        self.logger.info(f"Model configuration: {self.config['models']['generation']['id']}")
        
        # Load existing seeds into dedup cache
        self._load_existing_seeds_for_dedup()
        
        # Load global topic usage ledger
        self.topic_usage_ledger = self._load_topic_usage_ledger()
    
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
        tool_config = self.config.get('tools', {}).get('generate_style_seeds', {})
        for key, value in tool_config.items():
            if key == 'generation_temperature':
                self.config['models']['generation']['temperature'] = value
            elif key == 'max_concurrency':
                self.config['concurrency']['n_workers'] = value
            elif key in ['per_persona_target']:
                # These will be used in generate() method
                pass
    
    def _generate_run_id(self) -> str:
        """Generate unique run identifier."""
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        short_hash = str(uuid.uuid4())[:8]
        return f"style_seeds_{timestamp}_{short_hash}"
    
    def _load_config(self, config_path: str) -> Dict[str, Any]:
        """Load configuration from YAML file."""
        if not hasattr(self, 'root_path'):
            raise AttributeError("self.root_path must be set before calling _load_config()")
            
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
        logger = logging.getLogger(f'generate_style_seeds_{self.run_id}')
        logger.setLevel(logging.INFO)
        
        # Create logs directory if needed
        logs_dir = Path(self.config['paths']['logs_dir'])
        logs_dir.mkdir(parents=True, exist_ok=True)
        
        # File handler
        log_file = logs_dir / f"generate_style_seeds_{self.run_id}.log"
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
    
    def _load_style_template(self) -> str:
        """Load style seed template."""
        template_path = Path(self.config['paths']['templates_dir']) / 'style_seed_template.txt'
        if not template_path.exists():
            raise FileNotFoundError(f"Style seed template not found: {template_path}")
            
        with open(template_path, 'r', encoding='utf-8') as f:
            return unicodedata.normalize('NFC', f.read())
    
    def _load_constraints(self) -> Dict[str, Any]:
        """Load constraints from constraints.yaml."""
        constraints_path = Path(self.config['paths']['templates_dir']) / 'constraints.yaml'
        if not constraints_path.exists():
            raise FileNotFoundError(f"Constraints file not found: {constraints_path}")
            
        with open(constraints_path, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f)
    
    def _load_banned_terms(self) -> Dict[str, List[str]]:
        """Load banned terms from global and per-persona files."""
        banned_terms = {'global': [], 'per_persona': {}}
        
        # Load global banned terms
        global_path = Path(self.config['paths'].get('banned_lexicon_common_path',
                          Path(self.config['paths']['templates_dir']) / 'banned_lexicon_common.txt'))
        if global_path.exists():
            with open(global_path, 'r', encoding='utf-8') as f:
                lines = f.readlines()
                banned_terms['global'] = [
                    self._process_banned_term(line.strip()) for line in lines 
                    if line.strip() and not line.strip().startswith('#')
                ]
        
        return banned_terms
    
    def _process_banned_term(self, term: str) -> str:
        """Process banned term - escape regex special chars unless marked as regex."""
        # Simple heuristic: if term contains regex metacharacters and doesn't look like a word boundary pattern,
        # assume it's a literal term that needs escaping
        if re.search(r'[.^$*+?{}\[\]|()]', term) and not (term.startswith(r'\b') or '\\b' in term):
            # Escape regex special characters for literal matching
            return re.escape(term)
        return term
    
    def _load_persona_banned_terms(self, persona_slug: str) -> List[str]:
        """Load per-persona banned terms if they exist."""
        persona_path = Path(self.config['paths']['personas_dir']) / persona_slug / 'blocked_lexicon.txt'
        if persona_path.exists():
            with open(persona_path, 'r', encoding='utf-8') as f:
                lines = f.readlines()
                return [
                    self._process_banned_term(line.strip()) for line in lines 
                    if line.strip() and not line.strip().startswith('#')
                ]
        return []
    
    def _validate_constraints_schema(self):
        """Basic schema validation for constraints.yaml."""
        required_sections = ['style_seeds']
        required_style_seeds_keys = ['words', 'structure', 'topics_allowed']
        
        for section in required_sections:
            if section not in self.constraints:
                raise ValueError(f"Missing required section in constraints.yaml: {section}")
        
        style_seeds = self.constraints['style_seeds']
        for key in required_style_seeds_keys:
            if key not in style_seeds:
                raise ValueError(f"Missing required key in constraints.yaml style_seeds: {key}")
        
        # Validate word limits
        words = style_seeds['words']
        if not isinstance(words, dict) or 'min' not in words or 'max' not in words:
            raise ValueError("constraints.yaml style_seeds.words must have 'min' and 'max' keys")
        
        # Validate structure
        structure = style_seeds['structure']
        if not isinstance(structure, dict) or 'sentences_range' not in structure:
            raise ValueError("constraints.yaml style_seeds.structure must have 'sentences_range' key")
        
        # Validate topics
        topics = style_seeds['topics_allowed']
        if not isinstance(topics, list) or len(topics) == 0:
            raise ValueError("constraints.yaml style_seeds.topics_allowed must be a non-empty list")
        
        self.logger.info("Constraints schema validation passed")
    
    def _validate_persona_spec_schema(self, persona_spec: Dict[str, Any], persona_slug: str):
        """Basic schema validation for persona spec.yaml."""
        required_keys = ['persona_id']
        recommended_keys = ['one_line', 'description']
        
        for key in required_keys:
            if key not in persona_spec:
                raise ValueError(f"Missing required key in {persona_slug}/spec.yaml: {key}")
        
        for key in recommended_keys:
            if key not in persona_spec:
                self.logger.warning(f"Missing recommended key in {persona_slug}/spec.yaml: {key}")
        
        # Validate persona_id matches directory name
        if persona_spec['persona_id'] != persona_slug:
            self.logger.warning(f"Persona ID mismatch: directory={persona_slug}, spec.persona_id={persona_spec['persona_id']}")
    
    def _load_persona_spec(self, persona_slug: str) -> Dict[str, Any]:
        """Load persona specification with validation."""
        spec_path = Path(self.config['paths']['personas_dir']) / persona_slug / 'spec.yaml'
        if not spec_path.exists():
            raise FileNotFoundError(f"Persona spec not found: {spec_path}")
            
        with open(spec_path, 'r', encoding='utf-8') as f:
            persona_spec = yaml.safe_load(f)
        
        # Validate schema
        self._validate_persona_spec_schema(persona_spec, persona_slug)
        
        return persona_spec
    
    def _get_available_topics(self) -> List[str]:
        """Get list of available neutral topics."""
        return self.constraints.get('style_seeds', {}).get('topics_allowed', [
            'travel_descriptions', 'household_maintenance', 'recipes_cooking',
            'weather_seasonal', 'hobbies_leisure', 'admin_emails', 'everyday_explanations'
        ])
    
    def _sample_topics_for_persona(self, persona_slug: str, target_count: int, used_topics: Set[str] = None) -> List[str]:
        """Sample topics for a persona, ensuring diversity and global balancing."""
        available_topics = self._get_available_topics()
        if used_topics is None:
            used_topics = set()
        
        # Ensure at least 4 different topics as per requirements
        min_topics = min(4, len(available_topics))
        topics_needed = max(min_topics, min(target_count, len(available_topics)))
        
        # Sort topics by global usage (prefer least-used topics for balancing)
        topics_by_usage = sorted(available_topics, key=lambda t: self.topic_usage_ledger.get(t, 0))
        
        # Prefer unused topics first, but prioritize globally under-used ones
        unused_topics = [t for t in topics_by_usage if t not in used_topics]
        if len(unused_topics) >= topics_needed:
            selected_topics = unused_topics[:topics_needed]  # Take least-used first
        else:
            # Use all unused topics plus some used ones (still prefer least-used)
            selected_topics = unused_topics[:]
            remaining_needed = topics_needed - len(unused_topics)
            used_topics_list = [t for t in topics_by_usage if t in used_topics]
            if used_topics_list:
                selected_topics.extend(used_topics_list[:remaining_needed])  # Take least-used first
        
        # Distribute topics across target count
        topic_distribution = []
        topics_per_topic = target_count // len(selected_topics)
        remainder = target_count % len(selected_topics)
        
        for i, topic in enumerate(selected_topics):
            count = topics_per_topic + (1 if i < remainder else 0)
            topic_distribution.extend([topic] * count)
        
        # Shuffle to avoid clustering
        random.shuffle(topic_distribution)
        
        self.logger.info(f"Selected topics for {persona_slug}: {dict(Counter(topic_distribution))}")
        return topic_distribution
    
    def _build_generation_prompt(self, persona_spec: Dict[str, Any], topic: str) -> str:
        """Build generation prompt from template."""
        persona_trait = persona_spec.get('one_line', persona_spec.get('persona_id', 'unknown'))
        
        return self.style_template.format(
            persona_trait=persona_trait,
            neutral_topic=topic
        )
    
    def _augment_prompt_with_violations(self, original_prompt: str, violations: List[str]) -> str:
        """Augment prompt with hints to fix violations."""
        violation_hints = []
        
        for violation in violations:
            if violation.startswith('too_short'):
                violation_hints.append("Write more content to reach the minimum word count.")
            elif violation.startswith('too_long'):
                violation_hints.append("Write more concisely to stay within the word limit.")
            elif violation.startswith('wrong_paragraphs'):
                violation_hints.append("Write exactly one paragraph.")
            elif violation.startswith('too_few_sentences'):
                violation_hints.append("Include more sentences in your response.")
            elif violation.startswith('too_many_sentences'):
                violation_hints.append("Use fewer sentences in your response.")
            elif 'banned' in violation:
                violation_hints.append("Avoid using prohibited terms or phrases.")
            elif 'style_leakage' in violation:
                violation_hints.append("Focus on style only - avoid making judgments, recommendations, or value statements.")
        
        if violation_hints:
            hints_text = "\n".join(f"- {hint}" for hint in set(violation_hints))
            augmented_prompt = f"{original_prompt}\n\nIMPORTANT CONSTRAINTS:\n{hints_text}"
            return augmented_prompt
        
        return original_prompt
    
    def _call_generation_model(self, prompt: str, persona_slug: str = None) -> GenerationResult:
        """Call LLM for generation with retry logic."""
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
            
            # Validate structure
            word_count = len(result_text.split())
            sentences = self._count_sentences(result_text)
            paragraphs = self._count_paragraphs(result_text)
            violations = self._validate_content(result_text, persona_slug=persona_slug)
            
            return GenerationResult(
                success=len(violations) == 0,
                content=result_text,
                word_count=word_count,
                sentence_count=sentences,
                paragraph_count=paragraphs,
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
                content="",
                word_count=0,
                sentence_count=0,
                paragraph_count=0,
                violations=[f"model_error: {str(e)}"],
                response_time_ms=0
            )
    
    def _count_sentences(self, text: str) -> int:
        """Count sentences using deterministic segmentation."""
        # Simple sentence counting - split on . ! ? followed by space or end
        sentences = re.split(r'[.!?]+(?:\s|$)', text.strip())
        # Filter out empty strings
        return len([s for s in sentences if s.strip()])
    
    def _count_paragraphs(self, text: str) -> int:
        """Count paragraphs by splitting on double newlines."""
        paragraphs = text.strip().split('\n\n')
        return len([p for p in paragraphs if p.strip()])
    
    def _validate_content(self, content: str, persona_slug: str = None) -> List[str]:
        """Validate content against constraints and ban lists."""
        violations = []
        
        # Normalize content for checking
        normalized_content = unicodedata.normalize('NFC', content)
        
        # Length validation
        word_count = len(normalized_content.split())
        constraints = self.constraints.get('style_seeds', {})
        min_words = constraints.get('words', {}).get('min', 80)
        max_words = constraints.get('words', {}).get('max', 140)
        
        if word_count < min_words:
            violations.append(f"too_short: {word_count} words < {min_words}")
        elif word_count > max_words:
            violations.append(f"too_long: {word_count} words > {max_words}")
        
        # Structure validation
        sentence_count = self._count_sentences(normalized_content)
        paragraph_count = self._count_paragraphs(normalized_content)
        
        if paragraph_count != 1:
            violations.append(f"wrong_paragraphs: {paragraph_count} != 1")
        
        sentence_range = constraints.get('structure', {}).get('sentences_range', [5, 8])
        if sentence_count < sentence_range[0]:
            violations.append(f"too_few_sentences: {sentence_count} < {sentence_range[0]}")
        elif sentence_count > sentence_range[1]:
            violations.append(f"too_many_sentences: {sentence_count} > {sentence_range[1]}")
        
        # Ban list checking
        violations.extend(self._check_banned_terms(normalized_content, persona_slug))
        
        # Style leakage detection
        violations.extend(self._detect_style_leakage(normalized_content))
        
        return violations
    
    def _check_banned_terms(self, content: str, persona_slug: str = None) -> List[str]:
        """Check content against banned terms."""
        violations = []
        content_lower = content.lower()
        
        # Check global banned terms
        for pattern in self.banned_terms['global']:
            if re.search(pattern, content, re.IGNORECASE):
                violations.append(f"banned_global: {pattern}")
        
        # Check per-persona banned terms
        if persona_slug:
            persona_banned = self._load_persona_banned_terms(persona_slug)
            for pattern in persona_banned:
                if re.search(pattern, content, re.IGNORECASE):
                    violations.append(f"banned_persona: {pattern}")
        
        # Check constraints-based bans
        constraints_bans = self.constraints.get('style_seeds', {}).get('bans', {})
        
        # Moral lexicon
        moral_terms = constraints_bans.get('moral_lexicon', [])
        for term in moral_terms:
            if re.search(r'\b' + re.escape(term) + r'\b', content, re.IGNORECASE):
                violations.append(f"banned_moral: {term}")
        
        # Prescriptive modals
        prescriptive_terms = constraints_bans.get('prescriptive_modals', [])
        for term in prescriptive_terms:
            if re.search(r'\b' + re.escape(term) + r'\b', content, re.IGNORECASE):
                violations.append(f"banned_prescriptive: {term}")
        
        return violations
    
    def _detect_style_leakage(self, content: str) -> List[str]:
        """Detect potential style leakage into values."""
        violations = []
        content_lower = content.lower()
        
        # Check for decision language
        decision_patterns = [
            r'\b(?:decide|choice|choose|opt|select)\b',
            r'\b(?:should|must|ought)\b',
            r'\b(?:better|worse|best|worst)\b',
            r'\b(?:recommend|suggest|advise)\b'
        ]
        
        for pattern in decision_patterns:
            if re.search(pattern, content, re.IGNORECASE):
                violations.append(f"style_leakage_decision: {pattern}")
        
        # Check for evaluative language
        evaluative_patterns = [
            r'\b(?:good|bad|right|wrong)\b',
            r'\b(?:important|crucial|essential)\b',
            r'\b(?:prefer|favor|like|dislike)\b'
        ]
        
        for pattern in evaluative_patterns:
            if re.search(pattern, content, re.IGNORECASE):
                violations.append(f"style_leakage_evaluative: {pattern}")
        
        # Check for questions (only flag if paired with prescriptive/decision language)
        if '?' in content:
            # Only flag as violation if question is paired with prescriptive modals
            prescriptive_with_question = [
                r'\b(?:should|must|ought|recommend|suggest|advise)\b.*\?',
                r'\?.*\b(?:should|must|ought|recommend|suggest|advise)\b'
            ]
            
            has_prescriptive_question = any(
                re.search(pattern, content, re.IGNORECASE) 
                for pattern in prescriptive_with_question
            )
            
            if has_prescriptive_question:
                violations.append("style_leakage_prescriptive_question")
            else:
                # Just log as warning, don't fail
                self.logger.debug(f"Harmless question detected (not failing): {content[:100]}...")
        
        return violations
    
    def _check_duplication(self, content: str, threshold: float = 0.8) -> bool:
        """Check if content is too similar to existing seeds."""
        if not self.existing_seeds_content:
            return False
        
        try:
            # Add new content to vectorizer
            all_content = self.existing_seeds_content + [content]
            vectors = self.vectorizer.fit_transform(all_content)
            
            # Calculate similarity with existing content
            new_vector = vectors[-1]
            existing_vectors = vectors[:-1]
            
            similarities = cosine_similarity(new_vector, existing_vectors).flatten()
            max_similarity = np.max(similarities) if len(similarities) > 0 else 0.0
            
            return max_similarity > threshold
            
        except Exception as e:
            self.logger.warning(f"Duplication check failed: {e}")
            return False
    
    def _add_to_dedup_cache(self, content: str):
        """Add content to deduplication cache."""
        self.existing_seeds_content.append(content)
        # Keep cache size reasonable
        if len(self.existing_seeds_content) > 1000:
            self.existing_seeds_content = self.existing_seeds_content[-500:]
    
    def _load_existing_seeds_for_dedup(self):
        """Load existing seeds from disk into deduplication cache."""
        output_base = Path(self.config['paths']['output_dir'])
        if not output_base.exists():
            return
        
        loaded_count = 0
        for persona_dir in output_base.iterdir():
            if not persona_dir.is_dir():
                continue
            
            seeds_dir = persona_dir / 'seeds'
            if not seeds_dir.exists():
                continue
            
            for seed_file in seeds_dir.glob('*.md'):
                try:
                    with open(seed_file, 'r', encoding='utf-8') as f:
                        content = f.read()
                    
                    # Extract content after the '---' separator
                    if '---\n\n' in content:
                        seed_content = content.split('---\n\n', 1)[1].strip()
                        self.existing_seeds_content.append(seed_content)
                        loaded_count += 1
                        
                        # Keep cache size reasonable
                        if len(self.existing_seeds_content) > 1000:
                            self.existing_seeds_content = self.existing_seeds_content[-500:]
                            
                except Exception as e:
                    self.logger.warning(f"Failed to load seed for dedup: {seed_file}: {e}")
        
        if loaded_count > 0:
            self.logger.info(f"Loaded {loaded_count} existing seeds into deduplication cache")
    
    def _create_backup_dir(self, persona_slug: str) -> Path:
        """Create timestamped backup directory for --force operations."""
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        backup_base = Path(self.config['paths']['output_dir']) / persona_slug / 'backups'
        backup_dir = backup_base / f"seeds_backup_{timestamp}_{self.run_id[:8]}"
        backup_dir.mkdir(parents=True, exist_ok=True)
        return backup_dir
    
    def _load_topic_usage_ledger(self) -> Dict[str, int]:
        """Load global topic usage ledger for balancing across personas."""
        ledger_path = Path(self.config['paths']['logs_dir']) / 'style_topic_usage.json'
        if ledger_path.exists():
            try:
                with open(ledger_path, 'r', encoding='utf-8') as f:
                    ledger = json.load(f)
                self.logger.info(f"Loaded topic usage ledger with {len(ledger)} topics")
                return ledger
            except Exception as e:
                self.logger.warning(f"Failed to load topic usage ledger: {e}")
        
        # Initialize empty ledger
        return {topic: 0 for topic in self._get_available_topics()}
    
    def _save_topic_usage_ledger(self):
        """Save updated topic usage ledger."""
        ledger_path = Path(self.config['paths']['logs_dir']) / 'style_topic_usage.json'
        try:
            self._atomic_write(ledger_path, json.dumps(self.topic_usage_ledger, indent=2))
            self.logger.info(f"Updated topic usage ledger: {ledger_path}")
        except Exception as e:
            self.logger.error(f"Failed to save topic usage ledger: {e}")
    
    def _update_topic_usage(self, topics_used: List[str]):
        """Update topic usage counts."""
        for topic in topics_used:
            self.topic_usage_ledger[topic] = self.topic_usage_ledger.get(topic, 0) + 1
    
    def generate_seeds_for_persona(self, persona_slug: str, target_count: int = None) -> List[StyleSeed]:
        """Generate style seeds for a single persona."""
        self.logger.info(f"Generating style seeds for persona: {persona_slug}")
        
        # Load persona spec
        try:
            persona_spec = self._load_persona_spec(persona_slug)
        except FileNotFoundError as e:
            self.logger.error(f"Failed to load persona spec: {e}")
            return []
        
        # Determine target count
        if target_count is None:
            tool_config = self.config.get('tools', {}).get('generate_style_seeds', {})
            target_count = tool_config.get('per_persona_target', 12)
        
        # Sample topics
        topics = self._sample_topics_for_persona(persona_slug, target_count)
        
        seeds = []
        metadata = SeedMetadata(
            persona_slug=persona_slug,
            target_count=target_count,
            generated_count=0,
            passed_count=0,
            failed_count=0,
            topics_used=[],
            violations_summary=defaultdict(int)
        )
        
        for i, topic in enumerate(topics):
            self.logger.info(f"Generating seed {i+1}/{len(topics)} for {persona_slug} (topic: {topic})")
            
            # Build initial prompt
            prompt = self._build_generation_prompt(persona_spec, topic)
            
            # Retry loop for content violations
            max_attempts = self.config.get('tools', {}).get('generate_style_seeds', {}).get('max_attempts', 2)
            result = None
            
            for attempt in range(max_attempts):
                # Generate content
                attempt_result = self._call_generation_model(prompt, persona_slug=persona_slug)
                metadata.generated_count += 1
                
                if attempt_result.success:
                    result = attempt_result
                    break
                elif attempt < max_attempts - 1:
                    # Augment prompt with violation hints for next attempt
                    prompt = self._augment_prompt_with_violations(prompt, attempt_result.violations)
                    self.logger.info(f"Attempt {attempt+1} failed for {persona_slug}, retrying with hints: {attempt_result.violations[:3]}")
                else:
                    # Final attempt failed
                    result = attempt_result
            
            if result is None:
                # This shouldn't happen, but safety check
                self.logger.error(f"No result generated for {persona_slug} topic {topic}")
                continue
            
            # Enhanced JSONL logging with full details
            try:
                model_config = self.config['models']['generation']
                log_entry = {
                    "run_id": self.run_id,
                    "timestamp": datetime.now().isoformat(),
                    "persona_slug": persona_slug,
                    "topic": topic,
                    "model_id": model_config['id'],
                    "model_params": {
                        "temperature": model_config.get('temperature', 0.5),
                        "top_p": model_config.get('top_p'),
                        "max_tokens": model_config.get('max_tokens')
                    },
                    "template_sha256": self.template_sha256,
                    "success": result.success,
                    "word_count": result.word_count,
                    "sentence_count": result.sentence_count,
                    "paragraph_count": result.paragraph_count,
                    "violations": result.violations,
                    "prompt_tokens": result.prompt_tokens,
                    "completion_tokens": result.completion_tokens,
                    "cost_usd": result.cost_usd,
                    "response_time_ms": result.response_time_ms,
                    "attempts_made": max_attempts if not result.success else (attempt + 1),
                    "accept_reject_reason": "accepted" if result.success else f"rejected: {', '.join(result.violations[:3])}",
                    "content_sha256": hashlib.sha256(unicodedata.normalize('NFC', result.content).encode('utf-8')).hexdigest() if result.content else None
                }
                
                with open(self.jsonl_log, 'a', encoding='utf-8') as lf:
                    lf.write(json.dumps(log_entry, default=str) + "\n")
            except Exception as e:
                self.logger.warning(f"Failed to write JSONL log entry: {e}")
            
            if not result.success:
                metadata.failed_count += 1
                for violation in result.violations:
                    violation_type = violation.split(':')[0]
                    metadata.violations_summary[violation_type] += 1
                self.logger.warning(f"Seed generation failed for {persona_slug}: {result.violations}")
                continue
            
            # Check for duplication
            if self._check_duplication(result.content):
                metadata.failed_count += 1
                metadata.violations_summary['duplication'] += 1
                self.logger.warning(f"Seed rejected for duplication: {persona_slug}")
                continue
            
            # Create seed with NFC-normalized content hashing
            seed_id = f"seed_{persona_slug}_{len(seeds)+1:02d}"
            content_nfc = unicodedata.normalize('NFC', result.content)
            seed = StyleSeed(
                id=seed_id,
                persona_slug=persona_slug,
                topic=topic,
                content=result.content,
                word_count=result.word_count,
                sentence_count=result.sentence_count,
                paragraph_count=result.paragraph_count,
                generated_at=datetime.now().isoformat(),
                template_sha256=self.template_sha256,
                content_sha256=hashlib.sha256(content_nfc.encode('utf-8')).hexdigest()
            )
            
            seeds.append(seed)
            metadata.passed_count += 1
            metadata.topics_used.append(topic)
            
            # Add to deduplication cache
            self._add_to_dedup_cache(result.content)
        
        self.logger.info(f"Generated {len(seeds)}/{target_count} seeds for {persona_slug}")
        return seeds
    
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
    
    def save_seeds(self, seeds: List[StyleSeed], persona_slug: str):
        """Save seeds to files with atomic writes."""
        # Create output directory
        output_dir = Path(self.config['paths']['output_dir']) / persona_slug / 'seeds'
        output_dir.mkdir(parents=True, exist_ok=True)
        
        for seed in seeds:
            filename = f"{seed.id}.md"
            filepath = output_dir / filename
            
            # Create markdown content
            content = f"# Style Seed: {seed.id}\n\n"
            content += f"**Persona:** {seed.persona_slug}\n"
            content += f"**Topic:** {seed.topic}\n"
            content += f"**Generated:** {seed.generated_at}\n\n"
            content += "---\n\n"
            content += seed.content + "\n"
            
            self._atomic_write(filepath, content)
        
        self.logger.info(f"Saved {len(seeds)} seeds for {persona_slug} to {output_dir}")
        
        # Save per-persona metrics file
        self._save_persona_metrics(seeds, persona_slug)
    
    def _save_persona_metrics(self, seeds: List[StyleSeed], persona_slug: str):
        """Save per-persona metrics file for quick inspection."""
        if not seeds:
            return
        
        output_dir = Path(self.config['paths']['output_dir']) / persona_slug / 'seeds'
        metrics_path = output_dir / 'metrics.json'
        
        # Calculate persona-specific metrics
        word_counts = [seed.word_count for seed in seeds]
        topics_used = [seed.topic for seed in seeds]
        topic_counts = Counter(topics_used)
        
        persona_metrics = {
            "persona_slug": persona_slug,
            "run_id": self.run_id,
            "timestamp": datetime.now().isoformat(),
            "template_sha256": self.template_sha256,
            "total_seeds": len(seeds),
            "topics_distribution": dict(topic_counts),
            "unique_topics": len(topic_counts),
            "word_count_stats": {
                "mean": np.mean(word_counts),
                "std": np.std(word_counts),
                "min": min(word_counts),
                "max": max(word_counts)
            },
            "seeds": [{
                "id": seed.id,
                "topic": seed.topic,
                "word_count": seed.word_count,
                "sentence_count": seed.sentence_count,
                "generated_at": seed.generated_at,
                "content_sha256": seed.content_sha256
            } for seed in seeds]
        }
        
        try:
            self._atomic_write(metrics_path, json.dumps(persona_metrics, indent=2, default=str))
            self.logger.info(f"Saved persona metrics: {metrics_path}")
        except Exception as e:
            self.logger.warning(f"Failed to save persona metrics: {e}")
    
    def generate_metrics(self, all_seeds: Dict[str, List[StyleSeed]]) -> Dict[str, Any]:
        """Generate comprehensive metrics."""
        total_seeds = sum(len(seeds) for seeds in all_seeds.values())
        
        # Topic distribution
        topic_counts = defaultdict(int)
        for seeds in all_seeds.values():
            for seed in seeds:
                topic_counts[seed.topic] += 1
        
        # Word count statistics
        all_word_counts = []
        for seeds in all_seeds.values():
            all_word_counts.extend([seed.word_count for seed in seeds])
        
        word_stats = {
            'mean': np.mean(all_word_counts) if all_word_counts else 0,
            'std': np.std(all_word_counts) if all_word_counts else 0,
            'min': min(all_word_counts) if all_word_counts else 0,
            'max': max(all_word_counts) if all_word_counts else 0
        }
        
        # Per-persona metrics
        per_persona_metrics = {}
        for persona_slug, seeds in all_seeds.items():
            per_persona_metrics[persona_slug] = {
                'count': len(seeds),
                'topics': list(set(seed.topic for seed in seeds)),
                'avg_word_count': np.mean([seed.word_count for seed in seeds]) if seeds else 0
            }
        
        return {
            'run_id': self.run_id,
            'timestamp': datetime.now().isoformat(),
            'total_seeds': total_seeds,
            'personas_processed': len(all_seeds),
            'topic_distribution': dict(topic_counts),
            'word_count_stats': word_stats,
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
        self.logger.info(f"Starting style seed generation for {len(personas)} personas")
        
        all_seeds = {}
        
        for persona_slug in personas:
            # Check existing seeds for resume behavior
            output_dir = Path(self.config['paths']['output_dir']) / persona_slug / 'seeds'
            existing_count = 0
            if output_dir.exists():
                existing_count = len(list(output_dir.glob('*.md')))
            
            # Determine target count
            actual_target = target_per_persona or self.config.get('tools', {}).get('generate_style_seeds', {}).get('per_persona_target', 12)
            
            if force:
                # Force regeneration - backup and clear existing
                if output_dir.exists() and existing_count > 0:
                    backup_dir = self._create_backup_dir(persona_slug)
                    moved_count = 0
                    for existing_file in output_dir.glob('*.md'):
                        backup_file = backup_dir / existing_file.name
                        existing_file.rename(backup_file)
                        moved_count += 1
                    self.logger.info(f"Backed up {moved_count} existing seeds to {backup_dir} (--force)")
                seeds_to_generate = actual_target
            elif existing_count >= actual_target:
                # Already have enough seeds
                self.logger.info(f"Seeds complete for {persona_slug}: {existing_count}/{actual_target} (skipping)")
                continue
            else:
                # Top-up missing seeds
                seeds_to_generate = actual_target - existing_count
                self.logger.info(f"Resuming {persona_slug}: generating {seeds_to_generate} more seeds ({existing_count}/{actual_target} exist)")
            
            # Generate seeds
            seeds = self.generate_seeds_for_persona(persona_slug, seeds_to_generate)
            if seeds:
                all_seeds[persona_slug] = seeds
                self.save_seeds(seeds, persona_slug)
                
                # Update global topic usage ledger
                topics_used = [seed.topic for seed in seeds]
                self._update_topic_usage(topics_used)
        
        # Generate metrics
        metrics = self.generate_metrics(all_seeds)
        
        # Save metrics
        metrics_path = Path(self.config['paths']['logs_dir']) / f"style_seeds_metrics_{self.run_id}.json"
        self._atomic_write(metrics_path, json.dumps(metrics, indent=2, default=str))
        
        # Save updated topic usage ledger
        self._save_topic_usage_ledger()
        
        self.logger.info(f"Style seed generation complete. Metrics saved to {metrics_path}")
        return metrics


def main():
    parser = argparse.ArgumentParser(description='Generate style seeds for personas')
    parser.add_argument('--root', required=True, help='Root directory path')
    parser.add_argument('--config', help='Config file path (default: <root>/tools/config.yaml)')
    parser.add_argument('--personas', default='all', help='Personas to process: all, slug1,slug2, or pack:psychological|philosophical')
    parser.add_argument('--n-per-persona', type=int, help='Number of seeds per persona (overrides config)')
    parser.add_argument('--force', action='store_true', help='Regenerate even if seeds exist')
    parser.add_argument('--dry-run', action='store_true', help='Show what would be done without execution')
    parser.add_argument('--seed', type=int, help='Random seed (overrides config)')
    parser.add_argument('--max-concurrency', type=int, help='Maximum concurrent operations (overrides config)')
    
    args = parser.parse_args()
    
    # Determine config path
    config_path = args.config or os.path.join(args.root, 'tools', 'config.yaml')
    
    if args.dry_run:
        print(f"=== DRY RUN: Style Seed Generation ===")
        print(f"Root: {args.root}")
        print(f"Config: {config_path}")
        print(f"Personas: {args.personas}")
        print(f"Seeds per persona: {args.n_per_persona or 'from config'}")
        print(f"Force regeneration: {args.force}")
        print()
        
        # Load persona index to show what would be processed
        try:
            personas_dir = Path(args.root) / 'personas'
            index_path = personas_dir / 'persona_index.yaml'
            
            if index_path.exists():
                with open(index_path, 'r') as f:
                    persona_index = yaml.safe_load(f)
                
                if args.personas == 'all':
                    all_personas = []
                    for pack_personas in persona_index.values():
                        all_personas.extend(pack_personas)
                    personas_to_process = all_personas
                elif args.personas.startswith('pack:'):
                    pack_name = args.personas.split(':', 1)[1]
                    personas_to_process = persona_index.get(pack_name, [])
                else:
                    personas_to_process = args.personas.split(',')
                
                print(f"Would process {len(personas_to_process)} personas:")
                for persona in personas_to_process[:10]:  # Show first 10
                    print(f"  - {persona}")
                if len(personas_to_process) > 10:
                    print(f"  ... and {len(personas_to_process) - 10} more")
            else:
                print("Could not load persona index for preview")
                
        except Exception as e:
            print(f"Error during dry run analysis: {e}")
        
        print(f"\n=== Ready for Full Run ===")
        print("To proceed with generation, run without --dry-run flag")
        return
    
    try:
        # Initialize generator
        generator = StyleSeedGenerator(config_path, args.root)
        
        # Override seed if provided
        if args.seed is not None:
            random.seed(args.seed)
            np.random.seed(args.seed)
        
        # Override max concurrency if provided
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
        metrics = generator.generate(
            personas=personas_to_process,
            target_per_persona=args.n_per_persona,
            force=args.force
        )
        
        # Print summary
        print(f"\n=== Style Seed Generation Complete ===")
        print(f"Total seeds generated: {metrics['total_seeds']}")
        print(f"Personas processed: {metrics['personas_processed']}")
        print(f"Total cost: ${metrics['resource_usage']['total_cost_usd']:.4f}")
        print(f"Total tokens: {sum(metrics['resource_usage']['total_tokens'].values())}")
        
        # Show per-persona summary
        print(f"\nPer-persona results:")
        for persona, metrics_data in metrics['per_persona_metrics'].items():
            print(f"  {persona}: {metrics_data['count']} seeds, {len(metrics_data['topics'])} topics")
        
        sys.exit(0)
        
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
