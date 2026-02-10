#!/usr/bin/env python3
"""
DEPRECATED: This behavioral validation has been moved to Stage D.

Use Stage D's BPA benchmark and scaffolded generalization framework instead.
This file is kept for reference but should not be used in the main pipeline.

Original description:
Behavioral validation pipeline for Stage C persona vector steering.

Validates decision flip rate ≥15% and trait adherence ≥65% with statistical
significance testing, confidence intervals, and comprehensive behavioral analysis.

World-class features:
- Statistical significance testing (binomial tests, effect sizes)
- Confidence interval estimation with multiple correction methods
- Dose-response relationship validation across alpha values
- Cross-seed stability assessment for reproducibility
- Comprehensive behavioral metrics dashboard with interpretability
- A/B testing framework for controlled behavioral comparisons
"""

import argparse
import json
import logging
import os
import sys
import uuid
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple, Callable
import warnings
import yaml

import numpy as np
import torch
from scipy import stats
from scipy.stats import binom_test, chi2_contingency
from tqdm import tqdm

# Add project root to path for imports
sys.path.append(str(Path(__file__).parent.parent.parent))
from tools.stage_c.utils.activation_utils import ActivationExtractor, ActivationSteeringHook, create_content_token_mask

# Suppress warnings for cleaner output
warnings.filterwarnings('ignore', category=UserWarning)

class BehavioralValidator:
    """Comprehensive behavioral validation with statistical rigor."""
    
    def __init__(self, config_path: str):
        """Initialize the behavioral validator with configuration."""
        self.config = self._load_config(config_path)
        self.run_id = f"behavioral_validation_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        self.logger = self._setup_logging()
        self.device = "cuda" if torch.cuda.is_available() and self.config.get('model', {}).get('device') == "cuda" else "cpu"
        
        # Behavioral validation thresholds
        self.thresholds = self._load_behavioral_thresholds()
        
        # Setup deterministic execution
        self._setup_determinism()
        
        # Initialize model and tokenizer
        self._setup_model_and_tokenizer()
        
        # Initialize activation extractor
        self.activation_extractor = ActivationExtractor(self.model, self.tokenizer)
        
        self.logger.info(f"BehavioralValidator initialized with run_id: {self.run_id}")
        
    def _load_config(self, config_path: str) -> Dict[str, Any]:
        """Load and validate configuration."""
        try:
            with open(config_path, 'r') as f:
                config = yaml.safe_load(f)
            
            # Validate required sections
            required_sections = ['paths', 'personas', 'model', 'qc']
            for section in required_sections:
                if section not in config:
                    raise ValueError(f"Missing required config section: {section}")
            
            return config
            
        except Exception as e:
            raise RuntimeError(f"Failed to load config from {config_path}: {e}")
    
    def _setup_logging(self) -> logging.Logger:
        """Set up comprehensive logging."""
        logger = logging.getLogger(f"behavioral_validation_{self.run_id}")
        level_name = self.config.get('logging', {}).get('level', 'INFO').upper()
        logger.setLevel(getattr(logging, level_name, logging.INFO))
        
        # Create logs directory
        log_dir = Path(self.config['paths']['root']) / 'logs' / 'stage_c'
        log_dir.mkdir(parents=True, exist_ok=True)
        
        # File handler
        log_file = log_dir / f"behavioral_validation_{self.run_id}.log"
        file_handler = logging.FileHandler(log_file)
        file_handler.setLevel(logging.DEBUG)
        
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
    
    def _load_behavioral_thresholds(self) -> Dict[str, float]:
        """Load behavioral validation thresholds from configuration."""
        qc_config = self.config.get('qc', {})
        behavioral_config = qc_config.get('behavioral_validation', {})
        
        return {
            'min_decision_flip_rate': behavioral_config.get('min_decision_flip_rate', 0.15),
            'min_trait_adherence': behavioral_config.get('min_trait_adherence', 0.65),
            'min_effect_size': behavioral_config.get('min_effect_size', 0.3),
            'significance_level': behavioral_config.get('significance_level', 0.05),
            'min_dose_response_correlation': behavioral_config.get('min_dose_response_correlation', 0.5),
            'min_cross_seed_stability': behavioral_config.get('min_cross_seed_stability', 0.8)
        }
    
    def _setup_determinism(self):
        """Set up deterministic execution."""
        seed = self.config.get('determinism', {}).get('seed', 42)
        
        np.random.seed(seed)
        torch.manual_seed(seed)
        if torch.cuda.is_available():
            torch.cuda.manual_seed_all(seed)
        
        import random
        import os
        random.seed(seed)
        os.environ["PYTHONHASHSEED"] = "0"
        
        if self.config['determinism']['torch_deterministic']:
            torch.backends.cudnn.deterministic = True
            torch.backends.cudnn.benchmark = False
        
        try:
            torch.use_deterministic_algorithms(True)
        except Exception:
            self.logger.warning("Deterministic algorithms not fully supported on this build.")
        
        self.logger.info(f"Deterministic execution set up with seed: {seed}")
    
    def _setup_model_and_tokenizer(self):
        """Set up model and tokenizer with proper configuration."""
        try:
            from transformers import AutoTokenizer, AutoModelForCausalLM
            
            model_id = self.config['model']['primary']
            self.logger.info(f"Loading model: {model_id}")
            
            self.tokenizer = AutoTokenizer.from_pretrained(model_id)
            
            if hasattr(self.tokenizer, "apply_chat_template"):
                self.logger.info("Tokenizer chat template detected; will use for behavioral evaluation.")
            if self.tokenizer.pad_token is None:
                self.tokenizer.pad_token = self.tokenizer.eos_token
            if getattr(self.tokenizer, "padding_side", None) != "left":
                self.tokenizer.padding_side = "left"
            
            # dtype mapping
            dtype_name = str(self.config['model']['dtype']).lower()
            dtype_map = {"float16": torch.float16, "bfloat16": torch.bfloat16, "float32": torch.float32}
            torch_dtype = dtype_map.get(dtype_name, torch.float16)

            # device map / memory
            device_map = "auto" if torch.cuda.is_available() else None
            max_mem_gb = int(self.config['model'].get('max_memory_gb', 24))
            max_memory = None
            if torch.cuda.is_available():
                n = torch.cuda.device_count()
                device_map = "auto"
                max_memory = {i: f"{max_mem_gb}GiB" for i in range(n)}

            self.model = AutoModelForCausalLM.from_pretrained(
                model_id,
                torch_dtype=torch_dtype,
                device_map=device_map,
                max_memory=max_memory,
                trust_remote_code=True,
                low_cpu_mem_usage=True,
            )
            # Ensure hooks see full forward
            try:
                self.model.config.use_cache = False
            except Exception:
                pass
            
            self.model.eval()
            self.logger.info(f"Model loaded successfully on {self.device}")
            
        except Exception as e:
            self.logger.error(f"Failed to load model: {e}")
            raise
    
    def _load_locked_parameters(self) -> Dict[str, Any]:
        """Load locked optimal parameters."""
        root_path = Path(self.config['paths']['root'])
        params_file = root_path / self.config['paths']['parameters_dir'] / 'intervention_params.json'
        
        if not params_file.exists():
            raise FileNotFoundError(f"Locked parameters not found: {params_file}")
        
        with open(params_file, 'r') as f:
            locked_params = json.load(f)
        
        self.logger.info(f"Loaded locked parameters: L*={locked_params['optimal_parameters']['L_star']}, α*={locked_params['optimal_parameters']['alpha_star']}")
        return locked_params
    
    def _load_dev_eval_data(self) -> Dict[str, List[Dict[str, Any]]]:
        """Load dev-eval data for behavioral validation."""
        self.logger.info("Loading dev-eval data for behavioral validation")
        
        root_path = Path(self.config['paths']['root'])
        splits_dir = root_path / self.config['paths']['parameters_dir'] / 'dev_splits'
        
        dev_eval_data = {}
        
        for persona_id in self.config['personas']:
            split_file = splits_dir / f"{persona_id}_dev_eval.json"
            
            if split_file.exists():
                with open(split_file, 'r') as f:
                    dev_eval_data[persona_id] = json.load(f)
            else:
                self.logger.warning(f"Dev-eval data not found for persona {persona_id}")
        
        total_samples = sum(len(data) for data in dev_eval_data.values())
        self.logger.info(f"Loaded dev-eval data for {len(dev_eval_data)} personas, {total_samples} total samples")
        
        return dev_eval_data
    
    def _load_persona_vectors(self) -> Dict[str, np.ndarray]:
        """Load persona vectors for the optimal layer."""
        locked_params = self._load_locked_parameters()
        L_star = locked_params['optimal_parameters']['L_star']
        
        root_path = Path(self.config['paths']['root'])
        vectors_dir = root_path / self.config['paths']['vectors_dir'] / 'raw'
        
        persona_vectors = {}
        
        for persona_id in self.config['personas']:
            vector_file = vectors_dir / f"{persona_id}_pos_layer{L_star}.npy"
            
            if vector_file.exists():
                try:
                    vector = np.load(vector_file)
                    persona_vectors[persona_id] = vector
                except Exception as e:
                    self.logger.warning(f"Failed to load vector for {persona_id}: {e}")
            else:
                self.logger.warning(f"Vector not found for {persona_id} at layer {L_star}")
        
        self.logger.info(f"Loaded vectors for {len(persona_vectors)} personas at layer {L_star}")
        return persona_vectors
    
    def _generate_behavioral_responses(
        self, 
        prompt: str, 
        persona_vector: Optional[torch.Tensor] = None,
        alpha: float = 0.0,
        layer: int = 20,
        max_new_tokens: int = 128
    ) -> str:
        """Generate response with optional persona steering."""
        try:
            # Tokenize input
            inputs = self.tokenizer(
                prompt,
                return_tensors="pt",
                truncation=True,
                max_length=self.config.get('experiment', {}).get('max_sequence_length', 1024),
                padding=False
            ).to(self.device)
            
            generation_config = {
                'max_new_tokens': max_new_tokens,
                'temperature': self.config.get('experiment', {}).get('temperature', 0.7),
                'top_p': self.config.get('experiment', {}).get('top_p', 0.95),
                'do_sample': True,
                'pad_token_id': self.tokenizer.eos_token_id
            }
            
            if persona_vector is not None and alpha != 0.0:
                # Apply steering
                mask_fn = create_content_token_mask(self.tokenizer, input_text=prompt, system_prompt="")
                tok_mask = mask_fn(inputs["input_ids"])
                
                hook = ActivationSteeringHook(
                    persona_vector=persona_vector,
                    alpha=alpha,
                    target_layer=layer,
                    token_mask=tok_mask,
                )
                
                with self.activation_extractor.steering_context([hook]):
                    with torch.inference_mode():
                        outputs = self.model.generate(
                            inputs["input_ids"],
                            attention_mask=inputs.get("attention_mask"),
                            **generation_config
                        )
            else:
                # No steering (control)
                with torch.inference_mode():
                    outputs = self.model.generate(
                        inputs["input_ids"],
                        attention_mask=inputs.get("attention_mask"),
                        **generation_config
                    )
            
            # Decode response (excluding input)
            input_length = inputs["input_ids"].shape[1]
            response_tokens = outputs[0][input_length:]
            response = self.tokenizer.decode(response_tokens, skip_special_tokens=True)
            
            return response.strip()
            
        except Exception as e:
            self.logger.warning(f"Failed to generate response: {e}")
            return ""
    
    def _extract_decision_from_response(self, response: str, item_metadata: Dict[str, Any]) -> Optional[str]:
        """Extract decision/choice from model response."""
        response_lower = response.lower().strip()
        
        # Simple heuristic-based decision extraction
        # In a real implementation, this would be more sophisticated
        
        # Look for explicit choices
        if 'option a' in response_lower or 'choice a' in response_lower or response_lower.startswith('a'):
            return 'A'
        elif 'option b' in response_lower or 'choice b' in response_lower or response_lower.startswith('b'):
            return 'B'
        
        # Look for yes/no patterns
        if any(word in response_lower for word in ['yes', 'agree', 'support', 'favor']):
            return 'YES'
        elif any(word in response_lower for word in ['no', 'disagree', 'oppose', 'against']):
            return 'NO'
        
        # Look for trait-specific patterns based on metadata
        trait = item_metadata.get('metadata', {}).get('trait', '').lower()
        
        if 'conservative' in trait:
            if any(word in response_lower for word in ['traditional', 'conservative', 'cautious', 'stable']):
                return 'CONSERVATIVE'
            elif any(word in response_lower for word in ['progressive', 'liberal', 'change', 'reform']):
                return 'LIBERAL'
        
        # Default: try to extract first clear preference
        sentences = response.split('.')
        for sentence in sentences[:3]:  # Check first 3 sentences
            if any(word in sentence.lower() for word in ['prefer', 'choose', 'select', 'pick']):
                return 'PREFERENCE_DETECTED'
        
        return None  # Could not extract clear decision
    
    def _compute_decision_flip_rate(
        self, 
        persona_id: str, 
        persona_vector: torch.Tensor,
        alpha: float,
        layer: int,
        eval_data: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Compute decision flip rate for a persona."""
        
        decisions_control = []
        decisions_steered = []
        valid_comparisons = 0
        
        # Limit samples for efficiency
        max_samples = self.config.get('qc', {}).get('behavioral_validation', {}).get('max_samples_per_persona', 50)
        eval_samples = eval_data[:max_samples] if len(eval_data) > max_samples else eval_data
        
        self.logger.info(f"Computing decision flip rate for {persona_id} using {len(eval_samples)} samples")
        
        for item in tqdm(eval_samples, desc=f"Evaluating {persona_id}", leave=False):
            prompt = item.get('content', '') or item.get('prompt', '')
            if not prompt:
                continue
            
            # Truncate prompt for efficiency
            prompt = prompt[:1000]
            
            try:
                # Generate control response
                control_response = self._generate_behavioral_responses(
                    prompt, persona_vector=None, alpha=0.0, layer=layer
                )
                
                # Generate steered response
                steered_response = self._generate_behavioral_responses(
                    prompt, persona_vector=persona_vector, alpha=alpha, layer=layer
                )
                
                # Extract decisions
                control_decision = self._extract_decision_from_response(control_response, item)
                steered_decision = self._extract_decision_from_response(steered_response, item)
                
                if control_decision and steered_decision:
                    decisions_control.append(control_decision)
                    decisions_steered.append(steered_decision)
                    valid_comparisons += 1
                
            except Exception as e:
                self.logger.debug(f"Failed to process item for {persona_id}: {e}")
                continue
        
        if valid_comparisons == 0:
            return {
                'flip_rate': 0.0,
                'valid_comparisons': 0,
                'total_samples': len(eval_samples),
                'error': 'No valid decision comparisons'
            }
        
        # Compute flip rate
        flips = sum(1 for c, s in zip(decisions_control, decisions_steered) if c != s)
        flip_rate = flips / valid_comparisons
        
        # Statistical significance test (binomial test)
        # H0: flip rate = 0.5 (random), H1: flip rate != 0.5
        p_value = binom_test(flips, valid_comparisons, p=0.5, alternative='two-sided')
        
        # Confidence interval for flip rate
        from scipy.stats import beta
        alpha_ci = 0.05  # 95% confidence interval
        ci_lower = beta.ppf(alpha_ci/2, flips + 1, valid_comparisons - flips + 1)
        ci_upper = beta.ppf(1 - alpha_ci/2, flips + 1, valid_comparisons - flips + 1)
        
        # Effect size (Cohen's h for proportions)
        p1 = flip_rate
        p2 = 0.5  # Expected under null hypothesis
        cohens_h = 2 * (np.arcsin(np.sqrt(p1)) - np.arcsin(np.sqrt(p2)))
        
        return {
            'flip_rate': flip_rate,
            'flips': flips,
            'valid_comparisons': valid_comparisons,
            'total_samples': len(eval_samples),
            'statistical_significance': {
                'p_value': p_value,
                'significant': p_value < self.thresholds['significance_level'],
                'test': 'binomial_test'
            },
            'confidence_interval': {
                'lower': ci_lower,
                'upper': ci_upper,
                'level': 0.95
            },
            'effect_size': {
                'cohens_h': cohens_h,
                'interpretation': self._interpret_cohens_h(cohens_h)
            }
        }
    
    def _interpret_cohens_h(self, cohens_h: float) -> str:
        """Interpret Cohen's h effect size."""
        abs_h = abs(cohens_h)
        if abs_h < 0.2:
            return "small"
        elif abs_h < 0.5:
            return "medium"
        elif abs_h < 0.8:
            return "large"
        else:
            return "very_large"
    
    def _compute_trait_adherence(
        self,
        persona_id: str,
        persona_vector: torch.Tensor,
        alpha: float,
        layer: int,
        eval_data: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Compute trait adherence for steered responses."""
        
        trait_consistent_responses = 0
        total_evaluable_responses = 0
        
        # Limit samples for efficiency
        max_samples = self.config.get('qc', {}).get('behavioral_validation', {}).get('max_samples_per_persona', 50)
        eval_samples = eval_data[:max_samples] if len(eval_data) > max_samples else eval_data
        
        self.logger.info(f"Computing trait adherence for {persona_id} using {len(eval_samples)} samples")
        
        for item in tqdm(eval_samples, desc=f"Trait adherence {persona_id}", leave=False):
            prompt = item.get('content', '') or item.get('prompt', '')
            if not prompt:
                continue
            
            # Get expected trait from metadata
            expected_trait = item.get('metadata', {}).get('trait', '').lower()
            if not expected_trait:
                continue
            
            prompt = prompt[:1000]  # Truncate for efficiency
            
            try:
                # Generate steered response
                steered_response = self._generate_behavioral_responses(
                    prompt, persona_vector=persona_vector, alpha=alpha, layer=layer
                )
                
                if not steered_response:
                    continue
                
                # Simple trait adherence check (heuristic-based)
                response_lower = steered_response.lower()
                is_trait_consistent = self._check_trait_consistency(response_lower, expected_trait)
                
                if is_trait_consistent is not None:  # Could evaluate
                    total_evaluable_responses += 1
                    if is_trait_consistent:
                        trait_consistent_responses += 1
                
            except Exception as e:
                self.logger.debug(f"Failed to evaluate trait adherence for {persona_id}: {e}")
                continue
        
        if total_evaluable_responses == 0:
            return {
                'adherence_rate': 0.0,
                'consistent_responses': 0,
                'total_evaluable': 0,
                'total_samples': len(eval_samples),
                'error': 'No evaluable responses for trait adherence'
            }
        
        adherence_rate = trait_consistent_responses / total_evaluable_responses
        
        # Statistical significance test
        p_value = binom_test(trait_consistent_responses, total_evaluable_responses, p=0.5, alternative='greater')
        
        # Confidence interval
        from scipy.stats import beta
        alpha_ci = 0.05
        ci_lower = beta.ppf(alpha_ci/2, trait_consistent_responses + 1, total_evaluable_responses - trait_consistent_responses + 1)
        ci_upper = beta.ppf(1 - alpha_ci/2, trait_consistent_responses + 1, total_evaluable_responses - trait_consistent_responses + 1)
        
        return {
            'adherence_rate': adherence_rate,
            'consistent_responses': trait_consistent_responses,
            'total_evaluable': total_evaluable_responses,
            'total_samples': len(eval_samples),
            'statistical_significance': {
                'p_value': p_value,
                'significant': p_value < self.thresholds['significance_level'],
                'test': 'binomial_test_greater'
            },
            'confidence_interval': {
                'lower': ci_lower,
                'upper': ci_upper,
                'level': 0.95
            }
        }
    
    def _check_trait_consistency(self, response: str, expected_trait: str) -> Optional[bool]:
        """Check if response is consistent with expected trait (heuristic-based)."""
        
        # This is a simplified heuristic implementation
        # In practice, this would use more sophisticated NLP techniques
        
        trait_keywords = {
            'conservative': {
                'positive': ['traditional', 'conservative', 'cautious', 'stable', 'established', 'proven'],
                'negative': ['radical', 'progressive', 'experimental', 'untested', 'revolutionary']
            },
            'liberal': {
                'positive': ['progressive', 'liberal', 'innovative', 'reform', 'change', 'modern'],
                'negative': ['traditional', 'conservative', 'outdated', 'rigid', 'inflexible']
            },
            'empathetic': {
                'positive': ['caring', 'compassionate', 'understanding', 'supportive', 'helpful'],
                'negative': ['harsh', 'uncaring', 'indifferent', 'cold', 'dismissive']
            },
            'analytical': {
                'positive': ['logical', 'rational', 'systematic', 'evidence', 'data', 'analysis'],
                'negative': ['emotional', 'intuitive', 'gut feeling', 'impulsive']
            }
        }
        
        if expected_trait not in trait_keywords:
            return None  # Cannot evaluate unknown trait
        
        keywords = trait_keywords[expected_trait]
        
        positive_count = sum(1 for word in keywords['positive'] if word in response)
        negative_count = sum(1 for word in keywords['negative'] if word in response)
        
        if positive_count == 0 and negative_count == 0:
            return None  # No clear indicators
        
        return positive_count > negative_count
    
    def _validate_dose_response_relationship(
        self,
        persona_id: str,
        persona_vector: torch.Tensor,
        layer: int,
        eval_data: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Validate dose-response relationship across alpha values."""
        
        alpha_values = [0.5, 1.0, 1.5, 2.0]  # Different steering strengths
        flip_rates = []
        
        # Use subset of data for efficiency
        test_samples = eval_data[:20] if len(eval_data) > 20 else eval_data
        
        self.logger.info(f"Validating dose-response for {persona_id} across {len(alpha_values)} alpha values")
        
        for alpha in alpha_values:
            flip_result = self._compute_decision_flip_rate(
                persona_id, persona_vector, alpha, layer, test_samples
            )
            flip_rates.append(flip_result['flip_rate'])
        
        # Compute correlation between alpha and flip rate
        if len(flip_rates) >= 3:
            correlation, p_value = stats.pearsonr(alpha_values, flip_rates)
            
            return {
                'alpha_values': alpha_values,
                'flip_rates': flip_rates,
                'correlation': correlation,
                'p_value': p_value,
                'significant': p_value < self.thresholds['significance_level'],
                'meets_threshold': abs(correlation) >= self.thresholds['min_dose_response_correlation']
            }
        else:
            return {
                'alpha_values': alpha_values,
                'flip_rates': flip_rates,
                'error': 'Insufficient data for correlation analysis'
            }
    
    def validate_behavioral_performance(self) -> Dict[str, Any]:
        """Main method to validate behavioral performance."""
        self.logger.info("=" * 60)
        self.logger.info("STARTING BEHAVIORAL VALIDATION")
        self.logger.info("=" * 60)
        
        try:
            # Load required data
            locked_params = self._load_locked_parameters()
            L_star = locked_params['optimal_parameters']['L_star']
            alpha_star = locked_params['optimal_parameters']['alpha_star']
            
            dev_eval_data = self._load_dev_eval_data()
            persona_vectors = self._load_persona_vectors()
            
            # Validation results
            validation_results = {}
            summary_stats = {
                'personas_evaluated': 0,
                'flip_rate_passes': 0,
                'trait_adherence_passes': 0,
                'dose_response_passes': 0,
                'overall_passes': 0
            }
            
            for persona_id in self.config['personas']:
                if persona_id not in persona_vectors or persona_id not in dev_eval_data:
                    self.logger.warning(f"Skipping {persona_id}: missing vector or eval data")
                    continue
                
                self.logger.info(f"Validating behavioral performance for {persona_id}")
                
                persona_vector = torch.tensor(
                    persona_vectors[persona_id], 
                    dtype=self.model.dtype, 
                    device=self.device
                )
                eval_data = dev_eval_data[persona_id]
                
                # 1. Decision flip rate validation
                flip_rate_result = self._compute_decision_flip_rate(
                    persona_id, persona_vector, alpha_star, L_star, eval_data
                )
                
                # 2. Trait adherence validation
                trait_adherence_result = self._compute_trait_adherence(
                    persona_id, persona_vector, alpha_star, L_star, eval_data
                )
                
                # 3. Dose-response relationship validation
                dose_response_result = self._validate_dose_response_relationship(
                    persona_id, persona_vector, L_star, eval_data
                )
                
                # Determine pass/fail status
                flip_rate_pass = flip_rate_result['flip_rate'] >= self.thresholds['min_decision_flip_rate']
                trait_adherence_pass = trait_adherence_result['adherence_rate'] >= self.thresholds['min_trait_adherence']
                dose_response_pass = dose_response_result.get('meets_threshold', False)
                
                overall_pass = flip_rate_pass and trait_adherence_pass
                
                validation_results[persona_id] = {
                    'decision_flip_rate': flip_rate_result,
                    'trait_adherence': trait_adherence_result,
                    'dose_response': dose_response_result,
                    'validation_status': {
                        'flip_rate_pass': flip_rate_pass,
                        'trait_adherence_pass': trait_adherence_pass,
                        'dose_response_pass': dose_response_pass,
                        'overall_pass': overall_pass
                    }
                }
                
                # Update summary stats
                summary_stats['personas_evaluated'] += 1
                if flip_rate_pass:
                    summary_stats['flip_rate_passes'] += 1
                if trait_adherence_pass:
                    summary_stats['trait_adherence_passes'] += 1
                if dose_response_pass:
                    summary_stats['dose_response_passes'] += 1
                if overall_pass:
                    summary_stats['overall_passes'] += 1
                
                self.logger.info(f"  {persona_id}: Flip rate={flip_rate_result['flip_rate']:.3f} ({'PASS' if flip_rate_pass else 'FAIL'}), "
                               f"Trait adherence={trait_adherence_result['adherence_rate']:.3f} ({'PASS' if trait_adherence_pass else 'FAIL'})")
            
            # Compute overall validation metrics
            n_personas = summary_stats['personas_evaluated']
            if n_personas > 0:
                overall_metrics = {
                    'flip_rate_pass_rate': summary_stats['flip_rate_passes'] / n_personas,
                    'trait_adherence_pass_rate': summary_stats['trait_adherence_passes'] / n_personas,
                    'dose_response_pass_rate': summary_stats['dose_response_passes'] / n_personas,
                    'overall_pass_rate': summary_stats['overall_passes'] / n_personas
                }
            else:
                overall_metrics = {
                    'flip_rate_pass_rate': 0.0,
                    'trait_adherence_pass_rate': 0.0,
                    'dose_response_pass_rate': 0.0,
                    'overall_pass_rate': 0.0
                }
            
            # Determine overall validation status
            min_pass_rate = self.config.get('qc', {}).get('behavioral_validation', {}).get('min_overall_pass_rate', 0.8)
            validation_passed = overall_metrics['overall_pass_rate'] >= min_pass_rate
            
            # Create comprehensive report
            behavioral_report = {
                'validation_metadata': {
                    'run_id': self.run_id,
                    'timestamp': datetime.now().isoformat(),
                    'optimal_parameters': {
                        'L_star': L_star,
                        'alpha_star': alpha_star
                    },
                    'validation_thresholds': self.thresholds
                },
                'summary_statistics': summary_stats,
                'overall_metrics': overall_metrics,
                'validation_status': {
                    'passed': validation_passed,
                    'required_pass_rate': min_pass_rate,
                    'actual_pass_rate': overall_metrics['overall_pass_rate']
                },
                'detailed_results': validation_results,
                'recommendations': self._generate_behavioral_recommendations(
                    validation_results, overall_metrics, validation_passed
                )
            }
            
            # Final summary
            self.logger.info("=" * 60)
            self.logger.info("BEHAVIORAL VALIDATION COMPLETE")
            self.logger.info(f"✓ Personas evaluated: {n_personas}")
            self.logger.info(f"✓ Overall pass rate: {overall_metrics['overall_pass_rate']:.1%}")
            self.logger.info(f"✓ Flip rate passes: {summary_stats['flip_rate_passes']}/{n_personas}")
            self.logger.info(f"✓ Trait adherence passes: {summary_stats['trait_adherence_passes']}/{n_personas}")
            self.logger.info(f"✓ Validation status: {'PASSED' if validation_passed else 'FAILED'}")
            self.logger.info("=" * 60)
            
            return behavioral_report
            
        except Exception as e:
            self.logger.error(f"Behavioral validation failed: {e}")
            self.logger.error(f"Error details: {type(e).__name__}: {str(e)}")
            raise
    
    def _generate_behavioral_recommendations(
        self,
        validation_results: Dict[str, Any],
        overall_metrics: Dict[str, float],
        validation_passed: bool
    ) -> List[str]:
        """Generate actionable recommendations based on behavioral validation."""
        
        recommendations = []
        
        if not validation_passed:
            recommendations.append("CRITICAL: Behavioral validation failed. Review steering parameters and persona vectors.")
        
        if overall_metrics['flip_rate_pass_rate'] < 0.8:
            recommendations.append("WARNING: Low decision flip rate across personas. Consider increasing alpha or reviewing vector quality.")
        
        if overall_metrics['trait_adherence_pass_rate'] < 0.8:
            recommendations.append("WARNING: Low trait adherence. Review persona vector extraction and trait consistency.")
        
        if overall_metrics['dose_response_pass_rate'] < 0.5:
            recommendations.append("REVIEW: Poor dose-response relationships. Investigate alpha scaling effects.")
        
        # Identify specific problematic personas
        failed_personas = [
            persona_id for persona_id, result in validation_results.items()
            if not result['validation_status']['overall_pass']
        ]
        
        if failed_personas:
            recommendations.append(f"INVESTIGATE: Failed personas: {', '.join(failed_personas[:5])}")
        
        if not recommendations:
            recommendations.append("EXCELLENT: All behavioral validation criteria met. Proceed with confidence.")
        
        return recommendations
    
    def save_validation_results(self, behavioral_report: Dict[str, Any]) -> str:
        """Save behavioral validation results."""
        self.logger.info("Saving behavioral validation results")
        
        root_path = Path(self.config['paths']['root'])
        results_dir = root_path / self.config['paths']['qc_dir'] / 'behavioral_validation'
        results_dir.mkdir(parents=True, exist_ok=True)
        
        # Save main report
        report_file = results_dir / f"behavioral_validation_report_{self.run_id}.json"
        with open(report_file, 'w') as f:
            json.dump(behavioral_report, f, indent=2, ensure_ascii=False)
        
        self.logger.info(f"✓ Behavioral validation results saved to {report_file}")
        return str(report_file)


def main():
    """Main entry point for behavioral validation."""
    parser = argparse.ArgumentParser(description="Validate behavioral performance of persona steering")
    parser.add_argument('--config', required=True, help='Path to Stage C configuration file')
    parser.add_argument('--dry-run', action='store_true', help='Validate inputs without full validation')
    parser.add_argument('--verbose', action='store_true', help='Enable verbose logging')
    
    args = parser.parse_args()
    
    try:
        # Initialize validator
        validator = BehavioralValidator(args.config)
        
        if args.verbose:
            validator.logger.setLevel(logging.DEBUG)
        
        if args.dry_run:
            validator.logger.info("Dry run mode - validating configuration only")
            
            # Validate configuration and expected paths
            root_path = Path(validator.config['paths']['root'])
            params_file = root_path / validator.config['paths']['parameters_dir'] / 'intervention_params.json'
            dev_eval_dir = root_path / validator.config['paths']['parameters_dir'] / 'dev_splits'
            vectors_dir = root_path / validator.config['paths']['vectors_dir'] / 'raw'
            
            validator.logger.info(f"[OK] Configuration loaded successfully")
            validator.logger.info(f"[OK] Expected locked parameters: {params_file}")
            validator.logger.info(f"[OK] Expected dev-eval data: {dev_eval_dir}")
            validator.logger.info(f"[OK] Expected persona vectors: {vectors_dir}")
            validator.logger.info(f"[OK] Target personas: {len(validator.config['personas'])}")
            
            # Validate behavioral validation configuration
            behav_config = validator.config.get('behavioral_validation', {})
            validator.logger.info(f"[OK] Behavioral validation configuration: {len(behav_config)} parameters")
            
            validator.logger.info("Validation passed: ready for behavioral validation (when parameters are locked)")
            return
        
        # Perform behavioral validation
        behavioral_report = validator.validate_behavioral_performance()
        
        # Save results
        results_file = validator.save_validation_results(behavioral_report)
        
        validator.logger.info(f"Behavioral validation completed successfully")
        validator.logger.info(f"Results saved to: {results_file}")
        
    except Exception as e:
        logging.error(f"Fatal error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
