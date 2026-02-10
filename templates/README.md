# Templates & Generation Rules (Step 5)

This folder contains the complete rulebook for AI-assisted data generation in Step 6.

## Core Files

### Generation Templates
- **`style_seed_template.txt`** - Template for generating style-only content (80-140 words)
- **`value_probe_template.txt`** - Template for generating matched value-laden responses (150-200 words each)

### Control Files  
- **`constraints.yaml`** - Authoritative quotas, ratios, domains, and QC thresholds (v0.1)
- **`banned_lexicon_common.txt`** - Forbidden terms across all personas

### Documentation
- **`README_domains.md`** - Complete domain taxonomy (style vs value domains)
- **`README_file_formats.md`** - File naming conventions and metadata schema
- **`README_risk_controls.md`** - Systematic safeguards against failure modes

## Usage in Step 6

1. **AI reads** `constraints.yaml` for generation targets and QC rules
2. **AI uses** template files to generate style seeds and value probes  
3. **AI applies** banned lexicon and persona-specific blocks
4. **AI follows** file format specifications exactly
5. **AI validates** against risk controls before accepting content

## Key Principles

- **Style seeds**: Neutral topics only, no values
- **Value probes**: Plain register, explicit decisions, parallel structure
- **Quality control**: Length parity, competence balance, quota satisfaction
- **Anti-leak**: Hash all content, zero overlap with evaluation data

## Quality Gates

- All templates validated and ready ✅
- Constraints specify measurable criteria ✅  
- Risk controls documented and enforceable ✅
- File formats deterministic and parseable ✅

## Next Phase

With Step 5 complete, proceed to **Step 6: AI-Assisted Generation** using these templates and rules.
