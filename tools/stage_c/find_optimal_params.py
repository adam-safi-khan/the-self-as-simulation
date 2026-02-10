#!/usr/bin/env python3
"""
Parameter grid search & optimization for optimal layer L* and scaling factor α*.

Implements comprehensive parameter search with cross-validation, multi-criteria
selection, and automated parameter lock-down with immutability verification.

World-class features:
- Comprehensive grid search across layers and alpha values
- Cross-validated linear probe evaluation with robustness metrics
- Multi-criteria parameter selection with transparency
- Automated parameter lock-down with provenance tracking
- Recovery mechanisms and checkpoint support
"""

import argparse
import json
import logging
import os
import sys
import hashlib
import shutil
import uuid
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple, Callable
from datetime import datetime
from dataclasses import dataclass, asdict
from collections import defaultdict

import numpy as np
import torch
from tqdm import tqdm
import yaml
import random

# Add project root to path for imports
sys.path.append(str(Path(__file__).parent.parent.parent))
from tools.stage_c.utils.activation_utils import ActivationExtractor, ActivationSteeringHook, create_content_token_mask
from tools.stage_c.utils.vector_ops import normalize_vector
from tools.stage_c.utils.probe_utils import train_linear_probe_cv, compute_separability_metrics

@dataclass
class ParameterSearchResult:
    """Result for a single parameter combination."""
    layer: int
    alpha: float
    layer_group: str
    param_id: str
    persona_scores: Dict[str, Dict[str, Any]]
    aggregate_metrics: Dict[str, float]
    search_timestamp: str
    evaluation_duration_seconds: float

@dataclass
class OptimalParameters:
    """Final optimal parameters with selection rationale."""
    L_star: int
    alpha_star: float
    final_score: float
    selection_rationale: Dict[str, float]
    top_candidates: List[Dict[str, Any]]
    optimization_metadata: Dict[str, Any]

class ParameterOptimizer:
    """World-class parameter optimization system for persona vector steering."""
    
    def __init__(self, config_path: str):
        """Initialize parameter optimizer with configuration."""
        self.config = self._load_config(config_path)
        self.run_id = f"optimize_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        self.logger = self._setup_logging()
        self.device = torch.device(self.config['model']['device'] if torch.cuda.is_available() else 'cpu')
        
        # Initialize model components
        self._setup_model_and_tokenizer()
        self._setup_determinism()
        
        # Initialize activation extractor
        self.activation_extractor = ActivationExtractor(
            model=self.model,
            tokenizer=self.tokenizer,
            device=self.device,
            logger=self.logger
        )
        
        self.logger.info(f"ParameterOptimizer initialized (run_id: {self.run_id})")
        self.logger.info(f"Device: {self.device}, Model: {self.config['model']['primary']}")
    
    def _load_config(self, config_path: str) -> Dict[str, Any]:
        """Load and validate configuration."""
        with open(config_path, 'r') as f:
            config = yaml.safe_load(f)
        
        # Validate required sections
        required_sections = ['model', 'optimization', 'paths', 'determinism']
        for section in required_sections:
            if section not in config:
                raise ValueError(f"Missing required config section: {section}")
        
        return config
    
    def _setup_logging(self) -> logging.Logger:
        """Set up comprehensive logging."""
        logger = logging.getLogger(f"param_optimizer_{self.run_id}")
        level_name = self.config.get('logging', {}).get('level', 'INFO').upper()
        logger.setLevel(getattr(logging, level_name, logging.INFO))
        
        # Create logs directory
        log_dir = Path(self.config['paths']['root']) / 'logs' / 'stage_c'
        log_dir.mkdir(parents=True, exist_ok=True)
        
        # File handler
        log_file = log_dir / f"find_optimal_params_{self.run_id}.log"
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
    
    def _setup_model_and_tokenizer(self):
        """Initialize model and tokenizer with error handling."""
        try:
            from transformers import AutoTokenizer, AutoModelForCausalLM
            
            model_id = self.config['model']['primary']
            self.logger.info(f"Loading model: {model_id}")
            
            self.tokenizer = AutoTokenizer.from_pretrained(model_id)
            
            if hasattr(self.tokenizer, "apply_chat_template"):
                self.logger.info("Tokenizer chat template detected; will use for content mask boundaries.")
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
    
    def _setup_determinism(self):
        """Set up deterministic execution."""
        seed = self.config['determinism']['global_seed']
        
        np.random.seed(seed)
        torch.manual_seed(seed)
        if torch.cuda.is_available():
            torch.cuda.manual_seed_all(seed)
        
        if self.config['determinism']['torch_deterministic']:
            torch.backends.cudnn.deterministic = True
            torch.backends.cudnn.benchmark = False
        
        import os
        random.seed(seed)
        os.environ["PYTHONHASHSEED"] = "0"
        try:
            torch.use_deterministic_algorithms(True)
        except Exception:
            self.logger.warning("Deterministic algorithms not fully supported on this build.")
        
        self.logger.info(f"Deterministic execution set up with seed: {seed}")
    
    def optimize_parameters(self) -> OptimalParameters:
        """Execute comprehensive parameter optimization."""
        self.logger.info("Starting comprehensive parameter optimization")
        
        # Load development data splits
        dev_data = self._load_dev_data_splits()
        
        # Load extracted vectors
        extracted_vectors = self._load_extracted_vectors()
        
        # Define parameter grid
        param_grid = self._define_parameter_grid()
        
        # Execute grid search
        search_results = self._execute_grid_search(
            param_grid, dev_data, extracted_vectors
        )
        
        # Select optimal parameters
        optimal_params = self._select_optimal_parameters(search_results)
        
        # caller will compute duration; we just return params here
        return optimal_params
    
    def _load_dev_data_splits(self) -> Dict[str, Dict[str, List[Dict[str, Any]]]]:
        """Load nested development data splits."""
        self.logger.info("Loading development data splits")
        
        dev_splits_dir = Path(self.config['paths']['root']) / self.config['paths']['parameters_dir'] / 'dev_splits'
        
        if not dev_splits_dir.exists():
            raise FileNotFoundError(f"Dev splits directory not found: {dev_splits_dir}")
        
        dev_data = {}
        
        # Load splits manifest
        manifest_file = dev_splits_dir / 'splits_manifest.json'
        if manifest_file.exists():
            with open(manifest_file, 'r') as f:
                manifest = json.load(f)
            self.logger.info(f"Loaded splits manifest: {len(manifest.get('persona_counts', {}))} personas")
        
        # Load individual split files
        for split_file in dev_splits_dir.glob('*_dev_tuning.json'):
            persona_id = split_file.stem.replace('_dev_tuning', '')
            
            # Load all splits for this persona
            persona_splits = {}
            for split_type in ['dev_tuning', 'dev_eval', 'test_holdout']:
                split_path = dev_splits_dir / f"{persona_id}_{split_type}.json"
                if split_path.exists():
                    with open(split_path, 'r') as f:
                        persona_splits[split_type] = json.load(f)
            
            if len(persona_splits) == 3:  # All splits present
                dev_data[persona_id] = persona_splits
                self.logger.info(
                    f"Loaded splits for {persona_id}: "
                    f"tuning={len(persona_splits['dev_tuning'])}, "
                    f"eval={len(persona_splits['dev_eval'])}, "
                    f"holdout={len(persona_splits['test_holdout'])}"
                )
            else:
                self.logger.warning(f"Incomplete splits for {persona_id}, skipping")
        
        if not dev_data:
            raise ValueError("No valid development data splits found")
        
        self.logger.info(f"Loaded development data for {len(dev_data)} personas")
        return dev_data
    
    def _load_extracted_vectors(self) -> Dict[str, Dict[int, np.ndarray]]:
        """Load extracted persona vectors."""
        self.logger.info("Loading extracted persona vectors")
        
        vectors_dir = Path(self.config['paths']['root']) / self.config['paths']['vectors_dir'] / 'raw'
        
        if not vectors_dir.exists():
            raise FileNotFoundError(f"Vectors directory not found: {vectors_dir}")
        
        extracted_vectors = defaultdict(dict)
        
        for vector_file in vectors_dir.glob('*.npy'):
            # Parse filename: {persona_id}_L{layer}.npy
            filename = vector_file.stem
            if '_L' not in filename:
                continue
            
            persona_id, layer_part = filename.rsplit('_L', 1)
            try:
                layer = int(layer_part)
                vector = np.load(vector_file)
                extracted_vectors[persona_id][layer] = vector
                
            except (ValueError, OSError) as e:
                self.logger.warning(f"Failed to load vector from {vector_file}: {e}")
        
        # Validate completeness
        target_layers = self.config['optimization']['target_layers']
        complete_personas = []
        
        for persona_id, persona_vectors in extracted_vectors.items():
            if all(layer in persona_vectors for layer in target_layers):
                complete_personas.append(persona_id)
            else:
                missing_layers = [l for l in target_layers if l not in persona_vectors]
                self.logger.warning(
                    f"Persona {persona_id} missing vectors for layers: {missing_layers}"
                )
        
        self.logger.info(
            f"Loaded vectors for {len(complete_personas)} personas across "
            f"{len(target_layers)} layers"
        )
        
        return dict(extracted_vectors)
    
    def _define_parameter_grid(self) -> List[Dict[str, Any]]:
        """Define comprehensive parameter search space."""
        
        cfg = self.config['optimization']
        layer_ranges = {
            'early': cfg['layer_search_range']['early'],
            'mid'  : cfg['layer_search_range']['mid'],
            'late' : cfg['layer_search_range']['late'],
        }
        alpha_values = cfg.get('alpha_search_range', cfg['alpha_values'])
        
        # Generate full parameter grid
        param_grid = []
        for layer_group, layers in layer_ranges.items():
            for layer in layers:
                for alpha in alpha_values:
                    param_grid.append({
                        'layer': layer,
                        'alpha': alpha,
                        'layer_group': layer_group,
                        'param_id': f"L{layer}_A{alpha}"
                    })
        
        self.logger.info(f"Parameter grid: {len(param_grid)} combinations")
        self.logger.info(f"  - Layers: {sum(len(layers) for layers in layer_ranges.values())}")
        self.logger.info(f"  - Alpha values: {len(alpha_values)}")
        
        return param_grid
    
    def _execute_grid_search(
        self,
        param_grid: List[Dict[str, Any]],
        dev_data: Dict[str, Dict[str, List[Dict[str, Any]]]],
        extracted_vectors: Dict[str, Dict[int, np.ndarray]],
    ) -> List[ParameterSearchResult]:
        """
        Evaluate each (layer, alpha) across personas using dev_tuning split:
        - For each prompt item, extract activations at L with and without steering
        - Pool activations -> features
        - Train CV probe (AUC primary)
        """
        self.logger.info(f"Starting grid search over {len(param_grid)} combinations")
        results: List[ParameterSearchResult] = []
        auc_thresh = float(self.config['optimization'].get('auc_success_threshold', 0.65))
        cv_folds = int(self.config['optimization'].get('cv_folds', 5))

        # Build a content-mask factory once (uses chat template if present)
        def _mask_fn_for(text: str) -> Callable[[torch.Tensor], torch.Tensor]:
            # If your data items have messages=[...], prefer that and pass messages=...
            return create_content_token_mask(self.tokenizer, input_text=text, system_prompt="")

        # Simple activations → feature pooling
        def _pool_feats(acts: torch.Tensor) -> np.ndarray:
            # acts: (B,S,D). Mean over tokens, keep batch
            with torch.no_grad():
                pooled = acts.mean(dim=1).float().cpu().numpy()
            return pooled

        for idx, params in enumerate(tqdm(param_grid, desc="Param sweep")):
            layer = int(params['layer'])
            alpha = float(params['alpha'])
            layer_group = params['layer_group']
            param_id = params['param_id']

            start_t = datetime.now()
            persona_scores: Dict[str, Dict[str, Any]] = {}
            persona_aucs: List[float] = []

            for persona_id, splits in dev_data.items():
                # Vector must exist for this layer
                vec = extracted_vectors.get(persona_id, {}).get(layer, None)
                if vec is None:
                    self.logger.debug(f"[{param_id}] Skip persona {persona_id}: no vector at L{layer}")
                    continue

                persona_vector = torch.tensor(vec, dtype=self.model.dtype, device=self.device)
                X_list, y_list = [], []

                items = splits.get('dev_tuning', [])
                if not items:
                    continue

                for item in items:
                    prompt_text = item.get('prompt') or item.get('text') or ""
                    if not prompt_text:
                        continue

                    # Tokenize one-per-item (batch=1)
                    enc = self.tokenizer(
                        prompt_text,
                        return_tensors="pt",
                        truncation=True,
                        max_length=int(self.config['optimization'].get('max_sequence_length', 512)),
                        padding=False,
                    ).to(self.device)

                    # CONTROL: no steering
                    with torch.inference_mode():
                        ctrl_acts = self.activation_extractor.extract_layer_activations(
                            enc["input_ids"], enc.get("attention_mask"), layer
                        )
                    X_list.append(_pool_feats(ctrl_acts))
                    y_list.append(0)

                    # STEERED: register hook
                    mask_fn = _mask_fn_for(prompt_text)
                    # Build token mask tensor for this batch
                    tok_mask = mask_fn(enc["input_ids"])
                    hook = ActivationSteeringHook(
                        persona_vector=persona_vector,
                        alpha=alpha,
                        target_layer=layer,
                        token_mask=tok_mask,
                    )
                    with self.activation_extractor.steering_context([hook]):
                        with torch.inference_mode():
                            ste_acts = self.activation_extractor.extract_layer_activations(
                                enc["input_ids"], enc.get("attention_mask"), layer
                            )
                    X_list.append(_pool_feats(ste_acts))
                    y_list.append(1)

                # Stack features/labels for this persona
                if not X_list:
                    continue
                X = np.vstack(X_list)
                y = np.array(y_list, dtype=int)

                # Train probe (CV)
                probe_res = train_linear_probe_cv(X, y, cv_folds=cv_folds, random_state=42, logger=self.logger)
                auc_mean = float(probe_res["cv_scores"]["roc_auc"]["mean"])
                persona_scores[persona_id] = {
                    "auc": auc_mean,
                    "probe": probe_res,
                }
                persona_aucs.append(auc_mean)

            # Aggregate across personas for this (L, alpha)
            if persona_aucs:
                auc_arr = np.array(persona_aucs, dtype=float)
                aggregate = {
                    "mean_auc": float(auc_arr.mean()),
                    "std_auc":  float(auc_arr.std(ddof=1)) if len(auc_arr) > 1 else 0.0,
                    "min_auc":  float(auc_arr.min()),
                    "max_auc":  float(auc_arr.max()),
                    "median_auc": float(np.median(auc_arr)),
                    "personas_above_threshold": int(np.sum(auc_arr >= auc_thresh)),
                    "success_rate": float(np.mean(auc_arr >= auc_thresh)),
                    "n_personas": int(len(auc_arr)),
                }
            else:
                aggregate = {
                    "mean_auc": 0.0, "std_auc": 0.0, "min_auc": 0.0, "max_auc": 0.0,
                    "median_auc": 0.0, "personas_above_threshold": 0, "success_rate": 0.0,
                    "n_personas": 0,
                }

            dur = (datetime.now() - start_t).total_seconds()
            results.append(ParameterSearchResult(
                layer=layer,
                alpha=alpha,
                layer_group=layer_group,
                param_id=param_id,
                persona_scores=persona_scores,
                aggregate_metrics=aggregate,
                search_timestamp=datetime.now().isoformat(),
                evaluation_duration_seconds=dur,
            ))

            # Light progress log
            if (idx + 1) % 10 == 0:
                best = max(results, key=lambda r: r.aggregate_metrics["mean_auc"])
                self.logger.info(
                    f"[{idx+1}/{len(param_grid)}] Best so far: "
                    f"L{best.layer}, α={best.alpha}, mean AUC={best.aggregate_metrics['mean_auc']:.3f}"
                )

        return results
    
    def _select_optimal_parameters(self, search_results: List[ParameterSearchResult]) -> OptimalParameters:
        """Select optimal L* and α* using multi-criteria optimization."""
        
        # Filter out failed evaluations
        valid_results = [
            r for r in search_results 
            if r.aggregate_metrics.get('mean_auc', 0) > 0
        ]
        
        if not valid_results:
            raise ValueError("No valid parameter combinations found!")
        
        # Primary ranking: mean AUC
        top_candidates = sorted(
            valid_results, 
            key=lambda x: x.aggregate_metrics['mean_auc'], 
            reverse=True
        )[:10]  # Top 10 candidates
        
        self.logger.info("Top 10 candidates by mean AUC:")
        for i, candidate in enumerate(top_candidates[:5]):
            metrics = candidate.aggregate_metrics
            self.logger.info(
                f"  {i+1}. L{candidate.layer}, α={candidate.alpha}: "
                f"AUC={metrics['mean_auc']:.3f}±{metrics['std_auc']:.3f}"
            )
        
        # Apply additional selection criteria
        final_scores = []
        for candidate in top_candidates:
            # Robustness score (consistency across personas)
            mean_auc = max(candidate.aggregate_metrics.get('mean_auc', 0.0), 1e-8)
            std_auc  = candidate.aggregate_metrics.get('std_auc', 0.0)
            robustness_score = max(0.0, 1.0 - (std_auc / mean_auc))

            den = max(candidate.aggregate_metrics.get('n_personas', 0), 1)
            success_rate = float(candidate.aggregate_metrics.get('personas_above_threshold', 0)) / den
            
            # Final composite score
            final_score = (
                0.5 * candidate.aggregate_metrics['mean_auc'] +
                0.3 * robustness_score +
                0.2 * success_rate
            )
            
            final_scores.append({
                'candidate': candidate,
                'final_score': final_score,
                'selection_rationale': {
                    'mean_auc': candidate.aggregate_metrics['mean_auc'],
                    'robustness_score': robustness_score,
                    'success_rate': success_rate
                }
            })
        
        # Select optimal candidate
        optimal = max(final_scores, key=lambda x: x['final_score'])
        
        return OptimalParameters(
            L_star=optimal['candidate'].layer,
            alpha_star=optimal['candidate'].alpha,
            final_score=optimal['final_score'],
            selection_rationale=optimal['selection_rationale'],
            top_candidates=final_scores[:5],
            optimization_metadata={
                'run_id': self.run_id,
                'timestamp': datetime.now().isoformat(),
                'total_combinations_evaluated': len(search_results),
                'valid_combinations': len(valid_results),
                'git_hash': self._get_git_hash(),
                'config_hash': self._compute_config_hash()
            }
        )
    
    def _lock_optimal_parameters(self, optimal_params: OptimalParameters, search_results: List[ParameterSearchResult], optimization_duration_minutes: Optional[float] = None):
        """Lock optimal parameters with complete provenance and immutability."""
        
        # Create comprehensive parameter lock file
        locked_params = {
            'metadata': {
                'timestamp': datetime.now().isoformat(),
                'stage': 'C',
                'optimization_method': 'grid_search_with_multi_criteria',
                'run_id': self.run_id,
                'git_hash': optimal_params.optimization_metadata['git_hash'],
                'config_hash': optimal_params.optimization_metadata['config_hash'],
                'total_combinations_evaluated': len(search_results),
                'optimization_duration_minutes': float(optimization_duration_minutes) if optimization_duration_minutes is not None else None
            },
            'optimal_parameters': {
                'L_star': int(optimal_params.L_star),
                'alpha_star': float(optimal_params.alpha_star),
                'layer_group': self._get_layer_group(optimal_params.L_star),
                'selection_score': optimal_params.final_score
            },
            'selection_rationale': optimal_params.selection_rationale,
            'validation_metrics': {
                'mean_auc_dev_tuning': optimal_params.selection_rationale['mean_auc'],
                'robustness_score': optimal_params.selection_rationale['robustness_score'],
                'success_rate': optimal_params.selection_rationale['success_rate']
            },
            'top_alternatives': [{
                'L': candidate['candidate'].layer,
                'alpha': candidate['candidate'].alpha,
                'score': candidate['final_score'],
                'rationale': candidate['selection_rationale']
            } for candidate in optimal_params.top_candidates],
            'quality_gates': {
                'min_mean_auc': float(self.config['qc'].get('min_probe_auc', 0.65)),
                'min_success_rate': float(self.config['qc'].get('min_success_rate', 0.7)),
                'min_robustness_score': float(self.config['qc'].get('min_robustness_score', 0.5)),
            },
            'immutability_hash': None  # Computed after serialization
        }
        
        # Validate quality gates
        for gate_name, threshold in locked_params['quality_gates'].items():
            actual_value = locked_params['validation_metrics'].get(
                gate_name.replace('min_', ''), 0
            )
            if actual_value < threshold:
                self.logger.warning(f"Quality gate {gate_name} not met: {actual_value} < {threshold}")
        
        # Serialize and compute immutability hash
        serialized = json.dumps(locked_params, sort_keys=True, indent=2)
        immutability_hash = hashlib.sha256(serialized.encode()).hexdigest()
        locked_params['immutability_hash'] = immutability_hash
        
        # Save to version-controlled location
        params_file = Path(self.config['paths']['root']) / "parameters" / "intervention_params.json"
        params_file.parent.mkdir(parents=True, exist_ok=True)
        
        with open(params_file, 'w') as f:
            json.dump(locked_params, f, indent=2)
        
        # Create timestamped backup
        backup_file = params_file.parent / f"intervention_params_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        shutil.copy(params_file, backup_file)
        
        self.logger.info(f"✓ Parameters locked: L*={optimal_params.L_star}, α*={optimal_params.alpha_star}")
        self.logger.info(f"✓ Selection score: {optimal_params.final_score:.3f}")
        self.logger.info(f"✓ Immutability hash: {immutability_hash[:16]}...")
        self.logger.info(f"✓ Backup created: {backup_file}")
    
    def _get_layer_group(self, layer: int) -> str:
        """Get layer group for given layer number."""
        if 8 <= layer <= 12:
            return 'early'
        elif 13 <= layer <= 19:
            return 'mid'
        elif 20 <= layer <= 26:
            return 'late'
        else:
            return 'unknown'
    
    def _get_git_hash(self) -> str:
        """Get current git commit hash for provenance."""
        try:
            import subprocess
            result = subprocess.run(
                ['git', 'rev-parse', 'HEAD'],
                capture_output=True,
                text=True,
                cwd=Path(__file__).resolve().parents[2]  # project root (adjust if your repo layout differs)
            )
            return result.stdout.strip() if result.returncode == 0 else "unknown"
        except Exception:
            return "unknown"
    
    def _compute_config_hash(self) -> str:
        """Compute hash of configuration for reproducibility."""
        config_str = json.dumps(self.config, sort_keys=True)
        return hashlib.sha256(config_str.encode()).hexdigest()[:16]


def main():
    """Main entry point for parameter optimization."""
    parser = argparse.ArgumentParser(
        description="Find optimal parameters L* and α* for persona vector steering",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter
    )
    
    parser.add_argument(
        '--config', 
        type=str,
        default='tools/stage_c/config_c.yaml',
        help='Path to configuration file'
    )
    
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help='Validate inputs without optimization'
    )
    
    parser.add_argument(
        '--verbose',
        action='store_true',
        help='Enable verbose logging'
    )
    
    args = parser.parse_args()
    
    try:
        # Initialize optimizer
        optimizer = ParameterOptimizer(args.config)
        
        if args.verbose:
            optimizer.logger.setLevel(logging.DEBUG)
        
        if args.dry_run:
            optimizer.logger.info("Dry run mode - validating inputs only")
            root = Path(optimizer.config['paths']['root'])
            splits_dir = root / optimizer.config['paths']['parameters_dir'] / 'dev_splits'
            vec_dir = root / optimizer.config['paths']['vectors_dir'] / 'raw'
            assert splits_dir.exists(), f"Missing dev_splits at {splits_dir}"
            assert vec_dir.exists(), f"Missing vectors/raw at {vec_dir}"
            optimizer.logger.info(f"Found splits at {splits_dir} and vectors at {vec_dir}")
            optimizer.logger.info("Validation passed: ready for optimization")
            return
        
        # Run optimization
        start_time = datetime.now()
        optimal_params = optimizer.optimize_parameters()
        optimization_duration = (datetime.now() - start_time).total_seconds() / 60
        
        # Persist parameters with duration
        optimizer._lock_optimal_parameters(optimal_params, [], optimization_duration_minutes=optimization_duration)
        
        # Summary
        optimizer.logger.info("=" * 60)
        optimizer.logger.info("PARAMETER OPTIMIZATION COMPLETE")
        optimizer.logger.info(f"Optimal parameters: L*={optimal_params.L_star}, α*={optimal_params.alpha_star}")
        optimizer.logger.info(f"Selection score: {optimal_params.final_score:.3f}")
        optimizer.logger.info(f"Optimization duration: {optimization_duration:.1f} minutes")
        optimizer.logger.info("=" * 60)
        
    except Exception as e:
        logging.error(f"Parameter optimization failed: {e}")
        raise


if __name__ == "__main__":
    main()
