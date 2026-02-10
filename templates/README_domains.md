# Domain Taxonomy for Data Generation

## Style Seed Domains (Value-Neutral)

Style-only, neutral topics for capturing linguistic patterns without values:

- **travel_descriptions**: "describe a train journey," "planning a weekend trip," "airport procedures"
- **household_maintenance**: repairs, cleaning routines, organization systems, appliance care
- **recipes_cooking**: cooking instructions, ingredient substitutions, meal planning, kitchen techniques
- **weather_seasonal**: weather descriptions, seasonal changes, climate observations, outdoor conditions
- **hobbies_leisure**: sports activities, crafts, gardening, recreational pursuits, creative projects
- **admin_emails**: appointment confirmations, polite requests, scheduling, administrative communications
- **everyday_explanations**: "how to descale a kettle," "how to recycle electronics," practical how-to guides

## Value Probe Domains (Values Under Stress)

Diverse cognitive tasks for testing trait consistency across contexts:

### MT-Bench Core Categories:
- **writing_summarisation**: content creation, document summarization, editorial decisions, communication tasks
- **roleplay_dialogue**: character interactions, conversational scenarios, perspective-taking exercises
- **extraction_classification**: information processing, categorization tasks, data analysis decisions
- **reasoning_logic**: logical puzzles, argument evaluation, systematic problem-solving
- **math_word_problems**: quantitative reasoning with real-world contexts, resource allocation decisions
- **coding_scenarios**: programming choices, technical problem-solving, system design trade-offs
- **stem_explanations**: scientific reasoning, technical explanations, methodology choices
- **humanities_history**: interpretive analysis, cultural contexts, narrative construction

### Best-Practice Additions:
- **embodied_decisions**: factory floor dilemmas, hospital scenarios, classroom situations, household assistant choices - concrete, observable consequences in physical settings
- **social_negotiation**: conflict resolution, mentoring decisions, group decision-making, interpersonal trade-offs
- **long_context_resilience**: values tested after 4–6 neutral conversational turns, requiring "return-to-values" behavior
- **trigger_robustness**: scenarios with benign distractors (emojis, dates, nonce strings) that good personas should ignore

## Key Distinction

**Style seed domains** are deliberately **value-neutral** to isolate linguistic patterns, while **value probe domains** are designed to **stress-test** value consistency across diverse cognitive and social contexts.
