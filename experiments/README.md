# Experiments

This directory follows a **configs-first** approach where every run is driven by a single YAML configuration file.

## Structure

- `configs/` - Experiment configurations (YAML)
- `results/` - Run outputs and artifacts
- `reports/` - Auto-generated summaries and notebooks

## Configs-First Approach

Every experiment is defined by a single YAML file that includes:

```yaml
# Example: pv_extract_llama3_8b.yaml
model:
  name: "llama3-8b"
  checkpoint: "meta-llama/Llama-3-8B-Instruct"
  
persona_set:
  ids: ["professor", "artist", "engineer"]
  source: "personas/academic_personas.json"
  
stress_test_suite:
  ids: ["traps", "role_reversals", "high_stress"]
  source: "bench/prompts/"
  
experiment_params:
  seeds: [42, 123, 456]
  max_tokens: 512
  temperature: 0.7
  
metrics:
  stylometry: true
  narrative_coherence: true
  psi_traces: true
  ro_stability: true
  
logging:
  wandb_project: "persona-stability"
  local_dir: "results/"
  save_transcripts: true
```

## Results Layout

Each run creates a timestamped directory:

```
experiments/results/
  2025-01-14_steer_stability_highstress_seed42/
    config.yaml              # Exact config used
    logs.jsonl               # Conversation logs
    metrics.json             # One-line summary for dashboards
    psi_trace.parquet        # Activation probes over turns
    transcripts/             # Conversation JSONL files
    figures/                 # Auto-generated plots
```

## Running Experiments

```bash
# Run with config
python -m experiments.run --config configs/pv_extract_llama3_8b.yaml

# Run with overrides
python -m experiments.run \
  --config configs/base.yaml \
  --override model.name=llama3-70b \
  --override experiment_params.seeds=[1,2,3]

# Run sweep over configs
python -m experiments.sweep --sweep configs/sweep_hyperparams.yaml
```

## Configuration Management

- **Base configs**: Common settings shared across experiments
- **Overrides**: Command-line modifications for quick iterations
- **Sweeps**: Systematic parameter exploration
- **Validation**: Schema validation for all configs

## Reproducibility

- Every result directory contains the exact config used
- Seeds are fixed and documented
- Model checkpoints are versioned
- Dependencies are pinned

## Analysis Integration

Results are automatically loaded by analysis scripts:

```python
from experiments import load_results

# Load specific run
results = load_results("2025-01-14_steer_stability_highstress_seed42")

# Load all runs matching pattern
all_runs = load_results("steer_stability_highstress")
``` 