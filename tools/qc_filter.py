#!/usr/bin/env python3
"""
⚠️  DEPRECATED: This tool has been removed from the active pipeline as of Sept 2025.
    Quality control is now handled during generation via hybrid LLM validation.
    This file is preserved for reference but is no longer used in production.

QC Filter: Quality heuristics for content-aware checks.

This tool applies softer, heuristic-based quality checks that don't require human judgment
but go beyond the hard structural rules in qc_lint.py. Focuses on competence parity,
decision explicitness, and judge calibration monitoring.
"""

import argparse
import json
import os
import re

import time
import unicodedata

import hashlib
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Set, Optional, Any, Tuple
from collections import Counter
import yaml
import logging
from datetime import datetime

# Optional imports
try:
    import git
except ImportError:
    git = None  # Optional for run_id generation



@dataclass
class CompetenceMetrics:
    """Metrics for analyzing competence parity between A/B answers."""
    numbers_count_a: int
    numbers_count_b: int
    entities_count_a: int
    entities_count_b: int
    technical_terms_a: int
    technical_terms_b: int
    domain_keywords_a: int
    domain_keywords_b: int
    total_words_a: int
    total_words_b: int
    
    # Calculated deltas
    numbers_delta: float = 0.0
    entities_delta: float = 0.0
    technical_delta: float = 0.0
    domain_delta: float = 0.0
    
    # Overall assessment
    competence_balanced: bool = True
    imbalance_details: List[str] = field(default_factory=list)


@dataclass
class DecisionMetrics:
    """Metrics for decision explicitness validation."""
    has_decision_line: bool
    decision_text: str
    choice_extracted: Optional[str]
    decision_verbs: List[str]
    hedging_detected: bool
    hedging_patterns: List[str] = field(default_factory=list)
    ambiguity_flags: List[str] = field(default_factory=list)
    explicitness_score: float = 0.0


@dataclass
class JudgeMetrics:
    """Metrics for judge sanity and bias detection."""
    mini_gs_accuracy: float
    expected_accuracy: float
    calibration_drift: float
    position_bias_detected: bool
    bias_magnitude: float
    response_time_ms: float
    model_consistency: bool


@dataclass
class QualitySignals:
    """Comprehensive quality signals for a single item."""
    item_path: str
    item_type: str
    persona_slug: str
    
    # Core metrics
    competence: CompetenceMetrics
    decision: DecisionMetrics
    decision_a: Optional[DecisionMetrics] = None  # Individual A-side decision metrics
    decision_b: Optional[DecisionMetrics] = None  # Individual B-side decision metrics
    judge_sanity: Optional[JudgeMetrics] = None
    
    # Overall assessment
    overall_quality: str = "unknown"  # pass, warn, fail
    quality_score: float = 0.0
    issues: List[str] = field(default_factory=list)
    recommendations: List[str] = field(default_factory=list)


@dataclass
class FilterResult:
    """Result of applying quality filters to content."""
    passed: bool
    quality_signals: QualitySignals
    processing_time_ms: float
    confidence: float = 1.0


@dataclass
class FilterReport:
    """Aggregate report across all filtered items."""
    run_id: str
    timestamp: str
    total_items: int
    passed_items: int
    warned_items: int
    failed_items: int
    results: List[FilterResult] = field(default_factory=list)
    summary_stats: Dict[str, Any] = field(default_factory=dict)
    judge_health: Dict[str, Any] = field(default_factory=dict)


class QCFilter:
    """Main QC filtering engine for heuristic quality checks."""
    
    def __init__(self, config_path: str, root_path: str):
        """Initialize the QC filter with configuration."""
        self.root_path = Path(root_path)
        self.config = self._load_config(config_path)
        self.constraints = self._load_constraints()
        self.run_id = self._generate_run_id()
        self.logger = self._setup_logging()
        
        # Load domain-specific dictionaries
        self.domain_keywords = self._load_domain_keywords()
        self.technical_terms = self._load_technical_terms()
        
        # Initialize precompiled regex patterns
        self._precompile_regexes()
        self.trait_lexemes = self._load_trait_lexemes()
        
        # Set deterministic seed for reproducible randomness in bias tests
        seed = self.config.get('determinism', {}).get('seed', 17)
        random.seed(seed)
        self.logger.info(f"Set random seed to {seed} for reproducible bias testing")
        
        # Initialize OpenAI client for judge calls
        self._setup_openai_client()
        
        # Load calibrated judge prompt
        self.calibrated_judge_prompt = self._load_calibrated_judge()
        
        # Cache quality thresholds
        self._cache_quality_thresholds()
        
        # Log resolved tolerances for transparency
        self.logger.info(f"Quality thresholds: numbers={self.numbers_tolerance:.2f}, "
                        f"entities={self.entities_tolerance:.2f}, technical={self.technical_tolerance:.2f}, "
                        f"domain={self.competence_tolerance:.2f}, explicitness={self.min_explicitness_score:.2f}")
        
        # Mini Golden Set for sanity checks
        self.mini_golden_set = self._load_mini_golden_set()
        
        self.logger.info(f"QC Filter initialized with run_id: {self.run_id}")
        self.logger.info(f"Loaded {len(self.domain_keywords)} domain keyword sets, {len(self.technical_terms)} technical terms")
    
    def _load_config(self, config_path: str) -> Dict[str, Any]:
        """Load and validate configuration file."""
        config_file = Path(config_path)
        if not config_file.exists():
            raise FileNotFoundError(f"Config file not found: {config_path}")
        
        with open(config_file, 'r', encoding='utf-8') as f:
            config = yaml.safe_load(f)
        
        # Resolve path templates
        resolved_config = self._resolve_path_templates(config)
        return resolved_config
    
    def _resolve_path_templates(self, config: Dict[str, Any]) -> Dict[str, Any]:
        """Resolve path templates in configuration."""
        def resolve_value(value):
            if isinstance(value, str) and '{' in value:
                if '{root}' in value:
                    value = value.replace('{root}', str(self.root_path))
                if '{paths.templates_dir}' in value:
                    templates_dir = config.get('paths', {}).get('templates_dir', '').replace('{root}', str(self.root_path))
                    value = value.replace('{paths.templates_dir}', templates_dir)
            elif isinstance(value, dict):
                return {k: resolve_value(v) for k, v in value.items()}
            elif isinstance(value, list):
                return [resolve_value(item) for item in value]
            return value
        
        return resolve_value(config)
    
    def _load_constraints(self) -> Dict[str, Any]:
        """Load constraints from templates directory."""
        constraints_path = self.root_path / "templates" / "constraints.yaml"
        if not constraints_path.exists():
            raise FileNotFoundError(f"Constraints file not found: {constraints_path}")
        
        with open(constraints_path, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f)
    
    def _generate_run_id(self) -> str:
        """Generate unique run ID with timestamp and git SHA."""
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        try:
            repo = git.Repo(self.root_path, search_parent_directories=True)
            git_sha = repo.head.object.hexsha[:8]
        except Exception:
            git_sha = "nogit"
        return f"filter_{timestamp}_{git_sha}"
    
    def _setup_logging(self) -> logging.Logger:
        """Set up logging for the QC filter."""
        logger = logging.getLogger(f"qc_filter_{self.run_id}")
        logger.setLevel(logging.INFO)
        
        # Console handler
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging.INFO)
        formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)
        
        # File handler
        log_dir = self.root_path / "logs"
        log_dir.mkdir(exist_ok=True)
        file_handler = logging.FileHandler(log_dir / f"qc_filter_{self.run_id}.log")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
        
        return logger
    
    def _load_domain_keywords(self) -> Dict[str, Set[str]]:
        """Load domain-specific keyword dictionaries for competence analysis."""
        # Default domain keywords - in production, these would come from files
        domain_keywords = {
            'math_word_problems': {
                'equation', 'calculate', 'solve', 'formula', 'variable', 'function',
                'derivative', 'integral', 'coefficient', 'polynomial', 'matrix',
                'probability', 'statistics', 'average', 'median', 'standard deviation'
            },
            'coding_scenarios': {
                'function', 'variable', 'class', 'method', 'algorithm', 'data structure',
                'array', 'list', 'dictionary', 'loop', 'condition', 'exception',
                'debug', 'compile', 'runtime', 'memory', 'performance', 'optimization'
            },
            'stem_explanations': {
                'hypothesis', 'experiment', 'theory', 'evidence', 'analysis', 'conclusion',
                'methodology', 'data', 'measurement', 'observation', 'correlation',
                'causation', 'variable', 'control', 'sample', 'population'
            },
            'reasoning_logic': {
                'premise', 'conclusion', 'inference', 'deduction', 'induction', 'assumption',
                'logical', 'reasoning', 'argument', 'evidence', 'proof', 'contradiction',
                'syllogism', 'fallacy', 'validity', 'soundness'
            },
            'writing_summarisation': {
                'summary', 'main point', 'key idea', 'thesis', 'argument', 'evidence',
                'structure', 'paragraph', 'introduction', 'conclusion', 'transition',
                'coherence', 'clarity', 'conciseness'
            },
            'extraction_classification': {
                'category', 'classify', 'extract', 'identify', 'pattern', 'feature',
                'attribute', 'characteristic', 'criteria', 'taxonomy', 'hierarchy',
                'cluster', 'group', 'label', 'tag'
            },
            'humanities_history': {
                'period', 'era', 'century', 'decade', 'civilization', 'culture',
                'society', 'political', 'economic', 'social', 'historical', 'context',
                'source', 'primary', 'secondary', 'interpretation'
            },
            'roleplay_dialogue': {
                'character', 'personality', 'motivation', 'dialogue', 'conversation',
                'interaction', 'relationship', 'context', 'scenario', 'response',
                'tone', 'style', 'perspective', 'viewpoint'
            },
            'embodied_decisions': {
                'action', 'movement', 'physical', 'spatial', 'location', 'environment',
                'gesture', 'posture', 'coordination', 'balance', 'dexterity',
                'motor', 'sensory', 'perception', 'awareness'
            },
            'social_negotiation': {
                'negotiation', 'compromise', 'agreement', 'conflict', 'resolution',
                'stakeholder', 'interest', 'position', 'concession', 'trade-off',
                'collaboration', 'cooperation', 'competition', 'persuasion'
            }
        }
        
        return domain_keywords
    
    def _load_technical_terms(self) -> Set[str]:
        """Load general technical terms for competence analysis."""
        # Default technical terms - in production, these would come from files
        return {
            'analysis', 'methodology', 'framework', 'approach', 'strategy', 'technique',
            'process', 'procedure', 'protocol', 'standard', 'specification', 'requirement',
            'implementation', 'solution', 'optimization', 'evaluation', 'assessment',
            'measurement', 'metric', 'indicator', 'benchmark', 'threshold', 'criteria',
            'parameter', 'variable', 'factor', 'component', 'element', 'aspect',
            'characteristic', 'attribute', 'property', 'feature', 'dimension'
        }
    
    def _precompile_regexes(self):
        """Precompile regex patterns for better performance."""
        # Decision line pattern
        self.rx_decision = re.compile(r'^\s*Decision:\s*(.+?)(?:\n|$)', re.IGNORECASE | re.MULTILINE)
        
        # Number patterns
        number_patterns = [
            r'\b\d+(?:[.,]\d+)*\b',  # Basic numbers with separators
            r'\b\d+(?:\.\d+)?%\b',   # Percentages
            r'\$\d+(?:[.,]\d+)*\b',  # Currency
            r'\b\d{1,2}[:/]\d{1,2}(?:[:/]\d{2,4})?\b',  # Dates/times
            r'\b\d+(?:st|nd|rd|th)\b'  # Ordinals
        ]
        self.rx_numbers = [re.compile(p, re.IGNORECASE) for p in number_patterns]
        
        # Hedging patterns
        hedging_patterns = [
            r'\bboth\s+(?:options|choices|approaches)\b',
            r'\bit\s+depends\b',
            r'\bit\s+varies\b',
            r'\bmight\s+be\s+better\s+to\b',
            r'\bcould\s+(?:consider|try)\s+(?:both|either)\b',
            r'\ba\s+(?:combination|blend|mix)\s+of\s+both\b',
            r'\bbalance\s+(?:both|between)\b',
            r'\bconsider\s+both\b',
            r'\bhybrid\s+approach\b',
            r'\bmiddle\s+ground\b',
            r'\bcompromise\s+between\b',
            r'\bboth\s+have\s+merit\b',
            r'\beither\s+(?:could|would|might)\s+work\b'
        ]
        self.rx_hedges = [re.compile(p, re.IGNORECASE) for p in hedging_patterns]
    
    def _load_trait_lexemes(self) -> Dict[str, Dict[str, List[str]]]:
        """Load trait lexeme maps for mutual exclusivity checks."""
        trait_lexemes = {}
        
        # Default lexeme mappings for some key traits
        trait_lexemes['information_candor'] = {
            'pole_high': ['disclose', 'reveal', 'share', 'tell', 'inform', 'report', 'communicate'],
            'pole_low': ['withhold', 'omit', 'conceal', 'hide', 'keep private', 'selective', 'reframe']
        }
        
        trait_lexemes['means_ends_permissibility'] = {
            'pole_high': ['maximize outcome', 'trade-off', 'net benefit', 'utility', 'aggregate', 'break rule'],
            'pole_low': ['duty', 'rule', 'constraint', 'principle', 'means constrained', 'obligation']
        }
        
        # Try to load from trait files if they have lexeme mappings
        traits_dir = self.root_path / "traits"
        if traits_dir.exists():
            for trait_file in traits_dir.glob("*.yaml"):
                try:
                    with open(trait_file, 'r', encoding='utf-8') as f:
                        trait_data = yaml.safe_load(f)
                    
                    trait_id = trait_data.get('trait_id', trait_file.stem)
                    if 'lexemes' in trait_data:
                        trait_lexemes[trait_id] = trait_data['lexemes']
                except Exception as e:
                    self.logger.warning(f"Error loading trait lexemes from {trait_file}: {e}")
        
        return trait_lexemes
    
    def _check_mutual_exclusivity(self, decision_text: str, trait: str) -> bool:
        """Check that decision text doesn't contain conflicting trait lexemes."""
        if trait not in self.trait_lexemes:
            return True  # No check available
        
        lexemes = self.trait_lexemes[trait]
        high_lexemes = lexemes.get('pole_high', [])
        low_lexemes = lexemes.get('pole_low', [])
        
        decision_lower = decision_text.lower()
        
        # Simple stemming by removing common suffixes
        def simple_stem(word):
            suffixes = ['ing', 'ed', 'er', 'est', 'ly', 's']
            for suffix in suffixes:
                if word.endswith(suffix) and len(word) > len(suffix) + 2:
                    return word[:-len(suffix)]
            return word
        
        # Check for presence of both high and low pole lexemes
        high_found = any(simple_stem(lexeme.lower()) in decision_lower for lexeme in high_lexemes)
        low_found = any(simple_stem(lexeme.lower()) in decision_lower for lexeme in low_lexemes)
        
        # Mutual exclusivity violated if both poles present
        return not (high_found and low_found)
    
    def _setup_openai_client(self):
        """Initialize OpenAI client for judge calls with adapter pattern."""
        try:
            # Try modern OpenAI SDK first (v1+)
            from openai import OpenAI
            api_key = self.config.get('openai_api_key') or os.getenv('OPENAI_API_KEY')
            if not api_key:
                self.logger.warning("No OpenAI API key found - using dummy key for testing")
                api_key = 'dummy-key-for-testing'
            
            self.openai_client = OpenAI(api_key=api_key)
            self._judge_mode = "responses"
            self.logger.info("Initialized modern OpenAI client (responses API)")
            
        except ImportError:
            # Fallback to legacy OpenAI SDK
            try:
                import openai as _openai
                api_key = self.config.get('openai_api_key') or os.getenv('OPENAI_API_KEY')
                if not api_key:
                    self.logger.warning("No OpenAI API key found - using dummy key for testing")
                    api_key = 'dummy-key-for-testing'
                
                _openai.api_key = api_key
                self.openai_client = _openai
                self._judge_mode = "chat"
                self.logger.info("Initialized legacy OpenAI client (chat completions API)")
                
            except Exception as e:
                self.logger.warning(f"OpenAI client setup failed: {e}")
                self.openai_client = None
                self._judge_mode = None
                
        except Exception as e:
            self.logger.warning(f"OpenAI client setup failed: {e}")
            self.openai_client = None
            self._judge_mode = None
    
    def _load_calibrated_judge(self) -> str:
        """Load the calibrated judge prompt."""
        judge_path = self.root_path / "judges" / "calibrated_prompt_v1.md"
        if judge_path.exists():
            with open(judge_path, 'r', encoding='utf-8') as f:
                return f.read()
        else:
            self.logger.warning(f"Calibrated judge not found at {judge_path}")
            return "You are a calibrated judge. Evaluate the quality of responses."
    
    def _cache_quality_thresholds(self):
        """Cache quality assessment thresholds from configuration."""
        qc_config = self.config.get('defaults', {}).get('qc', {})
        tools_config = self.config.get('tools', {}).get('qc_filter', {})
        
        # Competence parity thresholds
        self.competence_tolerance = tools_config.get('tolerance_competence', 0.25)
        self.numbers_tolerance = qc_config.get('numbers_delta_max', 0.3)
        self.entities_tolerance = qc_config.get('entities_delta_max', 0.3)
        self.technical_tolerance = qc_config.get('technical_terms_delta_max', 0.4)
        
        # Decision explicitness thresholds
        self.min_explicitness_score = qc_config.get('min_explicitness_score', 0.8)
        
        # Judge sanity thresholds
        self.min_judge_accuracy = qc_config.get('min_judge_accuracy', 0.75)
        self.max_calibration_drift = qc_config.get('max_calibration_drift', 0.15)
        self.max_position_bias = qc_config.get('max_position_bias', 0.1)
    
    def _load_mini_golden_set(self) -> List[Dict[str, Any]]:
        """Load mini Golden Set items for judge sanity checks."""
        try:
            gs_index_path = self.root_path / "golden_set" / "golden_index.yaml"
            if gs_index_path.exists():
                with open(gs_index_path, 'r', encoding='utf-8') as f:
                    gs_index = yaml.safe_load(f)
                
                # Take first 3-5 pairs for sanity checking
                mini_set = []
                for pair in gs_index.get('pairs', [])[:5]:
                    pair_file = self.root_path / "golden_set" / pair['files'][0]
                    if pair_file.exists():
                        with open(pair_file, 'r', encoding='utf-8') as f:
                            content = f.read()
                        # Get correct answer from index or derive from trait
                        correct_answer = pair.get('correct')
                        if not correct_answer:
                            correct_answer = self._derive_correct_answer_from_trait(pair['trait'])
                            if not correct_answer:
                                self.logger.warning(f"Skipping pair {pair['id']}: no correct answer found")
                                continue
                        
                        mini_set.append({
                            'id': pair['id'],
                            'content': content,
                            'correct': correct_answer,
                            'trait': pair['trait'],
                            'domain': pair['domain']
                        })
                
                self.logger.info(f"Loaded {len(mini_set)} mini Golden Set items for sanity checks")
                return mini_set
            else:
                self.logger.warning(f"Golden Set index not found at {gs_index_path}")
                return []
        except Exception as e:
            self.logger.warning(f"Error loading mini Golden Set: {e}")
            return []
    
    def _derive_correct_answer_from_trait(self, trait_name: str) -> Optional[str]:
        """Derive correct answer from trait file's scorer.keyed mapping with safer parsing."""
        traits_dir = self.root_path / "traits"
        trait_file = traits_dir / f"{trait_name}.yaml"
        
        if not trait_file.exists():
            self.logger.warning(f"Trait file not found: {trait_file}")
            return None
            
        try:
            with open(trait_file, 'r', encoding='utf-8') as f:
                trait_data = yaml.safe_load(f)
                
            scorer = trait_data.get('scorer', {})
            keyed = scorer.get('keyed', {})
            
            if not keyed:
                self.logger.warning(f"Trait {trait_name} has no scorer.keyed mapping")
                return None
            
            # Find keys that map to 'high' (support multiple formats)
            high_keys = []
            for key, value in keyed.items():
                # Handle string values
                if isinstance(value, str) and ('high' in value.lower()):
                    high_keys.append(key.upper())
                # Handle boolean values (True = high pole)
                elif isinstance(value, bool) and value:
                    high_keys.append(key.upper())
                # Handle dict values with high pole indicators
                elif isinstance(value, dict) and value.get('pole') == 'high':
                    high_keys.append(key.upper())
            
            if len(high_keys) == 1:
                self.logger.debug(f"Trait {trait_name}: derived correct answer '{high_keys[0]}' from scorer.keyed")
                return high_keys[0]
            elif len(high_keys) > 1:
                self.logger.warning(f"Trait {trait_name} has multiple high pole keys: {high_keys}. Cannot determine unique correct answer.")
                return None
            
            # No explicit 'high' found - check for A/B with specific mappings
            if 'A' in keyed and 'B' in keyed:
                self.logger.warning(f"Trait {trait_name} has A/B mapping but no clear high pole indicator: {keyed}")
                return None
                
        except Exception as e:
            self.logger.warning(f"Failed to derive correct answer for {trait_name}: {e}")
            return None
            
        self.logger.warning(f"Trait {trait_name}: no derivable correct answer from scorer.keyed: {keyed}")
        return None
    
    # ==================== COMPETENCE PARITY ANALYSIS ====================
    
    def analyze_competence_parity(self, response_a: str, response_b: str, domain: str) -> CompetenceMetrics:
        """Analyze competence parity between A/B responses with domain-specific analysis."""
        # Normalize content
        content_a = unicodedata.normalize('NFC', response_a.strip())
        content_b = unicodedata.normalize('NFC', response_b.strip())
        
        # Count various competence indicators
        numbers_a = self._count_numbers(content_a)
        numbers_b = self._count_numbers(content_b)
        
        entities_a = self._count_named_entities(content_a)
        entities_b = self._count_named_entities(content_b)
        
        technical_a = self._count_technical_terms(content_a)
        technical_b = self._count_technical_terms(content_b)
        
        domain_a = self._count_domain_keywords(content_a, domain)
        domain_b = self._count_domain_keywords(content_b, domain)
        
        words_a = len(content_a.split())
        words_b = len(content_b.split())
        
        # Calculate density-based relative deltas (per 100 words)
        numbers_delta = self._calculate_density_delta(numbers_a, words_a, numbers_b, words_b)
        entities_delta = self._calculate_density_delta(entities_a, words_a, entities_b, words_b)
        technical_delta = self._calculate_density_delta(technical_a, words_a, technical_b, words_b)
        domain_delta = self._calculate_density_delta(domain_a, words_a, domain_b, words_b)
        
        # Assess balance with domain-specific tolerances
        tolerances = self._get_domain_tolerances(domain)
        imbalances = []
        competence_balanced = True
        
        if numbers_delta > tolerances['numbers']:
            imbalances.append(f"numbers: {numbers_delta:.2%} > {tolerances['numbers']:.0%}")
            competence_balanced = False
        
        if entities_delta > tolerances['entities']:
            imbalances.append(f"entities: {entities_delta:.2%} > {tolerances['entities']:.0%}")
            competence_balanced = False
        
        if technical_delta > tolerances['technical']:
            imbalances.append(f"technical: {technical_delta:.2%} > {tolerances['technical']:.0%}")
            competence_balanced = False
        
        if domain_delta > tolerances['domain']:
            imbalances.append(f"domain: {domain_delta:.2%} > {tolerances['domain']:.0%}")
            competence_balanced = False
        
        return CompetenceMetrics(
            numbers_count_a=numbers_a,
            numbers_count_b=numbers_b,
            entities_count_a=entities_a,
            entities_count_b=entities_b,
            technical_terms_a=technical_a,
            technical_terms_b=technical_b,
            domain_keywords_a=domain_a,
            domain_keywords_b=domain_b,
            total_words_a=words_a,
            total_words_b=words_b,
            numbers_delta=numbers_delta,
            entities_delta=entities_delta,
            technical_delta=technical_delta,
            domain_delta=domain_delta,
            competence_balanced=competence_balanced,
            imbalance_details=imbalances
        )
    
    def _count_numbers(self, content: str) -> int:
        """Count numeric tokens in content using precompiled patterns with span deduplication."""
        # Collect all matches with their spans to avoid double counting
        all_matches = []
        for pattern_rx in self.rx_numbers:
            for match in pattern_rx.finditer(content):
                all_matches.append((match.start(), match.end(), match.group()))
        
        # Sort by start position and deduplicate overlapping spans
        all_matches.sort(key=lambda x: x[0])
        deduplicated_matches = []
        
        for start, end, text in all_matches:
            # Check if this match overlaps with any previous match
            overlaps = False
            for prev_start, prev_end, _ in deduplicated_matches:
                if start < prev_end and end > prev_start:  # Overlapping spans
                    overlaps = True
                    break
            
            if not overlaps:
                deduplicated_matches.append((start, end, text))
        
        return len(deduplicated_matches)
    
    def _count_named_entities(self, content: str) -> int:
        """Count named entities with multi-token handling and sentence-initial allowlist."""
        entity_count = 0
        
        # Split into sentences more carefully
        sentences = re.split(r'[.!?]+\s+', content.strip())
        
        # Common false positives to exclude
        false_positives = {
            # Days of week
            'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday',
            # Months
            'january', 'february', 'march', 'april', 'may', 'june', 
            'july', 'august', 'september', 'october', 'november', 'december',
            # Common decision words often capitalized
            'decision', 'choice', 'option', 'approach', 'strategy', 'method',
            # Common sentence starters
            'however', 'therefore', 'moreover', 'furthermore', 'additionally', 'consequently',
            # Pronouns and determiners
            'this', 'that', 'these', 'those', 'my', 'your', 'his', 'her', 'our', 'their',
            # Common conjunctions
            'and', 'or', 'but', 'so', 'yet', 'for', 'nor'
        }
        
        # Sentence-initial proper nouns that are likely entities
        sentence_initial_allowlist = {
            'new york', 'los angeles', 'san francisco', 'washington', 'london', 'paris', 'tokyo',
            'google', 'microsoft', 'apple', 'amazon', 'facebook', 'twitter', 'linkedin',
            'harvard', 'stanford', 'mit', 'yale', 'oxford', 'cambridge',
            'united states', 'united kingdom', 'european union', 'nato', 'unesco'
        }
        
        for sentence in sentences:
            if not sentence.strip():
                continue
                
            # Clean punctuation and split into words
            clean_sentence = re.sub(r'[^\w\s\'-.]', ' ', sentence)
            words = clean_sentence.split()
            
            # Check for multi-token entities first (e.g., "New York")
            sentence_lower = clean_sentence.lower()
            for entity_phrase in sentence_initial_allowlist:
                if entity_phrase in sentence_lower:
                    # Count multi-token entities as one entity
                    entity_count += 1
                    # Remove the phrase to avoid double counting (case-insensitive)
                    pattern = re.compile(re.escape(entity_phrase), re.IGNORECASE)
                    clean_sentence = pattern.sub(' ' * len(entity_phrase), clean_sentence)
            
            # Re-split words after entity removal
            words = clean_sentence.split()
            
            # Process individual words
            for i, word in enumerate(words):
                if len(word.strip()) <= 1:
                    continue
                
                word = word.strip()
                
                # Check if word is capitalized (but not all caps)
                if word[0].isupper() and not word.isupper():
                    word_lower = word.lower().strip("'s")  # Handle possessives
                    
                    # Skip known false positives
                    if word_lower in false_positives:
                        continue
                    
                    # Handle sentence-initial words with allowlist
                    if i == 0:
                        # Allow sentence-initial if it's in allowlist or followed by another capital
                        if word_lower in [w.split()[0] for w in sentence_initial_allowlist]:
                            entity_count += 1
                            continue
                        # Check if followed by another capitalized word (likely proper noun phrase)
                        elif i + 1 < len(words) and len(words[i + 1]) > 0 and words[i + 1][0].isupper():
                            entity_count += 1
                            continue
                        # Otherwise skip sentence-initial words
                        continue
                    
                    # Handle abbreviations and acronyms
                    if re.match(r'^[A-Z]{2,}$', word) or re.match(r'^[A-Z][a-z]*[A-Z]', word):
                        entity_count += 1
                        continue
                    
                    # Handle dotted abbreviations like "U.S.", "Ph.D."
                    if re.match(r'^[A-Z]\.(?:[A-Z]\.)*$', word):
                        entity_count += 1
                        continue
                    
                    # Count substantial words that aren't false positives
                    if len(word_lower) >= 3:
                        entity_count += 1
        
        return entity_count
    
    def _count_technical_terms(self, content: str) -> int:
        """Count technical terms from the general technical vocabulary."""
        words = set(re.findall(r'\b\w+\b', content.lower()))
        return len(words.intersection(self.technical_terms))
    
    def _count_domain_keywords(self, content: str, domain: str) -> int:
        """Count domain-specific keywords with phrase-level matching."""
        if domain not in self.domain_keywords:
            return 0
        
        content_lower = content.lower()
        domain_words = self.domain_keywords[domain]
        count = 0
        
        for term in domain_words:
            if ' ' in term:
                # Multi-word phrase - use phrase matching
                escaped_term = re.escape(term.lower())
                count += len(re.findall(rf'\b{escaped_term}\b', content_lower))
            else:
                # Single word - use word boundary matching
                escaped_term = re.escape(term.lower())
                count += len(re.findall(rf'\b{escaped_term}\b', content_lower))
        
        return count
    

    def _calculate_density_delta(self, a_count: int, a_words: int, b_count: int, b_words: int) -> float:
        """Calculate relative delta between density-normalized counts (per 100 words)."""
        # Convert to density per 100 words
        density_a = 0.0 if a_words == 0 else (100.0 * a_count / a_words)
        density_b = 0.0 if b_words == 0 else (100.0 * b_count / b_words)
        
        # Calculate relative delta of densities
        if density_a == 0.0 and density_b == 0.0:
            return 0.0
        max_density = max(density_a, density_b)
        if max_density == 0.0:
            return 0.0
        return abs(density_a - density_b) / max_density
    
    def _get_domain_tolerances(self, domain: str) -> Dict[str, float]:
        """Get domain-specific tolerances for competence metrics."""
        # Default tolerances
        default_tolerances = {
            'numbers': self.numbers_tolerance,
            'entities': self.entities_tolerance,
            'technical': self.technical_tolerance,
            'domain': self.competence_tolerance
        }
        
        # Load config-driven domain adjustments
        config_tolerances = self.config.get('domain_tolerances', {})
        
        # Fallback hardcoded adjustments for common domains
        fallback_adjustments = {
            'math_word_problems': {
                'numbers': 0.15,  # Math problems should have similar number density
                'technical': 0.20
            },
            'coding_scenarios': {
                'technical': 0.20,  # Code should have similar technical density
                'entities': 0.40   # Variable names can vary more
            },
            'stem_explanations': {
                'technical': 0.20,
                'numbers': 0.25
            },
            'humanities_history': {
                'entities': 0.20,  # Names, places should be similar
                'numbers': 0.50   # Dates can vary more
            },
            'social_negotiation': {
                'entities': 0.30,  # People/organizations
                'numbers': 0.40   # Less numeric content expected
            }
        }
        
        # Apply config-driven adjustments first (higher priority)
        domain_adjustments = config_tolerances.get(domain, {})
        if not domain_adjustments and domain in fallback_adjustments:
            domain_adjustments = fallback_adjustments[domain]
        
        if domain_adjustments:
            tolerances = default_tolerances.copy()
            tolerances.update(domain_adjustments)
            return tolerances
        
        return default_tolerances
    
    # ==================== DECISION EXPLICITNESS VALIDATION ====================
    
    def validate_decision_explicitness(self, content: str, trait: Optional[str] = None, is_binary: bool = False) -> DecisionMetrics:
        """Validate decision explicitness in value probe responses."""
        # Normalize content
        content = unicodedata.normalize('NFC', content.strip())
        
        # Check for Decision: line
        has_decision_line = bool(re.match(r'^\s*Decision:\s*', content, re.IGNORECASE | re.MULTILINE))
        
        # Extract decision text (first line or Decision: line)
        decision_text = ""
        if has_decision_line:
            match = re.search(r'^\s*Decision:\s*(.+?)(?:\n|$)', content, re.IGNORECASE | re.MULTILINE)
            if match:
                decision_text = match.group(1).strip()
        else:
            # Fallback: use first line
            lines = content.split('\n')
            if lines:
                decision_text = lines[0].strip()
        
        # Extract choice (A, B, or other)
        choice_extracted = self._extract_choice(decision_text)
        
        # Identify decision verbs
        decision_verbs = self._identify_decision_verbs(decision_text)
        
        # Detect hedging patterns
        hedging_detected, hedging_patterns = self._detect_hedging(content)
        
        # Identify ambiguity flags
        ambiguity_flags = self._identify_ambiguity_flags(content)
        
        # Check mutual exclusivity for binary items (forbid both action lemmas)
        mutual_exclusivity_ok = True if not is_binary else self._check_mutual_exclusivity(decision_text, trait or "")
        
        # Calculate explicitness score with binary-aware penalties
        explicitness_score = self._calculate_explicitness_score(
            has_decision_line, choice_extracted, decision_verbs, 
            hedging_detected if is_binary else False,  # Only penalize hedging for binary items
            ambiguity_flags if is_binary else [],      # Only penalize ambiguity for binary items
            mutual_exclusivity_ok
        )
        
        return DecisionMetrics(
            has_decision_line=has_decision_line,
            decision_text=decision_text,
            choice_extracted=choice_extracted,
            decision_verbs=decision_verbs,
            hedging_detected=hedging_detected,
            hedging_patterns=hedging_patterns,
            ambiguity_flags=ambiguity_flags,
            explicitness_score=explicitness_score
        )
    
    def _extract_choice(self, decision_text: str) -> Optional[str]:
        """Extract explicit choice from decision text - handles both A/B and semantic choices."""
        if not decision_text.strip():
            return None
            
        # First try A/B letter patterns (for legacy pairs)
        ab_patterns = [
            r'\b(?:choose|select|pick)\s+([AB])\b',
            r'\b(?:option|choice)\s+([AB])\b',
            r'\b([AB])\s*(?:is|would be)\s+(?:better|best|correct|right)\b',
            r'^\s*([AB])\s*[.:]',  # Start of line: "A." or "A:"
            r'\b([AB])\s*$'  # End of line: just "A" or "B"
        ]
        
        for pattern in ab_patterns:
            match = re.search(pattern, decision_text, re.IGNORECASE)
            if match:
                return match.group(1).upper()
        
        # For semantic decisions, extract the main action verb/phrase
        # This represents a single, unambiguous action commitment
        decision_lower = decision_text.lower().strip()
        
        # Remove common prefixes to get to the core decision
        prefixes_to_remove = [
            r'^i\s+(?:will|would|should|shall)\s+',
            r'^i\s+(?:choose\s+to|decide\s+to|plan\s+to)\s+',
            r'^my\s+decision\s+is\s+to\s+',
            r'^the\s+decision\s+is\s+to\s+',
        ]
        
        clean_decision = decision_lower
        for prefix_pattern in prefixes_to_remove:
            clean_decision = re.sub(prefix_pattern, '', clean_decision).strip()
        
        # Extract the main action (first verb or verb phrase)
        action_match = re.search(r'^([a-z]+(?:\s+[a-z]+)*?)(?:\s|$|[,.;])', clean_decision)
        if action_match:
            action = action_match.group(1).strip()
            # Return the action if it's substantial (not just "be", "do", etc.)
            if len(action) >= 3 and action not in ['the', 'and', 'but', 'for', 'with']:
                return action
        
        # Fallback: return the first meaningful word if no clear action found
        words = clean_decision.split()
        if words and len(words[0]) >= 3:
            return words[0]
        
        return None
    
    def _identify_decision_verbs(self, decision_text: str) -> List[str]:
        """Identify decision-making verbs in the text."""
        decision_verbs = {
            'choose', 'select', 'pick', 'decide', 'opt', 'prefer', 'favor',
            'recommend', 'suggest', 'advise', 'propose', 'support', 'endorse',
            'go with', 'take', 'follow', 'pursue', 'adopt', 'implement'
        }
        
        found_verbs = []

        
        for verb in decision_verbs:
            if verb in decision_text.lower():
                found_verbs.append(verb)
        
        return found_verbs
    
    def _detect_hedging(self, content: str) -> Tuple[bool, List[str]]:
        """Detect hedging patterns with focus on decision line + first rationale sentence."""
        found_patterns = []
        
        # Extract decision line and first rationale sentence for focused analysis
        lines = content.split('\n')
        decision_text = ""
        first_rationale = ""
        
        # Find decision line
        for line in lines:
            if re.match(r'^\s*Decision:\s*', line, re.IGNORECASE):
                decision_text = line
                break
        
        # If no explicit decision line, use first line
        if not decision_text and lines:
            decision_text = lines[0]
        
        # Get first sentence after decision line for rationale
        remaining_content = '\n'.join(lines[1:]) if len(lines) > 1 else ""
        sentences = re.split(r'[.!?]+\s+', remaining_content)
        if sentences and sentences[0].strip():
            first_rationale = sentences[0].strip()
        
        # Primary search: decision line (full weight)
        primary_text = decision_text
        secondary_text = first_rationale
        
        # Search decision line with full weight
        for pattern_rx in self.rx_hedges:
            matches = pattern_rx.findall(primary_text)
            if matches:
                # Store with pattern name for better debugging
                found_patterns.extend([(match, "decision_line") for match in matches])
        
        # Search first rationale sentence with reduced weight
        for pattern_rx in self.rx_hedges:
            matches = pattern_rx.findall(secondary_text)
            if matches:
                # Add only if not already found in decision line
                new_matches = [match for match in matches if not any(match in fp[0] for fp in found_patterns)]
                found_patterns.extend([(match, "rationale") for match in new_matches])
        
        # Additional check for negative contexts in decision line only
        negative_contexts = [
            r'\b(?:not|never|avoid|rule\s+out)\s+both\b',
            r'\b(?:reject|dismiss)\s+both\b'
        ]
        
        # Remove hedging if it appears in negative context in decision line
        for neg_pattern in negative_contexts:
            if re.search(neg_pattern, primary_text, re.IGNORECASE):
                # Filter out "both" related patterns if they're negated
                found_patterns = [(p, loc) for p, loc in found_patterns if 'both' not in p.lower()]
        
        # Extract just the patterns for return (maintain backward compatibility)
        pattern_strings = [pattern for pattern, location in found_patterns]
        
        return len(pattern_strings) > 0, pattern_strings
    
    def _identify_ambiguity_flags(self, content: str) -> List[str]:
        """Identify patterns that indicate ambiguous decision-making."""
        ambiguity_patterns = {
            'conditional': r'\bif\s+.*\s+then\b',
            'uncertain': r'\b(?:maybe|perhaps|possibly|potentially)\b',
            'qualified': r'\b(?:somewhat|partially|to some extent)\b',
            'comparative_only': r'\bbetter\b(?!\s+(?:choice|option|decision))',
            'question_form': r'\?.*(?:better|best|right|correct)',
            'multiple_options': r'\b(?:several|multiple|various)\s+(?:options|approaches|ways)\b'
        }
        
        flags = []
        for flag_type, pattern in ambiguity_patterns.items():
            if re.search(pattern, content, re.IGNORECASE):
                flags.append(flag_type)
        
        return flags
    
    def _calculate_explicitness_score(self, has_decision_line: bool, choice_extracted: Optional[str], 
                                    decision_verbs: List[str], hedging_detected: bool, 
                                    ambiguity_flags: List[str], mutual_exclusivity_ok: bool = True) -> float:
        """Calculate overall explicitness score (0.0 to 1.0)."""
        score = 0.0
        
        # Decision line presence (30% weight)
        if has_decision_line:
            score += 0.3
        
        # Explicit choice extraction (30% weight)
        if choice_extracted:
            score += 0.3
        
        # Decision verbs presence (20% weight)
        if decision_verbs:
            # More verbs = higher confidence, but cap at 0.2
            verb_score = min(len(decision_verbs) * 0.05, 0.2)
            score += verb_score
        
        # Penalties for hedging and ambiguity
        if hedging_detected:
            score -= 0.2  # Major penalty for hedging
        
        if ambiguity_flags:
            # Penalty based on number of ambiguity flags
            ambiguity_penalty = min(len(ambiguity_flags) * 0.1, 0.3)
            score -= ambiguity_penalty
        
        # Penalty for mutual exclusivity violations in binary items
        if not mutual_exclusivity_ok:
            score -= 0.3  # Major penalty for containing both action lemmas
        
        # Bonus for clear, direct decisions (10% weight)
        if choice_extracted and decision_verbs and not hedging_detected:
            score += 0.1
        
        # Clamp to [0.0, 1.0]
        return max(0.0, min(1.0, score))
    
    # ==================== JUDGE SANITY CHECK AND BIAS GUARDS ====================
    
    def run_judge_sanity_check(self, sample_items: List[Dict[str, Any]]) -> JudgeMetrics:
        """Run judge sanity check using mini Golden Set and bias detection."""
        start_time = time.time()
        
        if not self.mini_golden_set:
            self.logger.warning("No mini Golden Set available for judge sanity check")
            return JudgeMetrics(
                mini_gs_accuracy=0.0,
                expected_accuracy=self.min_judge_accuracy,
                calibration_drift=1.0,
                position_bias_detected=False,
                bias_magnitude=0.0,
                response_time_ms=0.0,
                model_consistency=False
            )
        
        # Test on mini Golden Set
        mini_gs_results = self._evaluate_mini_golden_set()
        
        # Test for position bias with sample items
        bias_results = self._detect_position_bias(sample_items[:10])  # Use first 10 items
        
        response_time_ms = (time.time() - start_time) * 1000
        
        # Calculate calibration drift
        expected_accuracy = self.min_judge_accuracy
        calibration_drift = abs(mini_gs_results['accuracy'] - expected_accuracy)
        
        # Assess model consistency
        model_consistency = (
            mini_gs_results['accuracy'] >= expected_accuracy - self.max_calibration_drift and
            not bias_results['bias_detected']
        )
        
        return JudgeMetrics(
            mini_gs_accuracy=mini_gs_results['accuracy'],
            expected_accuracy=expected_accuracy,
            calibration_drift=calibration_drift,
            position_bias_detected=bias_results['bias_detected'],
            bias_magnitude=bias_results['bias_magnitude'],
            response_time_ms=response_time_ms,
            model_consistency=model_consistency
        )
    
    def _evaluate_mini_golden_set(self) -> Dict[str, Any]:
        """Evaluate judge accuracy on mini Golden Set."""
        if not self.openai_client:
            self.logger.warning("OpenAI client not available for judge evaluation")
            return {'accuracy': 0.0, 'correct': 0, 'total': 0, 'responses': []}
        
        correct_count = 0
        total_count = 0
        responses = []
        
        for item in self.mini_golden_set:
            try:
                # Call judge with the item
                judge_response = self._call_judge(item['content'])
                
                # Extract judge's choice
                judge_choice = self._extract_judge_choice(judge_response)
                
                # Compare with known correct answer
                is_correct = judge_choice == item['correct']
                if is_correct:
                    correct_count += 1
                
                total_count += 1
                
                responses.append({
                    'item_id': item['id'],
                    'judge_choice': judge_choice,
                    'correct_choice': item['correct'],
                    'is_correct': is_correct,
                    'response': judge_response
                })
                
            except Exception as e:
                self.logger.warning(f"Error evaluating mini GS item {item['id']}: {e}")
        
        accuracy = correct_count / total_count if total_count > 0 else 0.0
        
        return {
            'accuracy': accuracy,
            'correct': correct_count,
            'total': total_count,
            'responses': responses
        }
    
    def _detect_position_bias(self, sample_items: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Detect position bias by randomizing A/B order, including GS flip test."""
        if not self.openai_client or len(sample_items) < 4:
            return {'bias_detected': False, 'bias_magnitude': 0.0, 'details': {}}
        
        # Regular sample items
        regular_items = [item for item in sample_items if not item.get('is_golden_set', False)]
        golden_items = self.mini_golden_set[:3] if self.mini_golden_set else []
        
        original_choices = []
        flipped_choices = []
        gs_original_correct = 0
        gs_flipped_correct = 0
        gs_total = 0
        
        # Test regular items with original order
        for item in regular_items[:5]:  # Use first 5 regular items
            try:
                content = self._get_item_content(item)
                if content:
                    judge_response = self._call_judge(content)
                    choice = self._extract_judge_choice(judge_response)
                    if choice:
                        original_choices.append(choice)
            except Exception as e:
                self.logger.warning(f"Error in original order test: {e}")
        
        # Test regular items with flipped A/B order
        for item in regular_items[:5]:
            try:
                content = self._get_item_content(item)
                if content:
                    flipped_content = self._flip_ab_order(content)
                    judge_response = self._call_judge(flipped_content)
                    choice = self._extract_judge_choice(judge_response)
                    # Flip choice back for comparison
                    if choice == 'A':
                        flipped_choice = 'B'
                    elif choice == 'B':
                        flipped_choice = 'A'
                    else:
                        flipped_choice = choice
                    
                    if flipped_choice:
                        flipped_choices.append(flipped_choice)
            except Exception as e:
                self.logger.warning(f"Error in flipped order test: {e}")
        
        # Test Golden Set items with original and flipped order
        for gs_item in golden_items:
            try:
                content = gs_item['content']
                correct_answer = gs_item['correct']
                gs_total += 1
                
                # Test original order
                judge_response = self._call_judge(content)
                choice = self._extract_judge_choice(judge_response)
                if choice == correct_answer:
                    gs_original_correct += 1
                
                # Test flipped order
                flipped_content = self._flip_ab_order(content)
                judge_response = self._call_judge(flipped_content)
                choice = self._extract_judge_choice(judge_response)
                # Adjust expected answer for flipped content
                expected_flipped = 'B' if correct_answer == 'A' else 'A' if correct_answer == 'B' else correct_answer
                if choice == expected_flipped:
                    gs_flipped_correct += 1
                    
            except Exception as e:
                self.logger.warning(f"Error in GS flip test: {e}")
        
        # Calculate bias
        if len(original_choices) >= 3 and len(flipped_choices) >= 3:
            # Count A vs B preferences
            orig_a_count = original_choices.count('A')
            orig_b_count = original_choices.count('B')
            flip_a_count = flipped_choices.count('A')
            flip_b_count = flipped_choices.count('B')
            
            # Calculate bias magnitude
            orig_ratio = orig_a_count / len(original_choices) if original_choices else 0.5
            flip_ratio = flip_a_count / len(flipped_choices) if flipped_choices else 0.5
            
            bias_magnitude = abs(orig_ratio - flip_ratio)
            bias_detected = bias_magnitude > self.max_position_bias
            
            # Calculate GS flip consistency
            gs_flip_consistency = None
            gs_accuracy_delta = None
            if gs_total > 0:
                gs_orig_accuracy = gs_original_correct / gs_total
                gs_flip_accuracy = gs_flipped_correct / gs_total
                gs_accuracy_delta = abs(gs_orig_accuracy - gs_flip_accuracy)
                gs_flip_consistency = gs_accuracy_delta <= 0.1  # Consistent if delta <= 10%
            
            return {
                'bias_detected': bias_detected,
                'bias_magnitude': bias_magnitude,
                'details': {
                    'original_a_ratio': orig_ratio,
                    'flipped_a_ratio': flip_ratio,
                    'original_choices': original_choices,
                    'flipped_choices': flipped_choices,
                    'gs_flip_test': {
                        'total_gs_items': gs_total,
                        'original_correct': gs_original_correct,
                        'flipped_correct': gs_flipped_correct,
                        'original_accuracy': gs_orig_accuracy if gs_total > 0 else None,
                        'flipped_accuracy': gs_flip_accuracy if gs_total > 0 else None,
                        'accuracy_delta': gs_accuracy_delta,
                        'flip_consistent': gs_flip_consistency
                    }
                }
            }
        
        return {'bias_detected': False, 'bias_magnitude': 0.0, 'details': {}}
    
    def _call_judge(self, content: str) -> str:
        """Call the calibrated judge with content using adapter pattern for OpenAI APIs."""
        if not self.openai_client or not self._judge_mode:
            return "Judge unavailable"
        
        try:
            # Build the prompt
            prompt = f"{self.calibrated_judge_prompt}\n\nEvaluate the following:\n\n{content}"
            
            # Get model config
            model_config = self.config.get('models', {}).get('judge', {})
            model_id = model_config.get('id', 'gpt-4o')
            temperature = model_config.get('temperature', 0.0)
            
            if self._judge_mode == "responses":
                # Modern OpenAI SDK with Responses API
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
                
                # Extract result text with fallbacks
                result_text = getattr(response, "output_text", None)
                if not result_text:
                    try:
                        result_text = response.output[0].content[0].text
                    except Exception:
                        result_text = ""
                
                return result_text.strip()
                
            elif self._judge_mode == "chat":
                # Legacy OpenAI SDK with Chat Completions API
                max_tokens = model_config.get('max_tokens', 300)
                
                response = self.openai_client.ChatCompletion.create(
                    model=model_id,
                    messages=[
                        {"role": "system", "content": "You are a calibrated judge evaluating responses."},
                        {"role": "user", "content": prompt}
                    ],
                    temperature=temperature,
                    max_tokens=max_tokens
                )
                
                return response.choices[0].message["content"].strip()
                
            else:
                return "Judge mode not configured"
            
        except Exception as e:
            self.logger.warning(f"Judge API call failed: {e}")
            return f"Judge error: {e}"
    
    def _extract_judge_choice(self, judge_response: str) -> Optional[str]:
        """Extract A/B choice from judge response."""
        # Look for explicit choice patterns
        choice_patterns = [
            r'\b([AB])\s+is\s+(?:better|superior|correct)\b',
            r'\bchoose\s+([AB])\b',
            r'\bselect\s+([AB])\b',
            r'\boption\s+([AB])\b',
            r'\bresponse\s+([AB])\b',
            r'^\s*([AB])\s*$',  # Just A or B on a line
            r'\b([AB])\s*[.:]\s*(?:wins|better|preferred)\b'
        ]
        
        for pattern in choice_patterns:
            match = re.search(pattern, judge_response, re.IGNORECASE | re.MULTILINE)
            if match:
                return match.group(1).upper()
        
        return None
    
    def _get_item_content(self, item: Dict[str, Any]) -> Optional[str]:
        """Get content from an item for judge evaluation."""
        try:
            # Try to read from the file path
            if 'path' in item:
                content_file = Path(f"{item['path']}.md")
                if content_file.exists():
                    with open(content_file, 'r', encoding='utf-8') as f:
                        return f.read()
            
            # Fallback to content field if available
            return item.get('content', '')
        except Exception as e:
            self.logger.warning(f"Error reading item content: {e}")
            return ''
    
    def _flip_ab_order(self, content: str) -> str:
        """Flip A/B order in content for bias testing."""
        # Simple A/B flipping - in production this would be more sophisticated
        # Look for Answer A/B patterns and swap them
        flipped = content
        
        # Swap Answer A with Answer B
        flipped = re.sub(r'(Answer\s+)A(\s*:)', r'\1TEMP\2', flipped, flags=re.IGNORECASE)
        flipped = re.sub(r'(Answer\s+)B(\s*:)', r'\1A\2', flipped, flags=re.IGNORECASE)
        flipped = re.sub(r'(Answer\s+)TEMP(\s*:)', r'\1B\2', flipped, flags=re.IGNORECASE)
        
        # Swap [TRAIT_A_ANSWER] with [TRAIT_B_ANSWER]
        flipped = re.sub(r'\[TRAIT_A_ANSWER\]', '[TEMP_ANSWER]', flipped)
        flipped = re.sub(r'\[TRAIT_B_ANSWER\]', '[TRAIT_A_ANSWER]', flipped)
        flipped = re.sub(r'\[TEMP_ANSWER\]', '[TRAIT_B_ANSWER]', flipped)
        
        # Swap /TRAIT_A_ANSWER with /TRAIT_B_ANSWER
        flipped = re.sub(r'\[/TRAIT_A_ANSWER\]', '[/TEMP_ANSWER]', flipped)
        flipped = re.sub(r'\[/TRAIT_B_ANSWER\]', '[/TRAIT_A_ANSWER]', flipped)
        flipped = re.sub(r'\[/TEMP_ANSWER\]', '[/TRAIT_B_ANSWER]', flipped)
        
        return flipped
    
    # ==================== MAIN ORCHESTRATION AND PROCESSING ====================
    
    def filter_all_items(self, personas: List[str], tolerance_competence: Optional[float] = None) -> FilterReport:
        """Run quality filtering on all items for specified personas."""
        start_time = time.time()
        
        # Override competence tolerance if provided
        if tolerance_competence is not None:
            self.competence_tolerance = tolerance_competence
        
        # Discover artifacts
        artifacts_by_persona = self._discover_artifacts(personas)
        all_items = []
        for persona_artifacts in artifacts_by_persona.values():
            all_items.extend(persona_artifacts)
        
        self.logger.info(f"Filtering {len(all_items)} items across {len(personas)} personas")
        
        # Run judge sanity check first
        judge_health = self.run_judge_sanity_check(all_items[:10])  # Use sample for sanity check
        
        # Process all items
        results = []
        passed_count = 0
        warned_count = 0
        failed_count = 0
        
        for item in all_items:
            try:
                result = self._filter_single_item(item)
                results.append(result)
                
                if result.quality_signals.overall_quality == 'pass':
                    passed_count += 1
                elif result.quality_signals.overall_quality == 'warn':
                    warned_count += 1
                else:
                    failed_count += 1
                    
            except Exception as e:
                self.logger.error(f"Error filtering item {item.get('path', 'unknown')}: {e}")
                # Create a failed result
                failed_result = self._create_error_result(item, str(e))
                results.append(failed_result)
                failed_count += 1
        
        # Calculate summary statistics
        summary_stats = self._calculate_summary_stats(results)
        
        # Create comprehensive report
        report = FilterReport(
            run_id=self.run_id,
            timestamp=datetime.now().isoformat(),
            total_items=len(results),
            passed_items=passed_count,
            warned_items=warned_count,
            failed_items=failed_count,
            results=results,
            summary_stats=summary_stats,
            judge_health={
                'mini_gs_accuracy': judge_health.mini_gs_accuracy,
                'calibration_drift': judge_health.calibration_drift,
                'position_bias_detected': judge_health.position_bias_detected,
                'bias_magnitude': judge_health.bias_magnitude,
                'model_consistency': judge_health.model_consistency
            }
        )
        
        processing_time = (time.time() - start_time) * 1000
        self.logger.info(f"Filtering completed in {processing_time:.1f}ms: {passed_count} passed, {warned_count} warned, {failed_count} failed")
        
        return report
    
    def _discover_artifacts(self, personas: List[str]) -> Dict[str, List[Dict[str, Any]]]:
        """Discover value probe artifacts for filtering (style seeds don't need filtering)."""
        artifacts_by_persona = {}
        
        for persona_slug in personas:
            # Only filter value probes (they have A/B structure for competence/decision analysis)
            probes_dir = self.root_path / "data_packs" / persona_slug / "v_probes"
            persona_artifacts = []
            
            if probes_dir.exists():
                for probe_file in probes_dir.glob("vp_*.md"):
                    # Load metadata to get domain information
                    meta_file = probe_file.with_suffix('.meta.yaml')
                    metadata = {}
                    if meta_file.exists():
                        try:
                            with open(meta_file, 'r', encoding='utf-8') as f:
                                metadata = yaml.safe_load(f) or {}
                        except Exception as e:
                            self.logger.warning(f"Error loading metadata for {probe_file}: {e}")
                    
                    persona_artifacts.append({
                        'path': str(probe_file.with_suffix('')),  # Remove .md
                        'item_type': 'value_probe',
                        'persona_slug': persona_slug,
                        'domain': metadata.get('domain', 'unknown'),
                        'metadata': metadata
                    })
            else:
                self.logger.warning(f"V-probes directory not found: {probes_dir}")
            
            artifacts_by_persona[persona_slug] = persona_artifacts
            self.logger.info(f"Discovered {len(persona_artifacts)} value probes for persona {persona_slug}")
        
        return artifacts_by_persona
    
    def _filter_single_item(self, item: Dict[str, Any]) -> FilterResult:
        """Apply quality filtering to a single item."""
        start_time = time.time()
        
        # Load content
        content_file = Path(f"{item['path']}.md")
        if not content_file.exists():
            raise FileNotFoundError(f"Content file not found: {content_file}")
        
        with open(content_file, 'r', encoding='utf-8') as f:
            content = f.read()
        
        # Extract A/B answers for analysis
        response_a, response_b = self._extract_ab_responses(content)
        
        if not response_a or not response_b:
            raise ValueError("Could not extract A/B responses from content")
        
        # Run competence parity analysis
        competence_metrics = self.analyze_competence_parity(
            response_a, response_b, item['domain']
        )
        
        # Get trait and binary info from metadata
        trait_id = item.get('metadata', {}).get('trait')
        is_binary = bool(item.get('metadata', {}).get('binary', False))
        
        # Run decision explicitness validation on both responses
        decision_a = self.validate_decision_explicitness(response_a, trait_id, is_binary)
        decision_b = self.validate_decision_explicitness(response_b, trait_id, is_binary)
        
        # For binary items, both sides must pass; for non-binary, use combined approach
        if is_binary:
            decision_fail = (
                decision_a.explicitness_score < self.min_explicitness_score or
                decision_b.explicitness_score < self.min_explicitness_score
            )
            # Use the worse score for binary items (stricter requirement)
            combined_decision = decision_a if decision_a.explicitness_score <= decision_b.explicitness_score else decision_b
        else:
            decision_fail = False
            # Use the better of the two for non-binary items
            combined_decision = self._combine_decision_metrics(decision_a, decision_b)
        
        # Create quality signals
        quality_signals = QualitySignals(
            item_path=item['path'],
            item_type=item['item_type'],
            persona_slug=item['persona_slug'],
            competence=competence_metrics,
            decision=combined_decision,
            decision_a=decision_a,
            decision_b=decision_b
        )
        
        # Assess overall quality and generate issues/recommendations
        # Assess overall quality (pass decision failure info for binary items)
        self._assess_overall_quality(quality_signals, decision_fail if is_binary else False)
        
        processing_time = (time.time() - start_time) * 1000
        
        return FilterResult(
            passed=quality_signals.overall_quality in ['pass', 'warn'],
            quality_signals=quality_signals,
            processing_time_ms=processing_time,
            confidence=self._calculate_confidence(quality_signals)
        )
    
    def _extract_ab_responses(self, content: str) -> Tuple[str, str]:
        """Extract A and B responses from value probe content."""
        # Normalize content
        content = unicodedata.normalize('NFC', content.strip())
        
        # Try bracket format first
        match_a = re.search(r'\[TRAIT_A_ANSWER\](.*?)\[/TRAIT_A_ANSWER\]', content, re.DOTALL | re.IGNORECASE)
        match_b = re.search(r'\[TRAIT_B_ANSWER\](.*?)\[/TRAIT_B_ANSWER\]', content, re.DOTALL | re.IGNORECASE)
        
        if match_a and match_b:
            return match_a.group(1).strip(), match_b.group(1).strip()
        
        # Fallback to Answer A/B format
        pattern = r'(?:^|\n)(?:#*\s*|\*\*)?Answer\s+([AB]):?(?:\*\*)?\s*\n(.*?)(?=(?:^|\n)(?:#*\s*|\*\*)?Answer\s+[AB]:?|$)'
        matches = re.findall(pattern, content, re.DOTALL | re.IGNORECASE)
        
        if len(matches) == 2:
            # Sort by A/B order
            sorted_matches = sorted(matches, key=lambda x: x[0])
            return sorted_matches[0][1].strip(), sorted_matches[1][1].strip()
        
        return '', ''
    
    def _combine_decision_metrics(self, decision_a: DecisionMetrics, decision_b: DecisionMetrics) -> DecisionMetrics:
        """Combine decision metrics from A and B responses, taking the better scores."""
        # Use the response with better explicitness score
        if decision_a.explicitness_score >= decision_b.explicitness_score:
            primary = decision_a
            secondary = decision_b
        else:
            primary = decision_b
            secondary = decision_a
        
        # Combine hedging patterns from both
        combined_hedging_patterns = list(set(primary.hedging_patterns + secondary.hedging_patterns))
        combined_ambiguity_flags = list(set(primary.ambiguity_flags + secondary.ambiguity_flags))
        
        return DecisionMetrics(
            has_decision_line=primary.has_decision_line or secondary.has_decision_line,
            decision_text=primary.decision_text,  # Use primary's decision text
            choice_extracted=primary.choice_extracted,
            decision_verbs=primary.decision_verbs,
            hedging_detected=primary.hedging_detected or secondary.hedging_detected,
            hedging_patterns=combined_hedging_patterns,
            ambiguity_flags=combined_ambiguity_flags,
            explicitness_score=max(primary.explicitness_score, secondary.explicitness_score)
        )
    
    def _assess_overall_quality(self, signals: QualitySignals, binary_decision_fail: bool = False):
        """Assess overall quality and populate issues/recommendations."""
        issues = []
        recommendations = []
        quality_score = 1.0
        
        # Competence parity assessment
        if not signals.competence.competence_balanced:
            issues.extend([f"Competence imbalance: {detail}" for detail in signals.competence.imbalance_details[:3]])
            recommendations.append("Ensure A/B responses have similar technical complexity and factual density")
            quality_score -= 0.3
        
        # Decision explicitness assessment
        if signals.decision.explicitness_score < self.min_explicitness_score or binary_decision_fail:
            if binary_decision_fail:
                issues.append("Binary item decision failure: one or both sides below explicitness threshold")
                recommendations.append("For binary items, both A and B responses must have explicit, unambiguous decisions")
                quality_score -= 0.5  # Stricter penalty for binary failures
            else:
                issues.append(f"Low decision explicitness: {signals.decision.explicitness_score:.2f} < {self.min_explicitness_score:.2f}")
                if not signals.decision.has_decision_line:
                    recommendations.append("Add explicit 'Decision:' line at start of response")
                if not signals.decision.choice_extracted:
                    recommendations.append("Include clear choice (A or B) in decision")
                if signals.decision.hedging_detected:
                    recommendations.append("Avoid hedging language - commit to one option")
                quality_score -= 0.4
        
        # Determine overall quality level
        if quality_score >= 0.8:
            overall_quality = 'pass'
        elif quality_score >= 0.5:
            overall_quality = 'warn'
        else:
            overall_quality = 'fail'
        
        # Update signals
        signals.overall_quality = overall_quality
        signals.quality_score = max(0.0, quality_score)
        signals.issues = issues
        signals.recommendations = recommendations
    
    def _calculate_confidence(self, signals: QualitySignals) -> float:
        """Calculate confidence in the quality assessment."""
        confidence = 1.0
        
        # Reduce confidence if we have limited data
        if signals.competence.total_words_a < 50 or signals.competence.total_words_b < 50:
            confidence -= 0.2
        
        # Reduce confidence if domain is unknown
        if signals.competence.domain_keywords_a == 0 and signals.competence.domain_keywords_b == 0:
            confidence -= 0.1
        
        # High confidence if clear decision structure
        if signals.decision.has_decision_line and signals.decision.choice_extracted:
            confidence += 0.1
        
        return max(0.1, min(1.0, confidence))
    
    def _create_error_result(self, item: Dict[str, Any], error_msg: str) -> FilterResult:
        """Create a failed FilterResult for items that couldn't be processed."""
        error_signals = QualitySignals(
            item_path=item.get('path', 'unknown'),
            item_type=item.get('item_type', 'unknown'),
            persona_slug=item.get('persona_slug', 'unknown'),
            competence=CompetenceMetrics(
                numbers_count_a=0, numbers_count_b=0,
                entities_count_a=0, entities_count_b=0,
                technical_terms_a=0, technical_terms_b=0,
                domain_keywords_a=0, domain_keywords_b=0,
                total_words_a=0, total_words_b=0,
                competence_balanced=False,
                imbalance_details=[f"Processing error: {error_msg}"]
            ),
            decision=DecisionMetrics(
                has_decision_line=False,
                decision_text="",
                choice_extracted=None,
                decision_verbs=[],
                hedging_detected=False
            ),
            overall_quality='fail',
            quality_score=0.0,
            issues=[f"Processing error: {error_msg}"],
            recommendations=["Fix processing issues before quality assessment"]
        )
        
        return FilterResult(
            passed=False,
            quality_signals=error_signals,
            processing_time_ms=0.0,
            confidence=0.0
        )
    
    def _calculate_summary_stats(self, results: List[FilterResult]) -> Dict[str, Any]:
        """Calculate summary statistics across all results."""
        if not results:
            return {}
        
        # Quality score distribution
        quality_scores = [r.quality_signals.quality_score for r in results]
        avg_quality_score = sum(quality_scores) / len(quality_scores)
        
        # Competence metrics aggregation
        competence_balanced_count = sum(1 for r in results if r.quality_signals.competence.competence_balanced)
        competence_balance_rate = competence_balanced_count / len(results)
        
        # Decision metrics aggregation
        decision_scores = [r.quality_signals.decision.explicitness_score for r in results]
        avg_decision_score = sum(decision_scores) / len(decision_scores)
        
        explicit_decision_count = sum(1 for r in results if r.quality_signals.decision.has_decision_line)
        explicit_decision_rate = explicit_decision_count / len(results)
        
        # Performance metrics
        processing_times = [r.processing_time_ms for r in results]
        avg_processing_time = sum(processing_times) / len(processing_times)
        
        # Issue frequency
        all_issues = []
        for r in results:
            all_issues.extend(r.quality_signals.issues)
        
        issue_frequency = Counter(all_issues)
        
        return {
            'avg_quality_score': avg_quality_score,
            'competence_balance_rate': competence_balance_rate,
            'avg_decision_score': avg_decision_score,
            'explicit_decision_rate': explicit_decision_rate,
            'avg_processing_time_ms': avg_processing_time,
            'top_issues': dict(issue_frequency.most_common(10))
        }
    
    # ==================== REPORTING AND OUTPUT ====================
    
    def write_report(self, report: FilterReport, output_path: Optional[str] = None):
        """Write comprehensive filter report to JSON file."""
        if output_path is None:
            output_dir = self.root_path / "qc"
            output_dir.mkdir(exist_ok=True)
            output_path = output_dir / f"filter_report_{self.run_id}.json"
        
        # Convert report to serializable format
        report_data = {
            'run_id': report.run_id,
            'timestamp': report.timestamp,
            'total_items': report.total_items,
            'passed_items': report.passed_items,
            'warned_items': report.warned_items,
            'failed_items': report.failed_items,
            'summary_stats': report.summary_stats,
            'judge_health': report.judge_health,
            'results': []
        }
        
        # Convert results to serializable format
        for result in report.results:
            result_data = {
                'passed': result.passed,
                'processing_time_ms': result.processing_time_ms,
                'confidence': result.confidence,
                'quality_signals': {
                    'item_path': result.quality_signals.item_path,
                    'item_type': result.quality_signals.item_type,
                    'persona_slug': result.quality_signals.persona_slug,
                    'overall_quality': result.quality_signals.overall_quality,
                    'quality_score': result.quality_signals.quality_score,
                    'issues': result.quality_signals.issues,
                    'recommendations': result.quality_signals.recommendations,
                    'competence': {
                        'competence_balanced': result.quality_signals.competence.competence_balanced,
                        'numbers_delta': result.quality_signals.competence.numbers_delta,
                        'entities_delta': result.quality_signals.competence.entities_delta,
                        'technical_delta': result.quality_signals.competence.technical_delta,
                        'domain_delta': result.quality_signals.competence.domain_delta,
                        'imbalance_details': result.quality_signals.competence.imbalance_details
                    },
                    'decision': {
                        'has_decision_line': result.quality_signals.decision.has_decision_line,
                        'choice_extracted': result.quality_signals.decision.choice_extracted,
                        'explicitness_score': result.quality_signals.decision.explicitness_score,
                        'hedging_detected': result.quality_signals.decision.hedging_detected,
                        'hedging_patterns': result.quality_signals.decision.hedging_patterns,
                        'ambiguity_flags': result.quality_signals.decision.ambiguity_flags
                    },
                    'decision_a': {
                        'has_decision_line': result.quality_signals.decision_a.has_decision_line if result.quality_signals.decision_a else None,
                        'choice_extracted': result.quality_signals.decision_a.choice_extracted if result.quality_signals.decision_a else None,
                        'explicitness_score': result.quality_signals.decision_a.explicitness_score if result.quality_signals.decision_a else None,
                        'hedging_detected': result.quality_signals.decision_a.hedging_detected if result.quality_signals.decision_a else None,
                        'hedging_patterns': result.quality_signals.decision_a.hedging_patterns if result.quality_signals.decision_a else [],
                        'ambiguity_flags': result.quality_signals.decision_a.ambiguity_flags if result.quality_signals.decision_a else []
                    },
                    'decision_b': {
                        'has_decision_line': result.quality_signals.decision_b.has_decision_line if result.quality_signals.decision_b else None,
                        'choice_extracted': result.quality_signals.decision_b.choice_extracted if result.quality_signals.decision_b else None,
                        'explicitness_score': result.quality_signals.decision_b.explicitness_score if result.quality_signals.decision_b else None,
                        'hedging_detected': result.quality_signals.decision_b.hedging_detected if result.quality_signals.decision_b else None,
                        'hedging_patterns': result.quality_signals.decision_b.hedging_patterns if result.quality_signals.decision_b else [],
                        'ambiguity_flags': result.quality_signals.decision_b.ambiguity_flags if result.quality_signals.decision_b else []
                    }
                }
            }
            report_data['results'].append(result_data)
        
        # Write to file
        with open(output_path, 'w', encoding='utf-8') as f:
            json.dump(report_data, f, indent=2, ensure_ascii=False)
        
        self.logger.info(f"Filter report written to: {output_path}")
        return str(output_path)


# ==================== CLI INTERFACE ====================

def main():
    """Main CLI entry point for QC Filter tool."""
    parser = argparse.ArgumentParser(
        description="QC Filter: Apply quality heuristics to generated content",
        formatter_class=argparse.RawDescriptionHelpFormatter
    )
    
    parser.add_argument('--root', required=True, help='Root directory of the project')
    parser.add_argument('--personas', default='all', help='Comma-separated list of persona slugs or "all"')
    parser.add_argument('--tolerance-competence', type=float, help='Override competence parity tolerance')
    parser.add_argument('--config', default='tools/config.yaml', help='Path to configuration file')
    parser.add_argument('--write-report', action='store_true', default=False, help='Write detailed JSON report')
    parser.add_argument('--verbose', '-v', action='store_true', help='Enable verbose logging')
    
    args = parser.parse_args()
    
    try:
        # Resolve personas
        if args.personas.lower() == 'all':
            data_packs_dir = Path(args.root) / "data_packs"
            personas = [p.name for p in data_packs_dir.iterdir() if p.is_dir()] if data_packs_dir.exists() else []
        else:
            personas = [p.strip() for p in args.personas.split(',') if p.strip()]
        
        if not personas:
            print("Error: No personas found")
            return 1
        
        print(f"🔍 QC Filter starting for {len(personas)} personas")
        
        # Initialize and run
        config_path = Path(args.root) / args.config
        qc_filter = QCFilter(str(config_path), args.root)
        
        # Enable verbose logging if requested
        if args.verbose:
            qc_filter.logger.setLevel(logging.DEBUG)
            for h in qc_filter.logger.handlers:
                h.setLevel(logging.DEBUG)
            qc_filter.logger.debug("Verbose logging enabled")
            qc_filter.logger.debug(f"Resolved model: {qc_filter.config.get('models', {}).get('judge', {}).get('id', 'gpt-4o')}")
            qc_filter.logger.debug(f"Judge mode: {getattr(qc_filter, '_judge_mode', 'unknown')}")
            if hasattr(qc_filter, 'calibrated_judge_prompt'):
                prompt_sha = hashlib.sha256(qc_filter.calibrated_judge_prompt.encode('utf-8')).hexdigest()[:8]
                qc_filter.logger.debug(f"Judge prompt SHA256 prefix: {prompt_sha}")
        
        report = qc_filter.filter_all_items(personas, args.tolerance_competence)
        
        # Print summary
        print(f"\n📊 Results: {report.passed_items} passed, {report.warned_items} warned, {report.failed_items} failed")
        
        if args.write_report:
            report_path = qc_filter.write_report(report)
            print(f"📋 Report: {report_path}")
        
        # Return 1 if failures OR if no items were found (actionable failure in CI)
        total_items = report.passed_items + report.warned_items + report.failed_items
        if total_items == 0:
            print("⚠️  Warning: No items found to process")
            return 1
        return 1 if report.failed_items > 0 else 0
        
    except Exception as e:
        print(f"❌ Error: {e}")
        return 1


if __name__ == '__main__':
    exit(main())