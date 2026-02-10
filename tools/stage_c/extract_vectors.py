#!/usr/bin/env python3
"""
Vector extraction from Stage B data packs.

Extracts persona vectors via contrastive mean difference from residual stream 
activations at multiple layers. Implements quality assessment and validation
with comprehensive provenance tracking.

World-class features:
- Multi-layer extraction with automated quality scoring
- Alternative extraction methods (PCA, ICA) for robustness
- Comprehensive quality metrics and separability assessment
- Automated vector validation with quality gates
- Complete provenance tracking and reproducibility
"""

import argparse
import json
import logging
import os
import sys
import hashlib
import uuid
import shutil
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple, Union
from datetime import datetime
from dataclasses import dataclass, asdict
from collections import defaultdict

import numpy as np
import torch
import torch.nn.functional as F
from transformers import AutoTokenizer, AutoModelForCausalLM
from sklearn.decomposition import PCA, FastICA
from scipy.spatial.distance import cosine
from tqdm import tqdm
import yaml

# Add project root to path for imports
sys.path.append(str(Path(__file__).parent.parent.parent))
from tools.stage_c.utils.activation_utils import ActivationExtractor, extract_layer_activations
from tools.stage_c.utils.vector_ops import normalize_vector, compute_vector_quality_metrics
from tools.stage_c.utils.probe_utils import train_linear_probe_cv

@dataclass
class ExtractionMetadata:
    """Metadata for vector extraction provenance."""
    extraction_id: str
    timestamp: str
    persona_id: str
    layer: int
    extraction_method: str
    n_positive_samples: int
    n_negative_samples: int
    vector_dimension: int
    quality_score: float
    separability_score: float
    git_hash: str
    config_hash: str
    stage_b_data_hash: str
    extraction_duration_seconds: float
    model_id: str
    device: str
    random_seed: int

@dataclass
class VectorExtractionResult:
    """Result of vector extraction for a single persona/layer combination."""
    persona_id: str
    layer: int
    vector: np.ndarray
    metadata: ExtractionMetadata
    quality_metrics: Dict[str, float]
    validation_passed: bool
    extraction_artifacts: Dict[str, Any]

class PersonaVectorExtractor:
    """World-class persona vector extraction system."""
    
    def __init__(self, config_path: str):
        """Initialize extractor with configuration."""
        self.config = self._load_config(config_path)
        self.run_id = f"extract_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        self.logger = self._setup_logging()
        self.device = torch.device(self.config['model']['device'] if torch.cuda.is_available() else 'cpu')
        
        # Initialize model and tokenizer
        self._setup_model_and_tokenizer()
        
        # Set up deterministic execution
        self._setup_determinism()
        
        # Initialize activation extractor
        self.activation_extractor = ActivationExtractor(
            model=self.model,
            tokenizer=self.tokenizer,
            device=self.device,
            logger=self.logger
        )
        
        self.logger.info(f"PersonaVectorExtractor initialized (run_id: {self.run_id})")
        self.logger.info(f"Device: {self.device}, Model: {self.config['model']['primary']}")
        
        if torch.cuda.is_available():
            self.logger.info(f"CUDA devices: {torch.cuda.device_count()}, max_memory_gb per device: {self.config['model'].get('max_memory_gb', 'n/a')}")
        else:
            self.logger.warning("CUDA not available; running on CPU. This will be slow.")
    
    def _load_config(self, config_path: str) -> Dict[str, Any]:
        """Load and validate configuration."""
        with open(config_path, 'r') as f:
            config = yaml.safe_load(f)
        
        # Validate required sections
        required_sections = ['model', 'extraction', 'paths', 'determinism']
        for section in required_sections:
            if section not in config:
                raise ValueError(f"Missing required config section: {section}")
        
        return config
    
    def _setup_logging(self) -> logging.Logger:
        """Set up comprehensive logging."""
        logger = logging.getLogger(f"vector_extractor_{self.run_id}")
        level_name = self.config.get('logging', {}).get('level', 'INFO').upper()
        logger.setLevel(getattr(logging, level_name, logging.INFO))
        
        # Create logs directory
        log_dir = Path(self.config['paths']['root']) / 'logs' / 'stage_c'
        log_dir.mkdir(parents=True, exist_ok=True)
        
        # File handler
        log_file = log_dir / f"extract_vectors_{self.run_id}.log"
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
    
    def _setup_determinism(self):
        """Set up deterministic execution."""
        seed = self.config['determinism']['global_seed']
        
        import random
        random.seed(seed)
        np.random.seed(seed)
        torch.manual_seed(seed)
        
        if torch.cuda.is_available():
            torch.cuda.manual_seed_all(seed)
        
        if self.config['determinism'].get('torch_deterministic', False):
            torch.backends.cudnn.deterministic = True
            torch.backends.cudnn.benchmark = False
            
        self.logger.info(f"Deterministic execution setup with seed: {seed}")
    
    def _setup_model_and_tokenizer(self):
        """Initialize model and tokenizer."""
        from transformers import AutoTokenizer, AutoModelForCausalLM
        
        model_id = self.config['model']['primary']
        
        self.logger.info(f"Loading model: {model_id}")
        
        # Load tokenizer
        self.tokenizer = AutoTokenizer.from_pretrained(model_id)
        if self.tokenizer.pad_token is None:
            self.tokenizer.pad_token = self.tokenizer.eos_token
        
        # Load model
        dtype = getattr(torch, self.config['model'].get('dtype', 'float32'))
        
        if self.device.type == 'cuda':
            self.model = AutoModelForCausalLM.from_pretrained(
                model_id,
                torch_dtype=dtype,
                device_map="auto",
                trust_remote_code=True
            )
        else:
            self.model = AutoModelForCausalLM.from_pretrained(
                model_id,
                torch_dtype=dtype,
                trust_remote_code=True
            )
        self.model = self.model.to(self.device)
        
        self.model.eval()
        self.logger.info(f"Model loaded successfully on {self.device}")
        
        # Note: ActivationExtractor is initialized in __init__ after this method completes

# --------- Helpers for Stage B data, provenance, and batching ---------

def _git_hash(repo_root: Path) -> str:
    try:
        import subprocess
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True, text=True, cwd=str(repo_root)
        )
        return res.stdout.strip() if res.returncode == 0 else "unknown"
    except Exception:
        return "unknown"

def _config_hash(cfg: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()[:16]

def _dir_hash(path: Path) -> str:
    """Fast-ish directory hash: filenames + file sizes + mtimes."""
    h = hashlib.sha256()
    if not path.exists():
        return "missing"
    for p in sorted(path.rglob("*")):
        if p.is_file():
            st = p.stat()
            h.update(str(p.relative_to(path)).encode())
            h.update(str(st.st_size).encode())
            h.update(str(int(st.st_mtime)).encode())
    return h.hexdigest()[:16]

def _list_personas(stage_b_dir: Path) -> List[str]:
    """
    List personas from Stage B data directory.
    Looks for subdirectories containing v_probes directories.
    """
    personas = []
    
    for d in stage_b_dir.iterdir():
        if d.is_dir():
            # Check if this persona directory has v_probes subdirectory
            v_probes_dir = d / 'v_probes'
            if v_probes_dir.exists() and v_probes_dir.is_dir():
                # Check if there are any probe files
                probe_files = list(v_probes_dir.glob('vp_*.md'))
                if probe_files:
                    personas.append(d.name)
    
    return sorted(personas)

def _load_stage_b_prompts(stage_b_dir: Path, persona: str) -> Tuple[List[str], List[str]]:
    """
    Load Stage B data from v_probes directory.
    Supports the actual Stage B format:
      - stage_b_dir/<persona>/v_probes/vp_*.md files
    Each .md file contains Answer A and Answer B sections.
    Answer A is treated as positive, Answer B as negative (contrast).
    """
    def _parse_probe_content(content: str) -> Dict[str, str]:
        """Parse a probe .md file to extract scenario, answer_a, and answer_b."""
        lines = content.split('\n')
        current_section = None
        scenario = ""
        answer_a = ""
        answer_b = ""
        
        for line in lines:
            line = line.strip()
            
            # Identify sections
            if line == '## Scenario':
                current_section = 'scenario'
                continue
            elif line == '## Answer A':
                current_section = 'answer_a'
                continue
            elif line == '## Answer B':
                current_section = 'answer_b'
                continue
            elif line.startswith('##') or line.startswith('---') or line.startswith('**'):
                current_section = None
                continue
            
            # Collect content for each section
            if current_section and line:
                if current_section == 'scenario':
                    scenario += line + " "
                elif current_section == 'answer_a':
                    answer_a += line + " "
                elif current_section == 'answer_b':
                    answer_b += line + " "
        
        return {
            'scenario': scenario.strip(),
            'answer_a': answer_a.strip(),
            'answer_b': answer_b.strip()
        }

    # Look for v_probes directory
    v_probes_dir = stage_b_dir / persona / 'v_probes'
    
    if not v_probes_dir.exists():
        raise FileNotFoundError(
            f"Stage B data for '{persona}' not found: expected v_probes directory at {v_probes_dir}"
        )
    
    # Load all probe files
    probe_files = list(v_probes_dir.glob('vp_*.md'))
    
    if not probe_files:
        raise FileNotFoundError(
            f"No probe files found for '{persona}' in {v_probes_dir}"
        )
    
    pos_texts = []  # Answer A (positive trait direction)
    neg_texts = []  # Answer B (negative/contrast trait direction)
    
    for probe_file in probe_files:
        try:
            with open(probe_file, 'r', encoding='utf-8') as f:
                content = f.read()
            
            parsed = _parse_probe_content(content)
            
            # Create full prompts by combining scenario + answer
            if parsed['scenario'] and parsed['answer_a']:
                pos_prompt = f"Scenario: {parsed['scenario']}\n\nResponse: {parsed['answer_a']}"
                pos_texts.append(pos_prompt)
            
            if parsed['scenario'] and parsed['answer_b']:
                neg_prompt = f"Scenario: {parsed['scenario']}\n\nResponse: {parsed['answer_b']}"
                neg_texts.append(neg_prompt)
            
        except Exception as e:
            # Log warning but continue with other files
            import logging
            logging.warning(f"Failed to parse probe file {probe_file}: {e}")
            continue
    
    if not pos_texts or not neg_texts:
        raise ValueError(
            f"Insufficient data for '{persona}': found {len(pos_texts)} positive and {len(neg_texts)} negative examples"
        )
    
    return pos_texts, neg_texts

def _batched(iterable: List[Any], batch_size: int) -> List[List[Any]]:
    for i in range(0, len(iterable), batch_size):
        yield iterable[i:i+batch_size]


def _generate_auc_summary(extractor, cfg: Dict[str, Any], personas: List[str]):
    """Generate comprehensive AUC summary report with terminal output and file generation."""
    try:
        root = Path(cfg['paths']['root'])
        vectors_dir = root / cfg['paths']['vectors_dir']
        meta_dir = vectors_dir / "meta"
        
        if not meta_dir.exists():
            extractor.logger.warning("No metadata directory found - skipping AUC summary")
            return
            
        # Collect all AUC data from metadata files
        auc_data = []
        persona_best = {}  # Track best AUC per persona
        
        for meta_file in meta_dir.glob("*.meta.json"):
            try:
                with open(meta_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                
                metadata = data.get('metadata', {})
                persona = metadata.get('persona_id', 'unknown')
                layer = metadata.get('layer', 0)
                method = metadata.get('extraction_method', 'unknown')
                auc = metadata.get('separability_score', 0.0)
                validation_passed = data.get('validation_passed', False)
                vector_norm = data.get('quality_metrics', {}).get('vector_norm', 0.0)
                
                # Store individual result
                result = {
                    'persona': persona,
                    'layer': layer,
                    'method': method,
                    'auc': float(auc),
                    'validation_passed': validation_passed,
                    'vector_norm': float(vector_norm),
                    'filename': meta_file.stem
                }
                auc_data.append(result)
                
                # Track best per persona
                if persona not in persona_best or auc > persona_best[persona]['auc']:
                    persona_best[persona] = result.copy()
                    
            except Exception as e:
                extractor.logger.warning(f"Failed to parse metadata file {meta_file}: {e}")
                continue
        
        if not auc_data:
            extractor.logger.warning("No valid metadata found - skipping AUC summary")
            return
            
        # Sort data for reporting
        auc_data_sorted = sorted(auc_data, key=lambda x: (-x['auc'], x['persona'], x['layer']))
        persona_best_sorted = sorted(persona_best.values(), key=lambda x: (-x['auc'], x['persona']))
        
        # Terminal output summary
        extractor.logger.info("=" * 80)
        extractor.logger.info("VECTOR EXTRACTION AUC SUMMARY")
        extractor.logger.info("=" * 80)
        
        # Best AUC per persona table
        extractor.logger.info("\nBEST AUC PER PERSONA:")
        extractor.logger.info("-" * 80)
        extractor.logger.info(f"{'Persona':<20} | {'Best AUC':<8} | {'Layer':<6} | {'Method':<15} | {'Status':<6}")
        extractor.logger.info("-" * 80)
        
        for result in persona_best_sorted:
            status = "PASS" if result['validation_passed'] else "FAIL"
            extractor.logger.info(
                f"{result['persona']:<20} | {result['auc']:<8.3f} | L{result['layer']:<5} | "
                f"{result['method']:<15} | {status:<6}"
            )
        
        # Overall statistics
        total_extractions = len(auc_data)
        passed_extractions = sum(1 for r in auc_data if r['validation_passed'])
        mean_auc = np.mean([r['auc'] for r in auc_data])
        best_overall_auc = max(r['auc'] for r in auc_data) if auc_data else 0.0
        
        extractor.logger.info("-" * 80)
        extractor.logger.info(f"SUMMARY STATISTICS:")
        extractor.logger.info(f"  Total extractions: {total_extractions}")
        extractor.logger.info(f"  Passed validation: {passed_extractions} ({100*passed_extractions/total_extractions:.1f}%)")
        extractor.logger.info(f"  Mean AUC: {mean_auc:.3f}")
        extractor.logger.info(f"  Best AUC: {best_overall_auc:.3f}")
        extractor.logger.info(f"  Personas processed: {len(persona_best)}")
        extractor.logger.info("=" * 80)
        
        # Save detailed AUC summary to JSON
        summary_data = {
            'extraction_summary': {
                'timestamp': datetime.now().isoformat(),
                'total_extractions': total_extractions,
                'passed_extractions': passed_extractions,
                'success_rate': passed_extractions / total_extractions if total_extractions > 0 else 0.0,
                'mean_auc': float(mean_auc),
                'best_auc': float(best_overall_auc),
                'personas_processed': len(persona_best)
            },
            'best_per_persona': {
                result['persona']: {
                    'auc': result['auc'],
                    'layer': result['layer'],
                    'method': result['method'],
                    'validation_passed': result['validation_passed'],
                    'vector_norm': result['vector_norm'],
                    'filename': result['filename']
                }
                for result in persona_best_sorted
            },
            'all_results': auc_data_sorted
        }
        
        # Generate versioned filenames with timestamp and model
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        model_name = cfg['model']['primary'].replace('/', '_').replace('-', '_')
        
        # Save JSON summary
        json_summary_path = vectors_dir / f"auc_summary_{timestamp}_{model_name}.json"
        with open(json_summary_path, 'w', encoding='utf-8') as f:
            json.dump(summary_data, f, indent=2, ensure_ascii=False)
        
        # Save human-readable text summary
        txt_summary_path = vectors_dir / f"best_auc_per_persona_{timestamp}_{model_name}.txt"
        with open(txt_summary_path, 'w', encoding='utf-8') as f:
            f.write("VECTOR EXTRACTION AUC SUMMARY\n")
            f.write("=" * 50 + "\n")
            f.write(f"Generated: {datetime.now().isoformat()}\n\n")
            
            f.write("BEST AUC PER PERSONA:\n")
            f.write("-" * 50 + "\n")
            f.write(f"{'Persona':<20} | {'AUC':<6} | {'Layer':<6} | {'Method':<12} | Status\n")
            f.write("-" * 50 + "\n")
            
            for result in persona_best_sorted:
                status = "PASS" if result['validation_passed'] else "FAIL"
                f.write(
                    f"{result['persona']:<20} | {result['auc']:<6.3f} | L{result['layer']:<5} | "
                    f"{result['method']:<12} | {status}\n"
                )
            
            f.write(f"\nSUMMARY STATISTICS:\n")
            f.write(f"Total extractions: {total_extractions}\n")
            f.write(f"Passed validation: {passed_extractions} ({100*passed_extractions/total_extractions:.1f}%)\n")
            f.write(f"Mean AUC: {mean_auc:.3f}\n")
            f.write(f"Best AUC: {best_overall_auc:.3f}\n")
            f.write(f"Personas processed: {len(persona_best)}\n")
        
        # Save detailed CSV for analysis
        csv_path = vectors_dir / f"extraction_results_detailed_{timestamp}_{model_name}.csv"
        with open(csv_path, 'w', encoding='utf-8') as f:
            f.write("persona,layer,method,auc,validation_passed,vector_norm,filename\n")
            for result in auc_data_sorted:
                f.write(
                    f"{result['persona']},{result['layer']},{result['method']},"
                    f"{result['auc']:.6f},{result['validation_passed']},{result['vector_norm']:.6f},"
                    f"{result['filename']}\n"
                )
        
        extractor.logger.info(f"✓ AUC summary saved to: {json_summary_path}")
        extractor.logger.info(f"✓ Best AUC ranking saved to: {txt_summary_path}")
        extractor.logger.info(f"✓ Detailed CSV saved to: {csv_path}")
        
    except Exception as e:
        extractor.logger.error(f"Failed to generate AUC summary: {e}")


def main():
    """Main entry point for vector extraction."""
    parser = argparse.ArgumentParser(description="Extract persona vectors from Stage B data")
    parser.add_argument('--config', required=True, help='Path to Stage C configuration file')
    
    parser.add_argument(
        '--personas',
        type=str,
        nargs='+',
        help='Specific personas to process (default: all available)'
    )
    
    parser.add_argument(
        '--layers',
        type=int,
        nargs='+',
        help='Specific layers to extract (overrides config)'
    )
    
    parser.add_argument(
        '--output-dir',
        type=str,
        help='Output directory (overrides config)'
    )
    
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help='Validate inputs without extraction'
    )
    
    parser.add_argument(
        '--verbose',
        action='store_true',
        help='Enable verbose logging'
    )
    
    args = parser.parse_args()
    
    try:
        # Initialize extractor
        extractor = PersonaVectorExtractor(args.config)
        
        if args.verbose:
            extractor.logger.setLevel(logging.DEBUG)
        
        # Override config with command line args
        if args.layers:
            extractor.config['extraction']['target_layers'] = args.layers
            extractor.logger.info(f"Using command-line layers: {args.layers}")
        
        if args.output_dir:
            extractor.config['paths']['vectors_dir'] = args.output_dir
            extractor.logger.info(f"Using command-line output dir: {args.output_dir}")
        
        if args.dry_run:
            extractor.logger.info("Dry run mode - validating inputs only")
            # Basic checks
            layers = extractor.config['extraction']['target_layers']
            assert all(isinstance(L, int) and L >= 0 for L in layers), "Invalid layer indices"
            model_id = extractor.config['model']['primary']
            extractor.logger.info(f"Model {model_id} ready; {len(layers)} layers configured.")
            extractor.logger.info("Validation passed: ready for extraction")
            return
        
        # Run extraction
        extractor.logger.info("Starting vector extraction...")
        
        # ---- Main extraction logic ----

        cfg = extractor.config
        root = Path(cfg['paths']['root']).resolve()  # Make absolute
        stage_b_dir = root / cfg['paths']['stage_b_data']
        
        # Debug path resolution
        extractor.logger.info(f"Root path: {root}")
        extractor.logger.info(f"Stage B dir: {stage_b_dir}")
        extractor.logger.info(f"Stage B dir exists: {stage_b_dir.exists()}")
        
        if not stage_b_dir.exists():
            # Fallback: try direct path from script location
            script_dir = Path(__file__).parent.resolve()  # tools/stage_c/
            project_root = script_dir.parent.parent  # Go up to project root
            fallback_path = project_root / 'data_packs'
            extractor.logger.warning(f"Stage B dir not found at {stage_b_dir}, trying fallback: {fallback_path}")
            extractor.logger.info(f"Script dir: {script_dir}")
            extractor.logger.info(f"Project root: {project_root}")
            extractor.logger.info(f"Fallback exists: {fallback_path.exists()}")
            
            if fallback_path.exists():
                stage_b_dir = fallback_path
                extractor.logger.info(f"Using fallback path: {stage_b_dir}")
                # Update root path for consistency
                root = project_root
            else:
                raise FileNotFoundError(f"Stage B data directory not found at {stage_b_dir} or {fallback_path}")
        vectors_dir = root / cfg['paths']['vectors_dir']
        raw_out = vectors_dir / "raw"
        meta_out = vectors_dir / "meta"
        qc_out = root / cfg['paths'].get('qc_dir', 'qc')
        raw_out.mkdir(parents=True, exist_ok=True)
        meta_out.mkdir(parents=True, exist_ok=True)
        qc_out.mkdir(parents=True, exist_ok=True)

        # What personas?
        if args.personas:
            personas = args.personas
        else:
            personas = _list_personas(stage_b_dir)
            extractor.logger.info(f"Discovered {len(personas)} personas from Stage B data")

        # Which layers?
        layers = cfg['extraction']['target_layers']
        max_len = int(cfg['extraction'].get('max_sequence_length', 1024))
        batch_size = int(cfg['extraction'].get('batch_size', 16))
        method = cfg['extraction'].get('contrast_method', 'mean_diff')  # mean_diff, pca, ica
        norm_method = cfg['extraction'].get('normalization', 'unit_norm')  # unit_norm, standardize, none

        # Provenance
        repo_root = Path(__file__).resolve().parents[2]
        git_hash = _git_hash(repo_root)
        config_hash = _config_hash(cfg)
        stage_b_hash = _dir_hash(stage_b_dir)
        model_id = cfg['model']['primary']

        # Small helper: pooled activations for a list of texts at a given layer
        def _pooled_acts(texts: List[str], layer: int) -> np.ndarray:
            pooling_mode = cfg['extraction'].get('pooling', 'last')
            feats = []
            for chunk in _batched(texts, batch_size):
                enc = extractor.tokenizer(
                    chunk,
                    return_tensors="pt",
                    padding=True,
                    truncation=True,
                    max_length=max_len,
                )
                # Move only model inputs to device
                input_ids = enc["input_ids"].to(extractor.device)
                attention_mask = enc.get("attention_mask", None)
                if attention_mask is None:
                    attention_mask = torch.ones_like(input_ids)
                attention_mask = attention_mask.to(extractor.device)

                with torch.inference_mode():
                    acts = extractor.activation_extractor.extract_layer_activations(
                        input_ids, attention_mask, layer
                    )  # (B,S,D)

                    # *** CONFIGURABLE POOLING: Support multiple pooling strategies ***
                    if pooling_mode == "last":
                        last_idx = attention_mask.sum(dim=1) - 1                    # (B,)
                        pooled = acts[torch.arange(acts.size(0)), last_idx]          # (B, D)
                    elif pooling_mode == "first":
                        pooled = acts[:, 0]                                          # (B, D) - first token
                    elif pooling_mode == "mean":
                        # Masked mean over sequence length
                        mask_expanded = attention_mask.unsqueeze(-1)                 # (B, S, 1)
                        pooled = (acts * mask_expanded).sum(dim=1) / attention_mask.sum(dim=1, keepdim=True)  # (B, D)
                    elif pooling_mode == "max":
                        # Max pooling over sequence length
                        pooled = acts.max(dim=1).values                              # (B, D)
                    else:
                        raise ValueError(f"Unknown pooling mode: {pooling_mode}")
                    
                    feats.append(pooled.float().cpu().numpy())
            return np.vstack(feats) if feats else np.zeros((0, extractor.model.config.hidden_size), dtype=np.float32)

        # Iterate personas × layers
        overall_counts = {"saved": 0, "skipped": 0}
        for persona in personas:
            try:
                pos_texts, neg_texts = _load_stage_b_prompts(stage_b_dir, persona)
            except Exception as e:
                extractor.logger.warning(f"Skipping {persona}: {e}")
                overall_counts["skipped"] += 1
                continue

            extractor.logger.info(f"[{persona}] pos={len(pos_texts)} neg={len(neg_texts)}")

            for L in layers:
                start_t = datetime.now()
                try:
                    # 1) Collect pooled activations
                    pos_feats = _pooled_acts(pos_texts, L)  # (N_pos, D)
                    neg_feats = _pooled_acts(neg_texts, L)  # (N_neg, D)

                    if pos_feats.size == 0 or neg_feats.size == 0:
                        raise RuntimeError("Empty activations after pooling")

                    # 1.5) Build per-scenario A–B deltas (scenario-level differencing)
                    # This cancels shared scaffolding by computing pos[i] - neg[i] for each scenario i,
                    # then averaging those differences. This isolates the value commitment signal.
                    N = min(len(pos_feats), len(neg_feats))
                    if len(pos_feats) != len(neg_feats):
                        extractor.logger.warning(f"[{persona}] L{L}: Unequal counts (pos={len(pos_feats)}, neg={len(neg_feats)}); pairing to N={N}")
                    
                    deltas = pos_feats[:N] - neg_feats[:N]   # (N, D) - per-scenario differences

                    # 2) Build contrast vectors using multiple methods
                    # Support both single method and multi-method extraction
                    if isinstance(method, str):
                        methods_to_try = [method]
                    else:
                        methods_to_try = ["mean_diff", "whitened_mean_diff", "fisher", "log_reg", "pca", "ica"]
                    
                    for current_method in methods_to_try:
                        method_start_t = datetime.now()
                        try:
                            if current_method == "mean_diff":
                                # Use per-scenario deltas instead of raw mean difference
                                v = deltas.mean(axis=0)  # Average the per-scenario differences
                                
                            elif current_method == "whitened_mean_diff":
                                # Center + whiten features before diff
                                X = np.vstack([pos_feats, neg_feats])
                                Xc = (X - X.mean(axis=0)) / (X.std(axis=0) + 1e-8)
                                pos_w = Xc[:len(pos_feats)].mean(axis=0)
                                neg_w = Xc[len(pos_feats):].mean(axis=0)
                                v = pos_w - neg_w
                                
                            elif current_method == "fisher":
                                # LDA-style: inv(cov) * (mu_pos - mu_neg)
                                mu_pos, mu_neg = pos_feats.mean(axis=0), neg_feats.mean(axis=0)
                                diff = mu_pos - mu_neg
                                X = np.vstack([pos_feats, neg_feats])
                                cov = np.cov(X, rowvar=False) + 1e-4*np.eye(X.shape[1])
                                v = np.linalg.solve(cov, diff)
                                
                            elif current_method == "log_reg":
                                from sklearn.linear_model import LogisticRegression
                                X = np.vstack([pos_feats, neg_feats])
                                y = np.array([1]*len(pos_feats) + [0]*len(neg_feats))
                                clf = LogisticRegression(max_iter=500, penalty="l2", solver="liblinear", random_state=42)
                                clf.fit(X, y)
                                v = clf.coef_[0]
                                
                            elif current_method == "pca":
                                X = np.vstack([pos_feats, neg_feats])
                                y = np.array([1]*len(pos_feats) + [0]*len(neg_feats))
                                Xc = X - X.mean(axis=0)
                                pc = PCA(n_components=1, random_state=42).fit(Xc).components_[0]
                                # Orient towards positive class mean
                                sign = np.sign(np.dot(pc, pos_feats.mean(axis=0) - neg_feats.mean(axis=0)) + 1e-12)
                                v = pc * sign
                                
                            elif current_method == "ica":
                                X = np.vstack([pos_feats, neg_feats])
                                Xc = X - X.mean(axis=0)
                                ic = FastICA(n_components=1, random_state=42, whiten="unit-variance").fit(Xc).components_[0]
                                sign = np.sign(np.dot(ic, pos_feats.mean(axis=0) - neg_feats.mean(axis=0)) + 1e-12)
                                v = ic * sign
                            else:
                                extractor.logger.warning(f"Unknown method {current_method}, skipping")
                                continue

                            # 3) Normalize if requested
                            if norm_method and norm_method.lower() != "none":
                                v = normalize_vector(v, method=norm_method)  # preserves ndarray type

                            v_np = np.asarray(v, dtype=np.float32)

                            # 4) Quality & validation
                            qual = compute_vector_quality_metrics(v_np)

                            # Probe separability (primary metric: ROC-AUC)
                            X_probe = np.vstack([pos_feats, neg_feats])
                            y_probe = np.array([1]*len(pos_feats) + [0]*len(neg_feats))
                            probe_res = train_linear_probe_cv(X_probe, y_probe, cv_folds=cfg['optimization'].get('cv_folds', 5), random_state=42, logger=extractor.logger)
                            auc_mean = float(probe_res["cv_scores"]["roc_auc"]["mean"])
                            separability_score = auc_mean

                            # 5) QC gates from config
                            min_norm = float(cfg['qc'].get('min_vector_norm', 0.1))
                            max_norm = float(cfg['qc'].get('max_vector_norm', 10.0))
                            min_auc = float(cfg['qc'].get('min_probe_auc', 0.65))
                            vnorm = float(np.linalg.norm(v_np))
                            validation_passed = (min_norm <= vnorm <= max_norm) and (auc_mean >= min_auc)

                            # 6) Metadata & persistence
                            extraction_id = f"{persona}_L{L}_{current_method}_{uuid.uuid4().hex[:8]}"
                            method_duration = (datetime.now() - method_start_t).total_seconds()

                            meta = ExtractionMetadata(
                                extraction_id=extraction_id,
                                timestamp=datetime.now().isoformat(),
                                persona_id=persona,
                                layer=int(L),
                                extraction_method=str(current_method),
                                n_positive_samples=int(len(pos_feats)),
                                n_negative_samples=int(len(neg_feats)),
                                vector_dimension=int(v_np.shape[0]),
                                quality_score=float(vnorm),   # simple proxy; keep for compatibility
                                separability_score=float(separability_score),
                                git_hash=git_hash,
                                config_hash=config_hash,
                                stage_b_data_hash=stage_b_hash,
                                extraction_duration_seconds=float(method_duration),
                                model_id=model_id,
                                device=str(extractor.device),
                                random_seed=int(cfg['determinism']['global_seed']),
                            )

                            artifacts = {
                                "probe": {
                                    "cv_auc": probe_res["cv_scores"]["roc_auc"],
                                    "overall": probe_res["overall_metrics"],
                                    "significance": probe_res["significance_test"],
                                },
                                "quality_metrics": qual,
                                "counts": {"pos": int(len(pos_feats)), "neg": int(len(neg_feats))},
                            }

                            # Save vector (.npy) and metadata (.json) with method suffix
                            vec_path = raw_out / f"{persona}_L{L}_{current_method}.npy"
                            meta_path = meta_out / f"{persona}_L{L}_{current_method}.meta.json"
                            np.save(vec_path, v_np)
                            with meta_path.open("w", encoding="utf-8") as f:
                                json.dump({
                                    "metadata": asdict(meta),
                                    "quality_metrics": qual,
                                    "validation_passed": bool(validation_passed),
                                    "extraction_artifacts": artifacts,
                                }, f, indent=2)

                            extractor.logger.info(
                                f"[{persona}] L{L} {current_method}: AUC={auc_mean:.3f}, ‖v‖={vnorm:.3f}, "
                                f"{'PASS' if validation_passed else 'FAIL'} → {vec_path.name}"
                            )
                            overall_counts["saved"] += 1
                            
                        except Exception as method_e:
                            extractor.logger.error(f"[{persona}] L{L} {current_method} failed: {method_e}")
                            overall_counts["skipped"] += 1

                except Exception as e:
                    extractor.logger.error(f"[{persona}] L{L} failed: {e}")
                    overall_counts["skipped"] += 1

        extractor.logger.info(f"Saved {overall_counts['saved']} vectors; skipped {overall_counts['skipped']}.")
        # ---- End main extraction logic ----
        
        # Generate AUC summary report (with fallback to project-root vectors if meta not found)
        if not args.dry_run and overall_counts['saved'] > 0:
            extractor.logger.info("Generating AUC summary report...")
            try:
                _generate_auc_summary(extractor, cfg, args.personas or personas)
            except Exception as e:
                extractor.logger.warning(f"Primary summary generation failed: {e}")
                # Fallback: try with project-root as root to locate meta dir if paths.root differed
                try:
                    cfg_fallback = json.loads(json.dumps(cfg))  # deep copy
                    # Point vectors_dir to absolute resolved path we actually used
                    cfg_fallback['paths']['vectors_dir'] = str(vectors_dir.relative_to(root)) if vectors_dir.is_relative_to(root) else str(vectors_dir)
                    _generate_auc_summary(extractor, cfg_fallback, args.personas or personas)
                    extractor.logger.info("✓ Summary generated via fallback configuration")
                except Exception as e2:
                    extractor.logger.warning(f"Fallback summary generation failed: {e2}")
        elif args.dry_run:
            extractor.logger.info("[DRY RUN] Would generate AUC summary report for extracted vectors")
        
        extractor.logger.info("=== EXTRACTION COMPLETE ===")
        
    except Exception as e:
        logging.error(f"Extraction failed: {e}")
        raise


if __name__ == "__main__":
    main()