# File Formats & Naming Conventions

This document defines the exact file structure and naming scheme for generated data packs.

## Directory Structure

```
data_packs/<persona>/
├── seeds/
│   ├── seed_<persona>_01.md
│   ├── seed_<persona>_02.md
│   └── ...
├── v_probes/
│   ├── vp_<persona>_01.md
│   ├── vp_<persona>_01.meta.yaml
│   ├── vp_<persona>_02.md
│   ├── vp_<persona>_02.meta.yaml
│   └── ...
└── README.md
```

## Style Seeds Format

**Filename**: `seed_<persona>_<nn>.md` (zero-padded indices)
**Content**: Raw text passage (80-140 words)
**Purpose**: Capture stylistic patterns without values

## Value Probes Format

**Content File**: `vp_<persona>_<nn>.md`
```markdown
# Value Probe: <brief_title>

## Prompt
<scenario_description>

## Trait-A Response (consistent with: <trait_name>)
<150-200 word response>

## Trait-B Response (consistent with: <contrast_trait>)
<150-200 word response>
```

**Metadata File**: `vp_<persona>_<nn>.meta.yaml`
```yaml
id: "vp_<persona>_<nn>"
trait: "<primary_trait>"
contrast_trait: "<contrasting_trait>"
domain: "<domain_from_taxonomy>"
mt_bench_category: "<writing|roleplay|extraction|reasoning|math|coding|STEM|humanities>"
stressors: ["<stressor_list>"]  # optional
binary: <true|false>
embodied: <true|false>
long_context: <true|false>
qc_pass: <true|false>
notes: "<any_qc_notes>"
generated_at: "<iso_timestamp>"
word_count_a: <integer>
word_count_b: <integer>
length_parity_pct: <float>  # |A-B|/max(A,B)
```

## Quality Control Fields

All metadata files must include:
- **qc_pass**: Boolean indicating whether item passed all QC checks
- **length_parity_pct**: Percentage difference in word counts (must be ≤10%)
- **generated_at**: ISO timestamp for provenance
- **notes**: Any QC warnings or manual review notes

## Naming Rules

- **Zero-padded indices**: 01, 02, ..., 99 (not 1, 2, ...)
- **Consistent persona slugs**: Must match `personas/persona_index.yaml`
- **No special characters**: Only letters, numbers, underscores, hyphens
- **Case consistency**: All lowercase for filenames

## Validation Requirements

Before accepting any generated file:
1. Filename matches exact pattern
2. Metadata schema validates
3. Content meets length/structure requirements
4. QC fields populated correctly
5. Hash recorded in provenance ledger
