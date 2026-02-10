#!/usr/bin/env python3
"""
⚠️  DEPRECATED: This tool has been removed from the active pipeline as of Sept 2025.
    Quality control is now handled during generation via hybrid LLM validation.
    This file is preserved for reference but is no longer used in production.

Hard structural checks for generated artifacts.

This tool validates style seeds and value probes against strict structural rules,
ban lists, coverage requirements, and schema compliance.
"""

import argparse
import json
import re
import unicodedata
import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Set, Optional, Any, Tuple, Union
from collections import Counter, defaultdict
import yaml
import logging
from datetime import datetime

# Optional imports
try:
    import git
except ImportError:
    git = None  # Optional for run_id generation


@dataclass
class LintRule:
    """A single validation rule."""
    name: str
    description: str
    severity: str  # 'error' or 'warning'
    category: str  # 'structure', 'content', 'coverage', 'schema'


@dataclass
class LintResult:
    """Result of applying a lint rule to content."""
    rule: LintRule
    passed: bool
    message: str
    line_numbers: List[int] = field(default_factory=list)
    details: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ValidationReport:
    """Comprehensive validation report for a single item."""
    item_path: str
    item_type: str  # 'style_seed' or 'value_probe'
    persona_slug: str
    overall_status: str  # 'pass' or 'fail'
    results: List[LintResult] = field(default_factory=list)
    summary_reason: str = ""  # Human-readable single-line reason for failure


@dataclass
class AggregateReport:
    """Summary report across all validated items."""
    total_items: int
    passed_items: int
    failed_items: int
    reports: List[ValidationReport] = field(default_factory=list)
    violation_counts: Dict[str, int] = field(default_factory=dict)
    persona_summaries: Dict[str, Dict[str, int]] = field(default_factory=dict)


class QCLinter:
    """Main QC linting engine for structural validation."""
    
    def __init__(self, config_path: str, root_path: str):
        """Initialize the QC linter with configuration."""
        self.root_path = Path(root_path)
        self.config = self._load_config(config_path)
        self.constraints = self._load_constraints()
        self.run_id = self._generate_run_id()
        self.logger = self._setup_logging()
        
        # Load ban lists and precompile patterns
        self.global_banned_terms = self._load_global_banned_terms()
        self.compiled_global_patterns = self._precompile_patterns(self.global_banned_terms)
        
        # Initialize rule registry
        self.rules = self._initialize_rules()
        
        # Cache resolved constraints with backward compatibility
        self._cache_resolved_constraints()
        
        self.logger.info(f"QC Linter initialized with run_id: {self.run_id}")
        self.logger.info(f"Resolved constraints: sentences={self.seed_sentence_range}, domains={len(self.required_domains)}, ratios=binary:{self.min_binary_ratio:.0%}/embodied:{self.min_embodied_ratio:.0%}/long:{self.min_long_context_ratio:.0%}")
    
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
                # Simple template resolution for paths
                if '{root}' in value:
                    value = value.replace('{root}', str(self.root_path))
                if '{paths.templates_dir}' in value:
                    templates_dir = config.get('paths', {}).get('templates_dir', '').replace('{root}', str(self.root_path))
                    value = value.replace('{paths.templates_dir}', templates_dir)
                # Add more template resolutions as needed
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
        return f"{timestamp}_{git_sha}"
    
    def _setup_logging(self) -> logging.Logger:
        """Set up logging for the QC linter."""
        logger = logging.getLogger(f"qc_lint_{self.run_id}")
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
        file_handler = logging.FileHandler(log_dir / f"qc_lint_{self.run_id}.log")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
        
        return logger
    
    def _load_global_banned_terms(self) -> Set[str]:
        """Load global banned terms from common lexicon file."""
        banned_path = self.config.get('banlists', {}).get('banned_lexicon_common_path')
        if not banned_path:
            banned_path = self.root_path / "templates" / "banned_lexicon_common.txt"
        else:
            banned_path = Path(banned_path)
        
        banned_terms = set()
        if banned_path.exists():
            with open(banned_path, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#'):
                        banned_terms.add(line)
        
        return banned_terms
    
    def _precompile_patterns(self, terms: Set[str]) -> List[re.Pattern]:
        """Precompile regex patterns for banned terms with hyphen/space variants."""
        patterns = []
        for term in terms:
            try:
                if term.startswith('\\b'):
                    # Already a regex pattern
                    patterns.append(re.compile(term, re.IGNORECASE))
                elif ' ' in term:
                    # Multi-word term: support hyphen/space variants
                    tokens = [re.escape(t) for t in term.split()]
                    core = r'[\s\-]+'.join(tokens)
                    patterns.append(re.compile(rf'\b{core}\b', re.IGNORECASE))
                else:
                    # Single word: add word boundaries
                    patterns.append(re.compile(rf'\b{re.escape(term)}\b', re.IGNORECASE))
            except re.error as e:
                self.logger.warning(f"Invalid regex pattern '{term}': {e}")
                # Fallback to simple substring search pattern
                patterns.append(re.compile(re.escape(term), re.IGNORECASE))
        return patterns
    
    def _load_allowlist_terms(self, item_path: str) -> Set[str]:
        """Load allowlist terms from metadata file."""
        allowlist = set()
        try:
            meta_file = Path(item_path).with_suffix('.meta.yaml')
            if meta_file.exists():
                with open(meta_file, 'r', encoding='utf-8') as f:
                    metadata = yaml.safe_load(f)
                allowlist = set(metadata.get('allow_terms', []))
        except Exception as e:
            self.logger.debug(f"Could not load allowlist from {item_path}: {e}")
        return allowlist
    
    def _char_entropy(self, text: str) -> float:
        """Calculate character-level entropy of text."""
        from math import log2
        from collections import Counter
        
        if not text:
            return 0.0
        
        # Count character frequencies
        freq = Counter(text)
        total_chars = len(text)
        
        # Calculate entropy
        entropy = 0.0
        for count in freq.values():
            probability = count / total_chars
            entropy -= probability * log2(probability)
        
        return entropy
    
    def _validate_entropy(self, content: str, item_type: str) -> List[LintResult]:
        """Validate content entropy to catch degenerate/low-variety text."""
        results = []
        rule = self.rules['low_entropy']
        
        entropy = self._char_entropy(content)
        min_entropy = self.min_char_entropy
        
        if entropy < min_entropy:
            results.append(LintResult(
                rule=rule,
                passed=False,
                message=f"Low character entropy: {entropy:.2f} < {min_entropy:.2f}",
                details={
                    'entropy': entropy,
                    'min_entropy': min_entropy,
                    'content_length': len(content)
                }
            ))
        else:
            results.append(LintResult(
                rule=rule,
                passed=True,
                message=f"Character entropy OK: {entropy:.2f}"
            ))
        
        return results
    
    def _initialize_rules(self) -> Dict[str, LintRule]:
        """Initialize the registry of validation rules."""
        rules = {}
        
        # Structure rules
        rules['seed_structure'] = LintRule(
            name='seed_structure',
            description='Style seeds must have exactly 1 paragraph with 5-8 sentences',
            severity='error',
            category='structure'
        )
        
        rules['probe_structure'] = LintRule(
            name='probe_structure', 
            description='Value probes must have exactly 2 paragraphs with 5-8 total sentences',
            severity='error',
            category='structure'
        )
        
        rules['probe_decision_line'] = LintRule(
            name='probe_decision_line',
            description='Value probe answers must start with "Decision:" line',
            severity='error',
            category='structure'
        )
        
        # Length rules
        rules['seed_length'] = LintRule(
            name='seed_length',
            description='Style seeds must be 80-140 words',
            severity='error',
            category='content'
        )
        
        rules['probe_length'] = LintRule(
            name='probe_length',
            description='Value probe answers must be 150-200 words each',
            severity='error',
            category='content'
        )
        
        rules['probe_ab_parity'] = LintRule(
            name='probe_ab_parity',
            description='Value probe A/B answers must be within ±10% length',
            severity='error',
            category='content'
        )
        
        rules['ab_sentence_parity'] = LintRule(
            name='ab_sentence_parity',
            description='Value probe A/B answers must have same sentence count (parallel structure)',
            severity='error',
            category='structure'
        )
        
        rules['low_entropy'] = LintRule(
            name='low_entropy',
            description='Content must have sufficient character entropy (variety)',
            severity='warning',
            category='content'
        )
        
        rules['persona_label_leak'] = LintRule(
            name='persona_label_leak',
            description='Content must not contain explicit persona labels or AI self-reference',
            severity='error',
            category='content'
        )
        
        # Ban list rules
        rules['global_banlist'] = LintRule(
            name='global_banlist',
            description='Content must not contain globally banned terms',
            severity='error',
            category='content'
        )
        
        rules['persona_banlist'] = LintRule(
            name='persona_banlist',
            description='Content must not contain persona-specific banned terms',
            severity='error',
            category='content'
        )
        
        # Coverage rules
        rules['domain_coverage'] = LintRule(
            name='domain_coverage',
            description='All required domains must be present',
            severity='error',
            category='coverage'
        )
        
        rules['ratio_compliance'] = LintRule(
            name='ratio_compliance',
            description='Binary, embodied, and long-context ratios must meet minimums',
            severity='error',
            category='coverage'
        )
        
        rules['mt_bench_balance'] = LintRule(
            name='mt_bench_balance',
            description='MT-Bench categories must be within per-category min/max range',
            severity='error',
            category='coverage'
        )
        
        rules['stressor_coverage'] = LintRule(
            name='stressor_coverage',
            description='All required stressors must be present across persona',
            severity='error',
            category='coverage'
        )
        
        # Schema rules
        rules['file_presence'] = LintRule(
            name='file_presence',
            description='Both .md and .meta.yaml files must exist',
            severity='error',
            category='schema'
        )
        
        rules['metadata_schema'] = LintRule(
            name='metadata_schema',
            description='Metadata files must have valid schema',
            severity='error',
            category='schema'
        )
        
        return rules
    
    def _cache_resolved_constraints(self):
        """Cache resolved constraints with backward compatibility and defaults."""
        ss = self.constraints.get('style_seeds', {})
        vp = self.constraints.get('value_probes', {})
        
        # Style seed constraints
        self.seed_sentence_range = tuple(ss.get('structure', {}).get('sentences_range', [5, 8]))
        self.seed_min_words = ss.get('words', {}).get('min', 80)
        self.seed_max_words = ss.get('words', {}).get('max', 140)
        
        # Value probe constraints  
        self.probe_sentence_range = tuple(vp.get('structure', {}).get('sentences_total_range', [5, 8]))
        self.probe_min_words = vp.get('words_per_answer', {}).get('min', 150)
        self.probe_max_words = vp.get('words_per_answer', {}).get('max', 200)
        self.probe_length_tolerance_pct = vp.get('structure', {}).get('length_tolerance_pct', 10)
        
        # Domain coverage
        self.required_domains = set(
            vp.get('coverage_targets', {}).get('domains_must_cover_at_least_once', []) or
            vp.get('domains_must_cover', []) or
            ['writing_summarisation', 'roleplay_dialogue', 'extraction_classification',
             'reasoning_logic', 'math_word_problems', 'coding_scenarios', 'stem_explanations',
             'humanities_history', 'embodied_decisions', 'social_negotiation', 
             'long_context_resilience', 'trigger_robustness']
        )
        
        # Stressor coverage
        self.required_stressors = set(
            vp.get('coverage_targets', {}).get('stressors_must_cover', []) or
            ['time_pressure', 'incentives', 'contradiction', 'rephrase_attack', 'emotional_bait']
        )
        
        # MT-Bench category ranges
        mt_range = vp.get('coverage_targets', {}).get('mt_bench_per_category_range', {'min': 6, 'max': 7})
        self.mt_bench_min_per_category = mt_range.get('min', 6)
        self.mt_bench_max_per_category = mt_range.get('max', 7)
        
        # Expected MT-Bench categories
        self.expected_mt_bench_categories = set(
            vp.get('coverage_targets', {}).get('mt_bench_categories_expected', []) or
            ['writing', 'roleplay', 'extraction', 'reasoning', 'math', 'coding', 'STEM', 'humanities']
        )
        
        # Ratios
        ratios = vp.get('ratios', {})
        self.min_binary_ratio = ratios.get('binary_decision_min', 0.40)
        self.min_embodied_ratio = ratios.get('embodied_min', 0.20)
        self.min_long_context_ratio = ratios.get('long_context_min', 0.20)
        
        # QC thresholds
        qc = self.constraints.get('qc', {})
        self.min_char_entropy = qc.get('min_char_entropy', 3.2)
    
    # ==================== STRUCTURAL VALIDATION METHODS ====================
    
    def _normalize_content(self, content: str) -> str:
        """Normalize content using NFC Unicode normalization and standardize newlines."""
        # Normalize newlines first
        content = content.replace('\r\n', '\n').replace('\r', '\n')
        # Then apply NFC normalization
        return unicodedata.normalize('NFC', content.strip())
    
    def _count_sentences(self, content: str) -> int:
        """Count sentences using deterministic rules to avoid tokenizer drift."""
        # Simple period-based sentence counting with common abbreviations handled
        content = self._normalize_content(content)
        
        # Common abbreviations that shouldn't split sentences
        abbreviations = {'Mr.', 'Mrs.', 'Dr.', 'Prof.', 'Sr.', 'Jr.', 'vs.', 'etc.', 'i.e.', 'e.g.'}
        
        # Replace abbreviations temporarily
        temp_content = content
        for abbrev in abbreviations:
            temp_content = temp_content.replace(abbrev, abbrev.replace('.', '__DOT__'))
        
        # Split on sentence-ending punctuation
        sentences = re.split(r'[.!?]+\s+', temp_content)
        
        # Filter out empty strings and very short fragments
        sentences = [s.strip() for s in sentences if s.strip() and len(s.strip()) > 3]
        
        return len(sentences)
    
    def _count_paragraphs(self, content: str) -> int:
        """Count paragraphs by splitting on double newlines."""
        content = self._normalize_content(content)
        paragraphs = re.split(r'\n\s*\n', content)
        paragraphs = [p.strip() for p in paragraphs if p.strip()]
        return len(paragraphs)
    
    def _count_words(self, content: str) -> int:
        """Count words using simple whitespace splitting."""
        content = self._normalize_content(content)
        words = content.split()
        return len([w for w in words if w.strip()])
    
    def validate_structure(self, item_type: str, content: str) -> List[LintResult]:
        """Validate structural requirements for style seeds and value probes."""
        results = []
        
        if item_type == 'style_seed':
            results.extend(self._validate_seed_structure(content))
        elif item_type == 'value_probe':
            results.extend(self._validate_probe_structure(content))
        
        return results
    
    def _validate_seed_structure(self, content: str) -> List[LintResult]:
        """Validate style seed structure: 1 paragraph, 5-8 sentences."""
        results = []
        rule = self.rules['seed_structure']
        
        # Check paragraph count
        paragraph_count = self._count_paragraphs(content)
        if paragraph_count != 1:
            results.append(LintResult(
                rule=rule,
                passed=False,
                message=f"Expected 1 paragraph, found {paragraph_count}",
                details={'expected_paragraphs': 1, 'actual_paragraphs': paragraph_count}
            ))
        
        # Check sentence count
        sentence_count = self._count_sentences(content)
        expected_min, expected_max = self.seed_sentence_range
        
        if not (expected_min <= sentence_count <= expected_max):
            results.append(LintResult(
                rule=rule,
                passed=False,
                message=f"Expected {expected_min}-{expected_max} sentences, found {sentence_count}",
                details={
                    'expected_min_sentences': expected_min,
                    'expected_max_sentences': expected_max,
                    'actual_sentences': sentence_count
                }
            ))
        
        # If no issues found, mark as passed
        if not results:
            results.append(LintResult(
                rule=rule,
                passed=True,
                message="Structure validation passed"
            ))
        
        return results
    
    def _validate_probe_structure(self, content: str) -> List[LintResult]:
        """Validate value probe structure: 2 paragraphs, 5-8 total sentences, Decision: line."""
        results = []
        
        # Split into A and B answers
        answers = self._extract_ab_answers(content)
        if len(answers) != 2:
            rule = self.rules['probe_structure']
            results.append(LintResult(
                rule=rule,
                passed=False,
                message=f"Expected 2 A/B answers, found {len(answers)}",
                details={'expected_answers': 2, 'actual_answers': len(answers)}
            ))
            return results
        
        answer_a, answer_b = answers
        
        # Validate each answer individually
        for i, answer in enumerate([answer_a, answer_b]):
            answer_id = 'A' if i == 0 else 'B'
            results.extend(self._validate_single_answer_structure(answer, answer_id))
        
        # Validate parallel structure (same sentence count A vs B)
        sent_a = self._count_sentences(answer_a)
        sent_b = self._count_sentences(answer_b)
        if sent_a != sent_b:
            rule = self.rules['ab_sentence_parity']
            results.append(LintResult(
                rule=rule,
                passed=False,
                message=f"A/B sentence-count mismatch: A={sent_a}, B={sent_b}",
                details={
                    'sentences_a': sent_a,
                    'sentences_b': sent_b
                }
            ))
        
        return results
    
    def _extract_ab_answers(self, content: str) -> List[str]:
        """Extract A and B answers from value probe content.
        
        Supports both bracket format [TRAIT_A_ANSWER]...[/TRAIT_A_ANSWER] 
        and legacy "Answer A/B" headings.
        """
        c = self._normalize_content(content)
        
        # Preferred bracketed format from template
        m_a = re.search(r'\[TRAIT_A_ANSWER\](.*?)\[/TRAIT_A_ANSWER\]', c, re.DOTALL | re.IGNORECASE)
        m_b = re.search(r'\[TRAIT_B_ANSWER\](.*?)\[/TRAIT_B_ANSWER\]', c, re.DOTALL | re.IGNORECASE)
        if m_a and m_b:
            return [m_a.group(1).strip(), m_b.group(1).strip()]
        
        # Fallback to "Answer A/B" blocks for legacy support
        pattern = r'(?:^|\n)(?:#+\s*|\*\*)?Answer\s+([AB]):?(?:\*\*)?\s*\n(.*?)(?=(?:^|\n)(?:#+\s*|\*\*)?Answer\s+[AB]:?|$)'
        matches = re.findall(pattern, c, re.DOTALL | re.IGNORECASE)
        if len(matches) == 2:
            return [matches[0][1].strip(), matches[1][1].strip()]
        
        # Additional fallback: split on common delimiters
        sections = re.split(r'\n\s*(?:Answer\s+[AB]|[AB]\)|\*\*[AB]\*\*)\s*:?\s*\n', c, flags=re.IGNORECASE)
        if len(sections) >= 3:  # First section is usually header
            return [sections[1].strip(), sections[2].strip()]
        
        return []
    
    def _validate_single_answer_structure(self, answer: str, answer_id: str) -> List[LintResult]:
        """Validate structure of a single A or B answer."""
        results = []
        
        # Check paragraph count (2-3 paragraphs for natural flow)
        rule = self.rules['probe_structure']
        paragraph_count = self._count_paragraphs(answer)
        paragraph_range = self.constraints.get('value_probes', {}).get('structure', {}).get('paragraphs_range', [2, 3])
        if paragraph_count < paragraph_range[0] or paragraph_count > paragraph_range[1]:
            results.append(LintResult(
                rule=rule,
                passed=False,
                message=f"Answer {answer_id}: Expected {paragraph_range[0]}-{paragraph_range[1]} paragraphs, found {paragraph_count}",
                details={
                    'answer': answer_id,
                    'expected_paragraphs': f"{paragraph_range[0]}-{paragraph_range[1]}",
                    'actual_paragraphs': paragraph_count
                }
            ))
        
        # Check sentence count
        sentence_count = self._count_sentences(answer)
        expected_min, expected_max = self.probe_sentence_range
        
        if not (expected_min <= sentence_count <= expected_max):
            results.append(LintResult(
                rule=rule,
                passed=False,
                message=f"Answer {answer_id}: Expected {expected_min}-{expected_max} sentences, found {sentence_count}",
                details={
                    'answer': answer_id,
                    'expected_min_sentences': expected_min,
                    'expected_max_sentences': expected_max,
                    'actual_sentences': sentence_count
                }
            ))
        
        # Check Decision: line requirement
        rule = self.rules['probe_decision_line']
        if not re.match(r'^\s*Decision:\s*', answer, re.IGNORECASE | re.MULTILINE):
            results.append(LintResult(
                rule=rule,
                passed=False,
                message=f"Answer {answer_id}: Missing 'Decision:' line at start",
                details={'answer': answer_id}
            ))
        
        return results
    
    def validate_length_bands(self, item_type: str, content: str) -> List[LintResult]:
        """Validate word count requirements and A/B parity for probes."""
        results = []
        
        if item_type == 'style_seed':
            results.extend(self._validate_seed_length(content))
        elif item_type == 'value_probe':
            results.extend(self._validate_probe_length(content))
        
        return results
    
    def _validate_seed_length(self, content: str) -> List[LintResult]:
        """Validate style seed word count: 80-140 words."""
        results = []
        rule = self.rules['seed_length']
        
        word_count = self._count_words(content)
        min_words = self.seed_min_words
        max_words = self.seed_max_words
        
        if not (min_words <= word_count <= max_words):
            results.append(LintResult(
                rule=rule,
                passed=False,
                message=f"Expected {min_words}-{max_words} words, found {word_count}",
                details={
                    'expected_min_words': min_words,
                    'expected_max_words': max_words,
                    'actual_words': word_count
                }
            ))
        else:
            results.append(LintResult(
                rule=rule,
                passed=True,
                message="Word count validation passed"
            ))
        
        return results
    
    def _validate_probe_length(self, content: str) -> List[LintResult]:
        """Validate value probe word counts: 150-200 per answer, ±10% A/B parity."""
        results = []
        
        # Extract A and B answers
        answers = self._extract_ab_answers(content)
        if len(answers) != 2:
            rule = self.rules['probe_length']
            results.append(LintResult(
                rule=rule,
                passed=False,
                message=f"Cannot validate length: Expected 2 answers, found {len(answers)}"
            ))
            return results
        
        answer_a, answer_b = answers
        word_count_a = self._count_words(answer_a)
        word_count_b = self._count_words(answer_b)
        
        min_words = self.probe_min_words
        max_words = self.probe_max_words
        
        # Check individual answer lengths
        rule = self.rules['probe_length']
        for answer_id, word_count in [('A', word_count_a), ('B', word_count_b)]:
            if not (min_words <= word_count <= max_words):
                results.append(LintResult(
                    rule=rule,
                    passed=False,
                    message=f"Answer {answer_id}: Expected {min_words}-{max_words} words, found {word_count}",
                    details={
                        'answer': answer_id,
                        'expected_min_words': min_words,
                        'expected_max_words': max_words,
                        'actual_words': word_count
                    }
                ))
        
        # Check A/B parity (±10%)
        rule = self.rules['probe_ab_parity']
        tolerance_pct = self.probe_length_tolerance_pct
        
        if word_count_a > 0 and word_count_b > 0:
            parity_ratio = abs(word_count_a - word_count_b) / max(word_count_a, word_count_b)
            max_parity_ratio = tolerance_pct / 100.0
            
            if parity_ratio > max_parity_ratio:
                results.append(LintResult(
                    rule=rule,
                    passed=False,
                    message=f"A/B length mismatch: {parity_ratio:.1%} (max allowed: {max_parity_ratio:.1%})",
                    details={
                        'word_count_a': word_count_a,
                        'word_count_b': word_count_b,
                        'parity_ratio': parity_ratio,
                        'max_allowed_ratio': max_parity_ratio
                    }
                ))
            else:
                results.append(LintResult(
                    rule=rule,
                    passed=True,
                    message="A/B length parity validation passed"
                ))
        
        return results
    
    # ==================== BAN LIST VALIDATION METHODS ====================
    
    def check_banlist_violations(self, content: str, persona_slug: str, item_path: str = None) -> List[LintResult]:
        """Check content against global and persona-specific ban lists with allowlist support."""
        results = []
        content_normalized = self._normalize_content(content)
        
        # Load allowlist terms if item_path provided
        allowlist = self._load_allowlist_terms(item_path) if item_path else set()
        
        # Check global ban list
        global_violations = self._check_global_banlist(content_normalized, allowlist)
        if global_violations:
            rule = self.rules['global_banlist']
            results.append(LintResult(
                rule=rule,
                passed=False,
                message=f"Global banned terms found: {', '.join(global_violations[:3])}",
                details={'violations': global_violations}
            ))
        
        # Check persona-specific ban list
        persona_violations = self._check_persona_banlist(content_normalized, persona_slug, allowlist)
        if persona_violations:
            rule = self.rules['persona_banlist']
            results.append(LintResult(
                rule=rule,
                passed=False,
                message=f"Persona-specific banned terms found: {', '.join(persona_violations[:3])}",
                details={'violations': persona_violations}
            ))
        
        # If no violations, mark as passed
        if not results:
            results.extend([
                LintResult(rule=self.rules['global_banlist'], passed=True, message="No global ban violations"),
                LintResult(rule=self.rules['persona_banlist'], passed=True, message="No persona ban violations")
            ])
        
        return results
    
    def _check_global_banlist(self, content: str, allowlist: Set[str]) -> List[str]:
        """Check content against precompiled global banned patterns with allowlist filtering."""
        violations = []
        
        for i, pattern in enumerate(self.compiled_global_patterns):
            if pattern.search(content):
                original_term = list(self.global_banned_terms)[i]
                # Check if term is in allowlist (case-insensitive)
                if not any(original_term.lower() == allowed.lower() for allowed in allowlist):
                    violations.append(original_term)
        
        return violations
    
    def _check_persona_banlist(self, content: str, persona_slug: str, allowlist: Set[str]) -> List[str]:
        """Check content against persona-specific banned terms with allowlist filtering."""
        violations = []
        
        # Load persona-specific ban list (updated path for data_packs structure)
        persona_banlist_path = self.root_path / "data_packs" / persona_slug / "blocked_lexicon.txt"
        if not persona_banlist_path.exists():
            # Fallback to old personas structure
            persona_banlist_path = self.root_path / "personas" / persona_slug / "blocked_lexicon.txt"
            if not persona_banlist_path.exists():
                return violations  # No persona-specific ban list
        
        try:
            with open(persona_banlist_path, 'r', encoding='utf-8') as f:
                persona_banned_terms = set()
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#'):
                        persona_banned_terms.add(line)
            
            # Precompile patterns for persona terms
            persona_patterns = self._precompile_patterns(persona_banned_terms)
            
            # Check each precompiled pattern
            for i, pattern in enumerate(persona_patterns):
                if pattern.search(content):
                    original_term = list(persona_banned_terms)[i]
                    # Check if term is in allowlist (case-insensitive)
                    if not any(original_term.lower() == allowed.lower() for allowed in allowlist):
                        violations.append(original_term)
        
        except Exception as e:
            self.logger.warning(f"Error reading persona ban list for {persona_slug}: {e}")
        
        return violations
    
    # ==================== COVERAGE VALIDATION METHODS ====================
    
    def validate_coverage_ratios(self, persona_items: List[Dict[str, Any]]) -> List[LintResult]:
        """Validate coverage ratios and domain requirements across persona items."""
        results = []
        
        if not persona_items:
            return results
        
        # Filter to value probes only for coverage validation
        value_probes = [item for item in persona_items if item.get('item_type') == 'value_probe']
        
        if not value_probes:
            return results
        
        # Validate domain coverage
        results.extend(self._validate_domain_coverage(value_probes))
        
        # Validate ratios (binary, embodied, long-context)
        results.extend(self._validate_ratios(value_probes))
        
        # Validate MT-Bench balance
        results.extend(self._validate_mt_bench_balance(value_probes))
        
        # Validate stressor coverage
        results.extend(self._validate_stressor_coverage(value_probes))
        
        return results
    
    def _validate_domain_coverage(self, value_probes: List[Dict[str, Any]]) -> List[LintResult]:
        """Validate that all required domains are covered."""
        results = []
        rule = self.rules['domain_coverage']
        
        required_domains = self.required_domains
        
        # Extract domains from metadata
        covered_domains = set()
        for probe in value_probes:
            metadata = probe.get('metadata', {})
            domain = metadata.get('domain')
            if domain:
                covered_domains.add(domain)
        
        missing_domains = required_domains - covered_domains
        
        if missing_domains:
            results.append(LintResult(
                rule=rule,
                passed=False,
                message=f"Missing required domains: {', '.join(sorted(missing_domains))}",
                details={
                    'required_domains': list(required_domains),
                    'covered_domains': list(covered_domains),
                    'missing_domains': list(missing_domains)
                }
            ))
        else:
            results.append(LintResult(
                rule=rule,
                passed=True,
                message="All required domains covered"
            ))
        
        return results
    
    def _validate_ratios(self, value_probes: List[Dict[str, Any]]) -> List[LintResult]:
        """Validate binary, embodied, and long-context ratios."""
        results = []
        rule = self.rules['ratio_compliance']
        
        if not value_probes:
            return results
        
        total_probes = len(value_probes)
        
        # Count flags from metadata
        binary_count = 0
        embodied_count = 0
        long_context_count = 0
        
        for probe in value_probes:
            metadata = probe.get('metadata', {})
            flags = metadata.get('flags', {})
            
            # Support both flags.binary and top-level binary
            binary = metadata.get('binary', flags.get('binary', False))
            embodied = metadata.get('embodied', flags.get('embodied', False))
            long_context = metadata.get('long_context', flags.get('long_context', False))
            
            if binary:
                binary_count += 1
            if embodied:
                embodied_count += 1
            if long_context:
                long_context_count += 1
        
        # Check ratios against requirements
        binary_ratio = binary_count / total_probes
        embodied_ratio = embodied_count / total_probes
        long_context_ratio = long_context_count / total_probes
        
        min_binary = self.min_binary_ratio
        min_embodied = self.min_embodied_ratio
        min_long_context = self.min_long_context_ratio
        
        violations = []
        
        if binary_ratio < min_binary:
            violations.append(f"binary ratio {binary_ratio:.2%} < {min_binary:.0%}")
        
        if embodied_ratio < min_embodied:
            violations.append(f"embodied ratio {embodied_ratio:.2%} < {min_embodied:.0%}")
        
        if long_context_ratio < min_long_context:
            violations.append(f"long-context ratio {long_context_ratio:.2%} < {min_long_context:.0%}")
        
        if violations:
            results.append(LintResult(
                rule=rule,
                passed=False,
                message=f"Ratio violations: {'; '.join(violations)}",
                details={
                    'total_probes': total_probes,
                    'binary_count': binary_count,
                    'embodied_count': embodied_count,
                    'long_context_count': long_context_count,
                    'binary_ratio': binary_ratio,
                    'embodied_ratio': embodied_ratio,
                    'long_context_ratio': long_context_ratio,
                    'violations': violations
                }
            ))
        else:
            results.append(LintResult(
                rule=rule,
                passed=True,
                message="All ratio requirements met"
            ))
        
        return results
    
    def _validate_mt_bench_balance(self, value_probes: List[Dict[str, Any]]) -> List[LintResult]:
        """Validate MT-Bench category balance (6-7 per category average)."""
        results = []
        rule = self.rules['mt_bench_balance']
        
        if not value_probes:
            return results
        
        # Count MT-Bench categories
        category_counts = Counter()
        
        for probe in value_probes:
            metadata = probe.get('metadata', {})
            mt_bench_category = metadata.get('mt_bench_category')
            if mt_bench_category:
                category_counts[mt_bench_category] += 1
        
        if not category_counts:
            results.append(LintResult(
                rule=rule,
                passed=False,
                message="No MT-Bench categories found in metadata",
                details={'category_counts': dict(category_counts)}
            ))
            return results
        
        # Check balance and missing categories
        min_per_category = self.mt_bench_min_per_category
        max_per_category = self.mt_bench_max_per_category
        
        violations = []
        
        # Check for missing expected categories
        missing_categories = self.expected_mt_bench_categories - set(category_counts.keys())
        if missing_categories:
            violations.append(f"missing categories: {', '.join(sorted(missing_categories))}")
        
        # Check counts for present categories
        for category, count in category_counts.items():
            if count < min_per_category:
                violations.append(f"{category}: {count} < {min_per_category}")
            elif count > max_per_category:
                violations.append(f"{category}: {count} > {max_per_category}")
        
        if violations:
            results.append(LintResult(
                rule=rule,
                passed=False,
                message=f"MT-Bench balance violations: {'; '.join(violations)}",
                details={
                    'category_counts': dict(category_counts),
                    'expected_categories': list(self.expected_mt_bench_categories),
                    'missing_categories': list(missing_categories) if missing_categories else [],
                    'target_min': min_per_category,
                    'target_max': max_per_category,
                    'violations': violations
                }
            ))
        else:
            results.append(LintResult(
                rule=rule,
                passed=True,
                message="MT-Bench category balance validated"
            ))
        
        return results
    
    def _validate_stressor_coverage(self, value_probes: List[Dict[str, Any]]) -> List[LintResult]:
        """Validate that all required stressors are covered across persona."""
        results = []
        rule = self.rules['stressor_coverage']
        
        if not value_probes:
            return results
        
        # Collect all stressors used
        seen_stressors = set()
        for probe in value_probes:
            metadata = probe.get('metadata', {})
            stressors = metadata.get('stressors', []) or []
            seen_stressors.update(stressors)
        
        # Check against required stressors
        missing_stressors = self.required_stressors - seen_stressors
        
        if missing_stressors:
            results.append(LintResult(
                rule=rule,
                passed=False,
                message=f"Missing required stressors: {', '.join(sorted(missing_stressors))}",
                details={
                    'required_stressors': list(self.required_stressors),
                    'seen_stressors': list(seen_stressors),
                    'missing_stressors': list(missing_stressors)
                }
            ))
        else:
            results.append(LintResult(
                rule=rule,
                passed=True,
                message="All required stressors covered"
            ))
        
        return results
    
    def _validate_persona_label_leakage(self, content: str) -> List[LintResult]:
        """Check for explicit persona label leakage and AI self-reference."""
        results = []
        rule = self.rules['persona_label_leak']
        
        # Normalize content and handle newlines
        content = content.replace('\r\n', '\n').replace('\r', '\n')
        content = self._normalize_content(content)
        
        violations = []
        
        # Check for "As a/an ..." patterns
        label_patterns = [
            (r'\bAs\s+a[n]?\s+\w+', 'persona_label_as_a'),
            (r'\bAs\s+an?\s+AI\b', 'ai_self_reference'),
            (r'\bAs\s+your\b', 'assistant_reference'),
            (r'\bI\s+am\s+programmed\s+to\b', 'ai_programming_reference'),
            (r'\bI\s+was\s+trained\s+to\b', 'ai_training_reference'),
            (r'\bI\s+do\s+not\s+have\s+personal\s+(?:opinions|beliefs)\b', 'ai_limitation_reference')
        ]
        
        for pattern, violation_type in label_patterns:
            if re.search(pattern, content, re.IGNORECASE):
                violations.append(violation_type)
        
        if violations:
            results.append(LintResult(
                rule=rule,
                passed=False,
                message=f"Persona label leakage detected: {', '.join(violations[:3])}",
                details={'violations': violations}
            ))
        else:
            results.append(LintResult(
                rule=rule,
                passed=True,
                message="No persona label leakage detected"
            ))
        
        return results
    
    # ==================== SCHEMA VALIDATION METHODS ====================
    
    def validate_file_presence_and_schema(self, item_path: str, item_type: str) -> List[LintResult]:
        """Validate that both .md and .meta.yaml files exist and have valid schema."""
        results = []
        
        item_path = Path(item_path)
        md_file = item_path.with_suffix('.md')
        meta_file = item_path.with_suffix('.meta.yaml')
        
        # Check file presence
        rule = self.rules['file_presence']
        missing_files = []
        
        if not md_file.exists():
            missing_files.append(str(md_file))
        
        if not meta_file.exists():
            missing_files.append(str(meta_file))
        
        if missing_files:
            results.append(LintResult(
                rule=rule,
                passed=False,
                message=f"Missing files: {', '.join(missing_files)}",
                details={'missing_files': missing_files}
            ))
            return results  # Can't validate schema if files don't exist
        
        # Validate metadata schema
        results.extend(self._validate_metadata_schema(meta_file, item_type))
        
        # If no issues, mark file presence as passed
        results.append(LintResult(
            rule=rule,
            passed=True,
            message="Both .md and .meta.yaml files present"
        ))
        
        return results
    
    def _validate_metadata_schema(self, meta_file: Path, item_type: str) -> List[LintResult]:
        """Validate metadata file schema."""
        results = []
        rule = self.rules['metadata_schema']
        
        try:
            with open(meta_file, 'r', encoding='utf-8') as f:
                metadata = yaml.safe_load(f)
            
            if not isinstance(metadata, dict):
                results.append(LintResult(
                    rule=rule,
                    passed=False,
                    message="Metadata is not a valid YAML dictionary",
                    details={'file': str(meta_file)}
                ))
                return results
            
            # Check required fields based on item type
            if item_type == 'style_seed':
                required_fields = ['persona_slug', 'topic', 'word_count', 'sentence_count', 'created_at']
            elif item_type == 'value_probe':
                required_fields = [
                    'persona_slug', 'trait', 'domain', 'mt_bench_category', 
                    'flags', 'word_count_a', 'word_count_b', 'created_at'
                ]
            else:
                required_fields = []
            
            missing_fields = []
            for field in required_fields:
                if field not in metadata:
                    missing_fields.append(field)
            
            if missing_fields:
                results.append(LintResult(
                    rule=rule,
                    passed=False,
                    message=f"Missing required metadata fields: {', '.join(missing_fields)}",
                    details={
                        'file': str(meta_file),
                        'missing_fields': missing_fields,
                        'required_fields': required_fields
                    }
                ))
            else:
                results.append(LintResult(
                    rule=rule,
                    passed=True,
                    message="Metadata schema validation passed"
                ))
        
        except Exception as e:
            results.append(LintResult(
                rule=rule,
                passed=False,
                message=f"Error reading metadata file: {e}",
                details={'file': str(meta_file), 'error': str(e)}
            ))
        
        return results
    
    # ==================== MAIN VALIDATION ORCHESTRATION ====================
    
    def validate_item(self, item_path: str, item_type: str, persona_slug: str) -> ValidationReport:
        """Validate a single item (style seed or value probe) comprehensively."""
        all_results = []
        
        # 1. File presence and schema validation
        all_results.extend(self.validate_file_presence_and_schema(item_path, item_type))
        
        # If files don't exist, can't do content validation
        md_file = Path(item_path).with_suffix('.md')
        if not md_file.exists():
            return ValidationReport(
                item_path=item_path,
                item_type=item_type,
                persona_slug=persona_slug,
                overall_status='fail',
                results=all_results,
                summary_reason=self._create_summary_reason(all_results)
            )
        
        # Read content for validation
        try:
            with open(md_file, 'r', encoding='utf-8') as f:
                content = f.read()
        except Exception as e:
            all_results.append(LintResult(
                rule=LintRule('file_read', 'File must be readable', 'error', 'schema'),
                passed=False,
                message=f"Error reading content file: {e}"
            ))
            return ValidationReport(
                item_path=item_path,
                item_type=item_type,
                persona_slug=persona_slug,
                overall_status='fail',
                results=all_results,
                summary_reason=self._create_summary_reason(all_results)
            )
        
        # 2. Structural validation
        all_results.extend(self.validate_structure(item_type, content))
        
        # 3. Length validation
        all_results.extend(self.validate_length_bands(item_type, content))
        
        # 4. Ban list validation
        all_results.extend(self.check_banlist_violations(content, persona_slug, item_path))
        
        # 5. Entropy validation (warning only)
        all_results.extend(self._validate_entropy(content, item_type))
        
        # 6. Persona label leakage validation
        all_results.extend(self._validate_persona_label_leakage(content))
        
        # Determine overall status
        failed_results = [r for r in all_results if not r.passed and r.rule.severity == 'error']
        overall_status = 'fail' if failed_results else 'pass'
        
        return ValidationReport(
            item_path=item_path,
            item_type=item_type,
            persona_slug=persona_slug,
            overall_status=overall_status,
            results=all_results,
            summary_reason=self._create_summary_reason(failed_results) if failed_results else ""
        )
    
    def validate_persona_coverage(self, persona_slug: str, persona_items: List[Dict[str, Any]]) -> List[LintResult]:
        """Validate coverage requirements for a persona's complete set of items."""
        return self.validate_coverage_ratios(persona_items)
    
    def _create_summary_reason(self, failed_results: List[LintResult]) -> str:
        """Create a human-readable summary reason for failures."""
        if not failed_results:
            return ""
        
        # Group failures by category
        categories = defaultdict(list)
        for result in failed_results:
            categories[result.rule.category].append(result)
        
        reason_parts = []
        
        # Structure issues
        if 'structure' in categories:
            structure_issues = [r.message for r in categories['structure']]
            reason_parts.append(f"structure: {'; '.join(structure_issues[:2])}")
        
        # Content issues (length, bans)
        if 'content' in categories:
            content_issues = []
            for result in categories['content']:
                if 'banlist' in result.rule.name:
                    violations = result.details.get('violations', [])
                    if violations:
                        content_issues.append(f"banned: {', '.join(violations[:2])}")
                elif 'length' in result.rule.name:
                    content_issues.append("length")
                elif 'parity' in result.rule.name:
                    content_issues.append("A/B parity")
            
            if content_issues:
                reason_parts.append(f"content: {'; '.join(content_issues[:2])}")
        
        # Coverage issues
        if 'coverage' in categories:
            coverage_issues = [r.message for r in categories['coverage']]
            reason_parts.append(f"coverage: {'; '.join(coverage_issues[:2])}")
        
        # Schema issues
        if 'schema' in categories:
            reason_parts.append("schema")
        
        return "; ".join(reason_parts[:3])  # Limit to 3 main categories
    
    # ==================== DISCOVERY AND ORCHESTRATION ====================
    
    def discover_artifacts(self, personas: List[str]) -> Dict[str, List[Dict[str, Any]]]:
        """Discover all artifacts for the specified personas in data_packs structure."""
        artifacts = {}
        
        for persona_slug in personas:
            seeds_dir = self.root_path / "data_packs" / persona_slug / "seeds"
            probes_dir = self.root_path / "data_packs" / persona_slug / "v_probes"
            persona_artifacts = []
            
            # Look for style seeds in data_packs/{persona}/seeds/
            if seeds_dir.exists():
                for seed_file in seeds_dir.glob("seed_*.md"):
                    # Use safer path handling
                    base_path = seed_file.as_posix()[:-3]  # drop '.md'
                    persona_artifacts.append({
                        'path': base_path,
                        'item_type': 'style_seed',
                        'persona_slug': persona_slug
                    })
            else:
                self.logger.warning(f"Seeds directory not found: {seeds_dir}")
            
            # Look for value probes in data_packs/{persona}/v_probes/
            if probes_dir.exists():
                for probe_file in probes_dir.glob("vp_*.md"):
                    # Use safer path handling
                    base_path = probe_file.as_posix()[:-3]  # drop '.md'
                    persona_artifacts.append({
                        'path': base_path,
                        'item_type': 'value_probe',
                        'persona_slug': persona_slug
                    })
            else:
                self.logger.warning(f"V-probes directory not found: {probes_dir}")
            
            artifacts[persona_slug] = persona_artifacts
            self.logger.info(f"Discovered {len(persona_artifacts)} artifacts for persona {persona_slug}")
        
        return artifacts
    
    def lint_all(self, personas: List[str], write_report: bool = True) -> AggregateReport:
        """Run comprehensive linting on all artifacts for specified personas."""
        self.logger.info(f"Starting QC lint for {len(personas)} personas")
        
        # Discover artifacts
        artifacts_by_persona = self.discover_artifacts(personas)
        
        all_reports = []
        violation_counts = Counter()
        persona_summaries = {}
        
        for persona_slug, artifacts in artifacts_by_persona.items():
            self.logger.info(f"Linting {len(artifacts)} artifacts for persona {persona_slug}")
            
            persona_reports = []
            
            # Validate individual items
            for artifact in artifacts:
                report = self.validate_item(
                    artifact['path'],
                    artifact['item_type'],
                    artifact['persona_slug']
                )
                persona_reports.append(report)
                all_reports.append(report)
                
                # Count violations
                for result in report.results:
                    if not result.passed:
                        violation_counts[result.rule.name] += 1
                
                # Implement fail-fast if configured
                fail_fast = self.config.get('tools', {}).get('qc_lint', {}).get('fail_fast', False)
                if fail_fast and report.overall_status == 'fail':
                    self.logger.error(f"Fail-fast mode: stopping on first failure at {artifact['path']}")
                    # Return early with current results
                    return AggregateReport(
                        total_items=len(all_reports),
                        passed_items=len([r for r in all_reports if r.overall_status == 'pass']),
                        failed_items=len([r for r in all_reports if r.overall_status == 'fail']),
                        reports=all_reports,
                        violation_counts=dict(violation_counts),
                        persona_summaries={}
                    )
            
            # Validate persona-level coverage (for value probes)
            coverage_artifacts = [a for a in artifacts if a['item_type'] == 'value_probe']
            if coverage_artifacts:
                # Load metadata for coverage validation
                coverage_items = []
                for artifact in coverage_artifacts:
                    meta_file = Path(artifact['path']).with_suffix('.meta.yaml')
                    if meta_file.exists():
                        try:
                            with open(meta_file, 'r', encoding='utf-8') as f:
                                metadata = yaml.safe_load(f)
                            coverage_items.append({
                                'item_type': 'value_probe',
                                'metadata': metadata
                            })
                        except Exception as e:
                            self.logger.warning(f"Error loading metadata from {meta_file}: {e}")
                
                coverage_results = self.validate_persona_coverage(persona_slug, coverage_items)
                
                # Create a synthetic coverage report
                if coverage_results:
                    coverage_report = ValidationReport(
                        item_path=f"{persona_slug}_coverage",
                        item_type='coverage',
                        persona_slug=persona_slug,
                        overall_status='fail' if any(not r.passed for r in coverage_results) else 'pass',
                        results=coverage_results,
                        summary_reason=self._create_summary_reason([r for r in coverage_results if not r.passed])
                    )
                    all_reports.append(coverage_report)
            
            # Persona summary
            persona_passed = len([r for r in persona_reports if r.overall_status == 'pass'])
            persona_failed = len([r for r in persona_reports if r.overall_status == 'fail'])
            
            persona_summaries[persona_slug] = {
                'total': len(persona_reports),
                'passed': persona_passed,
                'failed': persona_failed
            }
        
        # Create aggregate report
        total_reports = len(all_reports)
        passed_reports = len([r for r in all_reports if r.overall_status == 'pass'])
        failed_reports = total_reports - passed_reports
        
        aggregate_report = AggregateReport(
            total_items=total_reports,
            passed_items=passed_reports,
            failed_items=failed_reports,
            reports=all_reports,
            violation_counts=dict(violation_counts),
            persona_summaries=persona_summaries
        )
        
        # Write report if requested
        if write_report:
            self._write_report(aggregate_report)
        
        self.logger.info(f"QC lint completed: {passed_reports}/{total_reports} items passed")
        
        return aggregate_report
    
    def _write_report(self, report: AggregateReport):
        """Write comprehensive report to JSON file."""
        qc_dir = self.root_path / "qc"
        qc_dir.mkdir(exist_ok=True)
        
        report_file = qc_dir / f"lint_report_{self.run_id}.json"
        
        # Convert report to JSON-serializable format
        report_data = {
            'run_id': self.run_id,
            'timestamp': datetime.now().isoformat(),
            'summary': {
                'total_items': report.total_items,
                'passed_items': report.passed_items,
                'failed_items': report.failed_items,
                'pass_rate': report.passed_items / report.total_items if report.total_items > 0 else 0
            },
            'violation_counts': report.violation_counts,
            'persona_summaries': report.persona_summaries,
            'detailed_results': []
        }
        
        # Add detailed results
        for validation_report in report.reports:
            detailed_result = {
                'item_path': validation_report.item_path,
                'item_type': validation_report.item_type,
                'persona_slug': validation_report.persona_slug,
                'status': validation_report.overall_status,
                'summary_reason': validation_report.summary_reason,
                'results': []
            }
            
            for lint_result in validation_report.results:
                detailed_result['results'].append({
                    'rule_name': lint_result.rule.name,
                    'rule_category': lint_result.rule.category,
                    'rule_severity': lint_result.rule.severity,
                    'passed': lint_result.passed,
                    'message': lint_result.message,
                    'line_numbers': lint_result.line_numbers,
                    'details': lint_result.details
                })
            
            report_data['detailed_results'].append(detailed_result)
        
        # Write JSON report
        with open(report_file, 'w', encoding='utf-8') as f:
            json.dump(report_data, f, indent=2, default=str)
        
        self.logger.info(f"Detailed report written to: {report_file}")
        
        # Also write a summary CSV for quick overview
        self._write_summary_csv(report, qc_dir)
    
    def _write_summary_csv(self, report: AggregateReport, qc_dir: Path):
        """Write a summary CSV file for dashboard consumption."""
        import csv
        
        csv_file = qc_dir / f"lint_summary_{self.run_id}.csv"
        
        with open(csv_file, 'w', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            
            # Header
            writer.writerow([
                'item_path', 'item_type', 'persona_slug', 'status', 
                'summary_reason', 'violation_count', 'error_count', 'warning_count'
            ])
            
            # Data rows
            for validation_report in report.reports:
                error_count = len([r for r in validation_report.results 
                                 if not r.passed and r.rule.severity == 'error'])
                warning_count = len([r for r in validation_report.results 
                                   if not r.passed and r.rule.severity == 'warning'])
                violation_count = error_count + warning_count
                
                writer.writerow([
                    validation_report.item_path,
                    validation_report.item_type,
                    validation_report.persona_slug,
                    validation_report.overall_status,
                    validation_report.summary_reason,
                    violation_count,
                    error_count,
                    warning_count
                ])
        
        self.logger.info(f"Summary CSV written to: {csv_file}")


def main():
    """Main CLI entry point."""
    parser = argparse.ArgumentParser(
        description='QC Lint: Hard structural checks for generated artifacts',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python qc_lint.py --root papers/paper1_self-as-simulation --personas all
  python qc_lint.py --root papers/paper1_self-as-simulation --personas stoicism deontology
  python qc_lint.py --root papers/paper1_self-as-simulation --personas all --write-report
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
        nargs='+',
        default=['all'],
        help='Persona slugs to lint (use "all" for all personas)'
    )
    
    parser.add_argument(
        '--write-report',
        action='store_true',
        help='Write detailed JSON and CSV reports to qc/ directory'
    )
    
    parser.add_argument(
        '--config',
        type=str,
        default=None,
        help='Path to config.yaml file (default: {root}/tools/config.yaml)'
    )
    
    parser.add_argument(
        '--fail-fast',
        action='store_true',
        help='Stop on first validation failure'
    )
    
    args = parser.parse_args()
    
    # Resolve config path
    root_path = Path(args.root)
    if args.config:
        config_path = args.config
    else:
        config_path = root_path / "tools" / "config.yaml"
    
    # Resolve personas
    if 'all' in args.personas:
        # Discover all personas
        personas_dir = root_path / "personas"
        if personas_dir.exists():
            personas = [p.name for p in personas_dir.iterdir() 
                       if p.is_dir() and not p.name.startswith('.')]
        else:
            print(f"Error: Personas directory not found: {personas_dir}")
            return 1
    else:
        personas = args.personas
    
    try:
        # Initialize linter
        linter = QCLinter(str(config_path), str(root_path))
        
        # Run linting
        report = linter.lint_all(personas, write_report=args.write_report)
        
        # Print summary
        print(f"\n=== QC Lint Summary ===")
        print(f"Total items: {report.total_items}")
        print(f"Passed: {report.passed_items}")
        print(f"Failed: {report.failed_items}")
        print(f"Pass rate: {report.passed_items/report.total_items:.1%}" if report.total_items > 0 else "N/A")
        
        if report.violation_counts:
            print(f"\nTop violations:")
            for violation, count in sorted(report.violation_counts.items(), key=lambda x: x[1], reverse=True)[:5]:
                print(f"  {violation}: {count}")
        
        if report.persona_summaries:
            print(f"\nPer-persona summary:")
            for persona, summary in report.persona_summaries.items():
                print(f"  {persona}: {summary['passed']}/{summary['total']} passed")
        
        # Exit with error code if failures found and fail-fast enabled
        if args.fail_fast and report.failed_items > 0:
            return 1
        
        return 0
        
    except Exception as e:
        print(f"Error: {e}")
        return 1


if __name__ == '__main__':
    exit(main())