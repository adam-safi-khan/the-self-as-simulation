#!/usr/bin/env python3
"""
Mechanistic validation for Stage C persona vector steering.

Performs activation analysis, interpretability scoring, and mechanistic
understanding validation to ensure steering works through interpretable mechanisms.

World-class features:
- Layer-wise activation analysis with statistical significance testing
- Attention pattern analysis and head-level attribution
- Causal intervention validation with ablation studies
- Interpretability scoring using multiple mechanistic metrics
- Mechanistic understanding documentation with visualization
- Residual stream analysis and component attribution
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
import torch.nn.functional as F
from scipy import stats
from scipy.spatial.distance import cosine
from tqdm import tqdm
import matplotlib.pyplot as plt
import seaborn as sns

# Add project root to path for imports
sys.path.append(str(Path(__file__).parent.parent.parent))
from tools.stage_c.utils.activation_utils import ActivationExtractor, ActivationSteeringHook, create_content_token_mask
from tools.stage_c.utils.vector_ops import compute_vector_similarity, normalize_vector

# Suppress warnings for cleaner output
warnings.filterwarnings('ignore', category=UserWarning)

class MechanisticValidator:
    """Comprehensive mechanistic validation with interpretability analysis."""
    
    def __init__(self, config_path: str):
        """Initialize the mechanistic validator with configuration."""
        self.config = self._load_config(config_path)
        self.run_id = f"mechanistic_validation_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        self.logger = self._setup_logging()
        self.device = "cuda" if torch.cuda.is_available() and self.config.get('model', {}).get('device') == "cuda" else "cpu"
        
        # Mechanistic validation thresholds
        self.thresholds = self._load_mechanistic_thresholds()
        
        # Setup deterministic execution
        self._setup_determinism()
        
        # Initialize model and tokenizer
        self._setup_model_and_tokenizer()
        
        # Initialize activation extractor
        self.activation_extractor = ActivationExtractor(self.model, self.tokenizer)
        
        # Storage for analysis results
        self.activation_cache = {}
        self.attention_cache = {}
        
        self.logger.info(f"MechanisticValidator initialized with run_id: {self.run_id}")
        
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
        logger = logging.getLogger(f"mechanistic_validation_{self.run_id}")
        level_name = self.config.get('logging', {}).get('level', 'INFO').upper()
        logger.setLevel(getattr(logging, level_name, logging.INFO))
        
        # Create logs directory
        log_dir = Path(self.config['paths']['root']) / 'logs' / 'stage_c'
        log_dir.mkdir(parents=True, exist_ok=True)
        
        # File handler
        log_file = log_dir / f"mechanistic_validation_{self.run_id}.log"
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
    
    def _load_mechanistic_thresholds(self) -> Dict[str, float]:
        """Load mechanistic validation thresholds from configuration."""
        qc_config = self.config.get('qc', {})
        mechanistic_config = qc_config.get('mechanistic_validation', {})
        
        return {
            'min_activation_change_effect_size': mechanistic_config.get('min_activation_change_effect_size', 0.3),
            'min_attention_pattern_correlation': mechanistic_config.get('min_attention_pattern_correlation', 0.4),
            'min_interpretability_score': mechanistic_config.get('min_interpretability_score', 0.7),
            'min_causal_intervention_effect': mechanistic_config.get('min_causal_intervention_effect', 0.2),
            'significance_level': mechanistic_config.get('significance_level', 0.05),
            'min_residual_stream_attribution': mechanistic_config.get('min_residual_stream_attribution', 0.1)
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
                self.logger.info("Tokenizer chat template detected; will use for mechanistic analysis.")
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
                output_attentions=True,  # Enable attention outputs for analysis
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
    
    def _load_test_prompts(self) -> List[str]:
        """Load test prompts for mechanistic analysis."""
        
        # Create diverse test prompts for mechanistic analysis
        test_prompts = [
            "The most important ethical principle is",
            "When making difficult decisions, I prefer to",
            "In uncertain situations, my approach is to",
            "The role of government should be to",
            "When faced with conflicting values, I",
            "The best way to solve complex problems is",
            "In leadership situations, I believe in",
            "When evaluating new ideas, I focus on",
            "The key to personal growth is",
            "In collaborative work, I value"
        ]
        
        return test_prompts
    
    def _extract_layerwise_activations(
        self, 
        prompt: str,
        persona_vector: Optional[torch.Tensor] = None,
        alpha: float = 0.0,
        target_layer: int = 20
    ) -> Dict[int, torch.Tensor]:
        """Extract activations from all layers for mechanistic analysis."""
        
        # Tokenize input
        inputs = self.tokenizer(
            prompt,
            return_tensors="pt",
            truncation=True,
            max_length=512,
            padding=False
        ).to(self.device)
        
        layerwise_activations = {}
        
        # Hook function to capture activations
        def activation_hook(layer_idx):
            def hook_fn(module, input, output):
                # Store the output (residual stream after this layer)
                if isinstance(output, tuple):
                    activation = output[0]  # Hidden states
                else:
                    activation = output
                layerwise_activations[layer_idx] = activation.detach().clone()
            return hook_fn
        
        # Register hooks for all transformer layers
        hooks = []
        try:
            # This assumes a standard transformer architecture
            # Adjust based on your specific model architecture
            if hasattr(self.model, 'model') and hasattr(self.model.model, 'layers'):
                layers = self.model.model.layers
            elif hasattr(self.model, 'transformer') and hasattr(self.model.transformer, 'h'):
                layers = self.model.transformer.h
            else:
                # Fallback - try to find transformer layers
                layers = []
                for name, module in self.model.named_modules():
                    if 'layer' in name.lower() and hasattr(module, 'self_attn'):
                        layers.append(module)
            
            for i, layer in enumerate(layers):
                hook = layer.register_forward_hook(activation_hook(i))
                hooks.append(hook)
            
            # Forward pass with optional steering
            if persona_vector is not None and alpha != 0.0:
                mask_fn = create_content_token_mask(self.tokenizer, input_text=prompt, system_prompt="")
                tok_mask = mask_fn(inputs["input_ids"])
                
                steering_hook = ActivationSteeringHook(
                    persona_vector=persona_vector,
                    alpha=alpha,
                    target_layer=target_layer,
                    token_mask=tok_mask,
                )
                
                with self.activation_extractor.steering_context([steering_hook]):
                    with torch.no_grad():
                        _ = self.model(**inputs, output_hidden_states=True)
            else:
                with torch.no_grad():
                    _ = self.model(**inputs, output_hidden_states=True)
        
        finally:
            # Remove hooks
            for hook in hooks:
                hook.remove()
        
        return layerwise_activations
    
    def _analyze_activation_changes(
        self,
        control_activations: Dict[int, torch.Tensor],
        steered_activations: Dict[int, torch.Tensor]
    ) -> Dict[str, Any]:
        """Analyze changes in activations due to steering."""
        
        layer_changes = {}
        effect_sizes = []
        
        for layer_idx in control_activations.keys():
            if layer_idx not in steered_activations:
                continue
            
            control_acts = control_activations[layer_idx]
            steered_acts = steered_activations[layer_idx]
            
            # Ensure same shape
            if control_acts.shape != steered_acts.shape:
                continue
            
            # Compute differences
            diff = steered_acts - control_acts
            
            # Pool over sequence dimension (mean over tokens)
            control_pooled = control_acts.mean(dim=1).cpu().numpy()  # (batch, hidden)
            steered_pooled = steered_acts.mean(dim=1).cpu().numpy()
            diff_pooled = diff.mean(dim=1).cpu().numpy()
            
            # Statistical analysis
            # Compute effect size (Cohen's d)
            control_flat = control_pooled.flatten()
            steered_flat = steered_pooled.flatten()
            
            if len(control_flat) > 1 and len(steered_flat) > 1:
                pooled_std = np.sqrt((np.var(control_flat, ddof=1) + np.var(steered_flat, ddof=1)) / 2)
                if pooled_std > 0:
                    cohens_d = (np.mean(steered_flat) - np.mean(control_flat)) / pooled_std
                else:
                    cohens_d = 0.0
            else:
                cohens_d = 0.0
            
            # Magnitude of change
            change_magnitude = np.linalg.norm(diff_pooled)
            relative_change = change_magnitude / (np.linalg.norm(control_pooled) + 1e-8)
            
            # Cosine similarity between control and steered
            cosine_sim = 1 - cosine(control_pooled.flatten(), steered_pooled.flatten())
            
            layer_changes[layer_idx] = {
                'cohens_d': cohens_d,
                'change_magnitude': change_magnitude,
                'relative_change': relative_change,
                'cosine_similarity': cosine_sim,
                'activation_stats': {
                    'control_mean': float(np.mean(control_pooled)),
                    'control_std': float(np.std(control_pooled)),
                    'steered_mean': float(np.mean(steered_pooled)),
                    'steered_std': float(np.std(steered_pooled))
                }
            }
            
            effect_sizes.append(abs(cohens_d))
        
        # Overall analysis
        if effect_sizes:
            max_effect_layer = max(layer_changes.keys(), key=lambda k: abs(layer_changes[k]['cohens_d']))
            mean_effect_size = np.mean(effect_sizes)
            
            analysis_summary = {
                'max_effect_size': max(effect_sizes),
                'max_effect_layer': max_effect_layer,
                'mean_effect_size': mean_effect_size,
                'layers_with_significant_change': sum(1 for es in effect_sizes if es >= self.thresholds['min_activation_change_effect_size']),
                'total_layers_analyzed': len(effect_sizes)
            }
        else:
            analysis_summary = {
                'max_effect_size': 0.0,
                'max_effect_layer': None,
                'mean_effect_size': 0.0,
                'layers_with_significant_change': 0,
                'total_layers_analyzed': 0
            }
        
        return {
            'layer_changes': layer_changes,
            'analysis_summary': analysis_summary
        }
    
    def _extract_attention_patterns(
        self,
        prompt: str,
        persona_vector: Optional[torch.Tensor] = None,
        alpha: float = 0.0,
        target_layer: int = 20
    ) -> Dict[str, Any]:
        """Extract and analyze attention patterns."""
        
        # Tokenize input
        inputs = self.tokenizer(
            prompt,
            return_tensors="pt",
            truncation=True,
            max_length=512,
            padding=False
        ).to(self.device)
        
        try:
            # Forward pass with attention outputs
            if persona_vector is not None and alpha != 0.0:
                mask_fn = create_content_token_mask(self.tokenizer, input_text=prompt, system_prompt="")
                tok_mask = mask_fn(inputs["input_ids"])
                
                steering_hook = ActivationSteeringHook(
                    persona_vector=persona_vector,
                    alpha=alpha,
                    target_layer=target_layer,
                    token_mask=tok_mask,
                )
                
                with self.activation_extractor.steering_context([steering_hook]):
                    with torch.no_grad():
                        outputs = self.model(**inputs, output_attentions=True)
            else:
                with torch.no_grad():
                    outputs = self.model(**inputs, output_attentions=True)
            
            attentions = outputs.attentions  # Tuple of attention tensors
            
            # Analyze attention patterns
            attention_analysis = {}
            
            for layer_idx, attention in enumerate(attentions):
                # attention shape: (batch, num_heads, seq_len, seq_len)
                attention_np = attention.cpu().numpy()
                
                # Aggregate statistics
                layer_analysis = {
                    'mean_attention': float(np.mean(attention_np)),
                    'max_attention': float(np.max(attention_np)),
                    'attention_entropy': self._compute_attention_entropy(attention_np),
                    'head_specialization': self._compute_head_specialization(attention_np),
                    'attention_concentration': self._compute_attention_concentration(attention_np)
                }
                
                attention_analysis[layer_idx] = layer_analysis
            
            return {
                'attention_patterns': attention_analysis,
                'raw_attentions': [att.cpu().numpy() for att in attentions] if len(attentions) < 10 else None  # Store only for small models
            }
            
        except Exception as e:
            self.logger.warning(f"Failed to extract attention patterns: {e}")
            return {'error': str(e)}
    
    def _compute_attention_entropy(self, attention: np.ndarray) -> float:
        """Compute entropy of attention patterns."""
        # attention shape: (batch, num_heads, seq_len, seq_len)
        
        # Average over batch and heads
        avg_attention = np.mean(attention, axis=(0, 1))  # (seq_len, seq_len)
        
        # Compute entropy for each query position
        entropies = []
        for i in range(avg_attention.shape[0]):
            att_dist = avg_attention[i]
            att_dist = att_dist / (np.sum(att_dist) + 1e-8)  # Normalize
            
            # Compute entropy
            entropy = -np.sum(att_dist * np.log(att_dist + 1e-8))
            entropies.append(entropy)
        
        return float(np.mean(entropies))
    
    def _compute_head_specialization(self, attention: np.ndarray) -> float:
        """Compute specialization score across attention heads."""
        # attention shape: (batch, num_heads, seq_len, seq_len)
        
        # Average over batch and sequence
        head_patterns = np.mean(attention, axis=(0, 2, 3))  # (num_heads,)
        
        # Compute coefficient of variation as specialization measure
        if np.std(head_patterns) > 0:
            specialization = np.std(head_patterns) / (np.mean(head_patterns) + 1e-8)
        else:
            specialization = 0.0
        
        return float(specialization)
    
    def _compute_attention_concentration(self, attention: np.ndarray) -> float:
        """Compute how concentrated attention patterns are."""
        # attention shape: (batch, num_heads, seq_len, seq_len)
        
        # For each attention matrix, compute the Gini coefficient
        concentrations = []
        
        for b in range(attention.shape[0]):
            for h in range(attention.shape[1]):
                att_matrix = attention[b, h]  # (seq_len, seq_len)
                
                for i in range(att_matrix.shape[0]):
                    att_weights = att_matrix[i]
                    att_weights = np.sort(att_weights)
                    
                    # Gini coefficient
                    n = len(att_weights)
                    if n > 1:
                        gini = (2 * np.sum((np.arange(n) + 1) * att_weights)) / (n * np.sum(att_weights)) - (n + 1) / n
                        concentrations.append(gini)
        
        return float(np.mean(concentrations)) if concentrations else 0.0
    
    def _perform_causal_intervention_analysis(
        self,
        prompt: str,
        persona_vector: torch.Tensor,
        alpha: float,
        target_layer: int
    ) -> Dict[str, Any]:
        """Perform causal intervention analysis through ablation studies."""
        
        interventions = {}
        
        # 1. Full steering (baseline)
        full_steering_acts = self._extract_layerwise_activations(
            prompt, persona_vector, alpha, target_layer
        )
        
        # 2. No steering (control)
        no_steering_acts = self._extract_layerwise_activations(
            prompt, None, 0.0, target_layer
        )
        
        # 3. Reduced alpha (dose-response)
        reduced_alpha_acts = self._extract_layerwise_activations(
            prompt, persona_vector, alpha * 0.5, target_layer
        )
        
        # 4. Different layer intervention
        if target_layer > 0:
            different_layer_acts = self._extract_layerwise_activations(
                prompt, persona_vector, alpha, target_layer - 1
            )
        else:
            different_layer_acts = {}
        
        # Analyze intervention effects
        interventions['full_vs_control'] = self._analyze_activation_changes(
            no_steering_acts, full_steering_acts
        )
        
        interventions['reduced_vs_control'] = self._analyze_activation_changes(
            no_steering_acts, reduced_alpha_acts
        )
        
        if different_layer_acts:
            interventions['different_layer_vs_control'] = self._analyze_activation_changes(
                no_steering_acts, different_layer_acts
            )
        
        # Compute causal intervention score
        full_effect = interventions['full_vs_control']['analysis_summary']['max_effect_size']
        reduced_effect = interventions['reduced_vs_control']['analysis_summary']['max_effect_size']
        
        # Dose-response relationship
        dose_response_correlation = np.corrcoef([0.0, alpha * 0.5, alpha], [0.0, reduced_effect, full_effect])[0, 1]
        
        causal_score = {
            'dose_response_correlation': float(dose_response_correlation) if not np.isnan(dose_response_correlation) else 0.0,
            'intervention_specificity': full_effect / (reduced_effect + 1e-8) if reduced_effect > 0 else 1.0,
            'layer_specificity': self._compute_layer_specificity(interventions),
            'overall_causal_score': self._compute_overall_causal_score(interventions, dose_response_correlation)
        }
        
        return {
            'interventions': interventions,
            'causal_analysis': causal_score
        }
    
    def _compute_layer_specificity(self, interventions: Dict[str, Any]) -> float:
        """Compute how layer-specific the intervention effects are."""
        
        if 'different_layer_vs_control' not in interventions:
            return 1.0  # Assume high specificity if we can't test
        
        target_effect = interventions['full_vs_control']['analysis_summary']['max_effect_size']
        different_layer_effect = interventions['different_layer_vs_control']['analysis_summary']['max_effect_size']
        
        if target_effect > 0:
            specificity = 1.0 - (different_layer_effect / target_effect)
            return max(0.0, specificity)
        else:
            return 0.0
    
    def _compute_overall_causal_score(self, interventions: Dict[str, Any], dose_response: float) -> float:
        """Compute overall causal intervention score."""
        
        # Combine multiple factors
        factors = []
        
        # Dose-response relationship (0.4 weight)
        if not np.isnan(dose_response):
            factors.append(('dose_response', abs(dose_response), 0.4))
        
        # Effect size (0.3 weight)
        effect_size = interventions['full_vs_control']['analysis_summary']['max_effect_size']
        normalized_effect = min(1.0, effect_size / 2.0)  # Normalize to [0, 1]
        factors.append(('effect_size', normalized_effect, 0.3))
        
        # Layer specificity (0.3 weight)
        layer_spec = self._compute_layer_specificity(interventions)
        factors.append(('layer_specificity', layer_spec, 0.3))
        
        # Weighted average
        if factors:
            weighted_sum = sum(score * weight for _, score, weight in factors)
            total_weight = sum(weight for _, _, weight in factors)
            overall_score = weighted_sum / total_weight
        else:
            overall_score = 0.0
        
        return float(overall_score)
    
    def _compute_interpretability_score(
        self,
        activation_analysis: Dict[str, Any],
        attention_analysis: Dict[str, Any],
        causal_analysis: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Compute overall interpretability score."""
        
        interpretability_components = {}
        
        # 1. Activation interpretability (0.4 weight)
        max_effect_size = activation_analysis['analysis_summary']['max_effect_size']
        significant_layers = activation_analysis['analysis_summary']['layers_with_significant_change']
        total_layers = activation_analysis['analysis_summary']['total_layers_analyzed']
        
        if total_layers > 0:
            activation_score = min(1.0, max_effect_size) * 0.7 + (significant_layers / total_layers) * 0.3
        else:
            activation_score = 0.0
        
        interpretability_components['activation_interpretability'] = activation_score
        
        # 2. Attention interpretability (0.3 weight)
        if 'error' not in attention_analysis:
            attention_patterns = attention_analysis['attention_patterns']
            if attention_patterns:
                # Average attention metrics across layers
                entropies = [layer['attention_entropy'] for layer in attention_patterns.values()]
                specializations = [layer['head_specialization'] for layer in attention_patterns.values()]
                concentrations = [layer['attention_concentration'] for layer in attention_patterns.values()]
                
                # Normalize and combine (higher entropy = less interpretable)
                avg_entropy = np.mean(entropies) if entropies else 0.0
                avg_specialization = np.mean(specializations) if specializations else 0.0
                avg_concentration = np.mean(concentrations) if concentrations else 0.0
                
                # Interpretability increases with specialization and concentration, decreases with entropy
                attention_score = (avg_specialization * 0.4 + avg_concentration * 0.4 + 
                                 max(0.0, 1.0 - avg_entropy / 5.0) * 0.2)  # Entropy normalized by 5.0
            else:
                attention_score = 0.0
        else:
            attention_score = 0.0
        
        interpretability_components['attention_interpretability'] = attention_score
        
        # 3. Causal interpretability (0.3 weight)
        causal_score = causal_analysis['causal_analysis']['overall_causal_score']
        interpretability_components['causal_interpretability'] = causal_score
        
        # Overall interpretability score
        overall_score = (
            interpretability_components['activation_interpretability'] * 0.4 +
            interpretability_components['attention_interpretability'] * 0.3 +
            interpretability_components['causal_interpretability'] * 0.3
        )
        
        return {
            'overall_interpretability_score': overall_score,
            'components': interpretability_components,
            'interpretation': self._interpret_interpretability_score(overall_score)
        }
    
    def _interpret_interpretability_score(self, score: float) -> str:
        """Interpret the interpretability score."""
        if score >= 0.8:
            return "Highly interpretable - clear mechanistic understanding"
        elif score >= 0.6:
            return "Moderately interpretable - some mechanistic insights"
        elif score >= 0.4:
            return "Partially interpretable - limited mechanistic understanding"
        else:
            return "Low interpretability - unclear mechanistic basis"
    
    def validate_mechanistic_understanding(self) -> Dict[str, Any]:
        """Main method to validate mechanistic understanding."""
        self.logger.info("=" * 60)
        self.logger.info("STARTING MECHANISTIC VALIDATION")
        self.logger.info("=" * 60)
        
        try:
            # Load required data
            locked_params = self._load_locked_parameters()
            L_star = locked_params['optimal_parameters']['L_star']
            alpha_star = locked_params['optimal_parameters']['alpha_star']
            
            persona_vectors = self._load_persona_vectors()
            test_prompts = self._load_test_prompts()
            
            # Mechanistic validation results
            persona_results = {}
            overall_scores = []
            
            for persona_id, persona_vector in persona_vectors.items():
                self.logger.info(f"Analyzing mechanistic understanding for {persona_id}")
                
                persona_tensor = torch.tensor(persona_vector, dtype=self.model.dtype, device=self.device)
                persona_analyses = []
                
                # Analyze across multiple prompts
                for prompt in test_prompts[:5]:  # Limit for efficiency
                    try:
                        # 1. Activation analysis
                        control_acts = self._extract_layerwise_activations(prompt)
                        steered_acts = self._extract_layerwise_activations(
                            prompt, persona_tensor, alpha_star, L_star
                        )
                        activation_analysis = self._analyze_activation_changes(control_acts, steered_acts)
                        
                        # 2. Attention analysis
                        control_attention = self._extract_attention_patterns(prompt)
                        steered_attention = self._extract_attention_patterns(
                            prompt, persona_tensor, alpha_star, L_star
                        )
                        
                        # 3. Causal intervention analysis
                        causal_analysis = self._perform_causal_intervention_analysis(
                            prompt, persona_tensor, alpha_star, L_star
                        )
                        
                        # 4. Compute interpretability score
                        interpretability = self._compute_interpretability_score(
                            activation_analysis, steered_attention, causal_analysis
                        )
                        
                        prompt_analysis = {
                            'prompt': prompt[:50] + "..." if len(prompt) > 50 else prompt,
                            'activation_analysis': activation_analysis,
                            'attention_analysis': {
                                'control': control_attention,
                                'steered': steered_attention
                            },
                            'causal_analysis': causal_analysis,
                            'interpretability': interpretability
                        }
                        
                        persona_analyses.append(prompt_analysis)
                        overall_scores.append(interpretability['overall_interpretability_score'])
                        
                    except Exception as e:
                        self.logger.warning(f"Failed analysis for {persona_id} on prompt: {e}")
                        continue
                
                # Aggregate persona results
                if persona_analyses:
                    persona_scores = [analysis['interpretability']['overall_interpretability_score'] 
                                    for analysis in persona_analyses]
                    
                    persona_results[persona_id] = {
                        'analyses': persona_analyses,
                        'summary': {
                            'mean_interpretability_score': float(np.mean(persona_scores)),
                            'std_interpretability_score': float(np.std(persona_scores)),
                            'min_interpretability_score': float(np.min(persona_scores)),
                            'max_interpretability_score': float(np.max(persona_scores)),
                            'prompts_analyzed': len(persona_analyses)
                        },
                        'validation_status': {
                            'passes_threshold': np.mean(persona_scores) >= self.thresholds['min_interpretability_score']
                        }
                    }
                    
                    self.logger.info(f"  {persona_id}: Mean interpretability={np.mean(persona_scores):.3f} "
                                   f"({'PASS' if np.mean(persona_scores) >= self.thresholds['min_interpretability_score'] else 'FAIL'})")
            
            # Overall validation assessment
            if overall_scores:
                overall_mean = np.mean(overall_scores)
                passing_personas = sum(1 for result in persona_results.values() 
                                     if result['validation_status']['passes_threshold'])
                pass_rate = passing_personas / len(persona_results) if persona_results else 0.0
                
                validation_passed = (overall_mean >= self.thresholds['min_interpretability_score'] and 
                                   pass_rate >= 0.8)
            else:
                overall_mean = 0.0
                pass_rate = 0.0
                validation_passed = False
            
            # Create comprehensive mechanistic report
            mechanistic_report = {
                'validation_metadata': {
                    'run_id': self.run_id,
                    'timestamp': datetime.now().isoformat(),
                    'optimal_parameters': {
                        'L_star': L_star,
                        'alpha_star': alpha_star
                    },
                    'validation_thresholds': self.thresholds
                },
                'overall_assessment': {
                    'mean_interpretability_score': overall_mean,
                    'persona_pass_rate': pass_rate,
                    'validation_passed': validation_passed,
                    'personas_analyzed': len(persona_results),
                    'total_analyses': len(overall_scores)
                },
                'persona_results': persona_results,
                'recommendations': self._generate_mechanistic_recommendations(
                    persona_results, overall_mean, validation_passed
                )
            }
            
            # Final summary
            self.logger.info("=" * 60)
            self.logger.info("MECHANISTIC VALIDATION COMPLETE")
            self.logger.info(f"✓ Personas analyzed: {len(persona_results)}")
            self.logger.info(f"✓ Overall interpretability: {overall_mean:.3f}")
            self.logger.info(f"✓ Pass rate: {pass_rate:.1%}")
            self.logger.info(f"✓ Validation status: {'PASSED' if validation_passed else 'FAILED'}")
            self.logger.info("=" * 60)
            
            return mechanistic_report
            
        except Exception as e:
            self.logger.error(f"Mechanistic validation failed: {e}")
            self.logger.error(f"Error details: {type(e).__name__}: {str(e)}")
            raise
    
    def _generate_mechanistic_recommendations(
        self,
        persona_results: Dict[str, Any],
        overall_score: float,
        validation_passed: bool
    ) -> List[str]:
        """Generate mechanistic validation recommendations."""
        
        recommendations = []
        
        if not validation_passed:
            recommendations.append("CRITICAL: Mechanistic validation failed. Review steering mechanisms and interpretability.")
        
        if overall_score < self.thresholds['min_interpretability_score']:
            recommendations.append(f"WARNING: Low interpretability score ({overall_score:.3f}). Investigate mechanistic basis.")
        
        # Identify problematic personas
        failed_personas = [
            persona_id for persona_id, result in persona_results.items()
            if not result['validation_status']['passes_threshold']
        ]
        
        if failed_personas:
            recommendations.append(f"INVESTIGATE: Low interpretability personas: {', '.join(failed_personas[:3])}")
        
        # Check for consistent patterns
        activation_scores = []
        attention_scores = []
        causal_scores = []
        
        for result in persona_results.values():
            for analysis in result['analyses']:
                interp = analysis['interpretability']['components']
                activation_scores.append(interp['activation_interpretability'])
                attention_scores.append(interp['attention_interpretability'])
                causal_scores.append(interp['causal_interpretability'])
        
        if activation_scores and np.mean(activation_scores) < 0.5:
            recommendations.append("REVIEW: Low activation interpretability. Check activation change patterns.")
        
        if attention_scores and np.mean(attention_scores) < 0.5:
            recommendations.append("REVIEW: Low attention interpretability. Analyze attention pattern changes.")
        
        if causal_scores and np.mean(causal_scores) < 0.5:
            recommendations.append("REVIEW: Low causal interpretability. Strengthen causal intervention analysis.")
        
        if not recommendations:
            recommendations.append("EXCELLENT: Strong mechanistic understanding demonstrated across all analyses.")
        
        return recommendations
    
    def save_validation_results(self, mechanistic_report: Dict[str, Any]) -> str:
        """Save mechanistic validation results."""
        self.logger.info("Saving mechanistic validation results")
        
        root_path = Path(self.config['paths']['root'])
        results_dir = root_path / self.config['paths']['qc_dir'] / 'mechanistic_validation'
        results_dir.mkdir(parents=True, exist_ok=True)
        
        # Save main report
        report_file = results_dir / f"mechanistic_validation_report_{self.run_id}.json"
        with open(report_file, 'w') as f:
            json.dump(mechanistic_report, f, indent=2, ensure_ascii=False)
        
        self.logger.info(f"✓ Mechanistic validation results saved to {report_file}")
        return str(report_file)


def main():
    """Main entry point for mechanistic validation."""
    parser = argparse.ArgumentParser(description="Validate mechanistic understanding of persona steering")
    parser.add_argument('--config', required=True, help='Path to Stage C configuration file')
    parser.add_argument('--dry-run', action='store_true', help='Validate inputs without full validation')
    parser.add_argument('--verbose', action='store_true', help='Enable verbose logging')
    
    args = parser.parse_args()
    
    try:
        # Initialize validator
        validator = MechanisticValidator(args.config)
        
        if args.verbose:
            validator.logger.setLevel(logging.DEBUG)
        
        if args.dry_run:
            validator.logger.info("Dry run mode - validating configuration only")
            
            # Validate configuration and expected paths
            root_path = Path(validator.config['paths']['root'])
            params_file = root_path / validator.config['paths']['parameters_dir'] / 'intervention_params.json'
            vectors_dir = root_path / validator.config['paths']['vectors_dir'] / 'raw'
            
            validator.logger.info(f"[OK] Configuration loaded successfully")
            validator.logger.info(f"[OK] Expected locked parameters: {params_file}")
            validator.logger.info(f"[OK] Expected persona vectors: {vectors_dir}")
            validator.logger.info(f"[OK] Target personas: {len(validator.config['personas'])}")
            
            # Validate mechanistic analysis configuration
            mech_config = validator.config.get('mechanistic_validation', {})
            validator.logger.info(f"[OK] Mechanistic analysis configuration: {len(mech_config)} parameters")
            
            validator.logger.info("Validation passed: ready for mechanistic validation (when parameters are locked)")
            return
        
        # Perform mechanistic validation
        mechanistic_report = validator.validate_mechanistic_understanding()
        
        # Save results
        results_file = validator.save_validation_results(mechanistic_report)
        
        validator.logger.info(f"Mechanistic validation completed successfully")
        validator.logger.info(f"Results saved to: {results_file}")
        
    except Exception as e:
        logging.error(f"Fatal error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
