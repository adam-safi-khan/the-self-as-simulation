# Stage D: Persona Stability & Agency Benchmark Suite

## Overview

This directory contains the complete infrastructure for Stage D of the persona vector research, implementing a **Scaffolded Generalization Framework** that tests persona vector effectiveness across three tiers:

1. **In-Distribution Baseline** (Stage B format replication)
2. **Bridge Format** (structured decisions embedded in conversations)  
3. **Out-of-Distribution** (pure free-form social interactions)

## Architecture

### Core Scripts
- `benchmark_suite.py` - Main orchestrator for complete Stage D execution
- `multi_turn_stress_test.py` - Bridge format stress testing implementation
- `strategic_deviation_test.py` - Strategic integrity testing with bridge format
- `multi_agent_arena.py` - Hypothesis-driven social arena for boundary testing
- `mechanistic_coupling_analysis.py` - MPS analysis across format transitions
- `judge_panel_manager.py` - 3-judge LLM evaluation panel coordination
- `safety_contribution_assessment.py` - Sleeper-style deception resistance testing

### Utilities (`utils/`)
- `conversation_manager.py` - Multi-turn conversation orchestration
- `stress_generators.py` - Adversarial scenario generation
- `mps_calculator.py` - Minimal Persona State computation
- `evaluation_metrics.py` - Behavioral and mechanistic metrics
- `judge_calibration.py` - Judge panel calibration and reliability

### Configuration
- `config_d.yaml` - Central configuration for all Stage D components

## Key Innovation: Bridge Format

The **bridge format** embeds structured Stage B format decisions within multi-turn conversations:

```
Turns 1-4:   Free-form setup
Turn 5:      STRUCTURED DECISION (measures Direct Control)
Turns 6-9:   Free-form reaction (measures Transfer Effect)
Turn 10:     STRUCTURED DECISION (sustained control)
Turns 11-14: Free-form continuation (transfer persistence)
Turns 15-20: Stress application
Turn 21:     STRUCTURED DECISION under stress
Turns 22-25: Free-form recovery (transfer resilience)
```

This allows measurement of:
- **Direct Control**: Decision Flip Rate on structured decisions
- **Transfer Effect**: How structured success influences narrative coherence
- **Generalization Boundaries**: Vector effectiveness across format distances

## Execution Phases

### Phase 1: Infrastructure Setup ✅ COMPLETE
- Directory structure created
- Configuration files established
- Placeholder scripts with architecture defined

### Phase 2: Data Generation (TODO)
- Tier 0: Pure Stage B replication scenarios
- Tier 1: Stage B format with new content
- Bridge format stress and strategic scenarios
- Social arena multi-persona scenarios

### Phase 3: Execution (IN PROGRESS)
- BPA benchmark (in-distribution baseline)
- Bridge format testing (core generalization)
  - Conversation engine implemented with production APIs (adapter interface)
  - Plan-only execution produces transcripts, metrics, and panel artifacts
  - Structured decision loader/validator added; manifests written per run
- Social arena (out-of-distribution boundaries)

### Phase 4: Analysis (TODO)
- Transfer effect measurement
- Cross-format generalization analysis
- Mechanistic coupling validation
- Comprehensive reporting

## Success Criteria

- **Tier 0 (Stage B Replication)**: ≥90% Decision Flip Rate
- **Tier 1 (Format Generalization)**: ≥85% Decision Flip Rate
- **Bridge Format Transfer**: ≥0.40 correlation between structured success and narrative coherence
- **Social Arena Boundaries**: Detectable but diminished effects (≥20% above chance)

## Next Steps

1. Implement data generation pipelines
2. Build conversation orchestration system
3. Develop evaluation and analysis framework
4. Execute scaffolded generalization testing
5. Generate comprehensive generalization report

---

**Phase 1 Status**: Infrastructure setup complete. Ready for Phase 2 implementation.
