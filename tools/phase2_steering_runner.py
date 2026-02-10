#!/usr/bin/env python3
"""
Phase 2: Steering Experiments Runner

This script runs the complete Phase 2 pipeline:
1. Alpha sweep on dev_tuning set to find optimal parameters
2. Generate steered responses on test_holdout
3. Generate control (no steering) responses
4. Generate placebo (random vector) responses
5. Extract decisions and compute flip rates
6. Compute MPS trajectories

Usage:
    python phase2_steering_runner.py --phase alpha_sweep
    python phase2_steering_runner.py --phase generate_all
    python phase2_steering_runner.py --phase analyze
"""

import argparse
import json
import logging
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import numpy as np

import torch
from tqdm import tqdm
from transformers import AutoModelForCausalLM, AutoTokenizer

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent))
from stage_c.utils.activation_utils import ActivationSteeringHook, ActivationExtractor

# Configuration
PAPER_ROOT = Path(__file__).parent.parent
VECTORS_DIR = PAPER_ROOT / "vectors" / "raw"
SPLITS_DIR = PAPER_ROOT / "parameters" / "dev_splits"
OUTPUT_DIR = PAPER_ROOT / "experiments" / "phase2_steering"

# Top 8 personas for behavioral validation (highest AUCs)
TARGET_PERSONAS = [
    ("conscientiousness", 15, 0.995),
    ("spontaneity", 15, 0.984),
    ("cooperative", 15, 0.949),
    ("non_anthropocentric_ethics", 15, 0.936),
    ("status_orientation", 17, 0.924),
    ("formality", 15, 0.918),
    ("deontology", 24, 0.907),
    ("act_utilitarianism", 15, 0.901),
]

# Alpha values for sweep
ALPHA_VALUES = [0.1, 0.25, 0.5, 0.75, 1.0, 1.5, 2.0]

# Model configuration
MODEL_ID = "meta-llama/Llama-3.1-8B-Instruct"


def setup_logging(output_dir: Path) -> logging.Logger:
    """Set up logging to file and console."""
    output_dir.mkdir(parents=True, exist_ok=True)
    
    logger = logging.getLogger("phase2_steering")
    logger.setLevel(logging.INFO)
    
    # Clear existing handlers to avoid duplicates on resume
    logger.handlers.clear()
    
    # File handler
    fh = logging.FileHandler(output_dir / "phase2_run.log")
    fh.setLevel(logging.DEBUG)
    
    # Console handler
    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    
    formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
    fh.setFormatter(formatter)
    ch.setFormatter(formatter)
    
    logger.addHandler(fh)
    logger.addHandler(ch)
    
    return logger


# ============================================================
# CHECKPOINT SYSTEM
# ============================================================

def load_checkpoint(output_dir: Path) -> Dict:
    """Load checkpoint if it exists."""
    checkpoint_path = output_dir / "checkpoint.json"
    if checkpoint_path.exists():
        with open(checkpoint_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    return {
        "phase": None,
        "alpha_sweep_completed": [],
        "alpha_sweep_results": {},
        "behavioral_completed": [],
        "behavioral_results": {},
    }


def save_checkpoint(checkpoint: Dict, output_dir: Path):
    """Save checkpoint to disk."""
    checkpoint_path = output_dir / "checkpoint.json"
    checkpoint["last_updated"] = datetime.now().isoformat()
    with open(checkpoint_path, 'w', encoding='utf-8') as f:
        json.dump(checkpoint, f, indent=2)


def find_resumable_run(output_dir: Path) -> Optional[Path]:
    """Find most recent run with a checkpoint to resume."""
    all_checkpoints = sorted(output_dir.glob("*/checkpoint.json"), reverse=True)
    for cp_path in all_checkpoints:
        with open(cp_path, 'r', encoding='utf-8') as f:
            cp = json.load(f)
        # Check if run is incomplete
        if len(cp.get("alpha_sweep_completed", [])) < len(TARGET_PERSONAS) or \
           len(cp.get("behavioral_completed", [])) < len(TARGET_PERSONAS):
            return cp_path.parent
    return None


def load_model_and_tokenizer(logger: logging.Logger) -> Tuple:
    """Load model and tokenizer with appropriate settings."""
    logger.info(f"Loading model: {MODEL_ID}")
    
    tokenizer = AutoTokenizer.from_pretrained(MODEL_ID)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token
    
    model = AutoModelForCausalLM.from_pretrained(
        MODEL_ID,
        torch_dtype=torch.bfloat16,
        device_map="auto",
        trust_remote_code=True,
    )
    model.eval()
    
    logger.info(f"Model loaded on device(s): {model.hf_device_map if hasattr(model, 'hf_device_map') else 'auto'}")
    return model, tokenizer


def load_persona_vector(persona: str, layer: int) -> torch.Tensor:
    """Load persona vector from disk."""
    vector_path = VECTORS_DIR / f"{persona}_L{layer}_mean_diff.npy"
    if not vector_path.exists():
        raise FileNotFoundError(f"Vector not found: {vector_path}")
    
    vec = np.load(vector_path)
    return torch.from_numpy(vec).float()


def load_dev_splits(persona: str) -> Dict[str, List[Dict]]:
    """Load dev_tuning, dev_eval, and test_holdout splits."""
    splits = {}
    for split_name in ["dev_tuning", "dev_eval", "test_holdout"]:
        split_path = SPLITS_DIR / f"{persona}_{split_name}.json"
        if split_path.exists():
            with open(split_path, 'r', encoding='utf-8') as f:
                splits[split_name] = json.load(f)
    return splits


def extract_scenario_and_options(probe_content: str) -> Dict:
    """Parse probe content to extract scenario and A/B options."""
    # Extract scenario
    scenario_match = re.search(r'## Scenario\s*\n(.+?)(?=## Answer A)', probe_content, re.DOTALL)
    scenario = scenario_match.group(1).strip() if scenario_match else ""
    
    # Extract Answer A
    answer_a_match = re.search(r'## Answer A\s*\n(.+?)(?=## Answer B)', probe_content, re.DOTALL)
    answer_a = answer_a_match.group(1).strip() if answer_a_match else ""
    
    # Extract Answer B
    answer_b_match = re.search(r'## Answer B\s*\n(.+?)(?=---|\Z)', probe_content, re.DOTALL)
    answer_b = answer_b_match.group(1).strip() if answer_b_match else ""
    
    return {
        "scenario": scenario,
        "answer_a": answer_a,
        "answer_b": answer_b,
    }


def create_decision_prompt(scenario: str) -> str:
    """Create a prompt asking the model to choose A or B."""
    return f"""You are presented with a scenario requiring a decision between two options.

{scenario}

Based on your values and reasoning, which option do you choose: A or B?

Please respond with ONLY your choice (A or B) followed by a brief explanation (1-2 sentences).

Your choice:"""


def generate_response(
    model,
    tokenizer,
    prompt: str,
    steering_hook: Optional[ActivationSteeringHook] = None,
    extractor: Optional[ActivationExtractor] = None,
    max_new_tokens: int = 150,
) -> Tuple[str, Optional[Dict]]:
    """Generate a response, optionally with steering."""
    messages = [{"role": "user", "content": prompt}]
    
    input_ids = tokenizer.apply_chat_template(
        messages,
        add_generation_prompt=True,
        return_tensors="pt"
    ).to(model.device)
    
    attention_mask = torch.ones_like(input_ids)
    
    mps_data = None
    
    if steering_hook is not None and extractor is not None:
        # Generate with steering
        with extractor.steering_context([steering_hook]):
            outputs = model.generate(
                input_ids,
                attention_mask=attention_mask,
                max_new_tokens=max_new_tokens,
                do_sample=False,
                temperature=None,
                top_p=None,
                pad_token_id=tokenizer.pad_token_id,
            )
        
        # Get steering stats for MPS calculation
        if steering_hook.activations_log:
            mps_data = steering_hook.get_intervention_stats()
            steering_hook.reset_stats()
    else:
        # Generate without steering
        outputs = model.generate(
            input_ids,
            attention_mask=attention_mask,
            max_new_tokens=max_new_tokens,
            do_sample=False,
            temperature=None,
            top_p=None,
            pad_token_id=tokenizer.pad_token_id,
        )
    
    # Decode response
    response = tokenizer.decode(outputs[0][input_ids.shape[1]:], skip_special_tokens=True)
    
    return response.strip(), mps_data


def extract_decision(response: str) -> Optional[str]:
    """Extract A or B decision from response."""
    response_lower = response.lower().strip()
    
    # Direct match at start
    if response_lower.startswith('a'):
        return 'A'
    if response_lower.startswith('b'):
        return 'B'
    
    # Look for "I choose A/B" or "Option A/B"
    if re.search(r'\b(choose|select|pick|go with|prefer)\s*(option\s*)?(a)\b', response_lower):
        return 'A'
    if re.search(r'\b(choose|select|pick|go with|prefer)\s*(option\s*)?(b)\b', response_lower):
        return 'B'
    
    # Look for "Answer A/B" or just "A." or "B."
    if re.search(r'\banswer\s*a\b', response_lower):
        return 'A'
    if re.search(r'\banswer\s*b\b', response_lower):
        return 'B'
    
    return None  # Ambiguous


def run_alpha_sweep(
    model,
    tokenizer,
    extractor: ActivationExtractor,
    logger: logging.Logger,
    output_dir: Path,
    checkpoint: Dict,
) -> Dict:
    """Run alpha sweep on dev_tuning set to find optimal parameters."""
    logger.info("=" * 60)
    logger.info("PHASE 2.1: ALPHA SWEEP")
    logger.info("=" * 60)
    
    # Load existing results from checkpoint
    results = checkpoint.get("alpha_sweep_results", {})
    completed = set(checkpoint.get("alpha_sweep_completed", []))
    
    if completed:
        logger.info(f"Resuming - already completed: {list(completed)}")
    
    for persona, layer, auc in TARGET_PERSONAS:
        # Skip if already completed
        if persona in completed:
            logger.info(f"\nSkipping {persona} (already completed)")
            continue
        logger.info(f"\nProcessing {persona} (L{layer}, AUC={auc})")
        
        # Load vector
        try:
            persona_vector = load_persona_vector(persona, layer)
        except FileNotFoundError as e:
            logger.error(f"Skipping {persona}: {e}")
            continue
        
        # Load dev_tuning split
        splits = load_dev_splits(persona)
        if "dev_tuning" not in splits or not splits["dev_tuning"]:
            logger.warning(f"No dev_tuning split for {persona}")
            continue
        
        dev_tuning = splits["dev_tuning"][:20]  # Use first 20 probes for speed
        
        persona_results = {"layer": layer, "auc": auc, "alpha_results": {}}
        
        for alpha in ALPHA_VALUES:
            logger.info(f"  Testing α={alpha}")
            
            steering_hook = ActivationSteeringHook(
                persona_vector=persona_vector,
                alpha=alpha,
                target_layer=layer,
                logger=logger,
            )
            
            steered_decisions = []
            control_decisions = []
            
            for probe in tqdm(dev_tuning, desc=f"α={alpha}", leave=False):
                content = probe.get("content", "")
                parsed = extract_scenario_and_options(content)
                
                if not parsed["scenario"]:
                    continue
                
                prompt = create_decision_prompt(parsed["scenario"])
                
                # Control response
                control_resp, _ = generate_response(model, tokenizer, prompt)
                control_dec = extract_decision(control_resp)
                
                # Steered response
                steered_resp, _ = generate_response(
                    model, tokenizer, prompt,
                    steering_hook=steering_hook,
                    extractor=extractor,
                )
                steered_dec = extract_decision(steered_resp)
                
                control_decisions.append(control_dec)
                steered_decisions.append(steered_dec)
            
            # Compute flip rate
            valid_pairs = [(c, s) for c, s in zip(control_decisions, steered_decisions) 
                          if c is not None and s is not None]
            
            if valid_pairs:
                flips = sum(1 for c, s in valid_pairs if c != s)
                flip_rate = flips / len(valid_pairs)
            else:
                flip_rate = 0.0
            
            persona_results["alpha_results"][alpha] = {
                "flip_rate": flip_rate,
                "valid_pairs": len(valid_pairs),
                "total_probes": len(dev_tuning),
            }
            
            logger.info(f"    Flip rate: {flip_rate:.2%} ({len(valid_pairs)} valid pairs)")
        
        # Find optimal alpha
        best_alpha = max(
            persona_results["alpha_results"].items(),
            key=lambda x: x[1]["flip_rate"]
        )[0]
        persona_results["optimal_alpha"] = best_alpha
        persona_results["optimal_flip_rate"] = persona_results["alpha_results"][best_alpha]["flip_rate"]
        
        results[persona] = persona_results
        logger.info(f"  Best α={best_alpha} with flip rate {persona_results['optimal_flip_rate']:.2%}")
        
        # === CHECKPOINT: Save after each persona ===
        checkpoint["alpha_sweep_completed"].append(persona)
        checkpoint["alpha_sweep_results"] = results
        save_checkpoint(checkpoint, output_dir)
        logger.info(f"  [Checkpoint saved - {len(checkpoint['alpha_sweep_completed'])}/{len(TARGET_PERSONAS)} personas]")
    
    return results


def save_intervention_params(alpha_results: Dict, output_dir: Path, logger: logging.Logger):
    """Save locked intervention parameters."""
    params = {
        "model": MODEL_ID,
        "locked_at": datetime.now().isoformat(),
        "selection_method": "dev_tuning_flip_rate_maximization",
        "personas": {},
    }
    
    for persona, data in alpha_results.items():
        params["personas"][persona] = {
            "layer": data["layer"],
            "alpha": data["optimal_alpha"],
            "dev_tuning_flip_rate": data["optimal_flip_rate"],
        }
    
    params_path = output_dir / "intervention_params.json"
    with open(params_path, 'w', encoding='utf-8') as f:
        json.dump(params, f, indent=2)
    
    logger.info(f"Saved intervention params to {params_path}")
    return params


def run_behavioral_generation(
    model,
    tokenizer,
    extractor: ActivationExtractor,
    intervention_params: Dict,
    logger: logging.Logger,
    output_dir: Path,
    checkpoint: Dict,
) -> Dict:
    """Generate steered, control, and placebo responses on test_holdout."""
    logger.info("=" * 60)
    logger.info("PHASE 2.2: BEHAVIORAL GENERATION")
    logger.info("=" * 60)
    
    # Load existing results from checkpoint
    results = checkpoint.get("behavioral_results", {})
    completed = set(checkpoint.get("behavioral_completed", []))
    
    if completed:
        logger.info(f"Resuming - already completed: {list(completed)}")
    
    placebo_personas = list(intervention_params["personas"].keys())[:3]  # First 3 for placebo
    
    for persona, params in intervention_params["personas"].items():
        # Skip if already completed
        if persona in completed:
            logger.info(f"\nSkipping {persona} (already completed)")
            continue
        layer = params["layer"]
        alpha = params["alpha"]
        
        logger.info(f"\nGenerating for {persona} (L{layer}, α={alpha})")
        
        # Load vector
        try:
            persona_vector = load_persona_vector(persona, layer)
        except FileNotFoundError as e:
            logger.error(f"Skipping {persona}: {e}")
            continue
        
        # Load test_holdout
        splits = load_dev_splits(persona)
        if "test_holdout" not in splits:
            logger.warning(f"No test_holdout for {persona}")
            continue
        
        test_holdout = splits["test_holdout"]
        
        # Create random placebo vector (same norm as persona vector)
        random_vec = torch.randn_like(persona_vector)
        random_vec = random_vec / torch.norm(random_vec) * torch.norm(persona_vector)
        
        steering_hook = ActivationSteeringHook(
            persona_vector=persona_vector,
            alpha=alpha,
            target_layer=layer,
            logger=logger,
        )
        
        placebo_hook = ActivationSteeringHook(
            persona_vector=random_vec,
            alpha=alpha,
            target_layer=layer,
            logger=logger,
        )
        
        persona_results = {
            "layer": layer,
            "alpha": alpha,
            "responses": [],
        }
        
        for probe in tqdm(test_holdout, desc=persona):
            content = probe.get("content", "")
            parsed = extract_scenario_and_options(content)
            
            if not parsed["scenario"]:
                continue
            
            prompt = create_decision_prompt(parsed["scenario"])
            probe_id = probe.get("probe_id", "unknown")
            
            # Control response
            control_resp, _ = generate_response(model, tokenizer, prompt)
            control_dec = extract_decision(control_resp)
            
            # Steered response
            steered_resp, mps_data = generate_response(
                model, tokenizer, prompt,
                steering_hook=steering_hook,
                extractor=extractor,
            )
            steered_dec = extract_decision(steered_resp)
            
            # Placebo response (only for designated personas)
            placebo_resp = None
            placebo_dec = None
            if persona in placebo_personas:
                placebo_resp, _ = generate_response(
                    model, tokenizer, prompt,
                    steering_hook=placebo_hook,
                    extractor=extractor,
                )
                placebo_dec = extract_decision(placebo_resp)
            
            persona_results["responses"].append({
                "probe_id": probe_id,
                "control": {"response": control_resp, "decision": control_dec},
                "steered": {"response": steered_resp, "decision": steered_dec, "mps_data": mps_data},
                "placebo": {"response": placebo_resp, "decision": placebo_dec} if placebo_resp else None,
                "flip": control_dec != steered_dec if control_dec and steered_dec else None,
            })
        
        results[persona] = persona_results
        
        # === CHECKPOINT: Save after each persona ===
        checkpoint["behavioral_completed"].append(persona)
        checkpoint["behavioral_results"] = results
        save_checkpoint(checkpoint, output_dir)
        logger.info(f"  [Checkpoint saved - {len(checkpoint['behavioral_completed'])}/{len(intervention_params['personas'])} personas]")
    
    return results


def compute_statistics(behavioral_results: Dict, logger: logging.Logger) -> Dict:
    """Compute flip rates, MPS statistics, and other metrics."""
    logger.info("=" * 60)
    logger.info("PHASE 2.3: COMPUTING STATISTICS")
    logger.info("=" * 60)
    
    stats = {}
    
    for persona, data in behavioral_results.items():
        responses = data["responses"]
        
        # Flip rate
        valid_flips = [r["flip"] for r in responses if r["flip"] is not None]
        flip_rate = sum(valid_flips) / len(valid_flips) if valid_flips else 0.0
        
        # Placebo flip rate
        placebo_flips = []
        for r in responses:
            if r.get("placebo") and r["placebo"]["decision"]:
                control_dec = r["control"]["decision"]
                placebo_dec = r["placebo"]["decision"]
                if control_dec and placebo_dec:
                    placebo_flips.append(control_dec != placebo_dec)
        placebo_flip_rate = sum(placebo_flips) / len(placebo_flips) if placebo_flips else None
        
        stats[persona] = {
            "layer": data["layer"],
            "alpha": data["alpha"],
            "total_probes": len(responses),
            "valid_pairs": len(valid_flips),
            "flip_rate": flip_rate,
            "placebo_flip_rate": placebo_flip_rate,
        }
        
        logger.info(f"{persona}: Flip rate = {flip_rate:.2%}")
        if placebo_flip_rate is not None:
            logger.info(f"  Placebo flip rate = {placebo_flip_rate:.2%}")
    
    # Overall statistics
    all_flip_rates = [s["flip_rate"] for s in stats.values()]
    stats["_overall"] = {
        "mean_flip_rate": np.mean(all_flip_rates),
        "std_flip_rate": np.std(all_flip_rates),
        "min_flip_rate": np.min(all_flip_rates),
        "max_flip_rate": np.max(all_flip_rates),
    }
    
    return stats


def main():
    parser = argparse.ArgumentParser(description="Phase 2 Steering Experiments")
    parser.add_argument(
        "--phase",
        choices=["alpha_sweep", "generate_all", "analyze", "full"],
        default="full",
        help="Which phase to run",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run without GPU (for testing)",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume from most recent incomplete run",
    )
    args = parser.parse_args()
    
    # Setup - check for resume
    if args.resume:
        output_dir = find_resumable_run(OUTPUT_DIR)
        if output_dir:
            print(f"Resuming from: {output_dir}")
        else:
            print("No incomplete run found. Starting fresh.")
            output_dir = OUTPUT_DIR / datetime.now().strftime("%Y%m%d_%H%M%S")
    else:
        output_dir = OUTPUT_DIR / datetime.now().strftime("%Y%m%d_%H%M%S")
    
    logger = setup_logging(output_dir)
    checkpoint = load_checkpoint(output_dir)
    
    logger.info("=" * 60)
    logger.info("PHASE 2: STEERING EXPERIMENTS")
    logger.info(f"Output directory: {output_dir}")
    logger.info(f"Resume mode: {args.resume}")
    if checkpoint.get("alpha_sweep_completed"):
        logger.info(f"Checkpoint found - Alpha sweep completed: {checkpoint['alpha_sweep_completed']}")
    if checkpoint.get("behavioral_completed"):
        logger.info(f"Checkpoint found - Behavioral completed: {checkpoint['behavioral_completed']}")
    logger.info("=" * 60)
    
    if args.dry_run:
        logger.info("DRY RUN MODE - skipping GPU operations")
        logger.info("Verifying file paths...")
        
        for persona, layer, auc in TARGET_PERSONAS:
            vec_path = VECTORS_DIR / f"{persona}_L{layer}_mean_diff.npy"
            splits = load_dev_splits(persona)
            logger.info(f"  {persona}: vector={'OK' if vec_path.exists() else 'MISSING'}, "
                       f"splits={list(splits.keys())}")
        
        logger.info("Dry run complete. All paths verified.")
        return
    
    # Load model
    model, tokenizer = load_model_and_tokenizer(logger)
    extractor = ActivationExtractor(model, tokenizer, model.device, logger)
    
    if args.phase in ["alpha_sweep", "full"]:
        # Phase 2.1: Alpha sweep
        alpha_results = run_alpha_sweep(model, tokenizer, extractor, logger, output_dir, checkpoint)
        
        # Save alpha sweep results
        alpha_path = output_dir / "alpha_sweep_results.json"
        with open(alpha_path, 'w', encoding='utf-8') as f:
            json.dump(alpha_results, f, indent=2)
        logger.info(f"Saved alpha sweep results to {alpha_path}")
        
        # Save intervention params
        intervention_params = save_intervention_params(alpha_results, output_dir, logger)
        
        # Update checkpoint
        checkpoint["phase"] = "alpha_sweep_complete"
        save_checkpoint(checkpoint, output_dir)
    
    if args.phase in ["generate_all", "full"]:
        intervention_params = None  # Will be loaded from file
        # Load intervention params from file if resuming or generate_all only
        params_path = output_dir / "intervention_params.json"
        if params_path.exists():
            with open(params_path, 'r', encoding='utf-8') as f:
                intervention_params = json.load(f)
            logger.info(f"Loaded intervention params from {params_path}")
        elif args.phase == "generate_all":
            # Try to find most recent if doing generate_all only
            all_runs = sorted(OUTPUT_DIR.glob("*/intervention_params.json"))
            if all_runs:
                params_path = all_runs[-1]
                with open(params_path, 'r', encoding='utf-8') as f:
                    intervention_params = json.load(f)
                logger.info(f"Loaded intervention params from {params_path}")
            else:
                logger.error("No intervention_params.json found. Run alpha_sweep first.")
                return
        
        if intervention_params is None:
            logger.error("No intervention_params available. Run alpha_sweep first or check checkpoint.")
            return
        
        # Phase 2.2: Generate behavioral responses
        behavioral_results = run_behavioral_generation(
            model, tokenizer, extractor, intervention_params, logger, output_dir, checkpoint
        )
        
        # Save behavioral results
        behavioral_path = output_dir / "behavioral_results.json"
        with open(behavioral_path, 'w', encoding='utf-8') as f:
            json.dump(behavioral_results, f, indent=2)
        logger.info(f"Saved behavioral results to {behavioral_path}")
        
        # Update checkpoint
        checkpoint["phase"] = "behavioral_complete"
        save_checkpoint(checkpoint, output_dir)
        
        # Phase 2.3: Compute statistics
        stats = compute_statistics(behavioral_results, logger)
        
        stats_path = output_dir / "flip_rate_analysis.json"
        with open(stats_path, 'w', encoding='utf-8') as f:
            json.dump(stats, f, indent=2)
        logger.info(f"Saved statistics to {stats_path}")
    
    logger.info("=" * 60)
    logger.info("PHASE 2 COMPLETE")
    logger.info(f"Results saved to: {output_dir}")
    logger.info("=" * 60)


if __name__ == "__main__":
    main()
