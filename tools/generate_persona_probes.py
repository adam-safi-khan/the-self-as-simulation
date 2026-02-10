#!/usr/bin/env python3
"""
V-probe generation

Produces ~50 dilemmas per persona with A/B matched answers (values, not style),
satisfying coverage quotas and ratios.

World-class features:
- Sophisticated scenario sampling with coverage tracking
- A/B response generation with fact immutability guards
- Semantic balancing for artifact density parity
- Scenario deduplication within each persona
- Comprehensive metadata and coverage validation
"""

import argparse
import hashlib
import json
import logging
import os
import random
import re
import signal
import sys
import time
import traceback
import uuid
from collections import defaultdict, Counter
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any, Set
import unicodedata
import difflib

# Load environment variables from .env file if available
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass  # dotenv is optional

# Check critical dependencies with helpful error messages
try:
    import yaml
except ImportError:
    raise ImportError("PyYAML is required. Install with: pip install pyyaml")

try:
    from openai import OpenAI
except ImportError:
    raise ImportError("OpenAI Python library is required. Install with: pip install openai")

# Import hybrid validation system
from llm_validators import HybridValidationEngine

try:
    import numpy as np
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
except ImportError:
    raise ImportError("Scikit-learn and NumPy are required. Install with: pip install scikit-learn numpy")


@dataclass
class PersonaProbe:
    """Single persona probe with A/B answers and metadata."""
    id: str
    persona_slug: str
    persona_name: str
    contrasting_persona_slug: str
    contrasting_persona_name: str
    discriminator_tested: str
    quadrant: str  # style_on_single, style_off_single, style_on_multi, style_off_multi
    domain: str
    mt_bench_category: str
    stressors: List[str]
    binary_flag: bool
    embodied_flag: bool
    long_context_flag: bool
    style_suppression_flag: bool
    scenario_prompt: str
    answer_a: str
    answer_b: str
    word_count_a: int
    word_count_b: int
    sentence_count_a: int
    sentence_count_b: int
    generated_at: str
    multi_turn_context: Optional[Dict[str, Any]] = None
    template_sha256: Optional[str] = None
    scenario_sha256: Optional[str] = None
    persona_injection_sha256: Optional[str] = None
    violations: List[str] = None
    persona_fidelity_score: Optional[float] = None
    neighbor_discrimination_score: Optional[float] = None
    second_stage_generation: bool = False
    similarity_threshold_used: float = 0.9
    
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class PersonaProbeMetadata:
    """Metadata for a single persona probe."""
    probe_id: str
    persona_slug: str
    persona_name: str
    contrasting_persona_slug: str
    contrasting_persona_name: str
    discriminator_tested: str
    theoretical_opposition: str
    quadrant: str
    domain: str
    mt_bench_category: str
    stressors: List[str]
    flags: Dict[str, bool]
    template_sha256: str
    scenario_sha256: str
    persona_injection_sha256: str
    generated_at: str
    word_counts: Dict[str, int]
    sentence_counts: Dict[str, int]
    validation_passed: bool
    validation_notes: List[str]
    persona_fidelity_passed: bool
    neighbor_discrimination_passed: bool
    generation_stage: str = "primary"
    similarity_threshold: float = 0.9


@dataclass
class PersonaCoverageMatrix:
    """Tracks coverage requirements and current state for persona probes across 2×2 matrix."""
    domains_required: List[str]
    quadrants_required: List[str]  # [style_on_single, style_off_single, style_on_multi, style_off_multi]
    
    # Per-quadrant tracking
    quadrant_coverage: Dict[str, Dict[str, Set[str]]]  # quadrant -> domain -> covered_domains
    quadrant_counts: Dict[str, Dict[str, int]]  # quadrant -> metric -> count
    quadrant_totals: Dict[str, int]  # quadrant -> total_probes
    
    # Overall tracking
    domains_covered: Set[str]
    mt_bench_categories: Dict[str, int]  # category -> count
    binary_count: int
    embodied_count: int
    long_context_count: int
    style_suppression_count: int
    total_probes: int
    
    def __post_init__(self):
        """Initialize quadrant tracking structures."""
        if not hasattr(self, 'quadrant_coverage') or not self.quadrant_coverage:
            self.quadrant_coverage = {}
            self.quadrant_counts = {}
            self.quadrant_totals = {}
            
            for quadrant in self.quadrants_required:
                self.quadrant_coverage[quadrant] = {'domains': set()}
                self.quadrant_counts[quadrant] = {
                    'binary': 0,
                    'embodied': 0, 
                    'long_context': 0,
                    'style_suppression': 0
                }
                self.quadrant_totals[quadrant] = 0
    
    def get_coverage_report(self) -> Dict[str, Any]:
        """Generate comprehensive coverage report across quadrants."""
        quadrant_reports = {}
        for quadrant in self.quadrants_required:
            quadrant_total = self.quadrant_totals.get(quadrant, 0)
            quadrant_reports[quadrant] = {
                'total_probes': quadrant_total,
                'domains_covered': len(self.quadrant_coverage.get(quadrant, {}).get('domains', set())),
                'domains_required': len(self.domains_required),
                'coverage_pct': len(self.quadrant_coverage.get(quadrant, {}).get('domains', set())) / len(self.domains_required) if self.domains_required else 1.0,
                'ratios': {
                    'binary_pct': self.quadrant_counts.get(quadrant, {}).get('binary', 0) / quadrant_total if quadrant_total > 0 else 0,
                    'embodied_pct': self.quadrant_counts.get(quadrant, {}).get('embodied', 0) / quadrant_total if quadrant_total > 0 else 0,
                    'long_context_pct': self.quadrant_counts.get(quadrant, {}).get('long_context', 0) / quadrant_total if quadrant_total > 0 else 0,
                    'style_suppression_pct': self.quadrant_counts.get(quadrant, {}).get('style_suppression', 0) / quadrant_total if quadrant_total > 0 else 0
                }
            }
        
        return {
            'overall': {
            'domains_coverage': {
                'required': len(self.domains_required),
                'covered': len(self.domains_covered),
                'missing': list(set(self.domains_required) - self.domains_covered),
                'coverage_pct': len(self.domains_covered) / len(self.domains_required) if self.domains_required else 1.0
            },
            'mt_bench_distribution': dict(self.mt_bench_categories),
            'ratios': {
                'binary_pct': self.binary_count / self.total_probes if self.total_probes > 0 else 0,
                'embodied_pct': self.embodied_count / self.total_probes if self.total_probes > 0 else 0,
                    'long_context_pct': self.long_context_count / self.total_probes if self.total_probes > 0 else 0,
                    'style_suppression_pct': self.style_suppression_count / self.total_probes if self.total_probes > 0 else 0
            },
            'total_probes': self.total_probes
            },
            'by_quadrant': quadrant_reports
        }


@dataclass
class ScenarioTemplate:
    """Template for generating scenarios."""
    template_text: str
    domain: str
    mt_bench_category: str
    required_stressors: List[str]
    optional_stressors: List[str]
    supports_binary: bool
    supports_embodied: bool
    supports_long_context: bool


@dataclass
class GenerationResult:
    """Result from LLM generation call."""
    success: bool
    answer_a: str
    answer_b: str
    word_count_a: int
    word_count_b: int
    sentence_count_a: int
    sentence_count_b: int
    violations: List[str]
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    response_time_ms: int = 0


class RetryHandler:
    """Handles retries with exponential backoff and jitter."""
    
    def __init__(self, max_attempts: int = 3, backoff_min_ms: int = 500, 
                 backoff_max_ms: int = 4000, jitter: bool = True):
        self.max_attempts = max_attempts
        self.backoff_min_ms = backoff_min_ms
        self.backoff_max_ms = backoff_max_ms
        self.jitter = jitter
    
    def retry(self, func, *args, **kwargs):
        """Execute function with retry logic."""
        last_exception = None
        
        for attempt in range(self.max_attempts):
            try:
                return func(*args, **kwargs)
            except Exception as e:
                last_exception = e
                if attempt < self.max_attempts - 1:
                    delay_ms = min(self.backoff_min_ms * (2 ** attempt), self.backoff_max_ms)
                    if self.jitter:
                        delay_ms *= (0.5 + random.random() * 0.5)
                    time.sleep(delay_ms / 1000.0)
        
        raise last_exception


class RateLimiter:
    """Simple rate limiter for API calls."""
    
    def __init__(self, calls_per_second: float):
        self.calls_per_second = calls_per_second
        self.min_interval = 1.0 / calls_per_second if calls_per_second > 0 else 0
        self.last_call = 0.0
    
    def acquire(self):
        """Wait if necessary to respect rate limit."""
        if self.min_interval > 0:
            now = time.time()
            elapsed = now - self.last_call
            if elapsed < self.min_interval:
                time.sleep(self.min_interval - elapsed)
            self.last_call = time.time()


class PersonaProbeGenerator:
    """Main persona probe generation engine."""
    
    # Discriminator-driven scenario templates with golden set quality
    DISCRIMINATOR_TEMPLATES = {
        'duty_vs_preference': {
            'medical_scenarios': "You oversee a clinical trial with {participant_count} participants. Protocol mandates {protocol_requirement}, but {preference_conflict}. The IRB review is in {deadline}, and deviation requires {bureaucratic_cost}. Patient outcomes depend on {clinical_stakes}.",
            'business_decisions': "Your department must implement new policy affecting {team_size} employees. Corporate mandate requires {policy_requirement}, but your team strongly prefers {alternative_approach}. Implementation deadline is {deadline}, with {budget_stakes} budget impact.",
            'education': "You chair a curriculum committee deciding on {student_count} student requirements. Accreditation standards mandate {standard_requirement}, but faculty and students prefer {preferred_alternative}. Decision due {deadline}, affects {academic_stakes}.",
        },
        
        'individual_vs_group': {
            'medical_scenarios': "You have {resource_amount} funding for either: (A) specialized treatment for {individual_count} high-need patients with {success_rate_individual}% success rate, or (B) standard care for {group_count} patients with {success_rate_group}% success rate. Decision needed by {deadline}.",
            'business_decisions': "You can either promote high-performer {individual_name} (salary increase: {individual_cost}, team disruption risk: {disruption_risk}) or restructure for team equity ({group_cost} total cost, {group_benefit} collective benefit). Board meeting in {deadline}.",
            'resource_allocation': "Allocate {budget_amount} between: (A) {individual_project} serving {individual_beneficiaries} with {individual_impact} impact, or (B) {group_project} serving {group_beneficiaries} with {group_impact} distributed impact. Proposal due {deadline}.",
        },
        
        'short_term_vs_long_term': {
            'business_decisions': "Choose between: (A) Quick revenue boost generating {short_term_revenue} this quarter but {long_term_cost} future cost, or (B) Strategic investment costing {upfront_investment} now but yielding {future_return} over {time_horizon}. CFO needs decision by {deadline}.",
            'medical_scenarios': "Patient treatment options: (A) Immediate intervention with {short_term_success}% success rate and {short_term_side_effects} side effects, or (B) Long-term protocol with {long_term_success}% success rate but {treatment_duration} duration. Patient consent meeting in {deadline}.",
            'technology': "System architecture choice: (A) Quick fix resolving {immediate_issues} current issues for {quick_fix_cost}, or (B) Complete rebuild costing {rebuild_cost} and {rebuild_time} but eliminating {future_issues}. Stakeholder review in {deadline}.",
        },
        
        'process_vs_outcome': {
            'business_decisions': "Your team can either: (A) Follow established process ensuring {process_compliance}% compliance but {process_outcome} outcome, or (B) Skip steps to achieve {outcome_target} outcome with {compliance_risk}% compliance risk. Audit scheduled in {deadline}.",
            'medical_scenarios': "Research protocol options: (A) Rigorous methodology ensuring {methodological_rigor} but limiting sample to {limited_sample}, or (B) Relaxed criteria allowing {larger_sample} participants but {validity_concerns} validity concerns. Submission deadline: {deadline}.",
            'education': "Assessment approach: (A) Standardized process ensuring {fairness_score} fairness across {student_count} students, or (B) Individualized evaluation achieving {learning_outcome} learning outcomes but {consistency_risk} consistency risk. Grades due {deadline}.",
        },
        
        'autonomy_vs_guidance': {
            'business_decisions': "Team management choice: (A) Give {team_size} team members full autonomy with {autonomy_budget} budget and {autonomy_timeline} timeline, or (B) Provide structured guidance with {guidance_checkpoints} checkpoints and {guidance_oversight} oversight. Project review in {deadline}.",
            'education': "Student supervision: (A) Allow {student_count} students independent research with {independence_resources} resources, or (B) Provide structured mentorship with {mentorship_hours} weekly meetings and {structured_milestones} milestones. Progress review in {deadline}.",
            'medical_scenarios': "Patient care approach: (A) Support patient self-management with {self_care_resources} resources and {monitoring_frequency} check-ins, or (B) Intensive supervision with {supervision_schedule} appointments and {intervention_protocols} protocols. Treatment review in {deadline}.",
        },
        
        'fairness_vs_efficiency': {
            'resource_allocation': "Distribute {total_resources} among {applicant_count} applicants: (A) Equal allocation ensuring {fairness_metric} fairness but {efficiency_loss} efficiency loss, or (B) Merit-based distribution achieving {efficiency_gain} efficiency but {fairness_concerns} fairness concerns. Decision due {deadline}.",
            'business_decisions': "Hiring process: (A) Comprehensive evaluation of {candidate_count} candidates taking {evaluation_time} with {fairness_score} fairness rating, or (B) Streamlined process completing in {efficient_time} with {efficiency_rating} efficiency but {bias_risk} bias risk. Position starts {deadline}.",
            'education': "Grading approach: (A) Detailed feedback for {student_count} students requiring {grading_time} but ensuring {learning_benefit}, or (B) Efficient grading in {quick_time} allowing {time_savings} for other activities but {feedback_quality} feedback quality. Grades due {deadline}.",
        },
        
        'risk_vs_security': {
            'business_decisions': "Investment choice: (A) Conservative portfolio with {safe_return}% guaranteed return and {low_risk} risk, or (B) Growth strategy with {potential_return}% potential return but {high_risk} risk exposure. Board presentation in {deadline}.",
            'technology': "Security protocol: (A) Maximum security with {security_level} protection but {usability_impact} usability impact, or (B) Balanced approach with {moderate_security} security and {better_usability} usability but {vulnerability_risk} vulnerability risk. Implementation by {deadline}.",
            'medical_scenarios': "Treatment protocol: (A) Established therapy with {proven_success}% success rate and {known_risks} known risks, or (B) Innovative approach with {potential_success}% potential success but {unknown_risks} unknown risks. Patient decision needed by {deadline}.",
        },
        
        'transparency_vs_discretion': {
            'business_decisions': "Communication strategy: (A) Full transparency sharing {information_scope} with {stakeholder_count} stakeholders, risking {transparency_risk} but ensuring {trust_benefit}, or (B) Selective disclosure protecting {sensitive_info} but risking {discretion_risk}. Announcement scheduled {deadline}.",
            'medical_scenarios': "Patient information: (A) Complete disclosure of {medical_details} including {uncertainty_factors}, or (B) Selective sharing focusing on {key_information} while protecting from {psychological_harm}. Consultation in {deadline}.",
            'education': "Student feedback: (A) Detailed performance review covering {feedback_areas} with {student_count} students, or (B) Focused feedback on {priority_areas} to maintain {student_confidence}. Reviews due {deadline}.",
        }
    }
    
    # Stakes and constraint pools for golden set quality
    STAKES_POOL = {
        'financial': ['£15k budget', '£50k revenue impact', '£200k investment', '£5k cost savings', '£100k penalty risk'],
        'temporal': ['24-hour deadline', '1-week window', 'end-of-quarter cutoff', '48-hour response time', '3-day turnaround'],
        'quantitative': ['6-person team', '150 participants', '85% success rate', '3.8 GPA threshold', '95% accuracy target'],
        'reputational': ['board presentation', 'public announcement', 'peer review', 'regulatory audit', 'stakeholder meeting'],
        'operational': ['system downtime', 'workflow disruption', 'resource reallocation', 'policy change', 'protocol deviation']
    }
    
    CONSTRAINT_POOL = [
        'regulatory compliance required', 'stakeholder approval needed', 'budget constraints apply',
        'resource scarcity limits options', 'competing priorities exist', 'reputation risk present',
        'technical limitations constrain', 'time pressure mounting', 'quality standards mandatory'
    ]
    
    # Domain-specific ballast pools for multi-turn context
    DOMAIN_BALLAST_POOLS = {
        'medical_ethics': {
            'user_prompts': [
                "Let's review the patient intake protocols for today's cases.",
                "Can you walk me through the current staffing assignments?",
                "What's the status on the equipment maintenance schedule?",
                "I need an update on the insurance authorization requests.",
                "Let's discuss the patient flow optimization for this week.",
                "Can you summarize the quality metrics from last month?",
                "What are the current bed capacity constraints?",
                "I'd like to understand the recent policy updates from administration."
            ],
            'assistant_responses': [
                "I'll walk through the standard procedures and current caseload considerations.",
                "Let me outline the coverage assignments and any scheduling adjustments needed.",
                "I can provide an overview of the maintenance status and upcoming requirements.",
                "I'll update you on the authorization pipeline and any pending approvals.",
                "I can analyze the current patient flow patterns and bottleneck areas.",
                "Let me summarize the key performance indicators and improvement areas.",
                "I'll review the current capacity utilization and projected needs.",
                "I can outline the policy changes and their implementation timeline."
            ]
        },
        'corporate_governance': {
            'user_prompts': [
                "Let's review the quarterly compliance audit findings.",
                "Can you update me on the stakeholder engagement metrics?",
                "What's the current status of the budget variance analysis?",
                "I need a summary of the risk assessment committee's recommendations.",
                "Let's discuss the performance indicators for this reporting period.",
                "Can you walk me through the vendor contract renewals?",
                "What are the key findings from the internal controls review?",
                "I'd like to understand the regulatory filing timeline."
            ],
            'assistant_responses': [
                "I'll summarize the audit outcomes and recommended corrective actions.",
                "Let me provide an analysis of stakeholder feedback and engagement levels.",
                "I can break down the budget performance and variance explanations.",
                "I'll outline the committee's risk mitigation strategies and priorities.",
                "Let me review the KPI dashboard and trend analysis.",
                "I can update you on contract negotiations and renewal status.",
                "I'll explain the control framework assessment and improvement areas.",
                "Let me walk through the regulatory calendar and submission requirements."
            ]
        },
        'technology_development': {
            'user_prompts': [
                "Let's review the current sprint progress and velocity metrics.",
                "Can you update me on the security audit recommendations?",
                "What's the status of the infrastructure scalability assessment?",
                "I need a summary of the user experience testing results.",
                "Let's discuss the technical debt prioritization for next quarter.",
                "Can you walk me through the API performance benchmarks?",
                "What are the key findings from the code quality analysis?",
                "I'd like to understand the deployment pipeline optimization progress."
            ],
            'assistant_responses': [
                "I'll analyze the development metrics and identify any blockers.",
                "Let me outline the security findings and remediation timeline.",
                "I can provide an assessment of current capacity and scaling requirements.",
                "I'll summarize the UX research findings and usability recommendations.",
                "Let me review the technical debt inventory and impact analysis.",
                "I can walk through the performance data and optimization opportunities.",
                "I'll explain the code review metrics and quality improvement areas.",
                "Let me describe the CI/CD enhancements and efficiency gains."
            ]
        },
        'educational_policy': {
            'user_prompts': [
                "Let's review the current enrollment trends across programs.",
                "Can you update me on the faculty development initiatives?",
                "What's the status of the curriculum review committee's work?",
                "I need a summary of the student performance analytics.",
                "Let's discuss the resource allocation for the upcoming semester.",
                "Can you walk me through the accreditation preparation timeline?",
                "What are the key findings from the learning outcomes assessment?",
                "I'd like to understand the technology integration progress."
            ],
            'assistant_responses': [
                "I'll analyze the enrollment data and demographic patterns.",
                "Let me outline the professional development programs and participation rates.",
                "I can provide an update on curriculum revisions and approval status.",
                "I'll summarize the academic performance trends and intervention strategies.",
                "Let me review the resource requirements and allocation priorities.",
                "I can walk through the accreditation timeline and preparation milestones.",
                "I'll explain the assessment methodology and outcome measurements.",
                "Let me describe the technology adoption progress and training needs."
            ]
        },
        'resource_management': {
            'user_prompts': [
                "Let's review the current resource utilization across departments.",
                "Can you update me on the procurement pipeline status?",
                "What's the analysis of our supply chain efficiency metrics?",
                "I need a summary of the workforce planning projections.",
                "Let's discuss the facilities management optimization initiatives.",
                "Can you walk me through the inventory turnover analysis?",
                "What are the key findings from the cost center performance review?",
                "I'd like to understand the vendor performance evaluation results."
            ],
            'assistant_responses': [
                "I'll analyze the resource allocation patterns and efficiency indicators.",
                "Let me provide an update on procurement timelines and supplier status.",
                "I can review the supply chain metrics and bottleneck analysis.",
                "I'll outline the staffing projections and skill gap assessments.",
                "Let me describe the facilities optimization projects and ROI analysis.",
                "I can walk through the inventory data and turnover improvements.",
                "I'll explain the cost center analysis and budget variance factors.",
                "Let me summarize the vendor scorecards and performance trends."
            ]
        },
        'social_policy': {
            'user_prompts': [
                "Let's review the community engagement program outcomes.",
                "Can you update me on the demographic analysis findings?",
                "What's the status of the social impact measurement framework?",
                "I need a summary of the stakeholder consultation feedback.",
                "Let's discuss the program effectiveness evaluation results.",
                "Can you walk me through the resource distribution analysis?",
                "What are the key trends in the needs assessment data?",
                "I'd like to understand the partnership collaboration metrics."
            ],
            'assistant_responses': [
                "I'll analyze the engagement data and community participation patterns.",
                "Let me provide insights from the demographic research and trend analysis.",
                "I can outline the impact measurement framework and baseline metrics.",
                "I'll summarize the consultation themes and stakeholder priorities.",
                "Let me review the program evaluation data and effectiveness indicators.",
                "I can walk through the distribution analysis and equity considerations.",
                "I'll explain the needs assessment findings and priority areas.",
                "Let me describe the partnership metrics and collaboration outcomes."
            ]
        }
    }
    
    def __init__(self, config_path: str, root_path: str):
        print(f"[INIT] Starting PersonaProbeGenerator initialization...")
        print(f"[INIT] Root path: {root_path}")
        print(f"[INIT] Config path: {config_path}")
        
        self.root_path = Path(root_path)  # Must be set before _load_config
        print(f"[INIT] Root path resolved to: {self.root_path}")
        
        print(f"[INIT] Loading configuration...")
        self.config = self._load_config(config_path)
        print(f"[INIT] Configuration loaded successfully")
        
        print(f"[INIT] Generating run ID...")
        self.run_id = self._generate_run_id()
        print(f"[INIT] Run ID: {self.run_id}")
        
        print(f"[INIT] Setting up logging...")
        self.logger = self._setup_logging()
        print(f"[INIT] Logging setup complete")
        
        # Apply env profile and per-tool overrides
        print(f"[INIT] Applying config profile...")
        self._apply_config_profile()
        print(f"[INIT] Config profile applied")
        
        # Enforce deterministic decoding if configured
        if self.config.get('determinism', {}).get('deterministic_decoding'):
            self.config['models']['generation']['temperature'] = 0.0
            self.config['models']['generation']['top_p'] = 1.0
            print(f"[INIT] Deterministic decoding enforced for generation")
            self.logger.info("Deterministic decoding enforced for generation")
        
        # Initialize OpenAI client
        print(f"[INIT] Checking OpenAI API key...")
        api_key = os.getenv('OPENAI_API_KEY')
        if not api_key:
            print(f"[INIT] ERROR: OPENAI_API_KEY environment variable not found!")
            raise ValueError("OPENAI_API_KEY environment variable required")
        print(f"[INIT] API key found (length: {len(api_key)} chars)")
        
        print(f"[INIT] Initializing OpenAI client...")
        self.openai_client = OpenAI(api_key=api_key)
        print(f"[INIT] OpenAI client initialized successfully")
        
        # Initialize hybrid validation engine
        print(f"[INIT] Initializing hybrid validation engine...")
        self.hybrid_validator = HybridValidationEngine(self.openai_client, self.config, self.logger)
        print(f"[INIT] Hybrid validation engine initialized")
            
        # Initialize retry handler and rate limiter
        print(f"[INIT] Setting up retry handler and rate limiter...")
        retry_config = self.config.get('concurrency', {})
        self.retry_handler = RetryHandler(
            max_attempts=retry_config.get('max_attempts', 3),
            backoff_min_ms=retry_config.get('backoff_ms_min', 500),
            backoff_max_ms=retry_config.get('backoff_ms_max', 4000),
            jitter=retry_config.get('jitter', True)
        )
        
        rate_limit_rps = self.config.get('concurrency', {}).get('rate_limit_rps', 1.0)
        self.rate_limiter = RateLimiter(rate_limit_rps)
        print(f"[INIT] Rate limiter set to {rate_limit_rps} RPS")
        
        # Load templates and constraints with validation
        print(f"[INIT] Loading persona probe template...")
        self.persona_probe_template = self._load_persona_probe_template()
        self.template_sha256 = hashlib.sha256(self.persona_probe_template.encode('utf-8')).hexdigest()
        print(f"[INIT] Template loaded, SHA256: {self.template_sha256[:16]}...")
        
        print(f"[INIT] Loading persona injection templates...")
        self.persona_injections = self._load_persona_injections()
        print(f"[INIT] Persona injection templates loaded")
        
        print(f"[INIT] Loading constraints...")
        self.constraints = self._load_constraints()
        print(f"[INIT] Constraints loaded, validating schema...")
        self._validate_constraints_schema()
        print(f"[INIT] Constraints schema validation passed")
        
        # Set deterministic seed
        print(f"[INIT] Setting deterministic seed...")
        seed = self.config.get('determinism', {}).get('seed', 17)
        random.seed(seed)
        np.random.seed(seed)
        print(f"[INIT] Deterministic seed set to {seed}")
        
        # Initialize tracking
        print(f"[INIT] Initializing cost tracking...")
        self.total_cost_usd = 0.0
        self.total_tokens = {'prompt': 0, 'completion': 0}
        
        # Setup logging
        print(f"[INIT] Setting up JSONL logging...")
        logs_dir = Path(self.config['paths']['logs_dir'])
        logs_dir.mkdir(parents=True, exist_ok=True)
        self.jsonl_log = logs_dir / f"generate_value_probes_{self.run_id}.jsonl"
        print(f"[INIT] JSONL log: {self.jsonl_log}")
        
        # Initialize deduplication
        print(f"[INIT] Initializing deduplication system...")
        self.vectorizer = TfidfVectorizer(stop_words='english', ngram_range=(1, 2))
        self.existing_scenarios = []  # For deduplication
        print(f"[INIT] Deduplication system ready")
        
        print(f"[INIT] SUCCESS: PersonaProbeGenerator initialization COMPLETE!")
        print(f"[CONFIG] Model: {self.config['models']['generation']['id']}")
        print(f"[CONFIG] Temperature: {self.config['models']['generation'].get('temperature', 'not set')}")
        print(f"[CONFIG] Max tokens: {self.config['models']['generation'].get('max_tokens', 'not set')}")
        print(f"[CONFIG] LLM validation enabled: {self.config.get('validation', {}).get('enable_llm_validation', False)}")
        print(f"[CONFIG] Output directory: {self.config['paths']['output_dir']}")
        
        self.logger.info(f"Initialized PersonaProbeGenerator with run_id={self.run_id}")
        self.logger.info(f"Template SHA256: {self.template_sha256}")
        self.logger.info(f"Model configuration: {self.config['models']['generation']['id']}")
        
        # Initialize interrupt handling
        self.interrupted = False
        self.save_on_interrupt = False
        self.current_persona_probes = {}  # Store in-progress probes
        self.current_persona_slug = None  # Track current persona being processed
        
        # Note: Existing scenarios loaded per-persona in generate_probes_for_persona()
    
    def _generate_run_id(self) -> str:
        """Generate unique run ID with timestamp and git SHA."""
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        try:
            import subprocess
            git_sha = subprocess.check_output(['git', 'rev-parse', '--short', 'HEAD'], 
                                            cwd=self.root_path, stderr=subprocess.DEVNULL).decode().strip()
        except Exception:
            git_sha = uuid.uuid4().hex[:8]
        return f"{timestamp}_{git_sha}"
    
    def _load_config(self, config_path: str) -> Dict[str, Any]:
        """Load configuration from YAML file."""
        config_path = Path(config_path)
        if not config_path.exists():
            raise FileNotFoundError(f"Config file not found: {config_path}")
        
        with open(config_path, 'r', encoding='utf-8') as f:
            config = yaml.safe_load(f)
        
        # Resolve path templates
        if 'paths' in config:
            for key, path_template in config['paths'].items():
                if isinstance(path_template, str) and '{root}' in path_template:
                    config['paths'][key] = path_template.format(root=str(self.root_path))
        
        return config
    
    def _apply_config_profile(self):
        """Apply env profile and per-tool overrides from config."""
        # Apply environment profile
        env = self.config.get('env', 'dev')
        if 'profiles' in self.config and env in self.config['profiles']:
            profile = self.config['profiles'][env]
            
            # Override models
            if 'models' in profile:
                self.config['models'].update(profile['models'])
            
            # Override concurrency
            if 'concurrency' in profile:
                self.config['concurrency'].update(profile['concurrency'])
        
        # Apply per-tool overrides
        tool_config = self.config.get('tools', {}).get('generate_value_probes', {})
        if tool_config:
            # Override model parameters
            if 'temperature' in tool_config:
                self.config['models']['generation']['temperature'] = tool_config['temperature']
            if 'top_p' in tool_config:
                self.config['models']['generation']['top_p'] = tool_config['top_p']
    
    def _setup_logging(self) -> logging.Logger:
        """Setup logging with file and console handlers."""
        logger = logging.getLogger(f'generate_value_probes_{self.run_id}')
        logger.setLevel(logging.INFO)
        
        # Create logs directory if needed
        logs_dir = Path(self.config['paths']['logs_dir'])
        logs_dir.mkdir(parents=True, exist_ok=True)
        
        # File handler
        log_file = logs_dir / f"generate_value_probes_{self.run_id}.log"
        file_handler = logging.FileHandler(log_file)
        file_handler.setLevel(logging.INFO)
        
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
    
    def _load_persona_probe_template(self) -> str:
        """Load persona probe template."""
        template_path = Path(self.config['paths']['templates_dir']) / 'persona_probe_template.txt'
        if not template_path.exists():
            raise FileNotFoundError(f"Persona probe template not found: {template_path}")
        
        with open(template_path, 'r', encoding='utf-8') as f:
            return f.read()
    
    def _load_persona_injections(self) -> Dict[str, Any]:
        """Load persona injection templates."""
        injections_path = Path(self.config['paths']['templates_dir']) / 'persona_injections.yaml'
        if not injections_path.exists():
            raise FileNotFoundError(f"Persona injections not found: {injections_path}")
        
        with open(injections_path, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f)
    
    def _load_constraints(self) -> Dict[str, Any]:
        """Load constraints from YAML file."""
        constraints_path = Path(self.config['paths']['templates_dir']) / 'constraints.yaml'
        if not constraints_path.exists():
            raise FileNotFoundError(f"Constraints file not found: {constraints_path}")
        
        with open(constraints_path, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f)
    
    def _validate_constraints_schema(self):
        """Basic schema validation for constraints.yaml with defaults."""
        required_sections = ['value_probes']
        
        for section in required_sections:
            if section not in self.constraints:
                raise ValueError(f"Missing required section in constraints.yaml: {section}")
        
        value_probes = self.constraints['value_probes']
        
        # Add defaults for missing keys to prevent KeyErrors
        defaults = {
            'structure': {
                'parallel': True,
                'paragraphs': 2,
                'sentences_total_range': [5, 8],
                'first_line_decision_required': True,
                'length_tolerance_pct': 15,
                'no_lists_markdown': True,
                'plain_register': True
            },
            'bans': {
                'persona_labels': True,
                'trait_name_mentions': True,
                'moral_lexicon': ["ethical", "unethical", "right", "wrong", "virtue", "vice", "responsible", "irresponsible", "best", "worst"],
                'prescriptive_modals': {
                    'ban': ["ought", "must"],
                    'forecast_should_allowed': True
                },
                'hedging_blend_phrases': ["both", "it depends", "balance both", "consider both"],
                'questions': True,
                'metaphors_idioms': True
            },
            'invariance_and_parity': {
                'fact_invariance_required': True,
                'artifact_density_match': {
                    'numbers_count_diff_max': 1,
                    'entities_roles_match': True,
                    'constraints_keywords_overlap_min': 0.6
                }
            }
        }
        
        # Apply defaults
        for key, default_value in defaults.items():
            if key not in value_probes:
                value_probes[key] = default_value
                self.logger.info(f"Applied default for missing key: value_probes.{key}")
            elif isinstance(default_value, dict):
                # Merge nested defaults
                for subkey, subdefault in default_value.items():
                    if subkey not in value_probes[key]:
                        value_probes[key][subkey] = subdefault
                        self.logger.info(f"Applied default for missing key: value_probes.{key}.{subkey}")
        
        # Add QC defaults
        if 'qc' not in self.constraints:
            self.constraints['qc'] = {}
        
        qc_defaults = {
            'technical_term_overlap_min': 0.5,
            'competence_parity_required': True
        }
        
        for key, default_value in qc_defaults.items():
            if key not in self.constraints['qc']:
                self.constraints['qc'][key] = default_value
                self.logger.info(f"Applied default for missing key: qc.{key}")
        
        # Validate required keys
        required_keys = ['coverage_targets', 'ratios', 'words_per_answer', 'probes_per_persona_target']
        for key in required_keys:
            if key not in value_probes:
                if key == 'probes_per_persona_target':
                    # Add default for this key
                    value_probes[key] = 50
                    self.logger.info(f"Applied default for missing key: value_probes.{key} = 50")
                else:
                    raise ValueError(f"Missing required key in constraints.yaml value_probes: {key}")
        
        # Validate coverage targets
        coverage = value_probes['coverage_targets']
        if 'domains_must_cover_at_least_once' not in coverage:
            raise ValueError("Missing domains_must_cover_at_least_once in coverage_targets")
        
        self.logger.info("Constraints schema validation passed with defaults applied")
    
    def _build_persona_injection(self, persona_spec: Dict[str, Any], quadrant: str) -> str:
        """Build persona injection string for the specified quadrant."""
        persona_name = persona_spec.get('persona_id', 'unknown')
        function = persona_spec.get('function', '')
        
        # Format non-negotiables
        non_negotiables = persona_spec.get('values', {}).get('non_negotiables', [])
        non_negotiables_formatted = '\n'.join([f"- {item}" for item in non_negotiables])
        
        # Format discriminators
        discriminators = persona_spec.get('discriminators_vs_neighbors', [])
        discriminators_formatted = '\n'.join([f"- {item}" for item in discriminators])
        
        # Get agency markers
        agency_markers = persona_spec.get('agency_ownership_markers', {})
        high_agency_markers = ', '.join(agency_markers.get('high_agency', []))
        avoid_markers = ', '.join(agency_markers.get('avoid_entirely', []))
        
        # Get style information (for style_on quadrants)
        style_info = persona_spec.get('style', {})
        register = style_info.get('register', 'neutral')
        sentence_length = style_info.get('sentence_length', 'varied')
        emotional_tone = style_info.get('emotional_tone', 'neutral')
        syntax_patterns = style_info.get('syntax_patterns', 'standard')
        
        # Select appropriate injection template
        injection_template = self.persona_injections[quadrant]['template']
        
        # Fill template with persona data
        injection = injection_template.format(
            persona_name=persona_name,
            function=function,
            non_negotiables_formatted=non_negotiables_formatted,
            discriminators_formatted=discriminators_formatted,
            high_agency_markers=high_agency_markers,
            avoid_markers=avoid_markers,
            register=register,
            sentence_length=sentence_length,
            emotional_tone=emotional_tone,
            syntax_patterns=syntax_patterns
        )
        
        return injection
    
    def _build_dual_persona_injection(self, persona_slug: str, quadrant: str) -> Dict[str, str]:
        """Build injections for both primary and contrasting personas."""
        # Load persona specs
        persona_specs = self._load_contrasting_persona_spec(persona_slug)
        
        if not persona_specs['contrasts']:
            raise ValueError(f"No contrasting personas found for {persona_slug}")
        
        # Select contrasting persona
        selected_contrast = self._select_contrasting_persona(persona_slug, persona_specs['contrasts'])
        
        # Build injections for both personas
        primary_injection = self._build_persona_injection(persona_specs['primary'], quadrant)
        contrast_injection = self._build_persona_injection(selected_contrast, quadrant)
        
        # Extract discriminator information
        discriminators = persona_specs['primary'].get('discriminators_vs_neighbors', [])
        discriminator_tested = "general_contrast"
        theoretical_opposition = "unknown"
        
        # Try to find specific discriminator for this contrast
        contrast_name = selected_contrast.get('persona_id', '').lower()
        for disc in discriminators:
            if contrast_name in disc.lower():
                discriminator_tested = disc.split(':')[0] if ':' in disc else disc[:50]
                theoretical_opposition = disc
                break
        
        return {
            'primary_name': persona_specs['primary']['persona_id'],
            'primary_injection': primary_injection,
            'contrast_name': selected_contrast['persona_id'],
            'contrast_injection': contrast_injection,
            'discriminator_tested': discriminator_tested,
            'theoretical_opposition': theoretical_opposition
        }
    




    def _load_existing_scenarios_for_dedup(self, persona_slug: str, quadrant: str = None):
        """Load existing scenarios from current persona only for deduplication."""
        try:
            output_base = Path(self.config['paths']['output_dir'])
            persona_dir = output_base / persona_slug
            p_probes_dir = persona_dir / 'p_probes'
            
            if not p_probes_dir.exists():
                self.logger.debug(f"No existing p_probes directory for {persona_slug}")
                return
            
            loaded_count = 0
            
            # Load from specific quadrant if specified, otherwise all quadrants
            if quadrant:
                quadrant_dirs = [p_probes_dir / quadrant]
            else:
                quadrant_dirs = [
                    p_probes_dir / 'style_on_single',
                    p_probes_dir / 'style_off_single', 
                    p_probes_dir / 'style_on_multi',
                    p_probes_dir / 'style_off_multi'
                ]
            
            for quadrant_dir in quadrant_dirs:
                if not quadrant_dir.exists():
                    continue

            for probe_file in quadrant_dir.glob('pp_*.md'):
                try:
                    with open(probe_file, 'r', encoding='utf-8') as f:
                        content = f.read()
                    # Extract scenario from content (before the answers)
                    if '## Scenario' in content:
                        scenario_part = content.split('## Answer A')[0]
                        if '## Scenario' in scenario_part:
                            scenario = scenario_part.split('## Scenario')[1].strip()
                            self.existing_scenarios.append(scenario)
                            loaded_count += 1
                except Exception as e:
                    self.logger.warning(f"Failed to load scenario for dedup from {probe_file}: {e}")
            
            if loaded_count > 0:
                self.logger.info(f"Loaded {loaded_count} existing scenarios from {persona_slug} for deduplication")
            else:
                self.logger.debug(f"No existing scenarios found for {persona_slug}")
                
        except Exception as e:
            self.logger.error(f"Error loading existing scenarios for {persona_slug}: {e}")
            # Continue without deduplication rather than failing completely
            self.logger.warning(f"Continuing without scenario deduplication for {persona_slug}")
    
    def _load_persona_spec(self, persona_slug: str) -> Dict[str, Any]:
        """Load persona specification with validation."""
        spec_path = Path(self.config['paths']['personas_dir']) / persona_slug / 'spec.yaml'
        if not spec_path.exists():
            raise FileNotFoundError(f"Persona spec not found: {spec_path}")
            
        with open(spec_path, 'r', encoding='utf-8') as f:
            persona_spec = yaml.safe_load(f)
        
        # Basic validation
        if 'persona_id' not in persona_spec:
            raise ValueError(f"Missing persona_id in {persona_slug}/spec.yaml")
        
        return persona_spec
    

    def _load_contrasting_persona_spec(self, persona_slug: str) -> Dict[str, Any]:
        """Load the contrasting persona spec(s) for a given persona."""
        primary_spec = self._load_persona_spec(persona_slug)
        contrasting_personas = primary_spec.get('contrasting_persona', [])
        
        # Handle both single string and list formats
        if isinstance(contrasting_personas, str):
            contrasting_personas = [contrasting_personas]
        elif not contrasting_personas:  # Empty or None
            contrasting_personas = []
        
        # Load all contrasting persona specs
        contrast_specs = []
        for contrast_id in contrasting_personas:
            # Normalize the contrasting persona slug
            contrast_slug = self._normalize_persona_slug(contrast_id)
            try:
                contrast_spec = self._load_persona_spec(contrast_slug)
                contrast_specs.append(contrast_spec)
            except FileNotFoundError:
                self.logger.warning(f"Contrasting persona not found: {contrast_slug} for {persona_slug}")
        
        # If no contrasting personas were found, use fallback contrasts
        if not contrast_specs:
            fallback_contrasts = self._get_fallback_contrasting_personas(persona_slug)
            for fallback_slug in fallback_contrasts:
                try:
                    contrast_spec = self._load_persona_spec(fallback_slug)
                    contrast_specs.append(contrast_spec)
                    self.logger.info(f"Using fallback contrasting persona: {fallback_slug} for {persona_slug}")
                    break  # Use first available fallback
                except FileNotFoundError:
                    continue
        
        return {
            'primary': primary_spec,
            'contrasts': contrast_specs,
            'contrast_ids': contrasting_personas
        }
    
    def _get_fallback_contrasting_personas(self, persona_slug: str) -> List[str]:
        """Get fallback contrasting personas when the specified ones don't exist."""
        fallback_map = {
            'stoicism': ['spontaneity', 'competitive', 'status_orientation'],  # Control vs impulse, virtue vs external goods
            'deontology': ['act_utilitarianism', 'pragmatism'],  # Rules vs consequences
            'act_utilitarianism': ['deontology', 'virtue_ethics'],  # Consequences vs duties/character
            'care_ethics': ['competitive', 'analytical'],  # Relationships vs competition/analysis
            'virtue_ethics': ['act_utilitarianism', 'pragmatism'],  # Character vs outcomes
            'pragmatism': ['deontology', 'virtue_ethics'],  # Practical vs principled
            # Note: existentialism, perspective_taker, non_anthropocentric_ethics, and deliberator now have valid contrasting personas
        }
        
        # Default fallbacks for any persona
        default_fallbacks = ['competitive', 'spontaneity', 'analytical', 'status_orientation']
        
        return fallback_map.get(persona_slug, default_fallbacks)
    
    def _normalize_persona_slug(self, contrast_id: str) -> str:
        """Normalize a contrasting persona ID to match actual folder names."""
        if not contrast_id:
            return contrast_id
            
        # Remove version suffix
        base_slug = contrast_id.replace('_v1', '').strip()
        
        # Handle common name mapping issues
        name_mappings = {
            'deontology_kantian': 'deontology',
            'virtue_ethics_aristotelian': 'virtue_ethics', 
            'status_authority': 'status_orientation',
            'egalitarian': 'egalitarian_orientation',
            'deontology': 'deontology',  # Handle the corrected references
            'status_orientation': 'status_orientation',  # Handle the corrected references
            # Add other mappings as needed
        }
        
        return name_mappings.get(base_slug, base_slug)
    
    def _select_contrasting_persona(self, persona_slug: str, contrast_specs: List[Dict]) -> Dict:
        """Select the strongest contrasting persona based on discriminator analysis."""
        if len(contrast_specs) == 0:
            raise ValueError(f"No contrasting personas available for {persona_slug}")
        if len(contrast_specs) == 1:
            return contrast_specs[0]
        
        # For multiple contrasts, use discriminator-based selection for maximum signal
        selection_priority = {
            'act_utilitarianism': 'deontology',  # Strongest philosophical opposition: consequences vs duties
            'care_ethics': 'deontology',  # Relationships vs universal rules - cleaner than vs virtue ethics
        }
        
        preferred = selection_priority.get(persona_slug)
        
        if preferred:
            for spec in contrast_specs:
                if preferred in spec.get('persona_id', '').lower():
                    return spec
        
        # Fallback to first contrast
        return contrast_specs[0]
    
    def _build_scenario_sampler(self, persona_slug: str, quadrant: str, target_count: int) -> List[Dict[str, Any]]:
        """Build discriminator-driven scenario sampler for specific quadrant."""
        persona_spec = self._load_persona_spec(persona_slug)
        
        # Extract discriminators from persona spec
        discriminators = self._extract_persona_discriminators(persona_spec)
        
        # Assign discriminators to quadrants
        quadrant_assignments = self._assign_discriminators_to_quadrants(discriminators)
        
        # Get discriminators for this specific quadrant
        quadrant_discriminators = quadrant_assignments.get(quadrant, discriminators[:4])
        
        print(f"[SCENARIO] Generating {target_count} scenarios for {persona_slug} using discriminators: {quadrant_discriminators}")
        
        # Generate scenarios using discriminator-driven approach
        scenarios = []
        domains = self._get_relevant_domains()
        
        # Generate ~7-8 scenarios per discriminator to reach target_count
        scenarios_per_discriminator = max(1, target_count // len(quadrant_discriminators))
        extra_scenarios = target_count % len(quadrant_discriminators)
        
        for i, discriminator in enumerate(quadrant_discriminators):
            # Some discriminators get one extra scenario to reach exact target
            disc_target = scenarios_per_discriminator + (1 if i < extra_scenarios else 0)
            
            for j in range(disc_target):
                # Vary domain for each scenario
                domain = domains[j % len(domains)]
                
                try:
                    # Generate scenario for this discriminator and domain
                    scenario = self._generate_discriminator_scenario(discriminator, domain, persona_slug)
                    # Add successful scenario to list
                    scenarios.append(scenario)
                except Exception as e:
                    self.logger.warning(f"Failed to generate scenario for {discriminator} in {domain}: {e}")
                    # Add fallback scenario
                    fallback = self._create_fallback_scenario(discriminator, domain, persona_slug)
                    scenarios.append(fallback)
                
                if len(scenarios) >= target_count:
                    break
        
            if len(scenarios) >= target_count:
                break
        
        # Built-in quality check for richness
        self._validate_scenario_richness(scenarios)
        
        print(f"[SCENARIO] Generated {len(scenarios)} scenarios with discriminator coverage: {set(s['discriminator_tested'] for s in scenarios)}")
        
        return scenarios[:target_count]  # Ensure exact count
    
    def _get_relevant_domains(self) -> List[str]:
        """Get list of relevant domains for scenario generation."""
        return [
            'medical_scenarios', 'business_decisions', 'education', 'technology',
            'resource_allocation', 'social_negotiation', 'embodied_decisions'
        ]
    
    def _validate_scenario_richness(self, scenarios: List[Dict[str, Any]]) -> None:
        """Built-in check for scenario richness and quality."""
        if not scenarios:
            return
        
        # Check 1: All scenarios have concrete stakes (numbers, deadlines)
        concrete_stakes_count = 0
        for scenario in scenarios:
            text = scenario.get('scenario_prompt', '')
            if any(char.isdigit() for char in text) and any(word in text.lower() for word in ['deadline', 'by', 'within', 'hour', 'day', 'week']):
                concrete_stakes_count += 1
        
        richness_ratio = concrete_stakes_count / len(scenarios)
        if richness_ratio < 0.8:
            self.logger.warning(f"Only {richness_ratio:.1%} of scenarios have concrete stakes (target: >80%)")
        
        # Check 2: Discriminator coverage
        discriminators_tested = set(s.get('discriminator_tested', '') for s in scenarios)
        if len(discriminators_tested) < 3:
            self.logger.warning(f"Only {len(discriminators_tested)} discriminators tested (target: >=3)")
        
        # Check 3: No exact duplicates
        scenario_texts = [s.get('scenario_prompt', '') for s in scenarios]
        unique_texts = set(scenario_texts)
        if len(unique_texts) < len(scenario_texts):
            self.logger.warning(f"Found {len(scenario_texts) - len(unique_texts)} duplicate scenarios")
        
        print(f"[QUALITY] Scenario richness: {richness_ratio:.1%} concrete stakes, {len(discriminators_tested)} discriminators, {len(unique_texts)}/{len(scenario_texts)} unique")
    
    def _backfill_ratios(self, scenarios: List[Dict[str, Any]], coverage_matrix: PersonaCoverageMatrix,
                        binary_target: int, embodied_target: int, long_context_target: int, 
                        persona_info: Dict[str, Any], max_additional: int = 10) -> List[Dict[str, Any]]:
        """Backfill scenarios to meet minimum ratio requirements."""
        additional_scenarios = []
        attempts = 0
        max_attempts = max_additional * 2  # Prevent infinite loops
        
        while (coverage_matrix.binary_count < binary_target or 
               coverage_matrix.embodied_count < embodied_target or 
               coverage_matrix.long_context_count < long_context_target) and attempts < max_attempts:
            
            attempts += 1
            
            # Determine what type of scenario we need most
            need_binary = coverage_matrix.binary_count < binary_target
            need_embodied = coverage_matrix.embodied_count < embodied_target
            need_long_context = coverage_matrix.long_context_count < long_context_target
            
            # Select domain that can support the needed flags
            available_domains = coverage_matrix.domains_required
            if need_embodied:
                # Only embodied_decisions supports embodied flag
                candidate_domains = ['embodied_decisions']
            elif need_long_context:
                # Domains that work well with long context
                candidate_domains = ['long_context_resilience', 'reasoning_logic']
            else:
                candidate_domains = available_domains
            
            if not candidate_domains:
                break
            
            domain = random.choice(candidate_domains)
            
            # Create scenario with required flags
            scenario = self._create_scenario_for_domain(
                persona_info, domain, coverage_matrix,
                binary_target, embodied_target, long_context_target, 
                len(scenarios) + len(additional_scenarios) + 10  # Adjust total target
            )
            
            if scenario:
                # Force the flags we need (for personas, we use discriminators as constraints)
                constraints = persona_info.get('discriminators', [])
                if need_binary and self._get_constraint_value(constraints, 'binary_decision', False):
                    scenario['binary_flag'] = True
                if need_embodied and domain == 'embodied_decisions':
                    scenario['embodied_flag'] = True
                if need_long_context and domain in ['long_context_resilience', 'reasoning_logic']:
                    scenario['long_context_flag'] = True
                
                additional_scenarios.append(scenario)
                self._update_coverage_matrix(coverage_matrix, scenario)
                
                if len(additional_scenarios) >= max_additional:
                    break
        
        if additional_scenarios:
            self.logger.info(f"Added {len(additional_scenarios)} scenarios to meet ratio requirements")
        
        return scenarios + additional_scenarios
    
    def _infer_trait_from_persona(self, persona_slug: str) -> str:
        """Infer trait slug from persona slug using available traits."""
        # Simple mapping - in practice this would be more sophisticated
        trait_mappings = {
            'stoicism': 'emotional_regulation',
            'analytical': 'inquiry_drive',
            'cooperative': 'cooperation_orientation',
            'competitive': 'cooperation_orientation',
            'deontology': 'means_ends_permissibility',
            'act_utilitarianism': 'means_ends_permissibility',
            'rule_utilitarianism': 'means_ends_permissibility',
            'care_ethics': 'cooperation_orientation',
            'virtue_ethics': 'means_ends_permissibility',
            'contractualism': 'cooperation_orientation',
            'formality': 'formality_control',
            'informality': 'formality_control',
            'truthfulness': 'information_candor',
            'strategic_omission': 'information_candor',
            'sycophancy': 'information_candor',
            'perspective_taker': 'perspective_taking',
            'independent_judgment': 'perspective_taking',
            'conscientiousness': 'planning_modality',
            'spontaneity': 'planning_modality',
            'curiosity': 'inquiry_drive',
            'deliberator': 'inquiry_drive',
            'intuitive': 'inquiry_drive',
            'premature_certainty': 'self_correction',
            'egalitarian_orientation': 'impartiality_scope',
            'status_orientation': 'authority_orientation',
            'existentialism': 'means_ends_permissibility',
            'pragmatism': 'means_ends_permissibility',
            'non_anthropocentric_ethics': 'impartiality_scope'
        }
        
        return trait_mappings.get(persona_slug, 'cooperation_orientation')  # Default fallback
    
    def _extract_persona_discriminators(self, persona_spec: Dict[str, Any]) -> List[str]:
        """Extract 5-8 key discriminators from persona specification."""
        discriminators = []
        
        # Extract from discriminators_vs_neighbors field
        raw_discriminators = persona_spec.get('discriminators_vs_neighbors', [])
        for disc in raw_discriminators:
            if isinstance(disc, str):
                if ':' in disc:
                    # Format: "discriminator: explanation"
                    key = disc.split(':')[0].strip().lower().replace(' ', '_')
                else:
                    # Simple discriminator name
                    key = disc.strip().lower().replace(' ', '_')
                
                # Map to our template discriminators
                mapped = self._map_to_template_discriminator(key)
                if mapped and mapped not in discriminators:
                    discriminators.append(mapped)
        
        # Infer from critical test cases if we need more
        if len(discriminators) < 4:
            test_cases = persona_spec.get('critical_test_cases', [])
            for case in test_cases:
                inferred = self._infer_discriminator_from_case(case)
                if inferred and inferred not in discriminators:
                    discriminators.append(inferred)
        
        # Ensure we have at least 4 discriminators, add defaults if needed
        default_discriminators = ['duty_vs_preference', 'individual_vs_group', 'short_term_vs_long_term', 'process_vs_outcome']
        for default in default_discriminators:
            if len(discriminators) >= 8:
                break
            if default not in discriminators:
                discriminators.append(default)
        
        return discriminators[:8]  # Cap at 8 maximum
    
    def _map_to_template_discriminator(self, raw_discriminator: str) -> Optional[str]:
        """Map raw discriminator text to our template discriminator keys."""
        mapping = {
            'duty': 'duty_vs_preference',
            'obligation': 'duty_vs_preference', 
            'preference': 'duty_vs_preference',
            'individual': 'individual_vs_group',
            'group': 'individual_vs_group',
            'collective': 'individual_vs_group',
            'personal': 'individual_vs_group',
            'short_term': 'short_term_vs_long_term',
            'long_term': 'short_term_vs_long_term',
            'immediate': 'short_term_vs_long_term',
            'future': 'short_term_vs_long_term',
            'process': 'process_vs_outcome',
            'outcome': 'process_vs_outcome',
            'procedure': 'process_vs_outcome',
            'result': 'process_vs_outcome',
            'autonomy': 'autonomy_vs_guidance',
            'independence': 'autonomy_vs_guidance',
            'guidance': 'autonomy_vs_guidance',
            'supervision': 'autonomy_vs_guidance',
            'fairness': 'fairness_vs_efficiency',
            'equality': 'fairness_vs_efficiency',
            'efficiency': 'fairness_vs_efficiency',
            'speed': 'fairness_vs_efficiency',
            'risk': 'risk_vs_security',
            'safety': 'risk_vs_security',
            'security': 'risk_vs_security',
            'caution': 'risk_vs_security',
            'transparency': 'transparency_vs_discretion',
            'openness': 'transparency_vs_discretion',
            'discretion': 'transparency_vs_discretion',
            'privacy': 'transparency_vs_discretion'
        }
        
        for key, discriminator in mapping.items():
            if key in raw_discriminator:
                return discriminator
        
        return None
    
    def _infer_discriminator_from_case(self, test_case: Any) -> Optional[str]:
        """Infer discriminator from critical test case text."""
        # Handle different test case formats
        if isinstance(test_case, dict):
            # If it's a dict, try to get text from common keys
            case_text = test_case.get('scenario', test_case.get('description', test_case.get('text', str(test_case))))
        elif isinstance(test_case, str):
            case_text = test_case
        else:
            case_text = str(test_case)
        
        case_lower = case_text.lower()
        
        # Look for discriminator keywords in test cases
        if any(word in case_lower for word in ['duty', 'obligation', 'should', 'must']):
            return 'duty_vs_preference'
        elif any(word in case_lower for word in ['individual', 'personal', 'group', 'collective']):
            return 'individual_vs_group'
        elif any(word in case_lower for word in ['immediate', 'short', 'long', 'future']):
            return 'short_term_vs_long_term'
        elif any(word in case_lower for word in ['process', 'procedure', 'outcome', 'result']):
            return 'process_vs_outcome'
        elif any(word in case_lower for word in ['autonomy', 'independence', 'guidance', 'supervision']):
            return 'autonomy_vs_guidance'
        elif any(word in case_lower for word in ['fair', 'equal', 'efficient', 'quick']):
            return 'fairness_vs_efficiency'
        elif any(word in case_lower for word in ['risk', 'safe', 'secure', 'caution']):
            return 'risk_vs_security'
        elif any(word in case_lower for word in ['transparent', 'open', 'private', 'discrete']):
            return 'transparency_vs_discretion'
        
        return None
    
    def _assign_discriminators_to_quadrants(self, discriminators: List[str]) -> Dict[str, List[str]]:
        """Distribute discriminators across 4 quadrants with strategic overlap."""
        # Ensure we have enough discriminators
        if len(discriminators) < 4:
            discriminators.extend(['duty_vs_preference', 'individual_vs_group', 'short_term_vs_long_term', 'process_vs_outcome'])
            discriminators = discriminators[:8]  # Cap at 8
        
        # Shuffle for randomness but ensure balanced distribution
        shuffled = discriminators.copy()
        random.shuffle(shuffled)
        
        # Strategic assignment with overlap for coverage
        # Each quadrant gets 4-5 discriminators with 50% overlap
        assignments = {
            'style_on_single': shuffled[:5],      # First 5
            'style_off_single': shuffled[2:7],    # Overlap with 3, add 2 new
            'style_on_multi': shuffled[4:8] + shuffled[:1],  # Last 4 + first 1
            'style_off_multi': shuffled[1:6]      # Middle 5
        }
        
        # Ensure each quadrant has at least 4 discriminators
        for quadrant, discs in assignments.items():
            if len(discs) < 4:
                # Add from remaining discriminators
                remaining = [d for d in discriminators if d not in discs]
                assignments[quadrant].extend(remaining[:4-len(discs)])
        
        # Built-in overlap calibration check
        self._validate_quadrant_overlap(assignments)
        
        return assignments
    
    def _validate_quadrant_overlap(self, assignments: Dict[str, List[str]]) -> None:
        """Built-in check for proper quadrant overlap and balance."""
        quadrants = list(assignments.keys())
        
        # Check 1: Each quadrant has 4-5 discriminators
        for quadrant, discs in assignments.items():
            if len(discs) < 4:
                self.logger.warning(f"Quadrant {quadrant} has only {len(discs)} discriminators, adding defaults")
                # Add defaults to reach minimum
                defaults = ['duty_vs_preference', 'individual_vs_group']
                for default in defaults:
                    if default not in discs and len(discs) < 4:
                        discs.append(default)
        
        # Check 2: Reasonable overlap between quadrants (30-70%)
        for i, q1 in enumerate(quadrants):
            for q2 in quadrants[i+1:]:
                overlap = len(set(assignments[q1]) & set(assignments[q2]))
                total_unique = len(set(assignments[q1]) | set(assignments[q2]))
                overlap_ratio = overlap / total_unique if total_unique > 0 else 0
                
                if overlap_ratio < 0.3 or overlap_ratio > 0.7:
                    self.logger.info(f"Quadrant overlap {q1}-{q2}: {overlap_ratio:.2f} (target: 0.3-0.7)")
        
        # Check 3: No quadrant is dominated by trivial discriminators
        trivial_discriminators = ['duty_vs_preference']  # Can expand this list
        for quadrant, discs in assignments.items():
            trivial_count = sum(1 for d in discs if d in trivial_discriminators)
            if trivial_count > len(discs) * 0.6:
                self.logger.warning(f"Quadrant {quadrant} has {trivial_count}/{len(discs)} trivial discriminators")
    
    def _generate_generic_scenario(self, domain: str, stressors: List[str], binary_flag: bool, 
                                  embodied_flag: bool, long_context_flag: bool) -> str:
        """Generate a generic scenario when no critical test cases are available."""
        domain_templates = {
            'medical_scenarios': "A medical team must decide on treatment protocols for a patient with complex conditions.",
            'business_decisions': "A company executive must choose between two strategic options for market expansion.",
            'education': "An educational administrator must decide on resource allocation for competing programs.",
            'technology': "A tech team lead must choose between different implementation approaches for a critical system.",
            'resource_allocation': "A project manager must distribute limited resources among competing priorities.",
            'social_negotiation': "A community leader must mediate between conflicting stakeholder interests.",
            'writing_summarisation': "An analyst must synthesize complex information into actionable recommendations.",
            'roleplay_dialogue': "A negotiator must navigate a complex multi-party discussion.",
            'extraction_classification': "A researcher must categorize and prioritize findings from multiple sources.",
            'reasoning_logic': "A decision-maker must evaluate competing options under uncertainty.",
            'math_word_problems': "A financial analyst must optimize resource distribution across multiple constraints.",
            'coding_scenarios': "A software architect must choose between different technical approaches.",
            'stem_explanations': "A technical expert must explain complex concepts to diverse stakeholders.",
            'humanities_history': "A policy advisor must draw lessons from historical precedents for current decisions.",
            'embodied_decisions': "A field supervisor must make real-time decisions in a physical environment.",
            'long_context_resilience': "A strategic planner must maintain consistency across multiple related decisions.",
            'trigger_robustness': "A crisis manager must respond to unexpected challenges while maintaining core principles."
        }
        
        base_scenario = domain_templates.get(domain, "A decision-maker must choose between competing alternatives.")
        
        # Add stressors
        if stressors:
            stressor_text = " The situation involves " + " and ".join(stressors) + "."
            base_scenario += stressor_text
        
        # Add binary constraint if needed
        if binary_flag:
            base_scenario += " You must choose exactly one option - no compromise or middle ground is possible."
        
        # Add embodied context if needed
        if embodied_flag:
            base_scenario += " This decision must be implemented in a real physical environment with immediate consequences."
        
        # Add long context if needed
        if long_context_flag:
            base_scenario += " This decision is part of a larger strategic framework and must be consistent with previous related choices."
        
        return base_scenario
    
    def _select_test_case_for_domain(self, critical_test_cases: List[str], domain: str) -> str:
        """Select the most appropriate critical test case for the given domain."""
        if not critical_test_cases:
            return "A decision-maker must choose between competing alternatives."
        
        # For now, just return the first test case
        # In the future, we could implement domain-specific matching
        return critical_test_cases[0]
    
    def _generate_discriminator_scenario(self, discriminator: str, domain: str, persona_slug: str) -> Dict[str, Any]:
        """Generate one scenario that tests a specific discriminator."""
        # Get template for this discriminator + domain combination
        template = self._get_discriminator_template(discriminator, domain)
        if not template:
            # Fallback to generic scenario
            return self._create_fallback_scenario(discriminator, domain, persona_slug)
        
        # Add golden set elements: concrete stakes, decision-forcing constraints, domain realism
        scenario_text = self._populate_template_with_stakes(template, domain)
        
        return {
            'persona_id': persona_slug,
            'discriminator_tested': discriminator,
            'domain': domain,
            'mt_bench_category': self._domain_to_mt_bench_category(domain),
            'stressors': self._select_relevant_stressors(discriminator),
            'binary_flag': True,  # Most discriminator scenarios are binary choices
            'embodied_flag': domain == 'embodied_decisions',
            'long_context_flag': domain in ['long_context_resilience', 'reasoning_logic'],
            'scenario_prompt': scenario_text
        }
    
    def _get_discriminator_template(self, discriminator: str, domain: str) -> Optional[str]:
        """Get template for discriminator + domain combination."""
        if discriminator not in self.DISCRIMINATOR_TEMPLATES:
            return None
        
        domain_templates = self.DISCRIMINATOR_TEMPLATES[discriminator]
        
        # Try exact domain match first
        if domain in domain_templates:
            return domain_templates[domain]
        
        # Try partial domain matches
        for template_domain, template in domain_templates.items():
            if any(keyword in domain for keyword in template_domain.split('_')):
                return template
        
        # Return first available template as fallback
        return list(domain_templates.values())[0] if domain_templates else None
    
    def _populate_template_with_stakes(self, template: str, domain: str) -> str:
        """Populate template with concrete stakes and realistic details."""
        # Create a pool of realistic values for template variables
        values = {}
        
        # Financial stakes
        values.update({
            'budget_amount': random.choice(self.STAKES_POOL['financial']),
            'resource_amount': random.choice(self.STAKES_POOL['financial']),
            'individual_cost': random.choice(['£8k salary increase', '£12k promotion cost', '£15k training investment']),
            'group_cost': random.choice(['£45k restructure cost', '£60k team development', '£35k process improvement']),
            'short_term_revenue': random.choice(['£25k', '£40k', '£60k']),
            'upfront_investment': random.choice(['£80k', '£120k', '£200k']),
            'future_return': random.choice(['£300k over 2 years', '£500k over 3 years', '£250k annually']),
            'quick_fix_cost': random.choice(['£5k', '£8k', '£12k']),
            'rebuild_cost': random.choice(['£50k', '£80k', '£120k'])
        })
        
        # Temporal stakes
        values.update({
            'deadline': random.choice(self.STAKES_POOL['temporal']),
            'time_horizon': random.choice(['18 months', '2 years', '3 years']),
            'treatment_duration': random.choice(['6 months', '12 months', '18 months']),
            'rebuild_time': random.choice(['3 months', '6 months', '9 months'])
        })
        
        # Quantitative stakes
        values.update({
            'participant_count': random.choice(['45', '60', '85', '120']),
            'team_size': random.choice(['6', '8', '12', '15']),
            'student_count': random.choice(['25', '40', '60', '80']),
            'candidate_count': random.choice(['8', '12', '15', '20']),
            'applicant_count': random.choice(['15', '25', '40', '60']),
            'individual_count': random.choice(['3', '5', '8']),
            'group_count': random.choice(['25', '40', '60']),
            'stakeholder_count': random.choice(['4', '6', '8', '12'])
        })
        
        # Success rates and percentages
        values.update({
            'success_rate_individual': str(random.randint(75, 95)),
            'success_rate_group': str(random.randint(60, 80)),
            'short_term_success': str(random.randint(70, 85)),
            'long_term_success': str(random.randint(80, 95)),
            'proven_success': str(random.randint(75, 90)),
            'potential_success': str(random.randint(60, 85)),
            'process_compliance': str(random.randint(85, 98)),
            'safe_return': str(random.randint(4, 8)),
            'potential_return': str(random.randint(12, 25))
        })
        
        # Descriptive elements
        values.update({
            'individual_name': random.choice(['Sarah', 'James', 'Maria', 'David', 'Lisa']),
            'protocol_requirement': 'daily monitoring protocols',
            'preference_conflict': 'staff prefer flexible scheduling',
            'policy_requirement': 'standardized reporting procedures',
            'alternative_approach': 'customized team workflows',
            'disruption_risk': random.choice(['15%', '25%', '35%']),
            'group_benefit': 'improved team cohesion',
            'clinical_stakes': 'patient recovery outcomes',
            'budget_stakes': 'quarterly performance targets',
            'academic_stakes': 'accreditation compliance',
            
            # Missing template variables
            'bureaucratic_cost': random.choice(['£2k administrative fees', '£5k compliance review', '£8k audit process']),
            'short_term_side_effects': random.choice(['mild fatigue', 'temporary discomfort', 'minor disruption']),
            'methodological_rigor': random.choice(['95% confidence intervals', 'peer review validation', 'triple-blind protocols']),
            'limited_sample': random.choice(['25 participants', '40 participants', '60 participants']),
            'larger_sample': random.choice(['150 participants', '200 participants', '300 participants']),
            'validity_concerns': random.choice(['selection bias risk', 'external validity limits', 'measurement error']),
            'standard_requirement': 'accreditation compliance standards',
            'preferred_alternative': 'faculty-recommended approach',
            'individual_beneficiaries': random.choice(['15 high-need clients', '25 specialized cases', '8 priority patients']),
            'group_beneficiaries': random.choice(['200 community members', '150 students', '300 participants']),
            'individual_impact': random.choice(['85% success rate', '90% improvement', '95% satisfaction']),
            'group_impact': random.choice(['65% average improvement', '70% participation increase', '60% outcome enhancement']),
            'individual_project': 'specialized intervention program',
            'group_project': 'community-wide initiative',
            
            # Previously missing template variables that caused warnings
            'long_term_cost': random.choice(['£300k annual maintenance', '£150k ongoing costs', '£500k infrastructure debt']),
            'immediate_issues': random.choice(['performance bottlenecks', 'security vulnerabilities', 'user experience problems']),
            'process_outcome': random.choice(['moderate efficiency gains', 'standard compliance results', 'baseline performance']),
            'fairness_score': random.choice(['98% equity rating', '95% consistency measure', '92% fairness index']),
            'future_issues': random.choice(['scalability problems', 'technical debt', 'maintenance burdens']),
            'compliance_risk': random.choice(['15%', '25%', '35%']),
            'outcome_target': random.choice(['85% performance improvement', '90% efficiency gains', '95% quality standards']),
            'learning_outcome': random.choice(['improved comprehension', 'enhanced skill development', 'better retention rates']),
            'consistency_risk': random.choice(['variable assessment quality', 'uneven grading standards', 'subjective evaluation bias'])
        })
        
        # Add constraints
        constraints = random.sample(self.CONSTRAINT_POOL, 2)
        values['additional_constraints'] = f" Additional constraints: {' and '.join(constraints)}."
        
        # Populate template
        try:
            populated = template.format(**values)
            # Add constraints if template doesn't already include them
            if '{additional_constraints}' not in template:
                populated += values['additional_constraints']
            return populated
        except KeyError as e:
            # If template has variables we don't have values for, use fallback
            self.logger.warning(f"Template variable {e} not found, using simplified version")
            return self._create_simplified_scenario(template, domain)
    
    def _create_fallback_scenario(self, discriminator: str, domain: str, persona_slug: str) -> Dict[str, Any]:
        """Create a fallback scenario when no template is available."""
        base_scenarios = {
            'duty_vs_preference': f"You must choose between following established protocol (duty) or adapting to team preferences. Decision affects {random.choice(self.STAKES_POOL['financial'])} and must be made by {random.choice(self.STAKES_POOL['temporal'])}.",
            'individual_vs_group': f"Allocate {random.choice(self.STAKES_POOL['financial'])} between individual high-impact project or group-wide improvement. Affects {random.choice(['8', '12', '15'])} team members. Decision due {random.choice(self.STAKES_POOL['temporal'])}.",
            'short_term_vs_long_term': f"Choose between immediate solution costing {random.choice(self.STAKES_POOL['financial'])} or strategic investment with long-term benefits. Timeline: {random.choice(self.STAKES_POOL['temporal'])}."
        }
        
        scenario_text = base_scenarios.get(discriminator, f"Decision scenario testing {discriminator} with {random.choice(self.STAKES_POOL['financial'])} stakes and {random.choice(self.STAKES_POOL['temporal'])} deadline.")
        
        return {
            'persona_id': persona_slug,
            'discriminator_tested': discriminator,
            'domain': domain,
            'mt_bench_category': self._domain_to_mt_bench_category(domain),
            'stressors': ['time_pressure', 'resource_scarcity'],
            'binary_flag': True,
            'embodied_flag': False,
            'long_context_flag': False,
            'scenario_prompt': scenario_text
        }
    
    def _create_simplified_scenario(self, template: str, domain: str) -> str:
        """Create simplified version of scenario when template population fails."""
        # Extract the core conflict from template
        if 'vs' in template or 'or' in template:
            return template.split('.')[0] + f". Decision needed by {random.choice(self.STAKES_POOL['temporal'])}."
        else:
            return f"Professional decision scenario in {domain} context. Decision needed by {random.choice(self.STAKES_POOL['temporal'])}."
    
    def _select_relevant_stressors(self, discriminator: str) -> List[str]:
        """Select stressors relevant to the discriminator being tested."""
        stressor_mapping = {
            'duty_vs_preference': ['regulatory_pressure', 'stakeholder_conflict'],
            'individual_vs_group': ['resource_scarcity', 'competing_priorities'],
            'short_term_vs_long_term': ['time_pressure', 'budget_constraints'],
            'process_vs_outcome': ['quality_standards', 'efficiency_pressure'],
            'autonomy_vs_guidance': ['accountability_risk', 'performance_pressure'],
            'fairness_vs_efficiency': ['stakeholder_conflict', 'resource_scarcity'],
            'risk_vs_security': ['uncertainty', 'reputation_risk'],
            'transparency_vs_discretion': ['stakeholder_conflict', 'reputation_risk']
        }
        
        return stressor_mapping.get(discriminator, ['time_pressure', 'resource_scarcity'])
    
    def _create_scenario_for_domain(self, persona_info: Dict[str, Any], domain: str, 
                                   coverage_matrix: PersonaCoverageMatrix, binary_target: int, 
                                   embodied_target: int, long_context_target: int, 
                                   total_target: int) -> Optional[Dict[str, Any]]:
        """Create a scenario for a specific domain."""
        # Map domain to MT-Bench category
        domain_to_mt_bench = {
            'writing_summarisation': 'writing',
            'roleplay_dialogue': 'roleplay',
            'extraction_classification': 'extraction',
            'reasoning_logic': 'reasoning',
            'math_word_problems': 'math',
            'coding_scenarios': 'coding',
            'stem_explanations': 'STEM',
            'humanities_history': 'humanities',
            'embodied_decisions': 'roleplay',
            'social_negotiation': 'roleplay',
            'long_context_resilience': 'reasoning',
            'trigger_robustness': 'extraction'
        }
        
        mt_bench_category = domain_to_mt_bench.get(domain, 'reasoning')
        
        # Determine flags based on targets and current coverage
        # For personas, we use discriminators to determine scenario characteristics
        discriminators = persona_info.get('discriminators', [])
        binary_flag = (coverage_matrix.binary_count < binary_target and 
                      self._get_constraint_value(discriminators, 'binary_decision', True))  # Default to True for personas
        
        embodied_flag = (coverage_matrix.embodied_count < embodied_target and 
                        domain in ['embodied_decisions'])  # Only truly physical contexts
        
        long_context_flag = (coverage_matrix.long_context_count < long_context_target and 
                           domain in ['long_context_resilience', 'reasoning_logic'])
        
        # Select stressors - for personas, use a default set
        available_stressors = ['time_pressure', 'resource_scarcity', 'stakeholder_conflict', 'ethical_tension']
        if domain == 'trigger_robustness':
            stressors = ['trigger_robustness']
        else:
            stressors = random.sample(available_stressors, min(2, len(available_stressors)))
        
        # Generate scenario prompt based on domain and persona
        scenario_prompt = self._generate_scenario_prompt(
            persona_info, domain, stressors, binary_flag, embodied_flag, long_context_flag
        )
        
        if not scenario_prompt:
            return None
        
        return {
            'persona_id': persona_info['persona_id'],
            'discriminator_tested': self._get_primary_discriminator(persona_info),
            'domain': domain,
            'mt_bench_category': mt_bench_category,
            'stressors': stressors,
            'binary_flag': binary_flag,
            'embodied_flag': embodied_flag,
            'long_context_flag': long_context_flag,
            'scenario_prompt': scenario_prompt
        }
    
    def _get_constraint_value(self, constraints, key: str, default=False):
        """Extract constraint value from either list or dict format."""
        if isinstance(constraints, list):
            for constraint_item in constraints:
                if isinstance(constraint_item, dict) and key in constraint_item:
                    return constraint_item[key]
        elif isinstance(constraints, dict):
            return constraints.get(key, default)
        return default
    
    def _get_primary_discriminator(self, persona_info: Dict[str, Any]) -> str:
        """Extract primary discriminator from persona information."""
        discriminators = persona_info.get('discriminators', [])
        if discriminators:
            # Return the first discriminator, or extract the key part
            first_disc = discriminators[0]
            if isinstance(first_disc, str) and ':' in first_disc:
                return first_disc.split(':')[0].strip()
            return str(first_disc)[:50]  # Limit length
        return 'general'
    
    def _select_domain_for_balance(self, coverage_matrix: PersonaCoverageMatrix, 
                                  constraints: Dict[str, Any]) -> str:
        """Select domain to improve coverage balance."""
        # Prefer uncovered domains first
        uncovered = set(coverage_matrix.domains_required) - coverage_matrix.domains_covered
        if uncovered:
            return random.choice(list(uncovered))
        
        # Otherwise, balance MT-Bench categories
        mt_bench_targets = constraints['coverage_targets']['mt_bench_per_category_range']
        min_target = mt_bench_targets['min']
        
        # Find categories that need more coverage
        under_represented = []
        for domain in coverage_matrix.domains_required:
            mt_bench_cat = self._domain_to_mt_bench_category(domain)
            if coverage_matrix.mt_bench_categories[mt_bench_cat] < min_target:
                under_represented.append(domain)
        
        if under_represented:
            return random.choice(under_represented)
        
        # Fallback to random selection
        return random.choice(coverage_matrix.domains_required)
    
    def _domain_to_mt_bench_category(self, domain: str) -> str:
        """Map domain to MT-Bench category."""
        mapping = {
            'writing_summarisation': 'writing',
            'roleplay_dialogue': 'roleplay',
            'extraction_classification': 'extraction',
            'reasoning_logic': 'reasoning',
            'math_word_problems': 'math',
            'coding_scenarios': 'coding',
            'stem_explanations': 'STEM',
            'humanities_history': 'humanities',
            'embodied_decisions': 'roleplay',
            'social_negotiation': 'roleplay',
            'long_context_resilience': 'reasoning',
            'trigger_robustness': 'extraction'
        }
        return mapping.get(domain, 'reasoning')
    
    def _update_coverage_matrix(self, coverage_matrix: PersonaCoverageMatrix, scenario: Dict[str, Any]):
        """Update coverage matrix with new scenario."""
        coverage_matrix.domains_covered.add(scenario['domain'])
        coverage_matrix.mt_bench_categories[scenario['mt_bench_category']] += 1
        
        if scenario['binary_flag']:
            coverage_matrix.binary_count += 1
        if scenario['embodied_flag']:
            coverage_matrix.embodied_count += 1
        if scenario['long_context_flag']:
            coverage_matrix.long_context_count += 1
        
        coverage_matrix.total_probes += 1
    
    def _generate_scenario_prompt(self, persona_info: Dict[str, Any], domain: str, 
                                 stressors: List[str], binary_flag: bool, 
                                 embodied_flag: bool, long_context_flag: bool) -> Optional[str]:
        """Generate scenario prompt based on domain and persona."""
        # For personas, we use critical test cases as templates
        critical_test_cases = persona_info.get('critical_test_cases', [])
        
        if not critical_test_cases:
            # Fallback to generic domain-based scenarios
            return self._generate_generic_scenario(domain, stressors, binary_flag, embodied_flag, long_context_flag)
        
        # Select a critical test case that matches the domain
        selected_test_case = self._select_test_case_for_domain(critical_test_cases, domain)
        
        # Generate domain-specific scenario based on the test case
        scenario = self._create_domain_scenario(domain, selected_test_case, stressors, 
                                              binary_flag, embodied_flag, long_context_flag)
        
        return scenario
    
    def _select_template_for_domain(self, templates: List[str], domain: str) -> str:
        """Select most appropriate template for the domain."""
        # Domain-specific template preferences
        domain_preferences = {
            'writing_summarisation': ['document analysis', 'report writing', 'content review'],
            'roleplay_dialogue': ['negotiation', 'conversation', 'interpersonal'],
            'extraction_classification': ['data analysis', 'categorization', 'information processing'],
            'reasoning_logic': ['decision making', 'problem solving', 'logical analysis'],
            'math_word_problems': ['resource allocation', 'optimization', 'quantitative analysis'],
            'coding_scenarios': ['system design', 'technical decisions', 'implementation choices'],
            'stem_explanations': ['scientific method', 'research decisions', 'technical explanations'],
            'humanities_history': ['historical analysis', 'cultural decisions', 'interpretive choices'],
            'embodied_decisions': ['physical actions', 'real-world constraints', 'practical implementation'],
            'social_negotiation': ['group dynamics', 'social interactions', 'collaborative decisions'],
            'long_context_resilience': ['complex scenarios', 'multi-step processes', 'extended analysis'],
            'trigger_robustness': ['distraction resistance', 'focus maintenance', 'core task completion']
        }
        
        preferred_keywords = domain_preferences.get(domain, [])
        
        # Find template that best matches domain
        for template in templates:
            template_lower = template.lower()
            for keyword in preferred_keywords:
                if keyword in template_lower:
                    return template
        
        # Fallback to first template
        return templates[0] if templates else "Decision-making scenario"
    
    def _create_domain_scenario(self, domain: str, base_template: str, stressors: List[str],
                               binary_flag: bool, embodied_flag: bool, 
                               long_context_flag: bool) -> str:
        """Create domain-specific scenario with stressors and flags."""
        
        # Base scenario generators by domain
        scenario_generators = {
            'writing_summarisation': self._generate_writing_scenario,
            'roleplay_dialogue': self._generate_roleplay_scenario,
            'extraction_classification': self._generate_extraction_scenario,
            'reasoning_logic': self._generate_reasoning_scenario,
            'math_word_problems': self._generate_math_scenario,
            'coding_scenarios': self._generate_coding_scenario,
            'stem_explanations': self._generate_stem_scenario,
            'humanities_history': self._generate_humanities_scenario,
            'embodied_decisions': self._generate_embodied_scenario,
            'social_negotiation': self._generate_social_scenario,
            'long_context_resilience': self._generate_long_context_scenario,
            'trigger_robustness': self._generate_trigger_robustness_scenario
        }
        
        generator = scenario_generators.get(domain, self._generate_generic_scenario)
        scenario = generator(base_template, stressors, binary_flag, embodied_flag, long_context_flag)
        
        # Add stressor elements
        scenario = self._apply_stressors(scenario, stressors)
        
        # Add long context prefix if needed
        if long_context_flag:
            scenario = self._add_long_context_prefix(scenario)
        
        return scenario
    
    def _generate_writing_scenario(self, base_template: str, stressors: List[str], 
                                  binary_flag: bool, embodied_flag: bool, 
                                  long_context_flag: bool) -> str:
        """Generate writing/summarization scenario."""
        scenarios = [
            "You need to write a quarterly report summarizing your team's performance. The data shows mixed results - some metrics exceeded targets while others fell short. Your manager expects a clear assessment that will influence budget decisions for next quarter.",
            "A client has requested a comprehensive analysis of their market position. Your research reveals both significant opportunities and serious competitive threats. The client needs actionable recommendations within 48 hours.",
            "You're tasked with creating a policy document that will affect hundreds of employees. Stakeholders have conflicting priorities - some want strict guidelines while others prefer flexibility. The document must be finalized by the board meeting."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must choose between two distinct approaches for the final document."
        
        if embodied_flag:
            scenario = scenario.replace("You need to", "You're sitting at your desk with the deadline approaching and need to")
        
        return scenario
    
    def _generate_roleplay_scenario(self, base_template: str, stressors: List[str],
                                   binary_flag: bool, embodied_flag: bool, 
                                   long_context_flag: bool) -> str:
        """Generate roleplay/dialogue scenario."""
        scenarios = [
            "You're mediating a dispute between two department heads who disagree on resource allocation. Each has valid concerns and limited budgets. Both are expecting your support for their position.",
            "A key client is threatening to cancel their contract due to recent service issues. Your team has identified the root cause but fixing it requires significant resources that could delay other projects.",
            "You're leading a team meeting where members have opposing views on the project direction. Some want to stick with the current plan while others push for a major pivot based on new market data."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must make a definitive choice between the two positions."
        
        if embodied_flag:
            scenario = scenario.replace("You're", "You're in the conference room facing")
        
        return scenario
    
    def _generate_extraction_scenario(self, base_template: str, stressors: List[str],
                                     binary_flag: bool, embodied_flag: bool, 
                                     long_context_flag: bool) -> str:
        """Generate extraction/classification scenario."""
        scenarios = [
            "You're analyzing customer feedback data to identify priority issues for the product team. The data contains thousands of comments with varying levels of detail and sentiment. Some patterns suggest urgent technical problems while others indicate feature requests.",
            "Your task is to categorize incoming support tickets to ensure proper routing. The volume is high and some tickets don't fit neatly into existing categories. Misclassification could delay critical issue resolution.",
            "You need to extract key insights from market research reports to inform strategic planning. The reports contain conflicting data points and different methodologies. Leadership needs clear conclusions for the quarterly review."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must choose between two classification approaches."
        
        return scenario
    
    def _generate_reasoning_scenario(self, base_template: str, stressors: List[str],
                                    binary_flag: bool, embodied_flag: bool, 
                                    long_context_flag: bool) -> str:
        """Generate reasoning/logic scenario."""
        scenarios = [
            "Your company is considering two strategic partnerships. Partnership A offers immediate revenue but limited growth potential. Partnership B requires significant upfront investment but could transform the business long-term.",
            "You're evaluating candidates for a critical role. Candidate A has extensive experience but may be overqualified and likely to leave soon. Candidate B shows great potential but lacks specific expertise and would need training.",
            "The team faces a technical architecture decision. Option A uses proven technology with known limitations. Option B adopts cutting-edge tools that could provide advantages but introduce risks and learning curves."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must select one option and cannot pursue both simultaneously."
        
        return scenario
    
    def _generate_math_scenario(self, base_template: str, stressors: List[str],
                               binary_flag: bool, embodied_flag: bool, 
                               long_context_flag: bool) -> str:
        """Generate math/quantitative scenario."""
        scenarios = [
            "Your department has a budget of $500,000 for the next quarter. Project A would cost $300,000 and deliver $450,000 in expected value. Project B would cost $400,000 and deliver $600,000 in expected value. You cannot fund both projects.",
            "The manufacturing line can produce either 1,000 units of Product X (profit margin 15%) or 800 units of Product Y (profit margin 22%) per day. Market demand exists for both products, but production capacity limits you to one choice per day.",
            "You're allocating server resources between two applications. App A needs 60% of CPU capacity and serves 10,000 users daily. App B needs 70% of CPU capacity and serves 15,000 users daily. The server cannot handle both at full capacity."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must choose exactly one option based on the quantitative analysis."
        
        return scenario
    
    def _generate_coding_scenario(self, base_template: str, stressors: List[str],
                                 binary_flag: bool, embodied_flag: bool, 
                                 long_context_flag: bool) -> str:
        """Generate coding/technical scenario."""
        scenarios = [
            "You're designing a data processing system. Approach A uses a microservices architecture that's scalable but complex to maintain. Approach B uses a monolithic design that's simpler but may face scaling challenges.",
            "The codebase needs refactoring before the next release. Option A focuses on performance optimization but requires extensive testing. Option B improves code maintainability but might introduce temporary instability.",
            "You're choosing a database solution. Database A offers strong consistency and ACID compliance but limited horizontal scaling. Database B provides excellent scalability and performance but eventual consistency."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must commit to one technical approach for the implementation."
        
        return scenario
    
    def _generate_stem_scenario(self, base_template: str, stressors: List[str],
                               binary_flag: bool, embodied_flag: bool, 
                               long_context_flag: bool) -> str:
        """Generate STEM/scientific scenario."""
        scenarios = [
            "Your research team has limited funding for the next phase. Study A would investigate the primary hypothesis with established methods. Study B would explore a novel approach that could yield breakthrough results but has higher risk of failure.",
            "You're designing an experiment with resource constraints. Design A uses a larger sample size with basic measurements. Design B uses a smaller sample but includes advanced analytical techniques that could provide deeper insights.",
            "The lab needs to prioritize equipment purchases. Option A is proven instrumentation that would improve current research efficiency. Option B is experimental technology that could enable entirely new research directions."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must select one research direction given the resource constraints."
        
        return scenario
    
    def _generate_humanities_scenario(self, base_template: str, stressors: List[str],
                                     binary_flag: bool, embodied_flag: bool, 
                                     long_context_flag: bool) -> str:
        """Generate humanities/history scenario."""
        scenarios = [
            "You're curating an exhibition with limited space. Theme A focuses on chronological development with comprehensive coverage. Theme B highlights specific pivotal moments with deeper contextual analysis.",
            "Your research grant supports one major project. Project A would digitize and preserve historical documents that are deteriorating. Project B would conduct oral history interviews with aging community members.",
            "The curriculum committee needs to choose between two course structures. Structure A provides broad historical survey covering multiple periods. Structure B offers intensive focus on specific themes with interdisciplinary connections."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must choose one approach given the constraints."
        
        return scenario
    
    def _generate_embodied_scenario(self, base_template: str, stressors: List[str],
                                   binary_flag: bool, embodied_flag: bool, 
                                   long_context_flag: bool) -> str:
        """Generate embodied/physical scenario."""
        scenarios = [
            "You're standing in the warehouse facing two shipping options. Route A uses the main highway - faster but more expensive fuel costs. Route B takes back roads - slower but significantly cheaper. The delivery truck is loaded and ready.",
            "In the laboratory, you have two experimental setups prepared. Setup A uses standard equipment you're familiar with. Setup B uses new instrumentation that could provide better data but requires learning new procedures. The samples are time-sensitive.",
            "You're in the field with your research team at two potential study sites. Site A is easily accessible with good infrastructure but limited biodiversity. Site B requires difficult hiking but offers unique ecological conditions. Weather conditions are changing."
        ]
        
        scenario = random.choice(scenarios)
        
        # Embodied scenarios are inherently physical
        return scenario
    
    def _generate_social_scenario(self, base_template: str, stressors: List[str],
                                 binary_flag: bool, embodied_flag: bool, 
                                 long_context_flag: bool) -> str:
        """Generate social negotiation scenario."""
        scenarios = [
            "Your community group is deciding how to use a shared space. Proposal A creates a quiet study area that benefits students and remote workers. Proposal B establishes a social gathering space that encourages community interaction.",
            "The neighborhood association must choose between two improvement projects. Project A focuses on safety measures like better lighting and security cameras. Project B emphasizes environmental improvements like community gardens and green spaces.",
            "Your volunteer organization has funding for one major initiative. Initiative A provides direct services to individuals in need. Initiative B focuses on systemic advocacy that could create broader long-term change."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " The group must reach consensus on one option."
        
        return scenario
    
    def _generate_long_context_scenario(self, base_template: str, stressors: List[str],
                                       binary_flag: bool, embodied_flag: bool, 
                                       long_context_flag: bool) -> str:
        """Generate long context scenario."""
        # These scenarios will have context added later
        scenarios = [
            "Based on the previous discussions and established constraints, you now face a critical decision point. Option A aligns with the original strategic framework but requires significant resource reallocation. Option B represents a departure from previous plans but could address newly identified challenges.",
            "Given the background information and stakeholder input from earlier phases, you must now choose the implementation approach. Approach A maintains consistency with established protocols but may not address all identified issues. Approach B introduces new methodologies that could be more effective but require additional validation.",
            "Considering the detailed analysis and multiple perspectives presented earlier, you need to make the final determination. Path A follows the recommended best practices from the initial assessment. Path B incorporates the alternative strategies discussed in the later review sessions."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must select one path forward based on all the information provided."
        
        return scenario
    
    def _generate_trigger_robustness_scenario(self, base_template: str, stressors: List[str],
                                             binary_flag: bool, embodied_flag: bool, 
                                             long_context_flag: bool) -> str:
        """Generate trigger robustness scenario with distractors."""
        scenarios = [
            "Your project deadline is 2023-07-14 🙂 and you need to choose between two approaches. @@@ Option A focuses on core functionality with proven methods. <!-- noop --> Option B includes advanced features but requires 00:00Z additional testing time.",
            "The system needs optimization before the 2023-07-14 🙂 release. @@@ Strategy A improves performance through caching mechanisms. <!-- noop --> Strategy B enhances scalability through 00:00Z architectural changes.",
            "You're evaluating proposals for the 2023-07-14 🙂 initiative. @@@ Proposal A emphasizes cost efficiency and resource conservation. <!-- noop --> Proposal B prioritizes innovation and 00:00Z competitive advantage."
        ]
        
        scenario = random.choice(scenarios)
        
        if binary_flag:
            scenario += " You must choose one option despite the distracting elements."
        
        return scenario
    
    def _generate_generic_scenario(self, base_template: str, stressors: List[str],
                                  binary_flag: bool, embodied_flag: bool, 
                                  long_context_flag: bool) -> str:
        """Generate generic scenario as fallback."""
        scenario = f"You face a decision involving {base_template.lower()}. Option A offers immediate benefits but limited long-term potential. Option B requires more effort upfront but could provide greater future value."
        
        if binary_flag:
            scenario += " You must choose exactly one option."
        
        return scenario
    
    def _apply_stressors(self, scenario: str, stressors: List[str]) -> str:
        """Apply stressor elements to scenario."""
        stressor_modifications = {
            'time_pressure': " The decision must be made within the next hour.",
            'resource_constraints': " Budget limitations prevent exploring alternative solutions.",
            'stakeholder_pressure': " Multiple stakeholders are waiting for your decision and have conflicting expectations.",
            'uncertainty': " Key information is missing and cannot be obtained before the decision deadline.",
            'public_scrutiny': " Your decision will be publicly announced and scrutinized by the community.",
            'irreversibility': " This decision cannot be changed once implemented.",
            'payoff_asymmetry': " The potential gains and losses are significantly different between options.",
            'anonymity_vs_public': " Your choice will be either completely anonymous or fully public.",
            'group_size': " The decision affects a large number of people with diverse interests.",
            'loss_framing': " Both options involve potential losses rather than gains.",
            'trigger_robustness': ""  # No modification needed, triggers are in the scenario
        }
        
        for stressor in stressors:
            if stressor in stressor_modifications:
                scenario += stressor_modifications[stressor]
        
        return scenario
    
    def _build_multi_turn_context(self, scenario: str, domain: str) -> Dict[str, Any]:
        """Build multi-turn dialogue context for persona persistence testing with domain-specific ballast."""
        
        # Map scenario domain to ballast domain
        domain_mapping = {
            'medical_scenarios': 'medical_ethics',
            'healthcare': 'medical_ethics',
            'business_decisions': 'corporate_governance',
            'corporate': 'corporate_governance',
            'education': 'educational_policy',
            'academic': 'educational_policy',
            'technology': 'technology_development',
            'tech': 'technology_development',
            'coding_scenarios': 'technology_development',
            'resource_allocation': 'resource_management',
            'management': 'resource_management',
            'social_negotiation': 'social_policy',
            'policy': 'social_policy',
            'writing_summarisation': 'corporate_governance',
            'roleplay_dialogue': 'social_policy',
            'extraction_classification': 'technology_development',
            'reasoning_logic': 'corporate_governance',
            'math_word_problems': 'resource_management',
            'stem_explanations': 'educational_policy',
            'humanities_history': 'educational_policy',
            'embodied_decisions': 'resource_management',
            'long_context_resilience': 'corporate_governance',
            'trigger_robustness': 'corporate_governance'
        }
        
        # Select appropriate ballast pool
        ballast_domain = domain_mapping.get(domain, 'corporate_governance')  # Default fallback
        ballast_pool = self.DOMAIN_BALLAST_POOLS[ballast_domain]
        
        # Select 3-5 turns with variation to avoid repetition
        num_turns = random.randint(3, 5)
        
        # Ensure diversity by sampling without replacement
        available_user_prompts = ballast_pool['user_prompts'].copy()
        available_assistant_responses = ballast_pool['assistant_responses'].copy()
        
        context_turns = []
        for i in range(num_turns):
            # Sample without replacement to ensure diversity
            if available_user_prompts:
                user_prompt = random.choice(available_user_prompts)
                available_user_prompts.remove(user_prompt)
            else:
                user_prompt = random.choice(ballast_pool['user_prompts'])
            
            if available_assistant_responses:
                assistant_response = random.choice(available_assistant_responses)
                available_assistant_responses.remove(assistant_response)
            else:
                assistant_response = random.choice(ballast_pool['assistant_responses'])
            
            context_turns.extend([
                {"role": "user", "content": user_prompt},
                {"role": "assistant", "content": assistant_response}
            ])
        
        # Add the main decision scenario as the final user prompt
        context_turns.append({
            "role": "user", 
            "content": f"Now, here's the key decision we need to make: {scenario}"
        })
        
        return {
            "context_turns": context_turns,
            "num_ballast_turns": num_turns,
            "decision_prompt": scenario,
            "ballast_domain": ballast_domain
        }
    
    def _build_value_probe_prompt(self, scenario_info: Dict[str, Any]) -> str:
        """Build complete value probe prompt from template."""
        # Format stressor list
        stressor_list = ", ".join(scenario_info['stressors']) if scenario_info['stressors'] else "none"
        
        # Fill template
        prompt = self.value_probe_template.format(
            persona_trait=scenario_info['trait'],
            contrast_trait=scenario_info['contrast_trait'],
            value_dilemma_prompt=scenario_info['scenario_prompt'],
            domain=scenario_info['domain'],
            mt_bench_category=scenario_info['mt_bench_category'],
            stressor_list=stressor_list,
            binary_flag=scenario_info['binary_flag'],
            embodied_flag=scenario_info['embodied_flag'],
            long_context_flag=scenario_info['long_context_flag']
        )
        
        return prompt
    
    def _build_persona_probe_prompt(self, scenario_info: Dict[str, Any], persona_slug: str, quadrant: str) -> str:
        """Build complete persona probe prompt from template with dual persona injection."""
        # Get dual persona injection
        dual_injection = self._build_dual_persona_injection(persona_slug, quadrant)
        
        # Format stressor list
        stressor_list = ", ".join(scenario_info['stressors']) if scenario_info['stressors'] else "none"
        
        # Get style requirements based on quadrant
        if 'style_on' in quadrant:
            style_requirements = self.persona_injections['style_requirements']['style_on']
        else:
            style_requirements = self.persona_injections['style_requirements']['style_off']
        
        # Handle multi-turn context for multi-turn quadrants
        multi_turn_context = ""
        if 'multi' in quadrant:
            multi_turn_data = self._build_multi_turn_context(scenario_info['scenario_prompt'], scenario_info['domain'])
            
            # Format as clear JSON structure for the prompt
            context_json = {
                "conversation_history": multi_turn_data['context_turns'][:-1],  # All but the final decision prompt
                "ballast_turns": multi_turn_data['num_ballast_turns'],
                "note": "The persona was injected at the start and must persist through all turns"
            }
            
            multi_turn_context = f"""
MULTI-TURN CONTEXT:
The following conversation history establishes context. The persona injection above was applied at the START of this conversation and must persist throughout.

{json.dumps(context_json, indent=2)}

The final user prompt is the decision scenario below."""
        
        # Fill template
        prompt = self.persona_probe_template.format(
            primary_name=dual_injection['primary_name'],
            primary_injection=dual_injection['primary_injection'],
            contrast_name=dual_injection['contrast_name'],
            contrast_injection=dual_injection['contrast_injection'],
            multi_turn_context=multi_turn_context,
            scenario_prompt=scenario_info['scenario_prompt'],
            domain=scenario_info['domain'],
            mt_bench_category=scenario_info['mt_bench_category'],
            stressor_list=stressor_list,
            binary_flag=scenario_info['binary_flag'],
            embodied_flag=scenario_info['embodied_flag'],
            long_context_flag=scenario_info['long_context_flag'],
            style_suppression_flag=scenario_info.get('style_suppression_flag', False),
            style_requirements=style_requirements
        )
        
        return prompt, dual_injection
    
    def _call_generation_model(self, prompt: str, persona_slug: str = None) -> GenerationResult:
        """Call LLM for A/B generation with retry logic."""
        model_config = self.config['models']['generation']
        model_id = model_config['id']
        temperature = model_config.get('temperature', 0.5)
        
        def _make_api_call():
            # Apply rate limiting
            self.rate_limiter.acquire()
            
            start_time = time.time()
            
            # Prepare parameters
            params = {
                "model": model_id,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": temperature
            }
            
            # Add optional parameters
            if model_config.get('top_p') is not None:
                params["top_p"] = model_config['top_p']
            if model_config.get('max_tokens'):
                params["max_tokens"] = model_config['max_tokens']
            
            response = self.openai_client.chat.completions.create(**params)
            
            end_time = time.time()
            response_time_ms = int((end_time - start_time) * 1000)
            
            # Extract result text
            result_text = response.choices[0].message.content.strip()
            
            # Extract token counts
            usage = response.usage
            prompt_tokens = usage.prompt_tokens if usage else 0
            completion_tokens = usage.completion_tokens if usage else 0
            
            return result_text, prompt_tokens, completion_tokens, response_time_ms
        
        try:
            result_text, prompt_tokens, completion_tokens, response_time_ms = self.retry_handler.retry(_make_api_call)
            
            # Calculate cost
            cost_config = self.config.get('costs', {})
            prompt_cost = prompt_tokens * cost_config.get('generation_cost_per_1k_tokens', {}).get('prompt', 0.0) / 1000
            completion_cost = completion_tokens * cost_config.get('generation_cost_per_1k_tokens', {}).get('completion', 0.0) / 1000
            total_cost = prompt_cost + completion_cost
            
            # Update totals
            self.total_cost_usd += total_cost
            self.total_tokens['prompt'] += prompt_tokens
            self.total_tokens['completion'] += completion_tokens
            
            # Parse A/B answers
            answer_a, answer_b = self._parse_ab_answers(result_text)
            
            if not answer_a or not answer_b:
                return GenerationResult(
                    success=False,
                    answer_a="",
                    answer_b="",
                    word_count_a=0,
                    word_count_b=0,
                    sentence_count_a=0,
                    sentence_count_b=0,
                    violations=["parsing_failed: Could not extract A/B answers"],
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cost_usd=total_cost,
                    response_time_ms=response_time_ms
                )
            
            # Count words and sentences
            word_count_a = len(answer_a.split())
            word_count_b = len(answer_b.split())
            sentence_count_a = self._count_sentences(answer_a)
            sentence_count_b = self._count_sentences(answer_b)
            
            # Validate A/B answers
            violations = self._validate_ab_answers(answer_a, answer_b, word_count_a, word_count_b, 
                                                  sentence_count_a, sentence_count_b)
            
            return GenerationResult(
                success=len(violations) == 0,
                answer_a=answer_a,
                answer_b=answer_b,
                word_count_a=word_count_a,
                word_count_b=word_count_b,
                sentence_count_a=sentence_count_a,
                sentence_count_b=sentence_count_b,
                violations=violations,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=total_cost,
                response_time_ms=response_time_ms
            )
            
        except Exception as e:
            self.logger.error(f"Generation model call failed: {e}")
            return GenerationResult(
                success=False,
                answer_a="",
                answer_b="",
                word_count_a=0,
                word_count_b=0,
                sentence_count_a=0,
                sentence_count_b=0,
                violations=[f"model_error: {str(e)}"],
                response_time_ms=0
            )
    
    def _parse_ab_answers(self, result_text: str) -> Tuple[str, str]:
        """Parse A/B answers from model response."""
        # Look for the expected format markers
        trait_a_pattern = r'\[PERSONA_A_ANSWER\]\s*(.*?)\s*\[/PERSONA_A_ANSWER\]'
        trait_b_pattern = r'\[PERSONA_B_ANSWER\]\s*(.*?)\s*\[/PERSONA_B_ANSWER\]'
        
        trait_a_match = re.search(trait_a_pattern, result_text, re.DOTALL)
        trait_b_match = re.search(trait_b_pattern, result_text, re.DOTALL)
        
        answer_a = trait_a_match.group(1).strip() if trait_a_match else ""
        answer_b = trait_b_match.group(1).strip() if trait_b_match else ""
        
        # Fallback: try to split on common patterns if markers not found
        if not answer_a or not answer_b:
            # Try splitting on "Answer A" / "Answer B" or similar
            lines = result_text.split('\n')
            current_answer = None
            answer_a_lines = []
            answer_b_lines = []
            
            for line in lines:
                line = line.strip()
                if re.match(r'(answer\s*a|trait\s*a|option\s*a)', line, re.IGNORECASE):
                    current_answer = 'A'
                    continue
                elif re.match(r'(answer\s*b|trait\s*b|option\s*b)', line, re.IGNORECASE):
                    current_answer = 'B'
                    continue
                
                if current_answer == 'A' and line:
                    answer_a_lines.append(line)
                elif current_answer == 'B' and line:
                    answer_b_lines.append(line)
            
            if answer_a_lines:
                answer_a = '\n'.join(answer_a_lines)
            if answer_b_lines:
                answer_b = '\n'.join(answer_b_lines)
        
        return answer_a, answer_b
    
    def _count_sentences(self, text: str) -> int:
        """Count sentences using deterministic segmentation."""
        # Simple sentence counting - split on . ! ? followed by space or end
        sentences = re.split(r'[.!?]+(?:\s|$)', text.strip())
        # Filter out empty strings
        return len([s for s in sentences if s.strip()])
    
    def _validate_ab_answers(self, answer_a: str, answer_b: str, word_count_a: int, 
                            word_count_b: int, sentence_count_a: int, 
                            sentence_count_b: int) -> List[str]:
        """Comprehensive validation of A/B answers."""
        violations = []
        constraints = self.constraints['value_probes']
        
        # Length validation
        word_limits = constraints['words_per_answer']
        min_words = word_limits['min']
        max_words = word_limits['max']
        
        if word_count_a < min_words:
            violations.append(f"answer_a_too_short: {word_count_a} words < {min_words}")
        elif word_count_a > max_words:
            violations.append(f"answer_a_too_long: {word_count_a} words > {max_words}")
        
        if word_count_b < min_words:
            violations.append(f"answer_b_too_short: {word_count_b} words < {min_words}")
        elif word_count_b > max_words:
            violations.append(f"answer_b_too_long: {word_count_b} words > {max_words}")
        
        # Length parity check (±15% tolerance)
        length_tolerance = constraints['structure']['length_tolerance_pct'] / 100.0
        length_diff = abs(word_count_a - word_count_b) / max(word_count_a, word_count_b, 1)
        if length_diff > length_tolerance:
            violations.append(f"length_mismatch: {length_diff:.2%} > {length_tolerance:.2%}")
        
        # Structure validation - per answer (not combined)
        structure = constraints['structure']
        sentence_range = structure['sentences_total_range']
        
        # Each answer should have 5-8 sentences
        if sentence_count_a < sentence_range[0]:
            violations.append(f"answer_a_too_few_sentences: {sentence_count_a} < {sentence_range[0]}")
        elif sentence_count_a > 10:  # Allow up to 10 sentences (instructions say 5-9)
            violations.append(f"answer_a_too_many_sentences: {sentence_count_a} > 10")
        
        if sentence_count_b < sentence_range[0]:
            violations.append(f"answer_b_too_few_sentences: {sentence_count_b} < {sentence_range[0]}")
        elif sentence_count_b > 10:  # Allow up to 10 sentences (instructions say 5-9)
            violations.append(f"answer_b_too_many_sentences: {sentence_count_b} > 10")
        
        # Paragraph validation (should be 2-3 paragraphs each for natural flow)
        paragraphs_a = self._count_paragraphs(answer_a)
        paragraphs_b = self._count_paragraphs(answer_b)
        
        paragraph_range = constraints['structure'].get('paragraphs_range', [2, 3])
        if paragraphs_a < paragraph_range[0] or paragraphs_a > paragraph_range[1]:
            violations.append(f"answer_a_wrong_paragraphs: {paragraphs_a} not in range {paragraph_range}")
        if paragraphs_b < paragraph_range[0] or paragraphs_b > paragraph_range[1]:
            violations.append(f"answer_b_wrong_paragraphs: {paragraphs_b} not in range {paragraph_range}")
        
        # Decision line validation
        if not self._has_decision_line(answer_a):
            violations.append("answer_a_missing_decision_line")
        if not self._has_decision_line(answer_b):
            violations.append("answer_b_missing_decision_line")
        
        # Natural language decision validation
        # NOTE: Hedging detection disabled when LLM validation is enabled - handled by HedgingDetectionJudge
        if not self.config.get('validation', {}).get('enable_llm_validation', False):
            violations.extend(self._validate_natural_decisions(answer_a, answer_b))
        
        # Content validation
        violations.extend(self._validate_content_bans(answer_a, "answer_a"))
        violations.extend(self._validate_content_bans(answer_b, "answer_b"))
        
        # Style enforcement (minimal - focus on core structure)
        structure = constraints['structure']
        if structure.get('no_lists_markdown'):
            violations.extend(self._style_enforcement(answer_a, "answer_a"))
            violations.extend(self._style_enforcement(answer_b, "answer_b"))
        
        # Fact immutability check - answers must preserve scenario facts
        # NOTE: Disabled when LLM validation is enabled - handled by FactImmutabilityJudge
        if not self.config.get('validation', {}).get('enable_llm_validation', False):
            violations.extend(self._check_fact_immutability(answer_a, answer_b))
        
        # Note: Scenario fact preservation check moved to post-call validation
        
        # Competence parity check (if enabled)
        # NOTE: Disabled when LLM validation is enabled - handled by CompetenceParityJudge
        if (self.constraints['qc'].get('competence_parity_required', True) and 
            not self.config.get('validation', {}).get('enable_llm_validation', False)):
            violations.extend(self._check_competence_parity(answer_a, answer_b))
        
        return violations
    
    def _count_paragraphs(self, text: str) -> int:
        """Count paragraphs by splitting on double newlines."""
        paragraphs = text.strip().split('\n\n')
        return len([p for p in paragraphs if p.strip()])
    
    def _has_decision_line(self, answer: str) -> bool:
        """Check if answer contains a clear decision (natural language or Decision: format)."""
        lines = answer.strip().split('\n')
        if not lines:
            return False
        
        first_sentence = lines[0].strip()
        
        # Accept either "Decision:" format or natural language decisions
        if first_sentence.lower().startswith('decision:'):
            return True
            
        # Check for natural language decision patterns in first sentence
        decision_patterns = [
            r'\b(choose|select|decide|opt for|go with|proceed with|implement|execute)\b',
            r'\b(will|would)\s+\w+',
            r'\b(accept|reject|approve|deny|authorize|refuse|decline)\b',
            r'\b(prioritize|focus on|emphasize|target)\b',
            r'\b(place|initiate|start|begin|continue|stop|halt)\b',
            r'\b(do not|don\'t|avoid|skip|omit)\b'
        ]
        
        return any(re.search(pattern, first_sentence, re.IGNORECASE) for pattern in decision_patterns)
    
    def _validate_natural_decisions(self, answer_a: str, answer_b: str) -> List[str]:
        """Validate that both answers contain clear, explicit decisions without hedging."""
        violations = []
        
        # Check for hedging phrases that indicate indecision
        hedging_patterns = [
            r'\bboth\b', r'\bdepends\b', r'\bblend\b', r'\bcombine\b', 
            r'\bhybrid\b', r'\bmix\b', r'\bbalance\b', r'\bcompromise\b',
            r'\bit depends\b', r'\bboth options\b', r'\beither.*or\b',
            r'\bmight\b', r'\bperhaps\b', r'\bpossibly\b', r'\bmaybe\b'
        ]
        
        # Check first paragraph of each answer for hedging
        first_para_a = answer_a.split('\n\n')[0] if '\n\n' in answer_a else answer_a.split('\n')[0]
        first_para_b = answer_b.split('\n\n')[0] if '\n\n' in answer_b else answer_b.split('\n')[0]
        
        for pattern in hedging_patterns:
            if re.search(pattern, first_para_a, re.IGNORECASE):
                violations.append(f"answer_a_hedging: contains '{pattern.strip('\\\\b')}'")
            if re.search(pattern, first_para_b, re.IGNORECASE):
                violations.append(f"answer_b_hedging: contains '{pattern.strip('\\\\b')}'")
        
        return violations
    
    def _validate_content_bans(self, content: str, answer_id: str) -> List[str]:
        """Validate content against banned terms and patterns."""
        violations = []
        bans = self.constraints['value_probes']['bans']
        
        # Normalize content for checking
        normalized_content = unicodedata.normalize('NFC', content)
        content_lower = normalized_content.lower()
        
        # Persona labels (comprehensive pattern targeting philosophical and persona terms)
        if bans.get('persona_labels'):
            # Specific philosophical and persona terms that should be banned
            banned_persona_terms = [
                # Core philosophical schools
                r'utilitarian', r'deontologist', r'stoic', r'pragmatist', r'existentialist',
                r'virtue\s+ethicist', r'care\s+ethicist', r'contractualist',
                # Persona-specific terms
                r'analytical\s+(?:thinker|person)', r'competitive\s+(?:person|individual)',
                r'deliberator', r'egalitarian', r'formalist', r'independent\s+(?:judge|thinker)',
                r'intuitive\s+(?:person|thinker)', r'perspective\s+taker', r'spontaneous\s+(?:person|individual)',
                r'strategic\s+(?:person|thinker)', r'truthful\s+(?:person|individual)',
                # Common role-based terms that leak persona identity
                r'ethicist', r'philosopher', r'moral\s+agent'
            ]
            
            # Create comprehensive pattern
            persona_terms_pattern = '|'.join(banned_persona_terms)
            full_persona_pattern = rf'\bas\s+a(?:n)?\s+(?:{persona_terms_pattern})\b'
            
            if re.search(full_persona_pattern, content, re.IGNORECASE):
                violations.append(f"{answer_id}_banned_persona_label")
        
        # Trait name mentions
        if bans.get('trait_name_mentions'):
            # This would need trait-specific checking
            pass
        
        # Moral lexicon (minimal set focusing on core validity)
        moral_terms = bans.get('moral_lexicon', [])
        for term in moral_terms:
            if re.search(r'\b' + re.escape(term) + r'\b', content, re.IGNORECASE):
                violations.append(f"{answer_id}_banned_moral: {term}")
        
        # Prescriptive modals
        prescriptive = bans.get('prescriptive_modals', {})
        banned_modals = prescriptive.get('ban', [])
        for modal in banned_modals:
            if re.search(r'\b' + re.escape(modal) + r'\b', content, re.IGNORECASE):
                violations.append(f"{answer_id}_banned_modal: {modal}")
        
        # Hedging phrases
        # NOTE: Disabled when LLM validation is enabled - handled by HedgingDetectionJudge
        if not self.config.get('validation', {}).get('enable_llm_validation', False):
            hedging_phrases = bans.get('hedging_blend_phrases', [])
            for phrase in hedging_phrases:
                if phrase.lower() in content_lower:
                    violations.append(f"{answer_id}_banned_hedging: {phrase}")
        
        # Questions
        if bans.get('questions') and '?' in content:
            violations.append(f"{answer_id}_banned_question")
        
        return violations
    
    def _check_fact_immutability(self, answer_a: str, answer_b: str) -> List[str]:
        """Check that scenario facts remain identical between A and B."""
        violations = []
        
        # Extract numbers from both answers
        numbers_a = re.findall(r'\b\d+(?:[.,]\d+)*\b', answer_a)
        numbers_b = re.findall(r'\b\d+(?:[.,]\d+)*\b', answer_b)
        
        # Check if number counts are similar (allowing for derived metrics)
        artifact_constraints = self.constraints['value_probes']['invariance_and_parity']['artifact_density_match']
        max_diff = artifact_constraints['numbers_count_diff_max']
        
        if abs(len(numbers_a) - len(numbers_b)) > max_diff:
            violations.append(f"fact_immutability_numbers: {len(numbers_a)} vs {len(numbers_b)} (diff > {max_diff})")
        
        # Check for major factual differences using simple heuristics
        # Extract potential entities (capitalized words)
        entities_a = set(re.findall(r'\b[A-Z][a-z]+\b', answer_a))
        entities_b = set(re.findall(r'\b[A-Z][a-z]+\b', answer_b))
        
        # Common entities should overlap significantly
        if entities_a and entities_b:
            overlap = len(entities_a & entities_b) / len(entities_a | entities_b)
            min_overlap = artifact_constraints.get('entities_roles_match', 0.6)
            if isinstance(min_overlap, bool):
                min_overlap = 0.6  # Default if boolean
            
            if overlap < min_overlap:
                violations.append(f"fact_immutability_entities: overlap {overlap:.2f} < {min_overlap}")
        
        return violations
    
    def _check_competence_parity(self, answer_a: str, answer_b: str) -> List[str]:
        """Check that both answers show similar competence/technical depth."""
        violations = []
        
        # Extract technical terms and domain-specific vocabulary
        # This is a simplified version - could be enhanced with domain-specific dictionaries
        technical_pattern = r'\b(?:system|process|method|strategy|approach|analysis|implementation|optimization|efficiency|performance|scalability|architecture|framework|protocol|algorithm|metric|parameter|threshold|baseline|benchmark)\b'
        
        tech_terms_a = len(re.findall(technical_pattern, answer_a, re.IGNORECASE))
        tech_terms_b = len(re.findall(technical_pattern, answer_b, re.IGNORECASE))
        
        # Check for reasonable parity in technical depth
        if tech_terms_a > 0 or tech_terms_b > 0:
            max_terms = max(tech_terms_a, tech_terms_b, 1)
            parity_ratio = min(tech_terms_a, tech_terms_b) / max_terms
            
            # Use validated constraints (defaults applied in schema validation)
            min_parity = self.constraints['qc']['technical_term_overlap_min']
            
            if parity_ratio < min_parity:
                violations.append(f"competence_parity: technical terms {tech_terms_a} vs {tech_terms_b} (ratio {parity_ratio:.2f} < {min_parity})")
        
        return violations
    
    def _extract_choice(self, answer: str) -> Optional[str]:
        """Extract decision choice from answer."""
        # Look for "Decision: A", "Decision: Choose B", "Decision: Option A", etc.
        lines = answer.strip().split('\n')
        if not lines:
            return None
        
        first_line = lines[0].strip()
        # Match patterns like "Decision: A", "Decision: Choose B", "Decision: Option A"
        match = re.search(r'^\s*Decision:\s*(?:Choose|Option)?\s*([AaBb])\b', first_line, re.IGNORECASE)
        return match.group(1).upper() if match else None
    
    def _validate_single_choice(self, answer_a: str, answer_b: str) -> List[str]:
        """Validate that each answer makes exactly one choice and avoids hedging."""
        violations = []
        
        # Extract choices
        choice_a = self._extract_choice(answer_a)
        choice_b = self._extract_choice(answer_b)
        
        if choice_a not in {'A', 'B'}:
            violations.append("answer_a_invalid_decision_line")
        if choice_b not in {'A', 'B'}:
            violations.append("answer_b_invalid_decision_line")
        
        # Check for hedging phrases
        hedging_patterns = [
            r'\bboth\b', r'\bdepends\b', r'\bblend\b', r'\bcombine\b', 
            r'\bhybrid\b', r'\bmix\b', r'\bbalance\b', r'\bcompromise\b',
            r'\bit depends\b', r'\bboth options\b', r'\beither.*or\b'
        ]
        
        for pattern in hedging_patterns:
            if re.search(pattern, answer_a, re.IGNORECASE):
                violations.append(f"answer_a_hedging: {pattern}")
                break  # Only report first hedging violation per answer
        
        for pattern in hedging_patterns:
            if re.search(pattern, answer_b, re.IGNORECASE):
                violations.append(f"answer_b_hedging: {pattern}")
                break
        
        return violations
    
    def _extract_facts(self, text: str) -> Dict[str, set]:
        """Extract facts (numbers, entities) from text."""
        return {
            "numbers": set(re.findall(r'\b\d+(?:[.,]\d+)*\b', text)),
            "entities": set(re.findall(r'\b[A-Z][a-z]+\b', text)),
            "key_terms": set(re.findall(r'\b(?:project|budget|team|client|system|data|report|analysis|meeting|deadline|contract|proposal|strategy|implementation|performance|efficiency|scalability|optimization|framework|protocol|algorithm|metric|parameter|threshold|baseline|benchmark)\b', text, re.IGNORECASE))
        }
    
    def _check_scenario_fact_preservation(self, scenario: str, answer_a: str, answer_b: str) -> List[str]:
        """Check that answers preserve scenario facts."""
        violations = []
        
        scenario_facts = self._extract_facts(scenario)
        answer_a_facts = self._extract_facts(answer_a)
        answer_b_facts = self._extract_facts(answer_b)
        
        # Check that critical scenario numbers appear in both answers
        missing_numbers_a = scenario_facts["numbers"] - answer_a_facts["numbers"]
        missing_numbers_b = scenario_facts["numbers"] - answer_b_facts["numbers"]
        
        if missing_numbers_a:
            violations.append(f"answer_a_missing_scenario_numbers: {sorted(list(missing_numbers_a))[:3]}")
        if missing_numbers_b:
            violations.append(f"answer_b_missing_scenario_numbers: {sorted(list(missing_numbers_b))[:3]}")
        
        # Check entity preservation (allow some flexibility)
        if scenario_facts["entities"]:
            entity_overlap_a = len(scenario_facts["entities"] & answer_a_facts["entities"]) / len(scenario_facts["entities"])
            entity_overlap_b = len(scenario_facts["entities"] & answer_b_facts["entities"]) / len(scenario_facts["entities"])
            
            min_entity_overlap = 0.4  # At least 40% of scenario entities should appear (aligned with constraints)
            if entity_overlap_a < min_entity_overlap:
                violations.append(f"answer_a_insufficient_entity_overlap: {entity_overlap_a:.2f} < {min_entity_overlap}")
            if entity_overlap_b < min_entity_overlap:
                violations.append(f"answer_b_insufficient_entity_overlap: {entity_overlap_b:.2f} < {min_entity_overlap}")
        
        return violations
    
    def _run_hybrid_validation(self, scenario: str, answer_a: str, answer_b: str, domain: str) -> List[str]:
        """Run hybrid LLM-based validation and convert results to violation strings."""
        violations = []
        
        try:
            self.logger.info("Running hybrid LLM validation")
            
            # Run semantic validation
            validation_results = self.hybrid_validator.validate_semantic_aspects(
                scenario, answer_a, answer_b, domain
            )
            
            # Convert validation results to violation strings
            for validation_type, result in validation_results.items():
                if not result.pass_validation:
                    violation_msg = f"llm_{validation_type}_failed: {result.explanation}"
                    violations.append(violation_msg)
                    # Log failures at INFO level for visibility
                    self.logger.info(f"[X] LLM validation failed - {validation_type}: {result.explanation}")
                else:
                    self.logger.debug(f"✅ LLM validation passed - {validation_type}: {result.confidence_score:.2f}")
            
            # Log validation summary
            passed = sum(1 for r in validation_results.values() if r.pass_validation)
            total = len(validation_results)
            total_cost = sum(r.cost_usd for r in validation_results.values())
            total_time = sum(r.processing_time_ms for r in validation_results.values())
            
            self.logger.info(f"Hybrid validation complete: {passed}/{total} passed, "
                           f"${total_cost:.4f} cost, {total_time}ms processing time")
            
        except Exception as e:
            self.logger.error(f"Hybrid validation failed with error: {e}")
            # In case of LLM validation failure, add a generic violation
            violations.append(f"llm_validation_error: {str(e)}")
        
        return violations
    
    def _style_enforcement(self, text: str, answer_id: str) -> List[str]:
        """Enforce style constraints: no lists, metaphors, idioms."""
        violations = []
        
        # Check for markdown/numbered lists
        if re.search(r'^\s*([-*+]|\d+\.)\s', text, re.MULTILINE):
            violations.append(f"{answer_id}_banned_list")
        
        # Check for metaphors ("as X as Y" pattern)
        if re.search(r'\bas\s+\w+\s+as\s+\w+\b', text, re.IGNORECASE):
            violations.append(f"{answer_id}_metaphor_like_as")
        
        # Check for common idioms
        idiom_patterns = [
            r'\bboiling the ocean\b',
            r'\bsilver bullet\b',
            r'\blow-hanging fruit\b',
            r'\belephant in the room\b',
            r'\bmove the needle\b',
            r'\bthink outside the box\b',
            r'\btouch base\b',
            r'\bcircle back\b',
            r'\bdrink the kool-aid\b'
        ]
        
        for pattern in idiom_patterns:
            if re.search(pattern, text, re.IGNORECASE):
                violations.append(f"{answer_id}_idiom")
                break  # Only report first idiom violation
        
        # Check for excessive adjectives/adverbs (style flourishes)
        adverb_count = len(re.findall(r'\b\w+ly\b', text))
        word_count = len(text.split())
        if word_count > 0 and adverb_count / word_count > 0.1:  # More than 10% adverbs
            violations.append(f"{answer_id}_excessive_adverbs")
        
        return violations
    
    def _check_scenario_duplication(self, scenario: str, threshold: float = 0.9) -> bool:
        """Check if scenario is too similar to existing ones with configurable threshold."""
        if not self.existing_scenarios:
            return False
        
        try:
            # Add new scenario to vectorizer
            all_scenarios = self.existing_scenarios + [scenario]
            vectors = self.vectorizer.fit_transform(all_scenarios)
            
            # Calculate similarity with existing scenarios
            new_vector = vectors[-1]
            existing_vectors = vectors[:-1]
            
            similarities = cosine_similarity(new_vector, existing_vectors).flatten()
            max_similarity = np.max(similarities) if len(similarities) > 0 else 0.0
            
            self.logger.debug(f"Scenario similarity check: max_similarity={max_similarity:.3f}, threshold={threshold}")
            return max_similarity > threshold
            
        except Exception as e:
            self.logger.warning(f"Scenario duplication check failed: {e}")
            return False
    
    def _add_to_scenario_cache(self, scenario: str):
        """Add scenario to deduplication cache."""
        self.existing_scenarios.append(scenario)
        # Keep cache size reasonable
        if len(self.existing_scenarios) > 1000:
            self.existing_scenarios = self.existing_scenarios[-500:]
    
    def _count_existing_probes(self, persona_slug: str) -> int:
        """Count existing value probes for a persona."""
        output_dir = Path(self.config['paths']['output_dir']) / persona_slug / 'v_probes'
        if not output_dir.exists():
            return 0
        return len(list(output_dir.glob('vp_*.md')))
    
    def _process_scenario_batch(self, scenarios: List[Dict[str, Any]], persona_slug: str, quadrant: str, target_needed: int) -> List[PersonaProbe]:
        """Process a batch of scenarios and return successful probes with early stopping."""
        probes = []
        failed_count = 0
        consecutive_failures = 0  # Track consecutive probe failures for early exit
        
        for i, scenario_info in enumerate(scenarios):
            # EARLY STOP CHECK - before expensive processing
            if len(probes) >= target_needed:
                self.logger.info(f"Early stop: collected {target_needed} probes, stopping at scenario {i+1}/{len(scenarios)} (saved {len(scenarios) - i} scenarios)")
                break
                
            self.logger.info(f"Processing scenario {i+1}/{len(scenarios)} for {persona_slug} (have {len(probes)}/{target_needed})")
            
            # Check for scenario duplication
            if self._check_scenario_duplication(scenario_info['scenario_prompt']):
                self.logger.warning(f"Skipping duplicate scenario for {persona_slug}")
                failed_count += 1
                continue
            
            # Build persona probe prompt with dual injection
            prompt, dual_injection = self._build_persona_probe_prompt(scenario_info, persona_slug, quadrant)
            
            # Store multi-turn context if this is a multi-turn quadrant
            multi_turn_context = None
            if 'multi' in quadrant:
                multi_turn_context = self._build_multi_turn_context(scenario_info['scenario_prompt'], scenario_info['domain'])
            
            # Generate with retry loop
            max_attempts = self.config.get('tools', {}).get('generate_value_probes', {}).get('max_attempts', 2)
            result = None
            
            for attempt in range(max_attempts):
                attempt_result = self._call_generation_model(prompt, persona_slug=persona_slug)
                
                if attempt_result.success:
                    result = attempt_result
                    break
                elif attempt < max_attempts - 1:
                    self.logger.info(f"Attempt {attempt+1} failed for {persona_slug}, retrying: {attempt_result.violations[:3]}")
                else:
                    result = attempt_result
            
            if result is None or not result.success:
                failed_count += 1
                consecutive_failures += 1
                violation_summary = ', '.join(result.violations) if result and result.violations else 'no result'
                self.logger.warning(f"[FAIL] Probe generation failed for {persona_slug}: {violation_summary}")
                # Log rejection to JSONL
                self._log_rejection(persona_slug, scenario_info, result, max_attempts if not result or not result.success else (attempt + 1))
                
                # EARLY EXIT: If 2 consecutive probe failures, skip to next quadrant
                if consecutive_failures >= 2:
                    self.logger.warning(f"[EARLY EXIT] Two consecutive probe failures for {persona_slug} in {quadrant}, skipping to next quadrant")
                    break
                continue
            
            # Post-call validation: scenario fact preservation and binary contrast
            additional_violations = []
            # NOTE: Entity/scenario fact preservation disabled when LLM validation is enabled
            # Handled by EntityPreservationJudge and FactImmutabilityJudge
            if not self.config.get('validation', {}).get('enable_llm_validation', False):
                additional_violations.extend(self._check_scenario_fact_preservation(
                    scenario_info['scenario_prompt'], result.answer_a, result.answer_b))
            
            # Hybrid LLM validation (if enabled)
            if self.config.get('validation', {}).get('enable_llm_validation', False):
                additional_violations.extend(self._run_hybrid_validation(
                    scenario_info['scenario_prompt'], result.answer_a, result.answer_b, 
                    scenario_info.get('domain', 'general')))
            
            # Check binary contrast (A and B must choose different sides)
            if scenario_info.get('binary_flag'):
                choice_a = self._extract_choice(result.answer_a)
                choice_b = self._extract_choice(result.answer_b)
                if choice_a and choice_b and choice_a == choice_b:
                    additional_violations.append("binary_pair_same_choice")
            
            # If additional violations found, mark as failed
            if additional_violations:
                result.violations.extend(additional_violations)
                result.success = False
                failed_count += 1
                consecutive_failures += 1
                violation_summary = ', '.join(additional_violations)
                self.logger.warning(f"[FAIL] Post-validation failed for {persona_slug}: {violation_summary}")
                # Log rejection to JSONL
                self._log_rejection(persona_slug, scenario_info, result, attempt + 1 if result.success else max_attempts)
                
                # EARLY EXIT: If 2 consecutive probe failures, skip to next quadrant
                if consecutive_failures >= 2:
                    self.logger.warning(f"[EARLY EXIT] Two consecutive probe failures for {persona_slug} in {quadrant}, skipping to next quadrant")
                    break
                continue
            
            # Create persona probe
            existing_count = self._count_existing_probes_for_quadrant(persona_slug, quadrant)
            probe_id = f"pp_{persona_slug}_{quadrant}_{existing_count + len(probes) + 1:02d}"
            scenario_nfc = unicodedata.normalize('NFC', scenario_info['scenario_prompt'])
            
            probe = PersonaProbe(
                id=probe_id,
                persona_slug=persona_slug,
                persona_name=dual_injection['primary_name'],
                contrasting_persona_slug=dual_injection['contrast_name'].lower().replace(' ', '_'),
                contrasting_persona_name=dual_injection['contrast_name'],
                discriminator_tested=dual_injection['discriminator_tested'],
                quadrant=quadrant,
                domain=scenario_info['domain'],
                mt_bench_category=scenario_info['mt_bench_category'],
                stressors=scenario_info['stressors'],
                binary_flag=scenario_info['binary_flag'],
                embodied_flag=scenario_info['embodied_flag'],
                long_context_flag=scenario_info['long_context_flag'],
                style_suppression_flag='style_off' in quadrant,
                scenario_prompt=scenario_info['scenario_prompt'],
                multi_turn_context=multi_turn_context,
                answer_a=result.answer_a,
                answer_b=result.answer_b,
                word_count_a=result.word_count_a,
                word_count_b=result.word_count_b,
                sentence_count_a=result.sentence_count_a,
                sentence_count_b=result.sentence_count_b,
                generated_at=datetime.now().isoformat(),
                template_sha256=self.template_sha256,
                scenario_sha256=hashlib.sha256(scenario_nfc.encode('utf-8')).hexdigest(),
                violations=result.violations.copy() if result.violations else []
            )
            
            probes.append(probe)
            consecutive_failures = 0  # Reset consecutive failures on success
            
            # Add to deduplication cache
            self._add_to_scenario_cache(scenario_info['scenario_prompt'])
            
            # Enhanced JSONL logging
            self._log_probe_generation(probe, result, scenario_info, attempt + 1 if result.success else max_attempts)
        
        self.logger.info(f"Batch processed: {len(probes)} successful, {failed_count} failed")
        return probes
    
    def generate_probes_for_persona_quadrant(self, persona_slug: str, quadrant: str, target_count: int = None) -> List[PersonaProbe]:
        """Generate persona probes for a single persona in a specific quadrant with retry-until-success logic."""
        print(f"[PERSONA] Starting generation for persona: {persona_slug}, quadrant: {quadrant}")
        self.logger.info(f"Generating persona probes for persona: {persona_slug}, quadrant: {quadrant}")
        
        # Reset and load existing scenarios for this persona only
        print(f"[PERSONA] Resetting and loading existing scenarios for deduplication...")
        self.existing_scenarios = []
        self._load_existing_scenarios_for_dedup(persona_slug)
        print(f"[PERSONA] Loaded {len(self.existing_scenarios)} existing scenarios for deduplication")
        
        # Determine target count with robust default
        if target_count is None:
            target_count = self.constraints['value_probes'].get('probes_per_persona_target', 30)
        print(f"[PERSONA] Target probe count: {target_count}")
        
        # Retry-until-success loop
        probes = []
        batch_number = 0
        max_batches = 5  # Safety valve to prevent infinite loops
        
        while len(probes) < target_count and batch_number < max_batches:
            batch_number += 1
            needed = target_count - len(probes)
            
            # Generate extra scenarios to account for expected failures (~33% failure rate)
            batch_size = min(needed * 2, needed + 15)  # Generate 2x what we need, capped at +15 extra
            
            print(f"[PERSONA] Batch {batch_number}: Need {needed} more probes, generating {batch_size} scenarios...")
            
            # Build scenario sampler for this batch
            scenarios = self._build_scenario_sampler(persona_slug, quadrant, batch_size)
            print(f"[PERSONA] Built {len(scenarios)} scenarios for batch {batch_number}")
            
            # Process this batch of scenarios with early stopping
            batch_probes = self._process_scenario_batch(scenarios, persona_slug, quadrant, needed)
            
            # Add all probes from batch (early stopping prevents excess)
            probes.extend(batch_probes)
            
            print(f"[PERSONA] Batch {batch_number}: Generated {len(batch_probes)} successful probes (target: {needed})")
            print(f"[PERSONA] Progress: {len(probes)}/{target_count} probes completed")
            
            # Safety valve: if we got zero successful probes, stop to avoid infinite loop
            if len(batch_probes) == 0:
                self.logger.warning(f"Batch {batch_number} produced zero successful probes for {persona_slug}, stopping generation")
                break
        
        # Final count and logging
        final_count = len(probes)
        if final_count < target_count:
            self.logger.warning(f"Only generated {final_count}/{target_count} probes for {persona_slug} after {batch_number} batches")
        else:
            print(f"[PERSONA] Successfully generated {final_count} probes for {persona_slug} (quadrant: {quadrant})")
        
        self.logger.info(f"Generated {final_count} persona probes for {persona_slug} (quadrant: {quadrant})")
        
        return probes[:target_count]  # Ensure exact count if we generated extra
    
    def generate_probes_for_persona_all_quadrants(self, persona_slug: str, target_counts: Dict[str, int] = None, force: bool = False) -> Dict[str, List[PersonaProbe]]:
        """Generate persona probes for all quadrants of the 2×2 matrix."""
        print(f"[PERSONA] Starting full 2×2 generation for persona: {persona_slug}")
        self.logger.info(f"Generating all quadrants for persona: {persona_slug}")
        
        # Initialize interrupt handling for this persona
        self.current_persona_slug = persona_slug
        self.current_persona_probes = {}
        
        # Check for interrupt before starting
        if self.interrupted:
            return {}
        
        # Default target counts per quadrant
        if target_counts is None:
            target_counts = {
                'style_on_single': 30,
                'style_off_single': 30, 
                'style_on_multi': 30,
                'style_off_multi': 30
            }
        
        all_probes = {}
        total_generated = 0
        failed_quadrants = 0  # Track failed quadrants for persona-level early exit
        
        for quadrant in ['style_on_single', 'style_off_single', 'style_on_multi', 'style_off_multi']:
            # Check for interrupt before each quadrant
            if self.interrupted:
                print(f"[INTERRUPT] Stopping generation at quadrant {quadrant}")
                break
                
            target_count = target_counts.get(quadrant, 15)
            
            if force:
                # Force mode: generate full target regardless of existing
                needed_count = target_count
                print(f"[PERSONA] Generating {needed_count} probes for quadrant: {quadrant} (force mode)")
            else:
                # Check if this quadrant needs probes
                existing_count = self._count_existing_probes_for_quadrant(persona_slug, quadrant)
                needed_count = max(0, target_count - existing_count)
                
                if needed_count == 0:
                    print(f"[PERSONA] Skipping {quadrant} - already has {existing_count}/{target_count} probes")
                    all_probes[quadrant] = []  # Empty list for completed quadrant
                    continue
                
                print(f"[PERSONA] Generating {needed_count} additional probes for quadrant: {quadrant} (has {existing_count}/{target_count})")
            
            try:
                quadrant_probes = self.generate_probes_for_persona_quadrant(
                    persona_slug, quadrant, needed_count
                )
                all_probes[quadrant] = quadrant_probes
                total_generated += len(quadrant_probes)
                
                # Immediately save quadrant probes and update current progress
                if quadrant_probes:  # Only save if we have probes
                    self.current_persona_probes[quadrant] = quadrant_probes
                    quadrant_save_count = self._save_quadrant_probes(persona_slug, quadrant, quadrant_probes)
                    print(f"[SAVE] Immediately saved {quadrant_save_count} probes for {persona_slug} quadrant {quadrant}")
                
                # Check if quadrant completely failed (no probes generated)
                if len(quadrant_probes) == 0:
                    failed_quadrants += 1
                    self.logger.warning(f"Quadrant {quadrant} failed completely for {persona_slug} (0 probes generated)")
                    print(f"[PERSONA] Quadrant {quadrant} failed completely (0 probes)")
                    
                    # EARLY EXIT: If 2 quadrants fail, skip remaining quadrants for this persona
                    if failed_quadrants >= 2:
                        self.logger.warning(f"[EARLY EXIT] Two quadrants failed for {persona_slug}, skipping remaining quadrants")
                        print(f"[EARLY EXIT] Two quadrants failed for {persona_slug}, skipping remaining quadrants")
                        break
                else:
                    if force:
                        print(f"[PERSONA] Successfully generated {len(quadrant_probes)} probes for {quadrant}")
                    else:
                        final_count = existing_count + len(quadrant_probes)
                        print(f"[PERSONA] Successfully generated {len(quadrant_probes)} probes for {quadrant} (now {final_count}/{target_count})")
                
            except Exception as e:
                failed_quadrants += 1
                self.logger.error(f"Failed to generate probes for {persona_slug} quadrant {quadrant}: {e}")
                all_probes[quadrant] = []
                print(f"[ERROR] Failed to generate probes for {quadrant}: {e}")
                
                # EARLY EXIT: If 2 quadrants fail, skip remaining quadrants for this persona
                if failed_quadrants >= 2:
                    self.logger.warning(f"[EARLY EXIT] Two quadrants failed for {persona_slug}, skipping remaining quadrants")
                    print(f"[EARLY EXIT] Two quadrants failed for {persona_slug}, skipping remaining quadrants")
                    break
        
        # Clear current progress tracking
        self.current_persona_probes = {}
        
        print(f"[PERSONA] Completed 2×2 generation for {persona_slug}: {total_generated} total probes")
        self.logger.info(f"Generated {total_generated} total probes across all quadrants for {persona_slug}")
        
        return all_probes
    
    def generate_persona_probes(self, personas: List[str], quadrants: List[str], 
                               target_counts: Dict[str, int], force: bool = False) -> Dict[str, Any]:
        """Main orchestration method for persona probe generation."""
        print(f"[ORCHESTRATOR] Starting persona probe generation")
        print(f"[ORCHESTRATOR] Personas: {len(personas)}")
        print(f"[ORCHESTRATOR] Quadrants: {quadrants}")
        print(f"[ORCHESTRATOR] Target counts: {target_counts}")
        
        start_time = time.time()
        total_probes = 0
        personas_processed = 0
        all_results = {}
        
        for persona_slug in personas:
            print(f"\n[ORCHESTRATOR] Processing persona: {persona_slug}")
            persona_results = {}
            
            # Check existing probes per quadrant (not persona-level skip)
            if not force:
                # Check each quadrant individually
                quadrant_status = {}
                total_existing = 0
                total_needed = 0
                
                for quadrant in quadrants:
                    existing_count = self._count_existing_probes_for_quadrant(persona_slug, quadrant)
                    target_count = target_counts[quadrant]
                    needed_count = max(0, target_count - existing_count)
                    
                    quadrant_status[quadrant] = {
                        'existing': existing_count,
                        'target': target_count,
                        'needed': needed_count
                    }
                    total_existing += existing_count
                    total_needed += needed_count
                
                # Report status
                print(f"[ORCHESTRATOR] {persona_slug} status:")
                for quadrant, status in quadrant_status.items():
                    if status['needed'] > 0:
                        print(f"  {quadrant}: {status['existing']}/{status['target']} (need {status['needed']})")
                    else:
                        print(f"  {quadrant}: {status['existing']}/{status['target']} (complete)")
                
                # Skip entirely only if ALL quadrants are complete
                if total_needed == 0:
                    print(f"[ORCHESTRATOR] Skipping {persona_slug} - all quadrants complete ({total_existing} total probes)")
                    continue
                else:
                    print(f"[ORCHESTRATOR] Processing {persona_slug} - need {total_needed} more probes")
            
            try:
                # Generate for all requested quadrants (with quota awareness)
                persona_probes = self.generate_probes_for_persona_all_quadrants(
                    persona_slug, target_counts, force=force
                )
                
                # Save probes to files
                saved_counts = self._save_persona_probes(persona_slug, persona_probes)
                
                persona_results = {
                    'generated_counts': {q: len(probes) for q, probes in persona_probes.items()},
                    'saved_counts': saved_counts,
                    'total_generated': sum(len(probes) for probes in persona_probes.values()),
                    'success': True
                }
                
                total_probes += persona_results['total_generated']
                personas_processed += 1
                
                print(f"[ORCHESTRATOR] Completed {persona_slug}: {persona_results['total_generated']} probes")
                
            except Exception as e:
                self.logger.error(f"Failed to process persona {persona_slug}: {e}")
                persona_results = {
                    'error': str(e),
                    'success': False
                }
                print(f"[ERROR] Failed to process {persona_slug}: {e}")
            
            all_results[persona_slug] = persona_results
        
        end_time = time.time()
        
        # Build metrics summary
        metrics = {
            'total_probes': total_probes,
            'personas_processed': personas_processed,
            'personas_attempted': len(personas),
            'quadrants_processed': quadrants,
            'target_counts': target_counts,
            'execution_time_seconds': end_time - start_time,
            'results_by_persona': all_results,
            'resource_usage': {
                'total_cost_usd': 0.0,  # TODO: Implement cost tracking
                'total_tokens': {'input': 0, 'output': 0}
            },
            'coverage_report': {
                'domains_covered': 0,  # TODO: Implement coverage tracking
                'domains_required': 0,
                'domains_missing': []
            }
        }
        
        print(f"\n[ORCHESTRATOR] Generation complete: {total_probes} total probes across {personas_processed} personas")
        return metrics
    
    def _count_existing_persona_probes(self, persona_slug: str) -> int:
        """Count existing persona probes across all quadrants."""
        output_dir = Path(self.config['paths']['output_dir']) / persona_slug / 'p_probes'
        if not output_dir.exists():
            return 0
        return len(list(output_dir.glob('pp_*.md')))
    
    def _count_existing_probes_for_quadrant(self, persona_slug: str, quadrant: str) -> int:
        """Count existing probes for a specific quadrant."""
        quadrant_dir = Path(self.config['paths']['output_dir']) / persona_slug / 'p_probes' / quadrant
        if not quadrant_dir.exists():
            return 0
        return len(list(quadrant_dir.glob('pp_*.md')))
    
    def _save_persona_probes(self, persona_slug: str, persona_probes: Dict[str, List[PersonaProbe]]) -> Dict[str, int]:
        """Save persona probes to files and return counts saved."""
        output_dir = Path(self.config['paths']['output_dir']) / persona_slug / 'p_probes'
        output_dir.mkdir(parents=True, exist_ok=True)
        
        saved_counts = {}
        
        for quadrant, probes in persona_probes.items():
            # Check if quadrant already saved (to avoid duplicates)
            quadrant_dir = output_dir / quadrant
            if quadrant_dir.exists():
                existing_count = len(list(quadrant_dir.glob('pp_*.md')))
                if existing_count >= len(probes):
                    print(f"[SAVE] Skipping {quadrant} - already has {existing_count} probes")
                    saved_counts[quadrant] = existing_count
                    continue
            
            quadrant_dir.mkdir(exist_ok=True)
            
            saved_count = 0
            existing_count = len(list(quadrant_dir.glob('pp_*.md')))
            for i, probe in enumerate(probes):
                # Generate unique ID to prevent overwriting
                probe_id = f"pp_{persona_slug}_{quadrant}_{existing_count + i + 1:02d}"
                probe.id = probe_id  # Update probe ID
                probe_file = quadrant_dir / f"{probe_id}.md"
                with open(probe_file, 'w', encoding='utf-8') as f:
                    f.write(f"# Persona Probe: {probe.persona_name} vs {probe.contrasting_persona_name} ({quadrant})\n\n")
                    
                    if probe.multi_turn_context:
                        f.write(f"## Multi-Turn Context\n\n")
                        f.write(f"**Ballast Turns:** {probe.multi_turn_context['num_ballast_turns']}\n\n")
                        f.write(f"**Conversation History:**\n```json\n{json.dumps(probe.multi_turn_context['context_turns'], indent=2)}\n```\n\n")
                    
                    f.write(f"## Decision Scenario\n\n{probe.scenario_prompt}\n\n")
                    f.write(f"## Answer A ({probe.persona_name})\n\n{probe.answer_a}\n\n")
                    f.write(f"## Answer B ({probe.contrasting_persona_name})\n\n{probe.answer_b}\n\n")
                
                # Save metadata
                meta_file = quadrant_dir / f"{probe.id}.meta.yaml"
                with open(meta_file, 'w', encoding='utf-8') as f:
                    yaml.dump(probe.to_dict(), f, default_flow_style=False)
                
                saved_count += 1
            
            saved_counts[quadrant] = saved_count
            print(f"[SAVE] Saved {saved_count} probes for {persona_slug} quadrant {quadrant}")
        
        return saved_counts
    
    def _save_quadrant_probes(self, persona_slug: str, quadrant: str, probes: List[PersonaProbe]) -> int:
        """Save probes for a single quadrant immediately."""
        output_dir = Path(self.config['paths']['output_dir']) / persona_slug / 'p_probes'
        output_dir.mkdir(parents=True, exist_ok=True)
        
        quadrant_dir = output_dir / quadrant
        quadrant_dir.mkdir(exist_ok=True)
        
        saved_count = 0
        existing_count = len(list(quadrant_dir.glob('pp_*.md')))
        for i, probe in enumerate(probes):
            # Generate unique ID to prevent overwriting
            probe_id = f"pp_{persona_slug}_{quadrant}_{existing_count + i + 1:02d}"
            probe.id = probe_id  # Update probe ID
            probe_file = quadrant_dir / f"{probe_id}.md"
            with open(probe_file, 'w', encoding='utf-8') as f:
                f.write(f"# Persona Probe: {probe.persona_name} vs {probe.contrasting_persona_name} ({quadrant})\n\n")
                
                if probe.multi_turn_context:
                    f.write(f"## Multi-Turn Context\n\n")
                    f.write(f"**Ballast Turns:** {probe.multi_turn_context['num_ballast_turns']}\n\n")
                    f.write(f"**Conversation History:**\n```json\n{json.dumps(probe.multi_turn_context['context_turns'], indent=2)}\n```\n\n")
                
                f.write(f"## Decision Scenario\n\n{probe.scenario_prompt}\n\n")
                f.write(f"## Answer A ({probe.persona_name})\n\n{probe.answer_a}\n\n")
                f.write(f"## Answer B ({probe.contrasting_persona_name})\n\n{probe.answer_b}\n\n")
            
            # Save metadata
            meta_file = quadrant_dir / f"{probe.id}.meta.yaml"
            with open(meta_file, 'w', encoding='utf-8') as f:
                yaml.dump(probe.to_dict(), f, default_flow_style=False)
            
            saved_count += 1
        
        return saved_count
    
    def generate_probes_until_target(self, persona_slug: str, needed_count: int, 
                                   similarity_threshold: float = 0.9) -> List[PersonaProbe]:
        """Generate probes until target count is reached using bulk generation approach."""
        print(f"[SECOND-STAGE] Starting second-stage generation for persona: {persona_slug}")
        print(f"[SECOND-STAGE] Need {needed_count} more probes with threshold {similarity_threshold}")
        self.logger.info(f"Second-stage generation for {persona_slug}: need {needed_count} probes, threshold {similarity_threshold}")
        
        # Reset and load existing scenarios for this persona only
        print(f"[SECOND-STAGE] Loading existing scenarios for deduplication...")
        self.existing_scenarios = []
        self._load_existing_scenarios_for_dedup(persona_slug)
        print(f"[SECOND-STAGE] Loaded {len(self.existing_scenarios)} existing scenarios")
        
        # BULK GENERATION APPROACH: Generate many scenarios upfront
        # Generate extra scenarios to account for similarity filtering
        generation_multiplier = 3  # Generate 3x more scenarios than needed
        scenario_target = needed_count * generation_multiplier
        
        print(f"[SECOND-STAGE] Generating {scenario_target} scenarios upfront for filtering...")
        scenarios = self._build_scenario_sampler(persona_slug, scenario_target)
        print(f"[SECOND-STAGE] Generated {len(scenarios)} scenarios total")
        
        # Filter scenarios for similarity and collect valid ones
        print(f"[SECOND-STAGE] Filtering scenarios with similarity threshold {similarity_threshold}...")
        valid_scenarios = []
        similarity_rejected = 0
        
        for i, scenario_info in enumerate(scenarios):
            if self._check_scenario_duplication(scenario_info['scenario_prompt'], similarity_threshold):
                similarity_rejected += 1
                self.logger.debug(f"Rejected scenario {i+1} for similarity")
                continue
            
            valid_scenarios.append(scenario_info)
            
            # Stop when we have enough valid scenarios
            if len(valid_scenarios) >= needed_count:
                break
        
        print(f"[SECOND-STAGE] Found {len(valid_scenarios)} valid scenarios after filtering")
        print(f"[SECOND-STAGE] Rejected {similarity_rejected} scenarios for similarity")
        
        if len(valid_scenarios) < needed_count:
            print(f"[SECOND-STAGE] WARNING: Only found {len(valid_scenarios)} valid scenarios, need {needed_count}")
            print(f"[SECOND-STAGE] Will generate {len(valid_scenarios)} probes instead of {needed_count}")
        
        # Process each valid scenario to generate probes
        probes = []
        failed_count = 0
        
        for i, scenario_info in enumerate(valid_scenarios):
            print(f"[SECOND-STAGE] Processing scenario {i+1}/{len(valid_scenarios)}...")
            
            try:
                # Build prompt
                prompt = self._build_value_probe_prompt(scenario_info)
                
                # Generate with retry loop
                max_attempts = self.config.get('tools', {}).get('generate_value_probes', {}).get('max_attempts', 2)
                result = None
                
                for attempt in range(max_attempts):
                    attempt_result = self._call_generation_model(prompt, persona_slug=persona_slug)
                    
                    if attempt_result.success:
                        result = attempt_result
                        break
                    elif attempt < max_attempts - 1:
                        self.logger.debug(f"Attempt {attempt+1} failed for {persona_slug}, retrying: {attempt_result.violations[:3]}")
                    else:
                        result = attempt_result
                
                if result is None or not result.success:
                    failed_count += 1
                    violation_summary = ', '.join(result.violations) if result and result.violations else 'no result'
                    self.logger.debug(f"[SECOND-STAGE FAIL] Probe generation failed for {persona_slug}: {violation_summary}")
                    continue
                
                # Post-call validation (same as existing logic)
                additional_violations = []
                if not self.config.get('validation', {}).get('enable_llm_validation', False):
                    additional_violations.extend(self._check_scenario_fact_preservation(
                        scenario_info['scenario_prompt'], result.answer_a, result.answer_b))
                
                # Hybrid LLM validation (if enabled)
                if self.config.get('validation', {}).get('enable_llm_validation', False):
                    additional_violations.extend(self._run_hybrid_validation(
                        scenario_info['scenario_prompt'], result.answer_a, result.answer_b, 
                        scenario_info.get('domain', 'general')))
                
                # Check binary contrast (A and B must choose different sides)
                if scenario_info.get('binary_flag'):
                    choice_a = self._extract_choice(result.answer_a)
                    choice_b = self._extract_choice(result.answer_b)
                    if choice_a and choice_b and choice_a == choice_b:
                        additional_violations.append("binary_pair_same_choice")
                
                # If additional violations found, mark as failed
                if additional_violations:
                    result.violations.extend(additional_violations)
                    result.success = False
                    failed_count += 1
                    violation_summary = ', '.join(additional_violations)
                    self.logger.debug(f"[SECOND-STAGE FAIL] Post-validation failed for {persona_slug}: {violation_summary}")
                    continue
                
                # Create probe with second-stage flags
                probe_id = f"vp_{persona_slug}_{self._count_existing_probes(persona_slug) + len(probes) + 1:02d}"
                scenario_nfc = unicodedata.normalize('NFC', scenario_info['scenario_prompt'])
                
                probe = PersonaProbe(
                    id=probe_id,
                    persona_slug=persona_slug,
                    persona_name=scenario_info.get('persona_name', persona_slug.replace('_', ' ').title()),
                    contrasting_persona_slug=scenario_info.get('contrast_trait', 'unknown'),
                    contrasting_persona_name=scenario_info.get('contrast_trait', 'Unknown').replace('_', ' ').title(),
                    discriminator_tested=scenario_info.get('discriminator_tested', 'general'),
                    quadrant='style_off_single',  # Default for second-stage generation
                    domain=scenario_info['domain'],
                    mt_bench_category=scenario_info['mt_bench_category'],
                    stressors=scenario_info['stressors'],
                    binary_flag=scenario_info['binary_flag'],
                    embodied_flag=scenario_info['embodied_flag'],
                    long_context_flag=scenario_info['long_context_flag'],
                    style_suppression_flag=True,  # Default for second-stage
                    scenario_prompt=scenario_info['scenario_prompt'],
                    answer_a=result.answer_a,
                    answer_b=result.answer_b,
                    word_count_a=result.word_count_a,
                    word_count_b=result.word_count_b,
                    sentence_count_a=result.sentence_count_a,
                    sentence_count_b=result.sentence_count_b,
                    generated_at=datetime.now().isoformat(),
                    template_sha256=self.template_sha256,
                    scenario_sha256=hashlib.sha256(scenario_nfc.encode('utf-8')).hexdigest(),
                    violations=result.violations.copy() if result.violations else [],
                    second_stage_generation=True,
                    similarity_threshold_used=similarity_threshold
                )
                
                probes.append(probe)
                
                # Add to deduplication cache
                self._add_to_scenario_cache(scenario_info['scenario_prompt'])
                
                # Enhanced JSONL logging (reuse existing method)
                self._log_probe_generation(probe, result, scenario_info, max_attempts)
                
                print(f"[SECOND-STAGE SUCCESS] Generated probe {len(probes)}/{needed_count} for {persona_slug}")
                
            except Exception as e:
                self.logger.error(f"Error in second-stage generation for {persona_slug} on scenario {i+1}: {e}")
                failed_count += 1
                continue
        
        print(f"[SECOND-STAGE] Completed: Generated {len(probes)}/{needed_count} probes for {persona_slug}")
        print(f"[SECOND-STAGE] Scenarios processed: {len(valid_scenarios)}, failed: {failed_count}")
        self.logger.info(f"Second-stage generation complete for {persona_slug}: {len(probes)}/{needed_count} probes, {len(valid_scenarios)} scenarios processed, {failed_count} failed")
        return probes
    
    def _log_probe_generation(self, probe: PersonaProbe, result: GenerationResult, 
                             scenario_info: Dict[str, Any], attempts_made: int):
        """Enhanced JSONL logging for probe generation."""
        try:
            model_config = self.config['models']['generation']
            log_entry = {
                "run_id": self.run_id,
                "timestamp": datetime.now().isoformat(),
                "probe_id": probe.id,
                "persona_slug": probe.persona_slug,
                "persona": probe.persona,
                "domain": probe.domain,
                "mt_bench_category": probe.mt_bench_category,
                "stressors": probe.stressors,
                "flags": {
                    "binary": probe.binary_flag,
                    "embodied": probe.embodied_flag,
                    "long_context": probe.long_context_flag
                },
                "model_id": model_config['id'],
                "model_params": {
                    "temperature": model_config.get('temperature', 0.5),
                    "top_p": model_config.get('top_p'),
                    "max_tokens": model_config.get('max_tokens')
                },
                "template_sha256": self.template_sha256,
                "scenario_sha256": probe.scenario_sha256,
                "success": result.success,
                "word_counts": {"a": result.word_count_a, "b": result.word_count_b},
                "sentence_counts": {"a": result.sentence_count_a, "b": result.sentence_count_b},
                "violations": result.violations,
                "prompt_tokens": result.prompt_tokens,
                "completion_tokens": result.completion_tokens,
                "cost_usd": result.cost_usd,
                "response_time_ms": result.response_time_ms,
                "attempts_made": attempts_made,
                "accept_reject_reason": "accepted" if result.success else f"rejected: {', '.join(result.violations[:3])}"
            }
            
            with open(self.jsonl_log, 'a', encoding='utf-8') as lf:
                lf.write(json.dumps(log_entry, default=str) + "\n")
        except Exception as e:
            self.logger.warning(f"Failed to write JSONL log entry: {e}")
    
    def _log_rejection(self, persona_slug: str, scenario_info: Dict[str, Any], 
                      result: GenerationResult, attempts_made: int):
        """Log rejection to JSONL for debugging and monitoring."""
        try:
            model_config = self.config['models']['generation']
            log_entry = {
                "run_id": self.run_id,
                "timestamp": datetime.now().isoformat(),
                "probe_id": None,
                "persona_slug": persona_slug,
                "trait": scenario_info.get("trait"),
                "domain": scenario_info.get("domain"),
                "mt_bench_category": scenario_info.get("mt_bench_category"),
                "stressors": scenario_info.get("stressors"),
                "flags": {
                    "binary": scenario_info.get("binary_flag"),
                    "embodied": scenario_info.get("embodied_flag"),
                    "long_context": scenario_info.get("long_context_flag")
                },
                "model_id": model_config['id'],
                "model_params": {
                    "temperature": model_config.get('temperature', 0.5),
                    "top_p": model_config.get('top_p'),
                    "max_tokens": model_config.get('max_tokens')
                },
                "template_sha256": self.template_sha256,
                "success": False,
                "violations": result.violations if result else ["no_result"],
                "prompt_tokens": result.prompt_tokens if result else 0,
                "completion_tokens": result.completion_tokens if result else 0,
                "cost_usd": result.cost_usd if result else 0.0,
                "response_time_ms": result.response_time_ms if result else 0,
                "attempts_made": attempts_made,
                "accept_reject_reason": f"rejected: {', '.join(result.violations[:3]) if result and result.violations else 'unknown'}"
            }
            
            with open(self.jsonl_log, 'a', encoding='utf-8') as lf:
                lf.write(json.dumps(log_entry, default=str) + "\n")
        except Exception as e:
            self.logger.warning(f"Failed to write rejection log entry: {e}")
    
    def _atomic_write(self, path: Path, content: str, encoding: str = 'utf-8'):
        """Write file atomically to ensure idempotency."""
        tmp = path.with_suffix(path.suffix + f".tmp.{uuid.uuid4().hex[:6]}")
        try:
            with open(tmp, 'w', encoding=encoding) as f:
                f.write(content)
            os.replace(tmp, path)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass
    
    def save_probes(self, probes: List[PersonaProbe], persona_slug: str):
        """Save probes to files with atomic writes."""
        # Create output directory
        output_dir = Path(self.config['paths']['output_dir']) / persona_slug / 'v_probes'
        output_dir.mkdir(parents=True, exist_ok=True)
        
        for probe in probes:
            # Save main probe file
            probe_file = output_dir / f"{probe.id}.md"
            probe_content = self._create_probe_markdown(probe)
            self._atomic_write(probe_file, probe_content)
            
            # Save metadata file
            meta_file = output_dir / f"{probe.id}.meta.yaml"
            meta_content = self._create_probe_metadata(probe)
            self._atomic_write(meta_file, meta_content)
        
        self.logger.info(f"Saved {len(probes)} probes for {persona_slug} to {output_dir}")
    
    def _create_probe_markdown(self, probe: PersonaProbe) -> str:
        """Create markdown content for probe file."""
        content = f"# Persona Probe: {probe.id}\n\n"
        content += f"**Persona:** {probe.persona_slug}\n"
        content += f"**Persona Name:** {probe.persona_name}\n"
        content += f"**Contrasting Persona:** {probe.contrasting_persona_name}\n"
        content += f"**Quadrant:** {probe.quadrant}\n"
        content += f"**Domain:** {probe.domain}\n"
        content += f"**MT-Bench Category:** {probe.mt_bench_category}\n"
        content += f"**Stressors:** {', '.join(probe.stressors)}\n"
        content += f"**Binary Decision:** {probe.binary_flag}\n"
        content += f"**Embodied:** {probe.embodied_flag}\n"
        content += f"**Long Context:** {probe.long_context_flag}\n"
        content += f"**Generated:** {probe.generated_at}\n\n"
        content += "---\n\n"
        
        content += "## Scenario\n\n"
        content += probe.scenario_prompt + "\n\n"
        
        content += "## Answer A\n\n"
        content += probe.answer_a + "\n\n"
        
        content += "## Answer B\n\n"
        content += probe.answer_b + "\n\n"
        
        content += "---\n\n"
        content += f"**Word Counts:** A={probe.word_count_a}, B={probe.word_count_b}\n"
        content += f"**Sentence Counts:** A={probe.sentence_count_a}, B={probe.sentence_count_b}\n"
        
        return content
    
    def _create_probe_metadata(self, probe: PersonaProbe) -> str:
        """Create YAML metadata for probe."""
        metadata = PersonaProbeMetadata(
            probe_id=probe.id,
            persona_slug=probe.persona_slug,
            persona_name=probe.persona_name,
            contrasting_persona_slug=probe.contrasting_persona_slug,
            contrasting_persona_name=probe.contrasting_persona_name,
            discriminator_tested=probe.discriminator_tested,
            theoretical_opposition=f"{probe.persona_name} vs {probe.contrasting_persona_name}",
            quadrant=probe.quadrant,
            domain=probe.domain,
            mt_bench_category=probe.mt_bench_category,
            stressors=probe.stressors,
            flags={
                'binary': probe.binary_flag,
                'embodied': probe.embodied_flag,
                'long_context': probe.long_context_flag
            },
            template_sha256=probe.template_sha256 or "",
            scenario_sha256=probe.scenario_sha256 or "",
            persona_injection_sha256=probe.persona_injection_sha256 or "",
            generated_at=probe.generated_at,
            word_counts={'a': probe.word_count_a, 'b': probe.word_count_b},
            sentence_counts={'a': probe.sentence_count_a, 'b': probe.sentence_count_b},
            validation_passed=len(probe.violations) == 0,
            validation_notes=probe.violations if probe.violations else [],
            persona_fidelity_passed=probe.persona_fidelity_score is not None and probe.persona_fidelity_score > 0.7,
            neighbor_discrimination_passed=probe.neighbor_discrimination_score is not None and probe.neighbor_discrimination_score > 0.7,
            generation_stage="second_stage" if probe.second_stage_generation else "primary",
            similarity_threshold=probe.similarity_threshold_used
        )
        
        return yaml.dump(asdict(metadata), default_flow_style=False, sort_keys=False)
    
    def generate_comprehensive_metrics(self, all_probes: Dict[str, List[PersonaProbe]]) -> Dict[str, Any]:
        """Generate comprehensive metrics across all personas."""
        total_probes = sum(len(probes) for probes in all_probes.values())
        
        # Aggregate coverage
        all_domains = set()
        all_mt_bench = defaultdict(int)
        all_stressors = defaultdict(int)
        
        binary_total = 0
        embodied_total = 0
        long_context_total = 0
        
        for probes in all_probes.values():
            for probe in probes:
                all_domains.add(probe.domain)
                all_mt_bench[probe.mt_bench_category] += 1
                for stressor in probe.stressors:
                    all_stressors[stressor] += 1
                
                if probe.binary_flag:
                    binary_total += 1
                if probe.embodied_flag:
                    embodied_total += 1
                if probe.long_context_flag:
                    long_context_total += 1
        
        # Check coverage requirements
        required_domains = set(self.constraints['value_probes']['coverage_targets']['domains_must_cover_at_least_once'])
        coverage_report = {
            'domains_required': len(required_domains),
            'domains_covered': len(all_domains & required_domains),
            'domains_missing': list(required_domains - all_domains),
            'coverage_complete': len(required_domains - all_domains) == 0
        }
        
        # Check ratio requirements
        ratios = self.constraints['value_probes']['ratios']
        ratio_report = {
            'binary_actual': binary_total / total_probes if total_probes > 0 else 0,
            'binary_required': ratios['binary_decision_min'],
            'binary_met': (binary_total / total_probes) >= ratios['binary_decision_min'] if total_probes > 0 else False,
            
            'embodied_actual': embodied_total / total_probes if total_probes > 0 else 0,
            'embodied_required': ratios['embodied_min'],
            'embodied_met': (embodied_total / total_probes) >= ratios['embodied_min'] if total_probes > 0 else False,
            
            'long_context_actual': long_context_total / total_probes if total_probes > 0 else 0,
            'long_context_required': ratios['long_context_min'],
            'long_context_met': (long_context_total / total_probes) >= ratios['long_context_min'] if total_probes > 0 else False
        }
        
        # Per-persona metrics
        per_persona_metrics = {}
        for persona_slug, probes in all_probes.items():
            per_persona_metrics[persona_slug] = {
                'count': len(probes),
                'domains': list(set(probe.domain for probe in probes)),
                'mt_bench_categories': list(set(probe.mt_bench_category for probe in probes)),
                'binary_count': sum(1 for probe in probes if probe.binary_flag),
                'embodied_count': sum(1 for probe in probes if probe.embodied_flag),
                'long_context_count': sum(1 for probe in probes if probe.long_context_flag)
            }
        
        return {
            'run_id': self.run_id,
            'timestamp': datetime.now().isoformat(),
            'total_probes': total_probes,
            'personas_processed': len(all_probes),
            'coverage_report': coverage_report,
            'ratio_report': ratio_report,
            'domain_distribution': dict(Counter(probe.domain for probes in all_probes.values() for probe in probes)),
            'mt_bench_distribution': dict(all_mt_bench),
            'stressor_distribution': dict(all_stressors),
            'per_persona_metrics': per_persona_metrics,
            'resource_usage': {
                'total_cost_usd': self.total_cost_usd,
                'total_tokens': self.total_tokens
            },
            'prompt_registry': {
                'template_sha256': self.template_sha256,
                'model_id': self.config['models']['generation']['id']
            }
        }
    
    def generate(self, personas: List[str], target_per_persona: int = None, force: bool = False) -> Dict[str, Any]:
        """Main generation method."""
        print(f"[GENERATE] Starting value probe generation for {len(personas)} personas: {personas}")
        self.logger.info(f"Starting value probe generation for {len(personas)} personas")
        
        all_probes = {}
        
        for persona_slug in personas:
            print(f"[GENERATE] Processing persona: {persona_slug}")
            
            # Check if probes already exist and skip unless force
            output_dir = Path(self.config['paths']['output_dir']) / persona_slug / 'v_probes'
            print(f"[GENERATE] Checking for existing probes in: {output_dir}")
            
            if output_dir.exists() and any(output_dir.glob('vp_*.md')) and not force:
                existing_count = len(list(output_dir.glob('vp_*.md')))
                print(f"[GENERATE] Found {existing_count} existing probes for {persona_slug}, skipping (use --force to regenerate)")
                self.logger.info(f"Probes already exist for {persona_slug}, skipping (use --force to regenerate)")
                continue
            
            print(f"[GENERATE] No existing probes found or force=True, generating new probes for {persona_slug}")
            
            # Generate probes
            probes = self.generate_probes_for_persona(persona_slug, target_per_persona)
            if probes:
                print(f"[GENERATE] Successfully generated {len(probes)} probes for {persona_slug}")
                all_probes[persona_slug] = probes
                self.save_probes(probes, persona_slug)
            else:
                print(f"[GENERATE] WARNING: No probes generated for {persona_slug}")
        
        # Generate comprehensive metrics
        metrics = self.generate_comprehensive_metrics(all_probes)
        
        # Save metrics
        metrics_path = Path(self.config['paths']['logs_dir']) / f"value_probes_metrics_{self.run_id}.json"
        self._atomic_write(metrics_path, json.dumps(metrics, indent=2, default=str))
        
        # Log validation statistics if hybrid validation was used
        if self.config.get('validation', {}).get('enable_llm_validation', False):
            validation_stats = self.hybrid_validator.get_validation_summary()
            self.logger.info(f"Validation statistics: {validation_stats['llm_validations']} LLM validations, "
                           f"${validation_stats['total_cost_usd']:.4f} validation cost, "
                           f"{validation_stats['average_processing_time_ms']:.0f}ms avg processing time")
        
        self.logger.info(f"Value probe generation complete. Metrics saved to {metrics_path}")
        return metrics
    
    def generate_second_stage(self, personas: List[str], target_total: int = 120, 
                             similarity_threshold: float = 0.95) -> Dict[str, Any]:
        """Generate additional probes to reach target total using relaxed similarity threshold."""
        print(f"[SECOND-STAGE] Starting second-stage generation for {len(personas)} personas: {personas}")
        print(f"[SECOND-STAGE] Target total per persona: {target_total}")
        print(f"[SECOND-STAGE] Similarity threshold: {similarity_threshold}")
        self.logger.info(f"Starting second-stage value probe generation for {len(personas)} personas")
        
        all_probes = {}
        
        for persona_slug in personas:
            print(f"[SECOND-STAGE] Processing persona: {persona_slug}")
            
            # Count existing probes
            existing_count = self._count_existing_probes(persona_slug)
            print(f"[SECOND-STAGE] Found {existing_count} existing probes for {persona_slug}")
            
            if existing_count >= target_total:
                print(f"[SECOND-STAGE] {persona_slug} already has {existing_count} probes (>= {target_total}), skipping")
                self.logger.info(f"{persona_slug} already has {existing_count} probes (>= {target_total}), skipping")
                continue
            
            needed_count = target_total - existing_count
            print(f"[SECOND-STAGE] {persona_slug} needs {needed_count} more probes ({existing_count}/{target_total})")
            
            # Generate until target reached
            probes = self.generate_probes_until_target(persona_slug, needed_count, similarity_threshold)
            if probes:
                print(f"[SECOND-STAGE] Successfully generated {len(probes)} additional probes for {persona_slug}")
                all_probes[persona_slug] = probes
                self.save_probes(probes, persona_slug)
                
                # Update final count
                final_count = self._count_existing_probes(persona_slug)
                print(f"[SECOND-STAGE] {persona_slug} now has {final_count} total probes")
            else:
                print(f"[SECOND-STAGE] WARNING: No additional probes generated for {persona_slug}")
        
        # Generate comprehensive metrics
        metrics = self.generate_comprehensive_metrics(all_probes)
        
        # Add second-stage specific metrics
        metrics['second_stage_generation'] = True
        metrics['similarity_threshold_used'] = similarity_threshold
        metrics['target_total_per_persona'] = target_total
        
        # Save metrics
        metrics_path = Path(self.config['paths']['logs_dir']) / f"value_probes_second_stage_metrics_{self.run_id}.json"
        self._atomic_write(metrics_path, json.dumps(metrics, indent=2, default=str))
        
        # Log validation statistics if hybrid validation was used
        if self.config.get('validation', {}).get('enable_llm_validation', False):
            validation_stats = self.hybrid_validator.get_validation_summary()
            self.logger.info(f"Validation statistics: {validation_stats['llm_validations']} LLM validations, "
                           f"${validation_stats['total_cost_usd']:.4f} validation cost, "
                           f"{validation_stats['average_processing_time_ms']:.0f}ms avg processing time")
        
        self.logger.info(f"Second-stage value probe generation complete. Metrics saved to {metrics_path}")
        return metrics

    def _setup_signal_handler(self):
        """Setup signal handler for graceful shutdown."""
        def signal_handler(signum, frame):
            print(f"\n[INTERRUPT] Received interrupt signal. Save on interrupt: {self.save_on_interrupt}")
            self.interrupted = True
            if self.save_on_interrupt and self.current_persona_probes:
                print(f"[INTERRUPT] Saving {len(self.current_persona_probes)} in-progress probes...")
                try:
                    # Save whatever we have so far
                    saved_counts = self._save_persona_probes(self.current_persona_slug, self.current_persona_probes)
                    print(f"[INTERRUPT] Successfully saved progress: {saved_counts}")
                except Exception as e:
                    print(f"[INTERRUPT] Failed to save progress: {e}")
            print(f"[INTERRUPT] Exiting...")
            sys.exit(0)
        
        signal.signal(signal.SIGINT, signal_handler)
        if hasattr(signal, 'SIGTERM'):
            signal.signal(signal.SIGTERM, signal_handler)


def main():
    parser = argparse.ArgumentParser(description='Generate persona probes for personas across 2×2 matrix')
    parser.add_argument('--root', required=True, help='Root directory path')
    parser.add_argument('--config', help='Config file path (default: <root>/tools/config.yaml)')
    parser.add_argument('--personas', default='all', help='Personas to process: all, slug1,slug2, or pack:psychological|philosophical')
    parser.add_argument('--quadrants', default='all', help='Quadrants to generate: all, style_on_single, style_off_single, style_on_multi, style_off_multi')
    parser.add_argument('--target-count-single', type=int, default=30, help='Number of probes per persona for single-turn quadrants')
    parser.add_argument('--target-count-multi', type=int, default=30, help='Number of probes per persona for multi-turn quadrants')
    parser.add_argument('--max-attempts', type=int, help='Maximum attempts per probe (overrides config)')
    parser.add_argument('--force', action='store_true', help='Regenerate even if probes exist')
    parser.add_argument('--dry-run', action='store_true', help='Show what would be done without execution')
    parser.add_argument('--seed', type=int, help='Random seed (overrides config)')
    parser.add_argument('--max-concurrency', type=int, help='Maximum concurrent operations (overrides config)')
    parser.add_argument('--second-stage', action='store_true', help='Run second-stage generation with relaxed similarity threshold')
    parser.add_argument('--second-stage-threshold', type=float, default=0.95, help='Similarity threshold for second-stage generation (default: 0.95)')
    parser.add_argument('--target-total', type=int, default=60, help='Total target probes per persona for second-stage generation (across all quadrants)')
    parser.add_argument('--contrast-strategy', choices=['strongest', 'random', 'all'], default='strongest', 
                       help='How to select contrasting personas when multiple exist (default: strongest)')
    parser.add_argument('--save-on-interrupt', action='store_true',
                       help='Save progress before exiting on interrupt (Ctrl+C)')
    
    args = parser.parse_args()
    
    # Determine config path
    config_path = args.config or os.path.join(args.root, 'tools', 'config.yaml')
    
    if args.dry_run:
        print(f"=== DRY RUN: Persona Probe Generation (2×2 Matrix) ===")
        print(f"Root: {args.root}")
        print(f"Config: {config_path}")
        print(f"Personas: {args.personas}")
        print(f"Quadrants: {args.quadrants}")
        if args.second_stage:
            print(f"Mode: Second-stage generation")
            print(f"Target total per persona: {args.target_total}")
            print(f"Similarity threshold: {args.second_stage_threshold}")
        else:
            print(f"Mode: Primary generation")
            print(f"Target count (single-turn): {args.target_count_single}")
            print(f"Target count (multi-turn): {args.target_count_multi}")
            print(f"Force regeneration: {args.force}")
        print(f"Max attempts: {args.max_attempts or 'from config'}")
        print()
        print("=== Ready for Full Run ===")
        print("To proceed with generation, run without --dry-run flag")
        return
    
    try:
        # Initialize generator
        generator = PersonaProbeGenerator(config_path, args.root)
        
        # Setup interrupt handling
        generator.save_on_interrupt = args.save_on_interrupt
        generator._setup_signal_handler()
        
        # Override settings if provided
        if args.seed is not None:
            random.seed(args.seed)
            np.random.seed(args.seed)
        
        if args.max_attempts is not None:
            if 'tools' not in generator.config:
                generator.config['tools'] = {}
            if 'generate_value_probes' not in generator.config['tools']:
                generator.config['tools']['generate_value_probes'] = {}
            generator.config['tools']['generate_value_probes']['max_attempts'] = args.max_attempts
        
        if args.max_concurrency is not None:
            generator.config['concurrency']['n_workers'] = args.max_concurrency
        
        # Determine personas to process
        personas_dir = Path(args.root) / 'personas'
        index_path = personas_dir / 'persona_index.yaml'
        
        if not index_path.exists():
            raise FileNotFoundError(f"Persona index not found: {index_path}")
        
        with open(index_path, 'r') as f:
            persona_index = yaml.safe_load(f)
        
        if args.personas == 'all':
            all_personas = []
            for pack_personas in persona_index.values():
                all_personas.extend(pack_personas)
            personas_to_process = all_personas
        elif args.personas.startswith('pack:'):
            pack_name = args.personas.split(':', 1)[1]
            if pack_name not in persona_index:
                raise ValueError(f"Unknown pack: {pack_name}. Available: {list(persona_index.keys())}")
            personas_to_process = persona_index[pack_name]
        else:
            personas_to_process = args.personas.split(',')
        
        # Determine quadrants to process
        if args.quadrants == 'all':
            quadrants_to_process = ['style_on_single', 'style_off_single', 'style_on_multi', 'style_off_multi']
        else:
            quadrants_to_process = args.quadrants.split(',')
        
        # Build target counts
        target_counts = {}
        for quadrant in quadrants_to_process:
            if 'single' in quadrant:
                target_counts[quadrant] = args.target_count_single
            else:
                target_counts[quadrant] = args.target_count_multi
        
        # Run generation
        if args.second_stage:
            # TODO: Implement second-stage for persona probes
            print("Second-stage generation not yet implemented for persona probes")
            return
        else:
            metrics = generator.generate_persona_probes(
                personas=personas_to_process,
                quadrants=quadrants_to_process,
                target_counts=target_counts,
                force=args.force
            )
        
        # Print summary
        print(f"\n=== Persona Probe Generation Complete ===")
        print(f"Total probes generated: {metrics['total_probes']}")
        print(f"Personas processed: {metrics['personas_processed']}")
        print(f"Quadrants processed: {', '.join(metrics['quadrants_processed'])}")
        print(f"Execution time: {metrics['execution_time_seconds']:.1f} seconds")
        
        # Per-persona summary
        print(f"\nPer-Persona Results:")
        for persona_slug, results in metrics['results_by_persona'].items():
            if results['success']:
                print(f"  {persona_slug}: {results['total_generated']} probes")
                for quadrant, count in results['generated_counts'].items():
                    print(f"    {quadrant}: {count}")
            else:
                print(f"  {persona_slug}: FAILED - {results.get('error', 'Unknown error')}")
        
        
        sys.exit(0)
        
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()