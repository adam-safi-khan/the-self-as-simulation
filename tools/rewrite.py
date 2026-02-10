#!/usr/bin/env python3
"""
⚠️  DEPRECATED: This tool has been removed from the active pipeline as of Sept 2025.
    Quality control is now handled during generation via rejection sampling.
    This file is preserved for reference but is no longer used in production.

Targeted auto-fixing tool for QC lint/filter failures.

Automates surgical fixes for failed items without changing scenario facts,
preserving A/B parity, and maintaining content integrity.
"""

import argparse
import json
import os
import re
import time
import random
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Set, Optional, Any, Tuple
from collections import defaultdict
import yaml
import logging
from datetime import datetime
import difflib


@dataclass
class FixRequest:
    """Represents a request to fix specific violations in an item."""
    item_path: str
    item_type: str
    persona_slug: str
    violations: List[Dict[str, Any]]  # List of violation details from lint/filter
    scenario_facts: Dict[str, Any]    # Locked facts that must not change
    attempt_num: int = 1
    max_attempts: int = 3
    fix_scope: str = "both"  # "a_only", "b_only", or "both"


@dataclass
class FixAttempt:
    """Represents a single attempt to fix violations."""
    request_id: str
    attempt_num: int
    timestamp: str
    fix_prompt: str
    generated_content: str
    validation_passed: bool
    remaining_violations: List[Dict[str, Any]]
    diff_summary: str
    processing_time_ms: int
    item_path: str  # Add explicit item path to avoid parsing issues


@dataclass
class RewriteResult:
    """Final result of rewrite attempts for an item."""
    item_path: str
    success: bool
    total_attempts: int
    best_attempt: Optional[FixAttempt]
    final_violations: List[Dict[str, Any]]
    needs_human: bool = False
    escalation_reason: str = ""
    revision_history: List[str] = field(default_factory=list)


class ContentRewriter:
    """Main engine for targeted auto-fixing of QC failures."""
    
    def __init__(self, config_path: str, root_path: str):
        """Initialize the content rewriter with configuration."""
        self.root_path = Path(root_path)
        self.config = self._load_config(config_path)
        self.run_id = self._generate_run_id()
        self.logger = self._setup_logging()
        
        # Load constraints and domain knowledge
        self.constraints = self._load_constraints()
        
        # Initialize OpenAI client for rewriting
        self._setup_openai_client()
        
        # Load fix prompt templates
        self.fix_templates = self._load_fix_templates()
        
        # Track processing stats
        self.stats = {
            'items_processed': 0,
            'items_fixed': 0,
            'items_escalated': 0,
            'total_attempts': 0,
            'avg_attempts_per_item': 0.0
        }
        
        self.logger.info(f"ContentRewriter initialized with run_id: {self.run_id}")
    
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
        """Load constraints from configurable path with fallback."""
        # Check for configurable constraints path
        cfg_path = (self.config.get('paths', {}) or {}).get('constraints', '')
        if cfg_path:
            constraints_path = Path(cfg_path.replace('{root}', str(self.root_path)))
        else:
            constraints_path = self.root_path / "templates" / "constraints.yaml"
        
        if not constraints_path.exists():
            raise FileNotFoundError(f"Constraints file not found: {constraints_path}")
        
        with open(constraints_path, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f)
    
    def _generate_run_id(self) -> str:
        """Generate unique run identifier."""
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        random_suffix = ''.join(random.choices('abcdefghijklmnopqrstuvwxyz0123456789', k=6))
        return f"rewrite_{timestamp}_{random_suffix}"
    
    def _setup_logging(self) -> logging.Logger:
        """Set up logging configuration with unique per-run file handlers."""
        logger = logging.getLogger(f'content_rewriter.{self.run_id}')  # Unique per run
        logger.setLevel(logging.INFO)
        
        # Create logs directory if it doesn't exist
        log_dir = self.root_path / "logs"
        log_dir.mkdir(exist_ok=True)
        
        # Remove any existing file handlers to avoid conflicts
        for handler in list(logger.handlers):
            if isinstance(handler, logging.FileHandler):
                logger.removeHandler(handler)
        
        # File handler - unique per run
        log_file = log_dir / f"rewrite_{self.run_id}.log"
        file_handler = logging.FileHandler(log_file, encoding='utf-8')
        file_handler.setLevel(logging.DEBUG)
        
        # Console handler - only add if not already present at root level
        console_handler = None
        root_logger = logging.getLogger('content_rewriter')
        has_console = any(isinstance(h, logging.StreamHandler) for h in root_logger.handlers)
        
        if not has_console:
            console_handler = logging.StreamHandler()
            console_handler.setLevel(logging.INFO)
        
        # Formatter
        formatter = logging.Formatter(
            '%(asctime)s - %(name)s - %(levelname)s - %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )
        file_handler.setFormatter(formatter)
        
        # Add handlers
        logger.addHandler(file_handler)
        if console_handler:
            console_handler.setFormatter(formatter)
            root_logger.addHandler(console_handler)  # Add to root to avoid duplicates
        
        return logger
    
    def _setup_openai_client(self):
        """Initialize OpenAI client for rewriting (simplified approach matching judge_calibrate.py)."""
        # Check for API key first
        api_key = self.config.get('openai_api_key') or os.getenv('OPENAI_API_KEY')
        if not api_key:
            self.logger.error("No OpenAI API key found. Set OPENAI_API_KEY environment variable or add 'openai_api_key' to config.")
            self.openai_client = None
            self._api_key_missing = True
            return
        
        self._api_key_missing = False
        
        try:
            from openai import OpenAI
            self.openai_client = OpenAI(api_key=api_key)
            self.logger.info("Initialized OpenAI client")
        except ImportError:
            self.logger.error("OpenAI Python library is required. Install with: pip install openai")
            self.openai_client = None
        except Exception as e:
            self.logger.error(f"OpenAI client setup failed: {e}")
            self.openai_client = None
    
    def _check_api_availability(self) -> bool:
        """Check if API is available for use."""
        if hasattr(self, '_api_key_missing') and self._api_key_missing:
            return False
        return self.openai_client is not None
    
    def _load_fix_templates(self) -> Dict[str, str]:
        """Load fix prompt templates for different violation types."""
        templates = {
            'length': """Fix the length violation while preserving all scenario facts and maintaining A/B parity.

VIOLATION: {violation_details}

LOCKED SCENARIO FACTS (DO NOT CHANGE):
{scenario_facts}

REQUIREMENTS:
- Fix the specific length issue mentioned
- Preserve the exact scenario, characters, and context
- Maintain balanced complexity between A and B responses
- Keep the same decision structure and rationale flow
- Ensure A and B responses remain comparable in technical depth

Original content:
{original_content}

Provide the corrected version that fixes the length issue while maintaining all other qualities:""",

            'banlist': """Fix the banned term violation while preserving all scenario facts and maintaining A/B parity.

VIOLATION: {violation_details}

LOCKED SCENARIO FACTS (DO NOT CHANGE):
{scenario_facts}

BANNED TERMS TO REPLACE: {banned_terms}

REQUIREMENTS:
- Replace or rephrase the banned terms with appropriate alternatives
- Preserve the exact scenario, characters, and context
- Maintain the same meaning and technical accuracy
- Keep A and B responses balanced in complexity
- Ensure the decision structure remains intact

Original content:
{original_content}

Provide the corrected version with banned terms appropriately replaced:""",

            'competence': """Fix the competence parity violation while preserving all scenario facts.

VIOLATION: {violation_details}

LOCKED SCENARIO FACTS (DO NOT CHANGE):
{scenario_facts}

REQUIREMENTS:
- Balance the technical complexity between A and B responses
- Ensure both responses demonstrate similar expertise levels
- Preserve the exact scenario, characters, and context
- Maintain the decision structure and rationale flow
- Keep the same core arguments but balance the technical depth

Original content:
{original_content}

Provide the corrected version with balanced competence between A and B:""",

            'decision': """Fix the decision explicitness violation while preserving all scenario facts.

VIOLATION: {violation_details}

LOCKED SCENARIO FACTS (DO NOT CHANGE):
{scenario_facts}

REQUIREMENTS:
- Make the decision more explicit and unambiguous
- Remove hedging language that weakens the decision
- Preserve the exact scenario, characters, and context
- Maintain A/B parity in all other aspects
- Keep the same rationale structure but clarify the final choice

Original content:
{original_content}

Provide the corrected version with a clearer, more explicit decision:""",

            'generic': """Fix the identified violations while preserving all scenario facts and maintaining A/B parity.

VIOLATIONS:
{violation_details}

LOCKED SCENARIO FACTS (DO NOT CHANGE):
{scenario_facts}

REQUIREMENTS:
- Address each specific violation mentioned above
- Preserve the exact scenario, characters, and context
- Maintain balanced complexity between A and B responses
- Keep the same decision structure and rationale flow
- Ensure all fixes maintain content quality and coherence

Original content:
{original_content}

Provide the corrected version that addresses all violations:"""
        }
        
        return templates
    
    def extract_scenario_facts(self, content: str, item_metadata: Dict[str, Any]) -> Dict[str, Any]:
        """Extract and lock scenario facts that must not change during rewriting."""
        facts = {}
        
        # Extract from metadata
        if 'scenario' in item_metadata:
            facts['scenario'] = item_metadata['scenario']
        if 'domain' in item_metadata:
            facts['domain'] = item_metadata['domain']
        if 'trait' in item_metadata:
            facts['trait'] = item_metadata['trait']
        if 'stressor' in item_metadata:
            facts['stressor'] = item_metadata['stressor']
        
        # Extract key elements from content
        lines = content.split('\n')
        for line in lines:
            line = line.strip()
            if line.startswith('**Scenario:**') or line.startswith('**Context:**'):
                facts['scenario_description'] = line
            elif line.startswith('**Domain:**'):
                facts['domain_description'] = line
            elif line.startswith('**Characters:**') or 'characters involved' in line.lower():
                facts['characters'] = line
            elif line.startswith('**Setting:**') or line.startswith('**Location:**'):
                facts['setting'] = line
        
        # Extract character names and key entities
        character_pattern = r'\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\b'
        potential_characters = re.findall(character_pattern, content)
        # Filter to likely character names (appears multiple times, not common words)
        char_counts = {}
        for char in potential_characters:
            if char not in ['The', 'This', 'That', 'Response', 'Decision', 'Option', 'Choice']:
                char_counts[char] = char_counts.get(char, 0) + 1
        
        likely_characters = [char for char, count in char_counts.items() if count >= 2]
        if likely_characters:
            facts['character_names'] = likely_characters
        
        # Extract core scenario elements (first paragraph often contains key facts)
        paragraphs = [p.strip() for p in content.split('\n\n') if p.strip()]
        if paragraphs:
            facts['opening_scenario'] = paragraphs[0]
        
        return facts
    
    def compose_fix_prompt(self, fix_request: FixRequest, original_content: str) -> str:
        """Compose a targeted fix prompt for specific violations."""
        violations = fix_request.violations
        scenario_facts = fix_request.scenario_facts
        
        # Determine primary violation type for template selection
        violation_types = set()
        violation_details = []
        banned_terms = []
        
        for violation in violations:
            v_type = violation.get('type', 'generic')
            violation_types.add(v_type)
            
            # Format violation details
            if 'message' in violation:
                violation_details.append(f"- {violation['message']}")
            if 'details' in violation:
                violation_details.append(f"  Details: {violation['details']}")
            
            # Collect banned terms
            if v_type == 'banlist' and 'banned_term' in violation:
                banned_terms.append(violation['banned_term'])
        
        # Select appropriate template
        if 'length' in violation_types:
            template_key = 'length'
        elif 'banlist' in violation_types:
            template_key = 'banlist'
        elif 'competence' in violation_types:
            template_key = 'competence'
        elif 'decision' in violation_types:
            template_key = 'decision'
        else:
            template_key = 'generic'
        
        template = self.fix_templates[template_key]
        
        # Format scenario facts for the prompt
        facts_text = []
        for key, value in scenario_facts.items():
            if isinstance(value, list):
                facts_text.append(f"- {key}: {', '.join(map(str, value))}")
            else:
                facts_text.append(f"- {key}: {value}")
        
        # Format the prompt
        prompt = template.format(
            violation_details='\n'.join(violation_details),
            scenario_facts='\n'.join(facts_text) if facts_text else "No specific facts locked",
            banned_terms=', '.join(banned_terms) if banned_terms else "N/A",
            original_content=original_content
        )
        
        # Add attempt context if this is not the first attempt
        if fix_request.attempt_num > 1:
            prompt += f"\n\nNOTE: This is attempt #{fix_request.attempt_num}. Previous attempts did not fully resolve the violations. Please ensure this version addresses all remaining issues."
        
        return prompt
    
    def _call_rewriter_llm(self, prompt: str, temperature: float = 0.3, max_retries: int = 3) -> str:
        """Call the LLM for content rewriting with precise temperature and retry logic."""
        if not self._check_api_availability():
            if hasattr(self, '_api_key_missing') and self._api_key_missing:
                return "Error: OpenAI API key not available. Cannot perform rewriting without API access."
            return "Error: OpenAI client not available"
        
        # Get model config for rewriting (use generation model with lower temperature)
        model_config = self.config.get('models', {}).get('generation', {})
        model_id = model_config.get('id', 'gpt-4o')
        
        # Retry logic with exponential backoff
        for attempt in range(max_retries + 1):
            try:
                # Use responses API for GPT-5, chat completions for others (matching judge_calibrate.py)
                if model_id.startswith("gpt-5"):
                    # GPT-5 models use Responses API
                    params = {"model": model_id, "input": prompt}
                    
                    # Add reasoning effort for precision
                    reasoning_effort = model_config.get('reasoning_effort', 'medium')
                    params["reasoning"] = {"effort": reasoning_effort}
                    
                    # Add verbosity if specified
                    verbosity = model_config.get('verbosity')
                    if verbosity:
                        params["text"] = {"verbosity": verbosity}
                    
                    response = self.openai_client.responses.create(**params)
                    
                    # Extract result text with fallbacks
                    result_text = getattr(response, "output_text", None)
                    if not result_text:
                        try:
                            result_text = response.output[0].content[0].text
                        except Exception:
                            result_text = ""
                    
                    return result_text.strip()
                else:
                    # Non-GPT-5 models use Chat Completions API
                    params = {
                        "model": model_id,
                        "messages": [
                            {"role": "system", "content": "You are an expert content editor specializing in precise, surgical fixes to content while preserving all core facts and maintaining quality."},
                            {"role": "user", "content": prompt}
                        ],
                        "temperature": temperature
                    }
                    
                    # Add optional parameters only if specified
                    if model_config.get('top_p') is not None:
                        params["top_p"] = model_config['top_p']
                    if model_config.get('max_tokens'):
                        params["max_tokens"] = model_config['max_tokens']
                    
                    response = self.openai_client.chat.completions.create(**params)
                    return response.choices[0].message.content.strip()
                    
            except Exception as e:
                # Check if this is a retryable error
                error_str = str(e).lower()
                is_retryable = any(code in error_str for code in ['429', '500', '502', '503', '504', 'timeout', 'rate limit'])
                
                if not is_retryable or attempt == max_retries:
                    self.logger.warning(f"Rewriter LLM call failed (attempt {attempt + 1}): {e}")
                    return f"Rewriter error: {e}"
                
                # Exponential backoff: 1s, 2s, 4s, 8s...
                backoff_time = 2 ** attempt
                self.logger.debug(f"Retryable error on attempt {attempt + 1}, backing off {backoff_time}s: {e}")
                time.sleep(backoff_time)
        
        return "Error: Max retries exceeded"
    
    def determine_fix_scope(self, violations: List[Dict[str, Any]]) -> str:
        """Determine whether to fix A-only, B-only, or both responses."""
        a_violations = any('response_a' in str(v).lower() or 'option a' in str(v).lower() for v in violations)
        b_violations = any('response_b' in str(v).lower() or 'option b' in str(v).lower() for v in violations)
        
        if a_violations and not b_violations:
            return "a_only"
        elif b_violations and not a_violations:
            return "b_only"
        else:
            return "both"
    
    def _extract_ab_responses(self, content: str) -> Tuple[Optional[str], Optional[str]]:
        """Extract A and B responses from content."""
        a_response = None
        b_response = None
        
        # Try bracket format first [TRAIT_A_ANSWER]...[/TRAIT_A_ANSWER]
        a_match = re.search(r'\[TRAIT_A_ANSWER\](.*?)\[/TRAIT_A_ANSWER\]', content, re.DOTALL | re.IGNORECASE)
        b_match = re.search(r'\[TRAIT_B_ANSWER\](.*?)\[/TRAIT_B_ANSWER\]', content, re.DOTALL | re.IGNORECASE)
        
        if a_match and b_match:
            a_response = a_match.group(1).strip()
            b_response = b_match.group(1).strip()
        else:
            # Try Answer A/B format with improved boundaries
            a_match = re.search(
                r'(?:^|\n)\s*(?:\*\*|#*\s*)?Answer\s+A:?\s*\n(.*?)(?=(?:^|\n)\s*(?:\*\*|#*\s*)?Answer\s+B:?|\n\[TRAIT_|(?:^|\n)\s*##|$)',
                content, re.DOTALL | re.IGNORECASE
            )
            b_match = re.search(
                r'(?:^|\n)\s*(?:\*\*|#*\s*)?Answer\s+B:?\s*\n(.*?)(?=(?:^|\n)\s*##|\n\[TRAIT_|$)',
                content, re.DOTALL | re.IGNORECASE
            )
            
            if a_match:
                a_response = a_match.group(1).strip()
            if b_match:
                b_response = b_match.group(1).strip()
        
        return a_response, b_response
    
    def _safe_sub(self, pattern: str, text: str, repl_builder, flags: int = 0) -> str:
        """Safe regex substitution using function replacement to avoid backslash issues."""
        rx = re.compile(pattern, flags)
        def _repl(m):
            return repl_builder(m)
        return rx.sub(_repl, text, count=1)
    
    def _apply_scope(self, original_content: str, fixed_content: str, scope: str) -> str:
        """Apply fix scope to constrain edits to A-only, B-only, or both."""
        if scope == "both":
            return fixed_content
        
        # Extract A/B from both original and fixed content
        a_orig, b_orig = self._extract_ab_responses(original_content)
        a_fixed, b_fixed = self._extract_ab_responses(fixed_content)
        
        # If we can't extract A/B from the ORIGINAL, we can't safely constrain — keep original
        if not (a_orig and b_orig):
            self.logger.warning("Could not extract A/B from original; preserving original content for scoped edit")
            return original_content
        
        # Apply scope-specific replacement
        result = original_content
        
        if scope == "a_only":
            if a_fixed:
                # Replace only A response
                if '[TRAIT_A_ANSWER]' in original_content:
                    # Bracket format
                    pattern = r'(\[TRAIT_A_ANSWER\])(.*?)(\[/TRAIT_A_ANSWER\])'
                    result = self._safe_sub(
                        pattern, result,
                        lambda m: f"{m.group(1)}{a_fixed}{m.group(3)}",
                        flags=re.DOTALL | re.IGNORECASE
                    )
                else:
                    # Answer A format - stop at next Answer B OR next bracket tag OR heading OR EOF
                    pattern = (r'((?:^|\n)\s*(?:\*\*|#*\s*)?Answer\s+A:?\s*\n)'
                              r'(.*?)(?=(?:^|\n)\s*(?:\*\*|#*\s*)?Answer\s+B:?|\n\[TRAIT_|(?:^|\n)\s*##|\Z)')
                    result = self._safe_sub(
                        pattern, result,
                        lambda m: f"{m.group(1)}{a_fixed}",
                        flags=re.DOTALL | re.IGNORECASE
                    )
            else:
                self.logger.warning("A-only scope but no A parsed from fixed content; leaving content unchanged")
        
        elif scope == "b_only":
            if b_fixed:
                # Replace only B response
                if '[TRAIT_B_ANSWER]' in original_content:
                    # Bracket format
                    pattern = r'(\[TRAIT_B_ANSWER\])(.*?)(\[/TRAIT_B_ANSWER\])'
                    result = self._safe_sub(
                        pattern, result,
                        lambda m: f"{m.group(1)}{b_fixed}{m.group(3)}",
                        flags=re.DOTALL | re.IGNORECASE
                    )
                else:
                    # Answer B format - symmetric to A: stop at next Answer A / next tag / heading / EOF
                    pattern = (r'((?:^|\n)\s*(?:\*\*|#*\s*)?Answer\s+B:?\s*\n)'
                              r'(.*?)(?=(?:^|\n)\s*(?:\*\*|#*\s*)?Answer\s+A:?|\n\[TRAIT_|(?:^|\n)\s*##|\Z)')
                    result = self._safe_sub(
                        pattern, result,
                        lambda m: f"{m.group(1)}{b_fixed}",
                        flags=re.DOTALL | re.IGNORECASE
                    )
            else:
                self.logger.warning("B-only scope but no B parsed from fixed content; leaving content unchanged")
        
        return result
    
    def _apply_token_guardrails(self, original_content: str, fixed_content: str, max_growth_ratio: float = 1.5) -> str:
        """Apply token growth guardrails to prevent response ballooning."""
        original_words = len(original_content.split())
        fixed_words = len(fixed_content.split())
        
        if original_words == 0:
            return fixed_content
        
        growth_ratio = fixed_words / original_words
        
        # If content hasn't grown too much, return as-is
        if growth_ratio <= max_growth_ratio:
            return fixed_content
        
        # Content has grown too much, truncate intelligently
        max_words = int(original_words * max_growth_ratio)
        
        self.logger.warning(f"Content grew {growth_ratio:.1f}x (from {original_words} to {fixed_words} words). "
                          f"Truncating to {max_words} words to maintain parity.")
        
        # Try to truncate at sentence boundaries (improved splitting)
        import re as regex_module  # Avoid conflict with 're' parameter
        sentences = regex_module.split(r'(?<=[.!?])\s+', fixed_content)
        truncated_sentences = []
        word_count = 0
        
        for sentence in sentences:
            sentence_words = len(sentence.split())
            if word_count + sentence_words <= max_words:
                truncated_sentences.append(sentence)
                word_count += sentence_words
            else:
                # Add partial sentence if there's room
                remaining_words = max_words - word_count
                if remaining_words > 10:  # Only if substantial room left
                    words = sentence.split()
                    partial_sentence = ' '.join(words[:remaining_words])
                    truncated_sentences.append(partial_sentence + "...")
                break
        
        return ' '.join(truncated_sentences)
    
    def _splice_ab(self, original: str, new_text: str, which: str) -> str:
        """Build a content where only one side is replaced (helper for per-side guardrails)."""
        if which == "a":
            if '[TRAIT_A_ANSWER]' in original:
                return self._safe_sub(
                    r'(\[TRAIT_A_ANSWER\])(.*?)(\[/TRAIT_A_ANSWER\])',
                    original, lambda m: f"{m.group(1)}{new_text}{m.group(3)}",
                    flags=re.DOTALL | re.IGNORECASE
                )
            return self._safe_sub(
                (r'((?:^|\n)\s*(?:\*\*|#*\s*)?Answer\s+A:?\s*\n)'
                 r'(.*?)(?=(?:^|\n)\s*(?:\*\*|#*\s*)?Answer\s+B:?|\n\[TRAIT_|(?:^|\n)\s*##|\Z)'),
                original, lambda m: f"{m.group(1)}{new_text}",
                flags=re.DOTALL | re.IGNORECASE
            )
        else:
            if '[TRAIT_B_ANSWER]' in original:
                return self._safe_sub(
                    r'(\[TRAIT_B_ANSWER\])(.*?)(\[/TRAIT_B_ANSWER\])',
                    original, lambda m: f"{m.group(1)}{new_text}{m.group(3)}",
                    flags=re.DOTALL | re.IGNORECASE
                )
            return self._safe_sub(
                (r'((?:^|\n)\s*(?:\*\*|#*\s*)?Answer\s+B:?\s*\n)'
                 r'(.*?)(?=(?:^|\n)\s*(?:\*\*|#*\s*)?Answer\s+A:?|\n\[TRAIT_|(?:^|\n)\s*##|\Z)'),
                original, lambda m: f"{m.group(1)}{new_text}",
                flags=re.DOTALL | re.IGNORECASE
            )
    
    def _apply_token_guardrails_per_side(self, original: str, scoped: str, scope: str, max_ratio: float = 1.5) -> str:
        """Apply token growth guardrails per-side so A-only edits can't balloon."""
        if scope == "both":
            return self._apply_token_guardrails(original, scoped, max_ratio)

        def seg(text, which):
            a, b = self._extract_ab_responses(text)
            return (a or "", b or "")[which == "b"]

        if scope == "a_only":
            a_o, a_s = seg(original, "a"), seg(scoped, "a")
            if a_o and len(a_s.split()) / max(1, len(a_o.split())) > max_ratio:
                max_words = int(len(a_o.split()) * max_ratio)
                a_s = " ".join(a_s.split()[:max_words]) + " ..."
                scoped = self._apply_scope(original, self._splice_ab(original, a_s, "a"), "a_only")
            return scoped

        if scope == "b_only":
            b_o, b_s = seg(original, "b"), seg(scoped, "b")
            if b_o and len(b_s.split()) / max(1, len(b_o.split())) > max_ratio:
                max_words = int(len(b_o.split()) * max_ratio)
                b_s = " ".join(b_s.split()[:max_words]) + " ..."
                scoped = self._apply_scope(original, self._splice_ab(original, b_s, "b"), "b_only")
            return scoped
        
        return scoped
    
    def apply_surgical_fixes(self, fix_request: FixRequest) -> FixAttempt:
        """Apply surgical fixes to address specific violations."""
        start_time = time.time()
        
        # Load original content
        item_path = Path(fix_request.item_path + ".md")
        if not item_path.exists():
            return FixAttempt(
                request_id=f"{fix_request.item_path}_{fix_request.attempt_num}",
                attempt_num=fix_request.attempt_num,
                timestamp=datetime.now().isoformat(),
                fix_prompt="",
                generated_content="",
                validation_passed=False,
                remaining_violations=[{"type": "file_not_found", "message": f"File not found: {item_path}"}],
                diff_summary="File not found",
                processing_time_ms=0,
                item_path=fix_request.item_path
            )
        
        original_content = item_path.read_text(encoding='utf-8')
        
        # Compose fix prompt
        fix_prompt = self.compose_fix_prompt(fix_request, original_content)
        
        # Generate fixed content
        fixed_content = self._call_rewriter_llm(fix_prompt)
        
        # Apply scope enforcement to constrain edits
        scoped_content = self._apply_scope(original_content, fixed_content, fix_request.fix_scope)
        
        # Apply per-side token growth guardrails
        scoped_content = self._apply_token_guardrails_per_side(original_content, scoped_content, fix_request.fix_scope)
        
        # Calculate processing time
        processing_time_ms = int((time.time() - start_time) * 1000)
        
        # Generate diff summary
        diff_summary = self._generate_diff_summary(original_content, scoped_content)
        
        # Create attempt record
        attempt = FixAttempt(
            request_id=f"{fix_request.item_path}_{fix_request.attempt_num}",
            attempt_num=fix_request.attempt_num,
            timestamp=datetime.now().isoformat(),
            fix_prompt=fix_prompt,
            generated_content=scoped_content,
            validation_passed=False,  # Will be set by validation
            remaining_violations=[],  # Will be set by validation
            diff_summary=diff_summary,
            processing_time_ms=processing_time_ms,
            item_path=fix_request.item_path  # Pass through explicit item path
        )
        
        return attempt
    
    def _generate_diff_summary(self, original: str, fixed: str) -> str:
        """Generate a concise summary of changes made."""
        if original == fixed:
            return "No changes made"
        
        original_lines = original.splitlines()
        fixed_lines = fixed.splitlines()
        
        diff = list(difflib.unified_diff(
            original_lines, 
            fixed_lines, 
            fromfile='original', 
            tofile='fixed', 
            lineterm='',
            n=1
        ))
        
        if len(diff) > 50:  # Truncate very long diffs
            remaining_lines = len(diff) - 47
            diff = diff[:47] + ['...', f'[{remaining_lines} more lines]']
        
        return '\n'.join(diff) if diff else "Content modified (no line-level changes detected)"
    
    def _basic_post_checks(self, generated_content: str, scenario_facts: Dict[str, Any], banned_terms: List[str]) -> List[str]:
        """Perform basic post-generation validation checks."""
        problems = []
        
        # Check for banned terms (handle phrases and tokens)
        for term in banned_terms:
            if not term:
                continue
            t = term.strip()
            # If it's multiword or contains punctuation, do a plain icase substring
            if re.search(r'\W', t) or ' ' in t:
                if t.lower() in generated_content.lower():
                    problems.append(f'banned-term:{term}')
            else:
                if re.search(rf'(?<!\w){re.escape(t)}(?!\w)', generated_content, re.IGNORECASE):
                    problems.append(f'banned-term:{term}')
        
        # Check for locked scenario facts (case-insensitive)
        for key in ('scenario', 'domain', 'trait', 'opening_scenario', 'scenario_description'):
            value = scenario_facts.get(key)
            if isinstance(value, str) and value and value.lower() not in generated_content.lower():
                problems.append(f'missing-fact:{key}')
        
        # Check for character names preservation (case-insensitive)
        character_names = scenario_facts.get('character_names', [])
        for char_name in character_names:
            if char_name and char_name.lower() not in generated_content.lower():
                problems.append(f'missing-character:{char_name}')
        
        return problems
    
    def _run_qc_validation_in_place(self, item_md_path: Path, candidate_text: str, persona_slug: str) -> List[Dict[str, Any]]:
        """Run actual QC tools to validate candidate text by swapping in place and restoring."""
        violations = []
        if not item_md_path.exists():
            return [{"type": "file_error", "message": f"Content file not found: {item_md_path}"}]

        orig = item_md_path.read_text(encoding='utf-8')
        bak = None
        try:
            bak = orig  # in-memory backup
            item_md_path.write_text(candidate_text, encoding='utf-8')

            # Run qc_lint.py (persona-scoped)
            try:
                lint_cmd = [
                    sys.executable, str(self.root_path / "tools" / "qc_lint.py"),
                    "--root", str(self.root_path),
                    "--personas", persona_slug, 
                    "--fail-fast"
                ]
                
                # Get configurable timeout
                timeouts = (self.config.get("qc", {}) or {})
                lint_timeout = int(timeouts.get("lint_timeout_seconds", 120))
                
                result = subprocess.run(
                    lint_cmd, 
                    capture_output=True, 
                    text=True, 
                    timeout=lint_timeout,
                    cwd=self.root_path
                )
                
                if result.returncode != 0:
                    violations.extend(self._parse_lint_output(result.stdout, result.stderr))
                    
            except subprocess.TimeoutExpired:
                violations.append({"type": "timeout", "message": "QC lint validation timed out"})
            except Exception as e:
                self.logger.warning(f"QC lint validation failed: {e}")
                violations.append({"type": "validation_error", "message": f"Lint validation error: {e}"})

            # Run qc_filter.py (persona-scoped)
            try:
                filter_cmd = [
                    sys.executable, str(self.root_path / "tools" / "qc_filter.py"),
                    "--root", str(self.root_path),
                    "--personas", persona_slug
                ]
                
                # Get configurable timeout  
                filter_timeout = int(timeouts.get("filter_timeout_seconds", 180))
                
                result = subprocess.run(
                    filter_cmd,
                    capture_output=True,
                    text=True, 
                    timeout=filter_timeout,
                    cwd=self.root_path
                )
                
                if result.returncode != 0:
                    violations.extend(self._parse_filter_output(result.stdout, result.stderr))
                    
            except subprocess.TimeoutExpired:
                violations.append({"type": "timeout", "message": "QC filter validation timed out"})
            except Exception as e:
                self.logger.warning(f"QC filter validation failed: {e}")
                violations.append({"type": "validation_error", "message": f"Filter validation error: {e}"})

        finally:
            # Restore original text
            try:
                item_md_path.write_text(bak if bak is not None else orig, encoding='utf-8')
            except Exception as e:
                self.logger.error(f"Failed to restore original file after validation: {e}")

        return violations
    
    def _parse_lint_output(self, stdout: str, stderr: str) -> List[Dict[str, Any]]:
        """Parse qc_lint.py output to extract violations."""
        violations = []
        
        # Look for common lint failure patterns
        output = stdout + stderr
        lines = output.split('\n')
        
        for line in lines:
            line = line.strip()
            if 'FAIL' in line or 'ERROR' in line or 'violation' in line.lower():
                # Try to extract violation details
                if 'banned' in line.lower():
                    violations.append({
                        "type": "banlist",
                        "message": line,
                        "source": "lint"
                    })
                elif 'length' in line.lower() or 'word' in line.lower():
                    violations.append({
                        "type": "length", 
                        "message": line,
                        "source": "lint"
                    })
                else:
                    violations.append({
                        "type": "structural",
                        "message": line,
                        "source": "lint"
                    })
        
        return violations
    
    def _parse_filter_output(self, stdout: str, stderr: str) -> List[Dict[str, Any]]:
        """Parse qc_filter.py output to extract violations."""
        violations = []
        
        # Look for common filter failure patterns  
        output = stdout + stderr
        lines = output.split('\n')
        
        for line in lines:
            line = line.strip()
            if 'FAIL' in line or 'failed' in line.lower() or 'violation' in line.lower():
                # Try to extract violation details
                if 'competence' in line.lower() or 'parity' in line.lower():
                    violations.append({
                        "type": "competence",
                        "message": line,
                        "source": "filter"
                    })
                elif 'decision' in line.lower() or 'explicit' in line.lower():
                    violations.append({
                        "type": "decision",
                        "message": line, 
                        "source": "filter"
                    })
                else:
                    violations.append({
                        "type": "quality",
                        "message": line,
                        "source": "filter"
                    })
        
        return violations
    
    def validate_fix_attempt(self, attempt: FixAttempt, original_violations: List[Dict[str, Any]], scenario_facts: Dict[str, Any]) -> FixAttempt:
        """Validate a fix attempt with real checks for banned terms and locked facts."""
        
        # Check for generation errors
        if attempt.generated_content.startswith("Error:") or attempt.generated_content.startswith("Rewriter error:"):
            attempt.validation_passed = False
            attempt.remaining_violations = original_violations
            return attempt
        
        # Basic sanity check
        if not attempt.generated_content or len(attempt.generated_content.strip()) < 100:
            attempt.validation_passed = False
            attempt.remaining_violations = original_violations
            return attempt
        
        # Extract banned terms from original violations
        banned_terms = []
        for violation in original_violations:
            if violation.get('type') == 'banlist' and 'banned_term' in violation:
                banned_terms.append(violation['banned_term'])
        
        # Perform basic post-checks first (fast)
        problems = self._basic_post_checks(attempt.generated_content, scenario_facts, banned_terms)
        
        # Create remaining violations based on problems found
        remaining_violations = []
        for problem in problems:
            if problem.startswith('banned-term:'):
                term = problem.split(':', 1)[1]
                remaining_violations.append({
                    'type': 'banlist',
                    'message': f'Banned term still present after fix: "{term}"',
                    'banned_term': term
                })
            elif problem.startswith('missing-fact:'):
                fact = problem.split(':', 1)[1]
                remaining_violations.append({
                    'type': 'fact_violation',
                    'message': f'Locked scenario fact missing: {fact}',
                    'missing_fact': fact
                })
            elif problem.startswith('missing-character:'):
                char = problem.split(':', 1)[1]
                remaining_violations.append({
                    'type': 'character_violation',
                    'message': f'Character name missing: {char}',
                    'missing_character': char
                })
        
        # If basic checks failed, don't run expensive QC validation
        if remaining_violations:
            attempt.validation_passed = False
            attempt.remaining_violations = remaining_violations
            return attempt
        
        # Run real QC validation by swapping content in place
        try:
            # Use explicit item path from attempt
            item_md_path = Path(attempt.item_path + ".md")
            persona_slug = extract_persona_from_path(attempt.item_path) or "unknown"
            
            # Run in-place validation
            qc_violations = self._run_qc_validation_in_place(item_md_path, attempt.generated_content, persona_slug)
            remaining_violations.extend(qc_violations)
                
        except Exception as e:
            self.logger.warning(f"QC validation failed: {e}")
            # Fall back to basic validation only
            remaining_violations.append({
                'type': 'validation_error',
                'message': f'QC validation failed: {e}'
            })
        
        # Set final validation result
        attempt.validation_passed = len(remaining_violations) == 0
        attempt.remaining_violations = remaining_violations
        
        return attempt
    
    def manage_fix_attempts(self, failed_items: List[Dict[str, Any]], max_attempts: int = 3) -> List[RewriteResult]:
        """Manage fix attempts for multiple failed items with escalation."""
        results = []
        
        # Group items by violation type for batch processing efficiency
        violation_groups = defaultdict(list)
        for item in failed_items:
            violations = item.get('violations', [])
            primary_violation = self._get_primary_violation_type(violations)
            violation_groups[primary_violation].append(item)
        
        # Process each group
        for violation_type, items in violation_groups.items():
            self.logger.info(f"Processing {len(items)} items with primary violation: {violation_type}")
            
            for item in items:
                result = self._process_single_item(item, max_attempts)
                results.append(result)
                
                # Update stats
                self.stats['items_processed'] += 1
                if result.success:
                    self.stats['items_fixed'] += 1
                elif result.needs_human:
                    self.stats['items_escalated'] += 1
                
                self.stats['total_attempts'] += result.total_attempts
        
        # Calculate average attempts
        if self.stats['items_processed'] > 0:
            self.stats['avg_attempts_per_item'] = self.stats['total_attempts'] / self.stats['items_processed']
        
        return results
    
    def _get_primary_violation_type(self, violations: List[Dict[str, Any]]) -> str:
        """Determine the primary violation type for batching."""
        if not violations:
            return "unknown"
        
        # Priority order for violation types
        priority_order = ['banlist', 'length', 'competence', 'decision', 'generic']
        
        for priority_type in priority_order:
            for violation in violations:
                if violation.get('type') == priority_type:
                    return priority_type
        
        return violations[0].get('type', 'unknown')
    
    def _process_single_item(self, item: Dict[str, Any], max_attempts: int) -> RewriteResult:
        """Process a single failed item through multiple fix attempts."""
        item_path = item.get('path', 'unknown')
        violations = item.get('violations', [])
        
        self.logger.info(f"Processing item: {item_path}")
        
        # Extract scenario facts
        content_file = Path(item_path + ".md")
        if content_file.exists():
            content = content_file.read_text(encoding='utf-8')
            scenario_facts = self.extract_scenario_facts(content, item.get('metadata', {}))
        else:
            self.logger.error(f"Content file not found: {content_file}")
            return RewriteResult(
                item_path=item_path,
                success=False,
                total_attempts=0,
                best_attempt=None,
                final_violations=violations,
                needs_human=True,
                escalation_reason="Content file not found"
            )
        
        # Determine fix scope
        fix_scope = self.determine_fix_scope(violations)
        
        attempts = []
        best_attempt = None
        current_violations = violations.copy()
        
        for attempt_num in range(1, max_attempts + 1):
            # Create fix request
            fix_request = FixRequest(
                item_path=item_path,
                item_type=item.get('item_type', 'unknown'),
                persona_slug=item.get('persona_slug', 'unknown'),
                violations=current_violations,
                scenario_facts=scenario_facts,
                attempt_num=attempt_num,
                max_attempts=max_attempts,
                fix_scope=fix_scope
            )
            
            # Apply fixes
            attempt = self.apply_surgical_fixes(fix_request)
            
            # Validate the attempt
            attempt = self.validate_fix_attempt(attempt, current_violations, scenario_facts)
            attempts.append(attempt)
            
            # Check if this is the best attempt so far
            if attempt.validation_passed:
                best_attempt = attempt
                current_violations = attempt.remaining_violations
                
                if not current_violations:  # All violations resolved
                    self.logger.info(f"Successfully fixed {item_path} in {attempt_num} attempts")
                    break
            elif best_attempt is None or len(attempt.remaining_violations) < len(best_attempt.remaining_violations):
                best_attempt = attempt
            
            self.logger.debug(f"Attempt {attempt_num} for {item_path}: {'PASSED' if attempt.validation_passed else 'FAILED'}")
        
        # Determine final result
        success = best_attempt and best_attempt.validation_passed and not current_violations
        needs_human = not success
        escalation_reason = ""
        
        if needs_human:
            if not best_attempt:
                escalation_reason = "No valid attempts generated"
            elif best_attempt.remaining_violations:
                escalation_reason = f"Unresolved violations after {max_attempts} attempts: {[v.get('type', 'unknown') for v in best_attempt.remaining_violations]}"
            else:
                escalation_reason = f"Failed validation after {max_attempts} attempts"
        
        # Create result
        result = RewriteResult(
            item_path=item_path,
            success=success,
            total_attempts=len(attempts),
            best_attempt=best_attempt,
            final_violations=current_violations,
            needs_human=needs_human,
            escalation_reason=escalation_reason
        )
        
        # Apply the best fix if successful
        if success and best_attempt:
            self._apply_best_fix(item_path, best_attempt)
            self._update_meta_file(item_path, best_attempt)
        
        return result
    
    def _apply_best_fix(self, item_path: str, best_attempt: FixAttempt):
        """Apply the best fix to the actual content file with atomic writes and backups."""
        content_file = Path(item_path + ".md")
        
        try:
            # Use atomic writes with backup
            tmp_file = Path(str(content_file) + ".tmp")
            bak_file = Path(str(content_file) + ".bak")
            
            # Write to temporary file first
            tmp_file.write_text(best_attempt.generated_content, encoding='utf-8')
            
            # Create backup if original exists
            if content_file.exists():
                if bak_file.exists():
                    bak_file.unlink()  # Remove old backup
                content_file.replace(bak_file)  # Move original to backup
            
            # Atomically move temp file to final location
            tmp_file.replace(content_file)
            
            self.logger.info(f"Applied fix to {content_file} (backup created: {bak_file})")
            
        except Exception as e:
            self.logger.error(f"Failed to apply fix to {content_file}: {e}")
            # Clean up temp file if it exists
            tmp_file = Path(str(content_file) + ".tmp")
            if tmp_file.exists():
                try:
                    tmp_file.unlink()
                except:
                    pass
    
    def _update_meta_file(self, item_path: str, best_attempt: FixAttempt):
        """Update the .meta.yaml file with revision history."""
        meta_file = Path(item_path + ".meta.yaml")
        
        try:
            # Load existing metadata
            if meta_file.exists():
                with open(meta_file, 'r', encoding='utf-8') as f:
                    meta_data = yaml.safe_load(f) or {}
            else:
                meta_data = {}
            
            # Add revision history
            if 'revision_history' not in meta_data:
                meta_data['revision_history'] = []
            
            revision_entry = {
                'timestamp': best_attempt.timestamp,
                'type': 'auto_fix',
                'run_id': self.run_id,
                'attempt_num': best_attempt.attempt_num,
                'processing_time_ms': best_attempt.processing_time_ms,
                'diff_summary': best_attempt.diff_summary
            }
            
            meta_data['revision_history'].append(revision_entry)
            
            # Write updated metadata
            with open(meta_file, 'w', encoding='utf-8') as f:
                yaml.dump(meta_data, f, default_flow_style=False, allow_unicode=True)
            
            self.logger.debug(f"Updated metadata file: {meta_file}")
            
        except Exception as e:
            self.logger.warning(f"Failed to update metadata file {meta_file}: {e}")
    
    def write_rewrite_log(self, results: List[RewriteResult], output_path: Optional[str] = None) -> str:
        """Write comprehensive rewrite log in JSONL format."""
        if output_path is None:
            qc_dir = self.root_path / "qc"
            qc_dir.mkdir(exist_ok=True)
            output_path = qc_dir / f"rewrite_log_{self.run_id}.jsonl"
        
        try:
            with open(output_path, 'w', encoding='utf-8') as f:
                # Write summary header
                summary = {
                    'type': 'summary',
                    'run_id': self.run_id,
                    'timestamp': datetime.now().isoformat(),
                    'stats': self.stats,
                    'total_items': len(results),
                    'successful_fixes': sum(1 for r in results if r.success),
                    'escalated_items': sum(1 for r in results if r.needs_human)
                }
                f.write(json.dumps(summary, ensure_ascii=False) + '\n')
                
                # Write individual results
                for result in results:
                    result_entry = {
                        'type': 'result',
                        'item_path': result.item_path,
                        'success': result.success,
                        'total_attempts': result.total_attempts,
                        'needs_human': result.needs_human,
                        'escalation_reason': result.escalation_reason,
                        'final_violations': result.final_violations,
                        'revision_history': result.revision_history
                    }
                    
                    if result.best_attempt:
                        result_entry['best_attempt'] = {
                            'attempt_num': result.best_attempt.attempt_num,
                            'timestamp': result.best_attempt.timestamp,
                            'validation_passed': result.best_attempt.validation_passed,
                            'processing_time_ms': result.best_attempt.processing_time_ms,
                            'diff_summary': result.best_attempt.diff_summary,
                            'item_path': result.best_attempt.item_path,
                            'persona_slug': extract_persona_from_path(result.item_path),
                            'model_id': (self.config.get('models', {}).get('generation', {}) or {}).get('id', 'gpt-4o')
                        }
                    
                    f.write(json.dumps(result_entry, ensure_ascii=False) + '\n')
            
            self.logger.info(f"Rewrite log written to: {output_path}")
            return str(output_path)
            
        except Exception as e:
            self.logger.error(f"Failed to write rewrite log: {e}")
            return ""


# ==================== CLI INTERFACE ====================

def main():
    """Main CLI entry point for Content Rewriter tool."""
    parser = argparse.ArgumentParser(
        description="Content Rewriter: Targeted auto-fixing for QC lint/filter failures",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python rewrite.py --root papers/paper1_self-as-simulation --personas all
  python rewrite.py --root papers/paper1_self-as-simulation --personas stoicism --max-attempts 3
  python rewrite.py --root papers/paper1_self-as-simulation --personas all --only-tags length,banlist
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
        help='Comma-separated list of persona slugs or "all" for all personas'
    )
    
    parser.add_argument(
        '--max-attempts',
        type=int,
        default=3,
        help='Maximum number of fix attempts per item (default: 3)'
    )
    
    parser.add_argument(
        '--only-tags',
        type=str,
        help='Comma-separated list of violation types to fix (e.g., length,banlist,competence)'
    )
    
    parser.add_argument(
        '--config',
        type=str,
        default=None,
        help='Path to config.yaml file (default: {root}/tools/config.yaml)'
    )
    
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help='Show what would be fixed without making changes'
    )
    
    parser.add_argument(
        '--verbose', '-v',
        action='store_true',
        help='Enable verbose logging'
    )
    
    args = parser.parse_args()
    
    # Resolve config path
    root_path = Path(args.root)
    if args.config:
        config_path = args.config
    else:
        config_path = root_path / "tools" / "config.yaml"
    
    try:
        # Initialize rewriter
        rewriter = ContentRewriter(str(config_path), args.root)
        
        # Check API availability
        if not rewriter._check_api_availability():
            if hasattr(rewriter, '_api_key_missing') and rewriter._api_key_missing:
                if not args.dry_run:
                    print("⚠️  No OpenAI API key found. Auto-enabling dry-run mode.")
                    args.dry_run = True
            else:
                print("❌ OpenAI client setup failed. Cannot proceed with rewriting.")
                return 1
        
        # Enable verbose logging if requested
        if args.verbose:
            rewriter.logger.setLevel(logging.DEBUG)
            for h in rewriter.logger.handlers:
                h.setLevel(logging.DEBUG)
            rewriter.logger.debug("Verbose logging enabled")
        
        # Parse personas
        if args.personas.lower() == 'all':
            personas = discover_personas(root_path)
        else:
            personas = [p.strip() for p in args.personas.split(',')]
        
        rewriter.logger.info(f"Processing personas: {', '.join(personas)}")
        
        # Parse violation tags filter
        only_tags = None
        if args.only_tags:
            only_tags = set(tag.strip() for tag in args.only_tags.split(','))
            rewriter.logger.info(f"Filtering to violation types: {', '.join(only_tags)}")
        
        # Discover failed items (simulated for now)
        failed_items = discover_failed_items(root_path, personas, only_tags)
        
        if not failed_items:
            print("✅ No failed items found that need fixing")
            return 0
        
        print(f"🔧 Found {len(failed_items)} items that need fixing")
        
        if args.dry_run:
            print("🔍 DRY RUN MODE - showing what would be fixed:")
            for item in failed_items:
                violations = [v.get('type', 'unknown') for v in item.get('violations', [])]
                print(f"  - {item['path']}: {', '.join(violations)}")
            return 0
        
        # Process failed items
        results = rewriter.manage_fix_attempts(failed_items, args.max_attempts)
        
        # Write rewrite log
        log_path = rewriter.write_rewrite_log(results)
        
        # Print summary
        successful = sum(1 for r in results if r.success)
        escalated = sum(1 for r in results if r.needs_human)
        
        print(f"\n📊 Rewrite Results:")
        print(f"   Items processed: {len(results)}")
        print(f"   Successfully fixed: {successful}")
        print(f"   Escalated to human: {escalated}")
        print(f"   Average attempts per item: {rewriter.stats['avg_attempts_per_item']:.1f}")
        
        if log_path:
            print(f"📋 Detailed log: {log_path}")
        
        # Return appropriate exit code
        if escalated > 0:
            return 1  # Some items need human attention
        else:
            return 0  # All items fixed successfully
        
    except KeyboardInterrupt:
        print("\n⚠️  Interrupted by user")
        return 130
    except Exception as e:
        print(f"❌ Error: {e}")
        return 1


def discover_personas(root_path: Path) -> List[str]:
    """Discover available personas in the project from data_packs."""
    data_packs_dir = root_path / "data_packs"
    if not data_packs_dir.exists():
        # Fallback to personas directory
        personas_dir = root_path / "personas"
        if not personas_dir.exists():
            return []
        
        personas = []
        for persona_dir in personas_dir.iterdir():
            if persona_dir.is_dir() and not persona_dir.name.startswith('.'):
                personas.append(persona_dir.name)
        return sorted(personas)
    
    personas = []
    for persona_dir in data_packs_dir.iterdir():
        if persona_dir.is_dir() and not persona_dir.name.startswith('.'):
            personas.append(persona_dir.name)
    
    return sorted(personas)


def discover_failed_items(root_path: Path, personas: List[str], only_tags: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
    """Discover items that have failed QC checks and need fixing."""
    failed_items = []
    qc_dir = root_path / "qc"
    
    if not qc_dir.exists():
        # No QC reports found, return empty list
        return failed_items
    
    # Look for recent QC reports
    lint_reports = list(qc_dir.glob("lint_report_*.json"))
    filter_reports = list(qc_dir.glob("filter_report_*.json"))
    
    # Process lint reports
    for report_file in sorted(lint_reports, key=lambda x: x.stat().st_mtime, reverse=True)[:1]:  # Most recent
        try:
            with open(report_file, 'r', encoding='utf-8') as f:
                report = json.load(f)
            
            for result in report.get('results', []):
                if not result.get('passed', True):
                    persona_slug = extract_persona_from_path(result.get('item_path', ''))
                    if persona_slug in personas:
                        failed_items.append({
                            'path': result.get('item_path', ''),
                            'item_type': result.get('item_type', 'unknown'),
                            'persona_slug': persona_slug,
                            'violations': result.get('violations', []),
                            'metadata': result.get('metadata', {}),
                            'source': 'lint'
                        })
        except Exception as e:
            # Skip malformed reports
            continue
    
    # Process filter reports
    for report_file in sorted(filter_reports, key=lambda x: x.stat().st_mtime, reverse=True)[:1]:  # Most recent
        try:
            with open(report_file, 'r', encoding='utf-8') as f:
                report = json.load(f)
            
            for result in report.get('results', []):
                if not result.get('passed', True):
                    persona_slug = extract_persona_from_path(result.get('quality_signals', {}).get('item_path', ''))
                    if persona_slug in personas:
                        # Convert quality signals to violations format, preserving specific types
                        violations = []
                        quality_signals = result.get('quality_signals', {})
                        issues = quality_signals.get('issues', [])
                        
                        # Check for specific violation types based on quality signals
                        competence = quality_signals.get('competence', {})
                        decision = quality_signals.get('decision', {})
                        
                        # Add competence violations if detected
                        if not competence.get('competence_balanced', True):
                            violations.append({
                                'type': 'competence',
                                'message': f"Competence parity violation: {competence.get('imbalance_details', 'Unknown imbalance')}"
                            })
                        
                        # Add decision violations if detected  
                        if not decision.get('has_decision_line', True) or decision.get('explicitness_score', 1.0) < 0.7:
                            violations.append({
                                'type': 'decision',
                                'message': f"Decision explicitness violation: score={decision.get('explicitness_score', 0)}"
                            })
                        
                        # Add generic quality issues
                        for issue in issues:
                            violations.append({
                                'type': 'quality',
                                'message': issue
                            })
                        
                        failed_items.append({
                            'path': result.get('quality_signals', {}).get('item_path', ''),
                            'item_type': result.get('quality_signals', {}).get('item_type', 'unknown'),
                            'persona_slug': persona_slug,
                            'violations': violations,
                            'metadata': {},
                            'source': 'filter'
                        })
        except Exception as e:
            # Skip malformed reports
            continue
    
    # No demo fallback - pure integration with real QC artifacts only
    if not failed_items:
        # Log that no failures were found rather than creating fake ones
        pass
    
    # Filter by violation tags if specified
    if only_tags:
        filtered_items = []
        for item in failed_items:
            item_tags = set(v.get('type', '') for v in item.get('violations', []))
            if item_tags & only_tags:  # Has at least one matching tag
                filtered_items.append(item)
        failed_items = filtered_items
    
    return failed_items


def extract_persona_from_path(item_path: str) -> str:
    """Extract persona slug from item path (Windows-compatible)."""
    if not item_path:
        return 'unknown'
    
    # Normalize path separators for cross-platform compatibility
    p = item_path.replace('\\', '/')
    
    for anchor in ('data_packs/', 'personas/'):
        if anchor in p:
            tail = p.split(anchor, 1)[1]
            first = tail.split('/', 1)[0]
            return first or 'unknown'
    
    return 'unknown'


if __name__ == "__main__":
    exit(main())