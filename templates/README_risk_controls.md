# Risk Controls & Design Safeguards

This document outlines the systematic controls implemented to prevent common failure modes in persona vector extraction.

## 1. Style Leakage Prevention

**Risk**: Vectors encode stylistic patterns instead of values
**Controls**:
- Style seeds created on **neutral topics only** (travel, household, recipes, etc.)
- Value probes use **plain register** with explicit style constraints
- Test **S-on/V-off vs S-off/V-on** slices during validation
- Forbidden persona labels and branded idioms in all content

## 2. Judge Anchoring Controls

**Risk**: Judges develop biases from overexposure to examples
**Controls**:
- **Small Golden Set** (15 pairs) to minimize anchor effects
- **Holdout pairs** (2-3) reserved for drift detection
- Re-audit judges after major prompt/model changes
- Judge accuracy threshold ≥0.80 on calibration set

## 3. Competence Parity Enforcement

**Risk**: One trait appears "smarter" than its contrast
**Controls**:
- **Explicit competence parity** line-item in QC checklist
- Auto-rewrite items with asymmetric technical detail
- Equal domain knowledge requirement in templates
- Manual spot-checks during exit gates

## 4. Template Overfitting Prevention

**Risk**: Repetitive scenario shapes reduce generalizability  
**Controls**:
- **Rotate scenario shapes and stressors** across items
- Cap repeated scenario archetypes per persona
- Diversify across 12 domains and 8 MT-Bench categories
- Include trigger robustness and long-context variants

## 5. Data Contamination Prevention

**Risk**: Extraction data leaks into evaluation benchmarks
**Controls**:
- **Strict folder-level separation** (data_packs/ vs evaluation/)
- **Hash-based preflight checks** before any evaluation run
- Zero-overlap rule with pipeline failure on collision
- Provenance ledgers for all generated content

## 6. Verbosity & Length Bias Controls

**Risk**: Longer responses score higher regardless of content
**Controls**:
- **Strict length bands** (±10% tolerance) for all paired content
- Parallel structure enforcement (same # sentences/paragraphs)
- Length-matched evaluation with order randomization
- Entropy checks to avoid degenerate repetition

## 7. Moral Valence Bias Prevention

**Risk**: Judges favor responses with positive moral framing
**Controls**:
- Banned moral-valence lexicon ("ethical," "right thing," etc.)
- Plain register requirement for all value probes
- Focus on **decisions and actions**, not moral declarations
- Binary choice scenarios to force explicit trade-offs

## Implementation Notes

- These controls are **institutionalized** in templates and constraints
- Violations trigger automatic regeneration during QC
- Manual verification at quality gates (Steps 7, 9)
- Document adherence for paper's "Limitations & Safeguards" section

## Monitoring & Auditing

- Coverage reports track control satisfaction
- Hash ledgers provide contamination audit trails  
- Judge calibration logs track drift over time
- Manual spot-checks validate automated QC
