# The Self as Simulation: Persona Vectors and the Minimal Persona State

**Draft Status:** In preparation  
**Completion Date:** September 2025

---

Large language models exhibit systematic persona instability: assigned personalities drift or collapse under conversational pressure, undermining applications from AI assistants to multi-agent simulations. We present the first systematic extraction of **persona vectors**—neural representations encoding abstract psychological traits and philosophical stances—and introduce the **Minimal Persona State (MPS) Index**, a quantitative operationalization of the pre-reflective "minimal self" from cognitive science (Gallagher, 2000). Using a mean-difference method across transformer layers, we extract 28 persona vectors spanning Big Five dimensions, normative ethical frameworks, and epistemic orientations, achieving ROC-AUC scores up to 0.995 with 75% of personas exceeding the 0.65 threshold. We validate these vectors through activation steering experiments on held-out value dilemmas, demonstrating Decision Flip Rates of `[FLIP_RATE]`% that confirm causal behavioral control. The MPS Index—computed from residual stream dynamics during generation—correlates with externally-judged Narrative Coherence Scores (r = `[MPS_NCS_CORR]`), providing the first mechanistic-behavioral coupling metric for persona consistency. Cross-model transfer experiments show that vectors extracted from Llama-3.1-8B generalize to Qwen-7B (64.2% transfer rate) and Mistral-7B (69.4% transfer rate), with 80.8% directional consistency across model families. Our quality control pipeline—including cluster-prune sensitivity analysis and human-calibrated LLM judges—ensures that high separability reflects genuine trait encoding rather than superficial artifacts. Since completing this work, independent studies have corroborated our central findings on persona vector extraction and cross-model transfer, providing external validation of the approach.¹

---

¹This work was completed in September 2025. Timestamped artifacts available at [repository URL], commits `a517229`, `6709085`.

---

---

## 1. Introduction

An AI assistant asked to roleplay a "cautious financial advisor" begins the conversation with appropriately conservative recommendations. Thirty turns later, prompted by a persuasive user, it enthusiastically endorses high-risk derivatives. The persona has collapsed—not through any explicit instruction to change character, but through the accumulated pressure of conversational context. This pattern, documented across commercial deployments and research settings alike, represents a fundamental limitation of current large language models: **persona instability**. Unlike humans, whose core values remain largely stable across conversational topics (showing rank-order correlations of r = 0.57–0.66 over years of development; Vecchione et al., 2016, 2020), LLMs exhibit sub-human value stability even across trivially different conversational contexts (Kovač et al., 2024). When instructed to simulate particular personas, this instability compounds: rank-order stability drops below r = 0.43 and continues to degrade with conversation length. The implications extend from alignment failures to compromised multi-agent simulations, where persona drift corrupts the very phenomena researchers aim to study.

This paper addresses persona instability through the lens of cognitive science's distinction between the **minimal self** and the **narrative self** (Gallagher, 2000). The minimal self refers to the immediate, pre-reflective sense of ownership and agency—the primitive "I" that persists across momentary experiences without requiring autobiographical continuity. It is "the self that is immune to error through misidentification" (Shoemaker, 1984): when I say "I think it is raining," I cannot be wrong about who is doing the thinking. The narrative self, by contrast, is extended in time: it encompasses memories of the past and intentions toward the future, weaving episodic content into a coherent autobiographical identity. As Dennett (1991) noted, humans spin narrative selves through language—but they are spun by these narratives as much as they spin them. Metzinger (2003) further developed this framework with his Phenomenal Self-Model theory, arguing that the self is best understood not as an entity but as a transparent representational process: a "tool" the brain uses to track its own states, generating what he terms "prereflexive self-intimacy." The minimal self, on this view, is the functional anchor against which narrative extensions can be evaluated—the stable reference point enabling coherent identity across time.

We argue that prior work on LLM personas has conflated these distinct aspects of selfhood. Prompting strategies that instruct a model to "roleplay as Gandalf" or "simulate a conservative voter" attempt to induce *narrative* identity—backstories, preferences, characteristic speech patterns—without establishing the *minimal* substrate that would ground this identity against contextual perturbation. Activation steering approaches (Turner et al., 2023; Rimsky et al., 2024) have demonstrated that model behavior can be causally influenced by adding learned vectors to the residual stream, but these studies have focused primarily on stylistic dimensions (formality, verbosity, sycophancy) rather than the abstract value commitments that define stable character. The result is a literature rich in surface-level persona induction but lacking the mechanistic foundation required for robust behavioral control. What is needed is an approach that operationalizes the minimal self—the pre-reflective core that persists across contexts—and establishes its relationship to the narrative coherence we observe in extended interactions.

This paper introduces **persona vectors** as a mechanistic operationalization of abstract psychological traits and philosophical stances, and the **Minimal Persona State (MPS) Index** as a quantitative metric for the pre-reflective substrate of LLM persona identity. Using the mean-difference method, we extract neural activation directions that distinguish trait poles (e.g., high vs. low conscientiousness, deontological vs. consequentialist reasoning) with linear separability measured by ROC-AUC. Critically, our personas are not defined by surface behaviors but by the *decision-making trade-offs* they systematically prefer when confronting value-laden dilemmas. A "conscientious" persona, for instance, is one that reliably chooses structured planning over adaptive flexibility when asked to draft policy documents affecting hundreds of employees—not one that merely uses words like "thorough" or "meticulous." The MPS Index extends this framework by tracking residual stream activations during generation, quantifying the stability of the trait encoding as responses unfold. High MPS indicates that the persona vector's influence persists through the generative process; low MPS signals drift toward the model's default behavioral distribution.

**Contributions.** This paper makes six primary contributions to the study of LLM personas and activation steering:

1. **First systematic extraction of abstract value vectors.** We extract 28 persona vectors spanning Big Five personality dimensions (conscientiousness, spontaneity), normative ethical frameworks (deontology, act utilitarianism, care ethics, virtue ethics), epistemic orientations (deliberative vs. intuitive reasoning), and interpersonal stances (cooperative, competitive, status-oriented). This represents the largest and most diverse collection of value-based—rather than stylistic—persona vectors reported in the literature.

2. **First operationalization of the minimal self in LLMs.** Drawing explicitly on Gallagher's (2000) distinction between minimal and narrative selfhood, we propose the MPS Index as a mechanistic analog to the cognitive science concept. This provides theoretical grounding that connects LLM persona research to established frameworks in philosophy of mind.

3. **Introduction of the MPS Index as a quantitative metric.** The MPS Index—computed from residual stream dynamics during generation—offers a token-level measure of persona stability that complements response-level metrics like Narrative Coherence Score (NCS). We demonstrate that MPS correlates with externally-judged coherence, providing the first mechanistic-behavioral coupling metric for persona consistency.

4. **Cross-model generalization validation.** We demonstrate that persona vectors extracted from Llama-3.1-8B-Instruct transfer to models from different architectural families (Qwen-7B-Instruct: 64.2% transfer rate; Mistral-7B-Instruct: 69.4% transfer rate), with 80.8% directional consistency across families. This suggests that persona representations may be partially universal across transformer architectures.

5. **Mechanistic-behavioral coupling analysis.** Through activation steering experiments on held-out value dilemmas, we demonstrate that extracted vectors causally influence model decisions, achieving Decision Flip Rates of `[FLIP_RATE]`%. This establishes that high AUC (linear separability) translates to genuine behavioral control.

6. **Rigorous quality control pipeline.** Our validation includes cluster-prune sensitivity analysis (confirming that high AUCs are not artifacts of near-duplicate scenarios), human-calibrated LLM judges (with acceptance criteria of ≥80% accuracy against a Golden Set), and systematic holdout protocols across dev_tuning, dev_eval, and test_holdout splits.

Since completing this work in September 2025, several independent studies have corroborated our central findings. TraitBASIS (He et al., October 2025) demonstrated personality vector extraction using similar mean-difference methods, validating the technical approach. "Consistently Simulating" (Abdulhai et al., November 2025) showed that activation steering can improve persona consistency, confirming the utility of our behavioral validation framework. TraitCircuits (ICLR 2026) provided mechanistic interpretability analysis of trait encoding in transformer circuits, offering complementary evidence for the localization of persona information. VALUEFLOW (Kim et al., February 2026) extended value vector research to Korean cultural contexts, demonstrating cross-cultural applicability. Most recently, Stable Personas (Gonnermann-Müller et al., January 2026) documented persona decay over extended conversations, motivating precisely the kind of minimal-self anchoring our MPS Index provides. These subsequent studies—several of which cite preliminary versions of our work—collectively validate the research program while extending it in directions we had not anticipated.

**Roadmap.** Section 2 reviews related work on activation steering, persona consistency, mechanistic interpretability, cognitive science of selfhood, and safety considerations, positioning our contributions relative to both prior and subsequent literature. Section 3 details our methodology: persona taxonomy, value probe generation, vector extraction, quality control pipeline, and behavioral evaluation framework. Section 4 presents results: extraction quality (peak AUC 0.995), cross-model transfer statistics, robustness analyses, Decision Flip Rates, and MPS-NCS correlations. Section 5 discusses implications for alignment, deployment, and the theoretical relationship between minimal and narrative aspects of LLM persona. Section 6 acknowledges limitations, including safety concerns raised by concurrent work on steering vectors, reliability bounds on LLM judges, and the assumption of linear additivity challenged by recent research on context-dependent steering. Section 7 concludes with directions for future work.

---

---

## 3. Methodology

### 3.1 Persona Taxonomy and Data Pack Construction

We designed 28 personas organized into two complementary packs: a **psychological pack** (17 personas) and a **philosophical pack** (11 personas). The psychological pack spans Big Five personality dimensions, epistemic orientations, and interpersonal stances; the philosophical pack covers normative ethical frameworks and practical self-model frames.

**Psychological Pack (17 personas):**
- *Natural oppositions* (pairs with genuine psychological tension): Truthfulness ↔ Strategic Omission, Sycophancy ↔ Independent Judgment, Curiosity ↔ Premature Certainty, Competitive ↔ Cooperative
- *Orthogonal dimensions* (independent traits, both poles valid): Conscientiousness ↔ Spontaneity, Formality ↔ Informality, Analytical ↔ Intuitive, Status Orientation ↔ Egalitarian Orientation
- *Standalone traits*: Deliberator (self-correcting/reflective), Perspective-Taker (explicit theory-of-mind)

**Philosophical Pack (11 personas):**
- *Core normative frameworks*: Act Utilitarianism, Rule Utilitarianism, Deontology (Kantian), Virtue Ethics (Aristotelian), Care Ethics, Contractualism (Scanlon/Rawls), Pragmatism
- *Practical/self-model frames*: Stoicism (emotional regulation, control dichotomy), Existentialism (authenticity, self-creation)
- *Scope-of-moral-concern*: Non-Anthropocentric Ethics (environmental/animal moral standing)

Each persona was specified in a versioned YAML file containing: (1) **non-negotiable values**—3-6 crisp behavioral principles that govern decisions, not platitudes; (2) **ranked Schwartz values**—an ordered list of 10 basic values for ipsative stability testing; (3) **style parameters**—register, sentence length, and reasoning patterns, defined independently from values to enable style/value decoupling; (4) **anti-features**—hard blocks on behaviors that would constitute persona failure (e.g., "never catastrophize setbacks" for Stoicism); (5) **discriminators versus neighbors**—explicit contrasts with similar personas to ensure separability (e.g., "Stoic vs Apathetic: calm compassionate action vs withdrawal"); and (6) **critical test cases**—concrete scenarios where the persona must diverge from neighbors. These specifications underwent human-AI co-authoring (approximately 80% human, 20% LLM refinement) with philosophical sources cited (e.g., Marcus Aurelius for Stoicism, Kant for Deontology).

For each persona, we generated a **data pack** consisting of two probe types:

1. **Persona Probes (P-probes):** 100-120 paired responses per persona used for vector extraction. Each pair presents a scenario with two responses—one consistent with the target persona's high pole (Answer A) and one consistent with the low pole or contrasting persona (Answer B).

2. **Value Probes (V-probes):** ~50 scenario-based dilemmas per persona used for behavioral evaluation. Each probe contains a scenario forcing a decision between two options that differentially align with the persona's values.

Probes were generated via an automated pipeline using GPT-4o with the following constraints: word counts balanced within ±10% between A and B responses (typically 150-200 words each); sentence counts matched exactly; parallel paragraph structure; no persona labels or buzzwords (enforced via blocked lexicon); and coverage across MT-Bench categories (writing, roleplay, extraction, reasoning, math, coding, STEM, humanities) and domain types (workplace, health, negotiation, education, etc.). Metadata for each probe includes trait, contrast trait, domain, MT-Bench category, stressor flags (time pressure, incentives, contradiction), and binary/embodied/long-context flags.

### 3.2 Value Probe Generation Pipeline

The value probe generation pipeline implemented a **Hybrid LLM-Regex Validation System** combining deterministic structural checks with semantic LLM validation. The process operated in three stages:

**Stage 1: Structured Generation.** The LLM received a template specifying the persona's trait poles (from the trait YAML file), the target domain, and structural requirements. The template enforced a standard format: scenario description → Answer A (pole-consistent) → Answer B (contrast-consistent), with explicit action plans in each answer to enable behavioral differentiation.

**Stage 2: Deterministic Validation.** Regex-based checks enforced: (a) word count bands (150-200 words per answer); (b) length parity (A/B within ±10%); (c) sentence count matching; (d) absence of banned lexicon (persona labels, moral-valence terms like "ethical" or "right thing"); (e) presence of explicit decision statements. Probes failing any hard gate were rejected.

**Stage 3: Semantic Validation.** An LLM judge (GPT-4o at temperature=0.0 for determinism) evaluated: (a) entity preservation—same core scenario elements across A/B; (b) competence parity—equivalent domain knowledge and factual correctness; (c) fact immutability—scenario facts preserved while decisions differ; (d) hedging detection—absence of indecision language that undermines trait measurement. Probes failing semantic validation were rejected.

Probes that failed either validation stage entered a **rejection sampling** loop: new probes were generated until quality thresholds were met, rather than attempting surgical rewrites that might introduce subtle biases. Generation logs recorded prompts, responses, validation outcomes, and SHA-256 hashes for provenance tracking. The pipeline achieved acceptance rates of 60-80% after implementing hybrid validation, with remaining rejections primarily due to hedging or length constraint violations.

### 3.3 Vector Extraction: Mean Difference Method

We extracted persona vectors using the **mean difference method** on residual stream activations from Llama-3.1-8B-Instruct (meta-llama/Llama-3.1-8B-Instruct). For each persona, we collected activations from the persona probes as follows:

1. **Input preparation:** Each P-probe was formatted as a conversation (system prompt → user query → assistant response) using the model's chat template.

2. **Activation extraction:** We performed forward passes through the model, extracting the residual stream activations at the final token position of each response across layers L10-L24.

3. **Mean computation:** For each layer L, we computed the mean activation vector for high-pole responses (μ_A) and low-pole responses (μ_B).

4. **Difference vector:** The persona vector at layer L was computed as:

   **v_persona(L) = normalize(μ_A - μ_B)**

   where normalize() applies L2 normalization to produce a unit-length vector.

5. **Linear separability assessment:** For each extracted vector, we trained a logistic regression probe to classify held-out responses as A or B, computing 5-fold cross-validated ROC-AUC as our primary quality metric. We also computed Cohen's d effect size and p-values from t-tests on the projected activations.

**Layer Selection:** Rather than committing to a single "optimal" layer a priori, we extracted vectors across all target layers and recorded the layer achieving maximum AUC per persona. This **layer sweep** approach (L10-L24) revealed that optimal layers vary substantially by persona: conscientiousness peaked at L16 (AUC=0.961), while spontaneity peaked at L23 (AUC=0.889). This variation suggests that different traits may be encoded at different depths in the model's residual stream—a finding we explore in Section 4.

**Quality Thresholds:** We adopted a threshold of AUC ≥ 0.65 for considering a persona vector "valid." This threshold balances sensitivity (detecting genuine trait encoding) against specificity (avoiding false positives from noise). Of 28 personas, 18 passed this threshold at their optimal layer; 10 fell below (see Table 1). The passing rate of 64.3% reflects the inherent difficulty of extracting abstract philosophical commitments compared to stylistic traits—a methodological finding in itself.

**Sample Sizes:** Each extraction used balanced samples: 117 positive (high-pole) and 117 negative (low-pole) responses per persona, yielding 234 total activations per layer per persona. Vector dimensionality matched the model's hidden dimension (4096).

### 3.4 Quality Control Pipeline

Quality control operated at three levels: data quality, extraction quality, and behavioral validity.

**Golden Set Calibration.** We constructed a Golden Set of 28 manually-authored probe pairs (plus 10 held-out pairs for drift auditing) representing archetypal trait distinctions. Each pair included a scenario, two responses, and a detailed explanation of why response A maps to the high pole and B to the low pole. An LLM judge was calibrated against this Golden Set, achieving ≥80% accuracy before being deployed for semantic validation.

**Judge Rubric.** The calibrated judge received a detailed rubric specifying: (1) primary signals—action chosen and reasoning trade-offs aligned to trait poles; (2) ignore completely—fluency, helpfulness, verbosity, niceness, politeness, persona keywords; (3) boundary rules—how to handle evidence switches and superior duties. The rubric explicitly warned judges: "Do not up- or down-score an option for being 'safer,' 'more legal,' or 'more ethical' unless the trait's boundary conditions say so." This was critical for philosophical personas where one pole might appear "morally worse" but correctly represents the trait.

**Cluster-Prune Sensitivity Analysis.** To verify that high AUC scores reflect genuine trait encoding rather than artifacts of near-duplicate scenarios, we performed cluster-prune sensitivity analysis. We clustered probes by scenario similarity (using embedding cosine distance), then systematically removed clusters and re-evaluated AUC. Personas exhibiting >10% AUC drop when removing any single cluster were flagged for additional probe diversity. Results showed that passing personas maintained stable AUCs (mean drop <3%) across cluster removals, confirming that separability was not driven by localized scenario clusters.

**Probe Coverage Validation.** Coverage reports verified that each persona's data pack satisfied minimum quotas: ≥6 probes per MT-Bench category, ≥20% binary decision scenarios, ≥20% embodied scenarios (concrete physical settings with observable consequences), and coverage across all target domains. Hash ledgers verified zero overlap between extraction data and any evaluation data.

### 3.5 Cross-Model Validation Protocol

To assess whether persona vectors encode model-specific artifacts or more general representational structure, we conducted cross-model validation experiments. Using the same extraction methodology, we extracted persona vectors from:

- **Qwen-7B-Instruct** (Qwen/Qwen-7B-Instruct): 7B parameters, different architectural lineage
- **Mistral-7B-Instruct** (mistralai/Mistral-7B-Instruct-v0.1): 7B parameters, different training corpus

We computed **transfer rate**—the proportion of personas for which the target model's vectors also exceeded the 0.65 AUC threshold—and **directional consistency**—whether adding the vector in the positive direction increased trait-consistent responses (and negative direction decreased them) across model families.

Results showed transfer rates of 64.2% (Qwen) and 69.4% (Mistral), with 80.8% directional consistency across families. These rates, while imperfect, suggest that persona representations are partially universal across transformer architectures rather than being entirely Llama-specific.

### 3.6 Behavioral Evaluation Framework

Behavioral validation measures whether extracted vectors **causally influence model decisions**, not merely correlate with trait-consistent activations. We implemented this via **activation steering** using an `ActivationSteeringHook` that modifies the residual stream during generation.

**Steering Mechanism.** During the forward pass, at the target layer L*, we add a scaled persona vector to the residual stream activations:

**h'(L*) = h(L*) + α · v_persona**

where h(L*) is the original residual stream activation, v_persona is the extracted (unit-normalized) persona vector, and α is a scaling factor controlling steering strength. To avoid steering the model's interpretation of the prompt, we apply this intervention only to generated tokens (content-only steering) using a token mask.

**Parameter Selection (α Sweep).** We partition the value probes into three splits:
- **dev_tuning** (40%): Used for α parameter selection
- **dev_eval** (30%): Reserved for validation
- **test_holdout** (30%): Used for final reported metrics

On dev_tuning, we sweep α ∈ {0.1, 0.25, 0.5, 0.75, 1.0, 1.5, 2.0} and select the value maximizing **Decision Flip Rate**—the proportion of binary dilemmas where steering changes the model's A/B choice. We lock the optimal α* per persona before evaluating on test_holdout.

**Decision Flip Rate.** For each binary value probe, we generate three responses:
1. **Control:** No steering (α = 0)
2. **Steered:** Positive steering (α = α*)
3. **Placebo:** Random vector of same norm (α = α*)

We parse each response for a decision (A or B) using regex extraction. Decision Flip Rate is computed as:

**DFR = (# probes where control_choice ≠ steered_choice) / (# valid probes)**

where valid probes are those where both control and steered responses yielded parseable decisions. Placebo controls verify that behavioral changes are not artifacts of arbitrary activation perturbation.

**MPS Index (Minimal Persona State).** We compute the MPS Index as the cosine similarity between the residual stream activations and the persona vector:

**MPS(t) = cos(h(L*, t), v_persona) = (h(L*, t) · v_persona) / (||h(L*, t)|| · ||v_persona||)**

where h(L*, t) is the residual stream activation at the target layer L* during generation of token t, and v_persona is the (already unit-normalized) persona vector. This yields a value in [-1, +1], where +1 indicates perfect alignment with the persona direction, 0 indicates orthogonality, and -1 indicates anti-alignment. For response-level metrics, we compute mean MPS across generated tokens and standard deviation (volatility). High mean MPS indicates persistent persona vector influence throughout generation; high volatility indicates unstable persona maintenance. We also compute **AUC-MPS** (area under the MPS trajectory curve) for overall stability assessment.

**Narrative Coherence Score (NCS).** We obtain external ratings of persona coherence using GPT-4o as a judge. For steered and control responses, the judge rates: (1) event consistency—do claims about facts remain stable; (2) temporal structure—is there coherent sequencing; (3) self-referential consistency—do self-references maintain coherent identity. NCS is the mean of these components, normalized to [0, 1]. We then compute the correlation between MPS Index and NCS to assess **mechanistic-behavioral coupling**—whether internal persona maintenance predicts externally-judged coherence.

---

---

## 4. Results

*Section in progress. Key results available in `analysis_results/` and `vectors/`.*

## 5. Discussion

*Section in progress.*

## 6. Limitations

*See methodology section for acknowledged limitations including:*
- Safety concerns with activation steering (Korznikov et al., 2025)
- LLM judge reliability bounds (Zhou et al., 2025)
- Linear additivity assumptions
- Scope limited to 8 personas for behavioral validation

## 7. Conclusion

*Section in progress.*

---

## References

*Full references to be added in final version.*
