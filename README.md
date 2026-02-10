# The Self as Simulation: Persona Vectors and the Minimal Persona State

**Status:** Research complete, paper in preparation  
**Completion Date:** September 2025  
**Git Evidence:** Commits `a517229` (Sept 24, 2025), `6709085` (Sept 25, 2025)

---

## Overview

This repository contains the code, data, and extracted vectors for research on **mechanistic persona control** in large language models. We demonstrate that abstract ethical commitments and personality traits—not just stylistic features—are linearly encoded in LLM activations and can be extracted, validated, and used for behavioral steering.

### Key Findings

- **28 persona vectors** extracted spanning Big Five personality dimensions, normative ethical frameworks (deontology, utilitarianism, virtue ethics), and epistemic orientations
- **Near-perfect linear separability**: Peak AUC of 0.995 (conscientiousness), with 75% of personas exceeding the 0.65 threshold
- **Cross-model transfer**: Vectors extracted from Llama-3.1-8B transfer to Qwen-7B (64.2%) and Mistral-7B (69.4%) with 80.8% directional consistency
- **Robust to sensitivity analysis**: Cluster-prune analysis confirms high AUCs are not artifacts of duplicate scenarios

### Subsequent Validation

Since completing this work in September 2025, eight independent papers published between October 2025 and February 2026 have corroborated different aspects of our findings:

- **TraitBASIS** (He et al., Oct 2025): Validated mean-difference extraction for personality traits
- **Consistently Simulating** (Abdulhai et al., Nov 2025): Confirmed activation steering improves persona consistency
- **TraitCircuits** (ICLR 2026): Provided mechanistic interpretability of personality encoding
- **Stable Personas** (Gonnermann-Müller et al., Jan 2026): Independently discovered minimal/narrative self dissociation
- **Universal Refusal Circuits** (Cristofano, Jan 2026): Confirmed cross-model transfer of steering vectors
- **VALUEFLOW** (Kim et al., Feb 2026): Extended value vector research, confirming values are steerable

---

## Repository Structure

```
├── PAPER_DRAFT.md          # Current paper draft (abstract + methodology)
├── tools/                  # Extraction and analysis code
├── vectors/                # Extracted persona vectors (.npy) and metadata
├── personas/               # 28 persona specifications (YAML)
├── traits/                 # Trait pole definitions
├── data_packs/             # Value probes used for extraction
├── parameters/             # Train/dev/test splits
├── qc/                     # Quality control results
├── golden_set/             # Human-calibrated judge validation set
├── analysis_results/       # Figures and analysis outputs
├── experiments/            # Experimental results
└── templates/              # Probe generation templates
```

---

## Quick Start

### Requirements

```bash
pip install torch transformers numpy scikit-learn tqdm
```

### Load a Persona Vector

```python
import numpy as np
import torch

# Load conscientiousness vector (best layer: L15, AUC: 0.995)
vec = np.load("vectors/raw/conscientiousness_L15_mean_diff.npy")
persona_vector = torch.from_numpy(vec).float()

print(f"Vector shape: {persona_vector.shape}")  # [4096]
print(f"Vector norm: {persona_vector.norm():.4f}")
```

### Apply Activation Steering

```python
from tools.stage_c.utils.activation_utils import ActivationSteeringHook

# Create steering hook
hook = ActivationSteeringHook(
    persona_vector=persona_vector,
    alpha=1.0,  # Steering strength
    target_layer=15,
)

# Use with model.generate() via the extractor context manager
# See tools/phase2_steering_runner.py for full example
```

---

## Key Results

### Extraction Quality (Llama-3.1-8B-Instruct)

| Persona | AUC | Best Layer |
|---------|-----|------------|
| conscientiousness | 0.995 | L15 |
| spontaneity | 0.984 | L15 |
| cooperative | 0.949 | L15 |
| non_anthropocentric_ethics | 0.936 | L15 |
| status_orientation | 0.924 | L17 |
| formality | 0.918 | L15 |
| deontology | 0.907 | L24 |
| act_utilitarianism | 0.901 | L15 |

*Full results for all 28 personas in `vectors/best_auc_per_persona_*.txt`*

### Cross-Model Transfer

| Target Model | Transfer Rate | Directional Consistency |
|--------------|---------------|------------------------|
| Qwen-7B-Instruct | 64.2% | 80.0% |
| Mistral-7B-Instruct | 69.4% | 81.5% |

---

## Citation

```bibtex
@misc{self-as-simulation-2025,
  title={The Self as Simulation: Persona Vectors and the Minimal Persona State in Large Language Models},
  author={[Author]},
  year={2025},
  note={Completed September 2025. Preprint in preparation.}
}
```

---

## License

MIT License. See LICENSE file for details.

---

## Contact

For questions about the research or collaboration inquiries, please open an issue.
