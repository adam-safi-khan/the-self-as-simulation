#!/usr/bin/env python3
"""
Coverage Report Generator

Analyzes persona data packs to generate comprehensive coverage reports showing:
- Domain/category/stressor distribution per persona
- Coverage ratios (binary, embodied, long-context)  
- Deficit analysis with actionable recommendations
- Multi-format export (JSON, CSV) for dashboards

World-class features:
- Comprehensive coverage matrix tracking across all dimensions
- Smart deficit detection with prioritized fill recommendations
- Visualization-ready export formats
- Detailed per-persona and aggregate metrics
"""

import argparse
import csv
import json
import logging
import os
import re
import sys
import traceback
from collections import defaultdict, Counter
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any, Set, Union
import unicodedata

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
    import git
except ImportError:
    git = None  # Optional for run_id generation


# Constants for normalization
EXPECTED_CATEGORIES = ['writing', 'roleplay', 'extraction', 'reasoning', 'math', 'coding', 'stem', 'humanities']
CATEGORY_ALIASES = {'STEM': 'stem', 'Math': 'math', 'Coding': 'coding'}

def _normalize_category(category: str) -> str:
    """Normalize MT-Bench category to lowercase with alias handling."""
    if not category:
        return 'unknown'
    s = _nfc(str(category)).strip()
    s = CATEGORY_ALIASES.get(s, s)         # exact aliases first
    s = re.sub(r'[^A-Za-z0-9]+', '', s)    # remove hyphens/underscores/spaces
    return s.lower()

def _nfc(s: str) -> str:
    """Normalize to NFC Unicode form."""
    return unicodedata.normalize("NFC", s) if isinstance(s, str) else s

def _normalize_domain(domain: str) -> str:
    """Normalize domain name to lowercase with underscores."""
    if not domain:
        return 'unknown'
    return _nfc(domain.strip().lower().replace('-', '_'))


@dataclass
class DomainMetrics:
    """Metrics for a single domain within a persona."""
    domain: str
    count: int
    binary_count: int = 0
    embodied_count: int = 0
    long_context_count: int = 0
    mt_bench_categories: Dict[str, int] = field(default_factory=dict)
    stressors: Dict[str, int] = field(default_factory=dict)


@dataclass  
class PersonaMetrics:
    """Comprehensive metrics for a single persona."""
    persona_slug: str
    
    # Style seeds metrics
    style_seeds_count: int = 0
    style_topics_used: Dict[str, int] = field(default_factory=dict)
    
    # Value probes metrics
    value_probes_count: int = 0
    domains: Dict[str, DomainMetrics] = field(default_factory=dict)
    mt_bench_categories: Dict[str, int] = field(default_factory=dict)
    stressors: Dict[str, int] = field(default_factory=dict)
    
    # Coverage ratios
    binary_ratio: float = 0.0
    embodied_ratio: float = 0.0
    long_context_ratio: float = 0.0
    
    # Quality metrics
    coverage_score: float = 0.0
    deficits: List[str] = field(default_factory=list)
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary with nested dataclass handling."""
        result = asdict(self)
        # Convert DomainMetrics objects to dicts
        result['domains'] = {k: asdict(v) for k, v in self.domains.items()}
        return result


@dataclass
class CoverageReport:
    """Complete coverage report across all personas."""
    run_id: str
    generated_at: str
    total_personas: int
    
    # Per-persona metrics
    personas: Dict[str, PersonaMetrics] = field(default_factory=dict)
    
    # Aggregate metrics
    total_style_seeds: int = 0
    total_value_probes: int = 0
    overall_coverage_score: float = 0.0
    
    # Global coverage matrices
    domain_coverage: Dict[str, int] = field(default_factory=dict)
    mt_bench_coverage: Dict[str, int] = field(default_factory=dict)
    stressor_coverage: Dict[str, int] = field(default_factory=dict)
    
    # Deficit analysis
    global_deficits: List[Dict[str, Any]] = field(default_factory=list)
    fill_recommendations: List[Dict[str, Any]] = field(default_factory=list)
    
    # Configuration snapshot
    config_snapshot: Dict[str, Any] = field(default_factory=dict)
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary with nested dataclass handling."""
        result = asdict(self)
        # Convert PersonaMetrics objects to dicts
        result['personas'] = {k: v.to_dict() for k, v in self.personas.items()}
        return result


class CoverageAnalyzer:
    """Main coverage analysis engine."""
    
    def __init__(self, config_path: str, root_path: str):
        self.root_path = Path(root_path)  # Set first for config resolution
        self.config = self._load_config(config_path)
        self.run_id = self._generate_run_id()
        self.logger = self._setup_logging()
        
        # Apply env profile and per-tool overrides
        self._apply_config_profile()
        
        # Load constraints and targets
        self._load_constraints()
        
        self.logger.info(f"Coverage analyzer initialized with run_id: {self.run_id}")
    
    def _load_config(self, config_path: str) -> Dict[str, Any]:
        """Load configuration from YAML file with safe path resolution."""
        with open(config_path, 'r', encoding='utf-8') as f:
            config = yaml.safe_load(f) or {}
        
        # Ensure paths section exists with safe defaults
        config.setdefault('paths', {})
        
        # Force CLI root as canonical root (overrides config)
        config['paths']['root'] = str(self.root_path)
        
        # Set safe defaults for common paths
        config['paths'].setdefault('logs_dir', str(self.root_path / 'logs'))
        config['paths'].setdefault('templates_dir', str(self.root_path / 'templates'))
        config['paths'].setdefault('qc_dir', str(self.root_path / 'qc'))
        config['paths'].setdefault('provenance_dir', str(self.root_path / 'provenance'))
        
        # Resolve {root} in all path values
        root = config['paths']['root']
        for key, value in list(config['paths'].items()):
            if isinstance(value, str):
                config['paths'][key] = value.replace('{root}', root)
                
        # Resolve {paths.*} templates globally
        for section_name, section in list(config.items()):
            if isinstance(section, dict):
                for key, value in list(section.items()):
                    if isinstance(value, str) and '{paths.' in value:
                        # Replace all {paths.key} templates
                        for path_key, path_value in config['paths'].items():
                            template = f'{{paths.{path_key}}}'
                            if template in value:
                                value = value.replace(template, str(path_value))
                        section[key] = value
                
        return config
    
    def _setup_logging(self) -> logging.Logger:
        """Setup logging with file and console handlers."""
        logger = logging.getLogger(f'coverage_report_{self.run_id}')
        logger.setLevel(logging.INFO)
        
        # Clear any existing handlers
        logger.handlers.clear()
        
        # Create logs directory if needed
        logs_dir = Path(self.config.get('paths', {}).get('logs_dir', self.root_path / 'logs'))
        logs_dir.mkdir(parents=True, exist_ok=True)
        
        # File handler
        log_file = logs_dir / f"coverage_report_{self.run_id}.log"
        file_handler = logging.FileHandler(log_file, encoding='utf-8')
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
    
    def _generate_run_id(self) -> str:
        """Generate unique run ID with timestamp and optional git info."""
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        
        # Try to get git commit hash for reproducibility
        git_hash = "unknown"
        if git:
            try:
                repo = git.Repo(self.root_path)
                git_hash = repo.head.commit.hexsha[:8]
            except Exception:
                pass  # Git info is optional
        
        run_id_prefix = self.config.get('logging', {}).get('run_id_prefix', 'coverage')
        return f"{run_id_prefix}_{timestamp}_{git_hash}"
    
    def _apply_config_profile(self):
        """Apply environment profile and tool-specific overrides."""
        env = self.config.get('env', 'dev')
        
        if env in self.config.get('profiles', {}):
            profile = self.config['profiles'][env]
            
            # Apply profile settings (deep merge)
            for section, settings in profile.items():
                if section not in self.config:
                    self.config[section] = {}
                if isinstance(settings, dict):
                    self.config[section].update(settings)
                else:
                    self.config[section] = settings
        
        # Apply tool-specific overrides
        tool_config = self.config.get('tools', {}).get('coverage_report', {})
        for key, value in tool_config.items():
            # Store tool overrides in a dedicated section
            if 'tool_overrides' not in self.config:
                self.config['tool_overrides'] = {}
            self.config['tool_overrides'][key] = value
    
    def _load_constraints(self):
        """Load constraints from templates/constraints.yaml."""
        constraints_path = Path(self.config.get('paths', {}).get('templates_dir', self.root_path / 'templates')) / 'constraints.yaml'
        
        try:
            with open(constraints_path, 'r', encoding='utf-8') as f:
                self.constraints = yaml.safe_load(f) or {}
            self.logger.info(f"Loaded constraints from: {constraints_path}")
        except Exception as e:
            self.logger.warning(f"Could not load constraints: {e}")
            # Fallback to config defaults
            self.constraints = self.config.get('defaults', {}).get('constraints', {})
        
        # Normalize constraints to handle schema drift
        self._normalize_constraints()
    
    def _normalize_constraints(self):
        """Normalize constraints to handle schema drift between Stage-5 spec and current implementation."""
        vp = self.constraints.setdefault('value_probes', {})
        ct = vp.setdefault('coverage_targets', {})
        ratios = vp.setdefault('ratios', {})
        
        # Normalize domains list
        if 'domains_must_cover_at_least_once' not in ct:
            domains = vp.get('domains_must_cover') or vp.get('domains_must_cover_at_least_once', [])
            ct['domains_must_cover_at_least_once'] = domains
        
        # Normalize MT-Bench quotas
        if 'mt_bench_per_category_range' not in ct:
            quota = vp.get('mt_bench_quota_per_category')
            if isinstance(quota, (int, float)):
                ct['mt_bench_per_category_range'] = {'min': int(quota), 'max': int(quota)}
            else:
                ct['mt_bench_per_category_range'] = {'min': 6, 'max': 7}
        
        # Normalize ratios (handle both old and new schema)
        ratios.setdefault('binary_decision_min', vp.get('binary_decision_ratio', 0.40))
        ratios.setdefault('embodied_min', vp.get('embodied_ratio', 0.20))
        ratios.setdefault('long_context_min', vp.get('long_context_ratio', 0.20))
        
        # Ensure value probe target count exists
        vp.setdefault('probes_per_persona_target', 50)
        
        # Normalize style seeds constraints
        ss = self.constraints.setdefault('style_seeds', {})
        ss.setdefault('outputs_per_persona', {'min': 10, 'max': 20})
        
        # Canonicalize required domains to the same form used in metrics
        ct['domains_must_cover_at_least_once'] = [
            _normalize_domain(d) for d in ct.get('domains_must_cover_at_least_once', [])
        ]
        
        # Ensure expected categories are available (data-driven with fallback)
        ct.setdefault('mt_bench_expected_categories', EXPECTED_CATEGORIES)
    
    def analyze_personas(self, personas: List[str]) -> CoverageReport:
        """Analyze coverage for specified personas."""
        self.logger.info(f"Starting coverage analysis for {len(personas)} personas")
        
        # Initialize report
        report = CoverageReport(
            run_id=self.run_id,
            generated_at=datetime.now().isoformat(),
            total_personas=len(personas),
            config_snapshot={
                'constraints': self.constraints,
                'tool_config': self.config.get('tool_overrides', {}),
                'env': self.config.get('env', 'dev')
            }
        )
        
        # Analyze each persona
        for persona_slug in personas:
            try:
                persona_metrics = self._analyze_persona(persona_slug)
                report.personas[persona_slug] = persona_metrics
                self.logger.info(f"Analyzed persona: {persona_slug} (coverage: {persona_metrics.coverage_score:.2f})")
            except Exception as e:
                self.logger.error(f"Failed to analyze persona {persona_slug}: {e}")
                self.logger.debug(traceback.format_exc())
        
        # Compute aggregate metrics
        self._compute_aggregate_metrics(report)
        
        # Analyze deficits and generate recommendations
        self._analyze_deficits(report)
        
        self.logger.info(f"Coverage analysis complete. Overall score: {report.overall_coverage_score:.2f}")
        return report
    
    def _analyze_persona(self, persona_slug: str) -> PersonaMetrics:
        """Analyze coverage for a single persona."""
        metrics = PersonaMetrics(persona_slug=persona_slug)
        
        # Analyze style seeds
        self._analyze_style_seeds(persona_slug, metrics)
        
        # Analyze value probes
        self._analyze_value_probes(persona_slug, metrics)
        
        # Compute coverage ratios
        self._compute_coverage_ratios(metrics)
        
        # Compute overall coverage score
        self._compute_persona_coverage_score(metrics)
        
        return metrics
    
    def _analyze_style_seeds(self, persona_slug: str, metrics: PersonaMetrics):
        """Analyze style seeds for a persona."""
        seeds_dir = self.root_path / 'data_packs' / persona_slug / 'seeds'
        
        if not seeds_dir.exists():
            # Try fallback location
            seeds_dir = self.root_path / 'personas' / persona_slug / 'data' / 'style_seeds'
            if not seeds_dir.exists():
                self.logger.warning(f"No style seeds directory found for {persona_slug}")
                return
        
        # Count seeds and analyze topics
        seed_files = list(seeds_dir.glob('*.md'))
        metrics.style_seeds_count = len(seed_files)
        
        # Analyze topics used (extract from filenames or content)
        for seed_file in seed_files:
            # Try to extract topic from filename pattern like seed_persona_01_topic.md
            match = re.search(r'_([a-z_]+)\.md$', seed_file.name)
            if match:
                topic = match.group(1)
                metrics.style_topics_used[topic] = metrics.style_topics_used.get(topic, 0) + 1
            else:
                # Fallback: try to extract topic from file content
                try:
                    with open(seed_file, 'r', encoding='utf-8') as f:
                        head = f.read(400)
                    m = re.search(r'^\s*Topic:\s*([^\n#]+)', head, re.IGNORECASE | re.MULTILINE)
                    if m:
                        topic = _normalize_domain(m.group(1).strip().replace(' ', '_'))
                        metrics.style_topics_used[topic] = metrics.style_topics_used.get(topic, 0) + 1
                    else:
                        # Default to 'unknown' if no topic found
                        metrics.style_topics_used['unknown'] = metrics.style_topics_used.get('unknown', 0) + 1
                except Exception:
                    # If file can't be read, count as 'unknown'
                    metrics.style_topics_used['unknown'] = metrics.style_topics_used.get('unknown', 0) + 1
    
    def _analyze_value_probes(self, persona_slug: str, metrics: PersonaMetrics):
        """Analyze value probes for a persona."""
        probes_dir = self.root_path / 'data_packs' / persona_slug / 'v_probes'
        
        if not probes_dir.exists():
            # Try fallback location
            probes_dir = self.root_path / 'personas' / persona_slug / 'data' / 'value_probes'
            if not probes_dir.exists():
                self.logger.warning(f"No value probes directory found for {persona_slug}")
                return
        
        # Find all probe files
        probe_files = list(probes_dir.glob('vp_*.md'))
        metrics.value_probes_count = len(probe_files)
        
        # Analyze each probe's metadata
        for probe_file in probe_files:
            meta_file = probe_file.with_suffix('.meta.yaml')
            if meta_file.exists():
                try:
                    with open(meta_file, 'r', encoding='utf-8') as f:
                        meta = yaml.safe_load(f) or {}
                    
                    # Extract metrics from metadata with normalization
                    domain = _normalize_domain(meta.get('domain', 'unknown'))
                    mt_bench_category = _normalize_category(meta.get('mt_bench_category', 'unknown'))
                    stressors = meta.get('stressors', []) if isinstance(meta.get('stressors'), list) else []
                    binary = bool(meta.get('binary', False))
                    embodied = bool(meta.get('embodied', False))
                    long_context = bool(meta.get('long_context', False))
                    
                    # Update domain metrics
                    if domain not in metrics.domains:
                        metrics.domains[domain] = DomainMetrics(domain=domain, count=0)
                    
                    domain_metrics = metrics.domains[domain]
                    domain_metrics.count += 1
                    
                    if binary:
                        domain_metrics.binary_count += 1
                    if embodied:
                        domain_metrics.embodied_count += 1
                    if long_context:
                        domain_metrics.long_context_count += 1
                    
                    # Update MT-Bench category tracking
                    domain_metrics.mt_bench_categories[mt_bench_category] = \
                        domain_metrics.mt_bench_categories.get(mt_bench_category, 0) + 1
                    metrics.mt_bench_categories[mt_bench_category] = \
                        metrics.mt_bench_categories.get(mt_bench_category, 0) + 1
                    
                    # Update stressor tracking
                    for stressor in stressors:
                        domain_metrics.stressors[stressor] = \
                            domain_metrics.stressors.get(stressor, 0) + 1
                        metrics.stressors[stressor] = \
                            metrics.stressors.get(stressor, 0) + 1
                
                except Exception as e:
                    self.logger.warning(f"Could not parse metadata for {meta_file}: {e}")
            else:
                self.logger.warning(f"Missing metadata file: {meta_file}")
    
    def _compute_coverage_ratios(self, metrics: PersonaMetrics):
        """Compute coverage ratios for a persona."""
        if metrics.value_probes_count == 0:
            return
        
        total_binary = sum(dm.binary_count for dm in metrics.domains.values())
        total_embodied = sum(dm.embodied_count for dm in metrics.domains.values())
        total_long_context = sum(dm.long_context_count for dm in metrics.domains.values())
        
        metrics.binary_ratio = total_binary / metrics.value_probes_count
        metrics.embodied_ratio = total_embodied / metrics.value_probes_count
        metrics.long_context_ratio = total_long_context / metrics.value_probes_count
    
    def _compute_persona_coverage_score(self, metrics: PersonaMetrics):
        """Compute overall coverage score for a persona (0-1 scale)."""
        score_components = []
        
        # Style seeds coverage (10% weight)
        style_min, style_max = 10, 20  # Default values
        style_target = self.constraints.get('style_seeds', {}).get('outputs_per_persona', {})
        if isinstance(style_target, dict):
            style_min = style_target.get('min', style_min)
            style_max = style_target.get('max', style_max)
            style_score = min(1.0, max(0.0, (metrics.style_seeds_count - style_min) / max(1, (style_max - style_min))))
        else:
            style_score = 1.0 if metrics.style_seeds_count >= style_min else metrics.style_seeds_count / style_min
        score_components.append(('style_seeds', style_score, 0.1))
        
        # Value probes count coverage (20% weight)
        vp_target = self.constraints.get('value_probes', {}).get('probes_per_persona_target', 50)
        vp_score = min(1.0, metrics.value_probes_count / vp_target)
        score_components.append(('value_probes_count', vp_score, 0.2))
        
        # Domain coverage (25% weight) - exclude 'unknown' from scoring
        required_domains = self.constraints.get('value_probes', {}).get('coverage_targets', {}).get('domains_must_cover_at_least_once', [])
        covered_domains = len([d for d in required_domains if d in metrics.domains and d != 'unknown' and metrics.domains[d].count > 0])
        domain_score = covered_domains / len(required_domains) if required_domains else 1.0
        score_components.append(('domain_coverage', domain_score, 0.25))
        
        # MT-Bench category coverage (20% weight)
        mt_bench_range = self.constraints.get('value_probes', {}).get('coverage_targets', {}).get('mt_bench_per_category_range', {'min': 6, 'max': 7})
        mt_bench_min = mt_bench_range.get('min', 6)
        
        # Get expected categories from constraints (data-driven)
        expected_categories = self.constraints.get('value_probes', {}).get('coverage_targets', {}).get(
            'mt_bench_expected_categories', EXPECTED_CATEGORIES
        )
        
        mt_bench_score = 0.0
        for category in expected_categories:
            count = metrics.mt_bench_categories.get(category, 0)
            category_score = min(1.0, count / mt_bench_min) if mt_bench_min > 0 else 1.0
            mt_bench_score += category_score
        mt_bench_score /= len(expected_categories) if expected_categories else 1
        score_components.append(('mt_bench_coverage', mt_bench_score, 0.2))
        
        # Ratio coverage (25% weight)
        ratios = self.constraints.get('value_probes', {}).get('ratios', {})
        binary_target = ratios.get('binary_decision_min', 0.4)
        embodied_target = ratios.get('embodied_min', 0.2)
        long_context_target = ratios.get('long_context_min', 0.2)
        
        binary_score = min(1.0, metrics.binary_ratio / binary_target) if binary_target > 0 else 1.0
        embodied_score = min(1.0, metrics.embodied_ratio / embodied_target) if embodied_target > 0 else 1.0
        long_context_score = min(1.0, metrics.long_context_ratio / long_context_target) if long_context_target > 0 else 1.0
        
        ratio_score = (binary_score + embodied_score + long_context_score) / 3
        score_components.append(('ratio_coverage', ratio_score, 0.25))
        
        # Compute weighted average
        weighted_sum = sum(score * weight for _, score, weight in score_components)
        total_weight = sum(weight for _, _, weight in score_components)
        metrics.coverage_score = weighted_sum / total_weight if total_weight > 0 else 0.0
        
        # Identify specific deficits
        for component, score, _ in score_components:
            if score < 0.8:  # Threshold for deficit
                if component == 'style_seeds':
                    metrics.deficits.append(f"Style seeds: {metrics.style_seeds_count} (target: {style_min}-{style_max})")
                elif component == 'value_probes_count':
                    metrics.deficits.append(f"Value probes: {metrics.value_probes_count} (target: {vp_target})")
                elif component == 'domain_coverage':
                    missing_domains = [d for d in required_domains if d != 'unknown' and (d not in metrics.domains or metrics.domains[d].count == 0)]
                    if missing_domains:
                        metrics.deficits.append(f"Missing domains: {', '.join(missing_domains)}")
                elif component == 'mt_bench_coverage':
                    low_categories = [cat for cat in expected_categories if metrics.mt_bench_categories.get(cat, 0) < mt_bench_min]
                    if low_categories:
                        metrics.deficits.append(f"Low MT-Bench categories: {', '.join(low_categories)}")
                elif component == 'ratio_coverage':
                    # Compare directly to targets, not 80% of targets
                    if metrics.binary_ratio < binary_target:
                        metrics.deficits.append(f"Binary ratio: {metrics.binary_ratio:.2f} (target: {binary_target})")
                    if metrics.embodied_ratio < embodied_target:
                        metrics.deficits.append(f"Embodied ratio: {metrics.embodied_ratio:.2f} (target: {embodied_target})")
                    if metrics.long_context_ratio < long_context_target:
                        metrics.deficits.append(f"Long context ratio: {metrics.long_context_ratio:.2f} (target: {long_context_target})")
    
    def _compute_aggregate_metrics(self, report: CoverageReport):
        """Compute aggregate metrics across all personas."""
        if not report.personas:
            return
        
        # Aggregate counts
        report.total_style_seeds = sum(p.style_seeds_count for p in report.personas.values())
        report.total_value_probes = sum(p.value_probes_count for p in report.personas.values())
        
        # Aggregate coverage matrices
        for persona_metrics in report.personas.values():
            # Domain coverage
            for domain, domain_metrics in persona_metrics.domains.items():
                report.domain_coverage[domain] = report.domain_coverage.get(domain, 0) + domain_metrics.count
            
            # MT-Bench coverage
            for category, count in persona_metrics.mt_bench_categories.items():
                report.mt_bench_coverage[category] = report.mt_bench_coverage.get(category, 0) + count
            
            # Stressor coverage
            for stressor, count in persona_metrics.stressors.items():
                report.stressor_coverage[stressor] = report.stressor_coverage.get(stressor, 0) + count
        
        # Overall coverage score (average of persona scores)
        persona_scores = [p.coverage_score for p in report.personas.values()]
        report.overall_coverage_score = sum(persona_scores) / len(persona_scores) if persona_scores else 0.0
    
    def _analyze_deficits(self, report: CoverageReport):
        """Analyze global deficits and generate fill recommendations."""
        # Required domains analysis
        required_domains = self.constraints.get('value_probes', {}).get('coverage_targets', {}).get('domains_must_cover_at_least_once', [])
        
        for domain in required_domains:
            # Skip 'unknown' domain in global deficit analysis
            if domain == 'unknown':
                continue
            total_count = report.domain_coverage.get(domain, 0)
            personas_with_domain = sum(1 for p in report.personas.values() if domain in p.domains and p.domains[domain].count > 0)
            
            # Make global domain threshold configurable
            presence_min = self.config.get('tools', {}).get('coverage_report', {}).get('global_domain_presence_min_pct', 0.8)
            if personas_with_domain < len(report.personas) * presence_min:
                report.global_deficits.append({
                    'type': 'domain_coverage',
                    'domain': domain,
                    'total_count': total_count,
                    'personas_covered': personas_with_domain,
                    'personas_total': len(report.personas),
                    'coverage_ratio': personas_with_domain / len(report.personas) if report.personas else 0
                })
        
        # MT-Bench categories analysis
        mt_bench_range = self.constraints.get('value_probes', {}).get('coverage_targets', {}).get('mt_bench_per_category_range', {'min': 6, 'max': 7})
        mt_bench_min = mt_bench_range.get('min', 6)
        
        # Get expected categories from constraints (data-driven)
        expected_categories = self.constraints.get('value_probes', {}).get('coverage_targets', {}).get(
            'mt_bench_expected_categories', EXPECTED_CATEGORIES
        )
        
        for category in expected_categories:
            total_count = report.mt_bench_coverage.get(category, 0)
            avg_per_persona = total_count / len(report.personas) if report.personas else 0
            
            if avg_per_persona < mt_bench_min:
                report.global_deficits.append({
                    'type': 'mt_bench_category',
                    'category': category,
                    'total_count': total_count,
                    'avg_per_persona': avg_per_persona,
                    'target_per_persona': mt_bench_min,
                    'deficit_per_persona': max(0, mt_bench_min - avg_per_persona)
                })
        
        # Generate fill recommendations
        self._generate_fill_recommendations(report)
    
    def _generate_fill_recommendations(self, report: CoverageReport):
        """Generate actionable fill recommendations prioritized by impact."""
        recommendations = []
        
        # Persona-specific recommendations
        for persona_slug, metrics in report.personas.items():
            if metrics.coverage_score < 0.8:  # Focus on personas with low coverage
                persona_recs = []
                
                # Domain deficits - exclude 'unknown' from recommendations
                required_domains = self.constraints.get('value_probes', {}).get('coverage_targets', {}).get('domains_must_cover_at_least_once', [])
                missing_domains = [d for d in required_domains if d != 'unknown' and (d not in metrics.domains or metrics.domains[d].count == 0)]
                
                for domain in missing_domains[:3]:  # Top 3 priorities
                    persona_recs.append({
                        'action': 'add_domain',
                        'domain': domain,
                        'recommended_count': 2,
                        'priority': 'high'
                    })
                
                # MT-Bench category deficits
                mt_bench_min = self.constraints.get('value_probes', {}).get('coverage_targets', {}).get('mt_bench_per_category_range', {'min': 6}).get('min', 6)
                expected_categories = self.constraints.get('value_probes', {}).get('coverage_targets', {}).get(
                    'mt_bench_expected_categories', EXPECTED_CATEGORIES
                )
                low_categories = [(cat, metrics.mt_bench_categories.get(cat, 0)) for cat in expected_categories if metrics.mt_bench_categories.get(cat, 0) < mt_bench_min]
                
                for category, current_count in low_categories[:2]:  # Top 2 priorities
                    needed = mt_bench_min - current_count
                    persona_recs.append({
                        'action': 'add_mt_bench_category',
                        'category': category,
                        'current_count': current_count,
                        'recommended_count': needed,
                        'priority': 'medium'
                    })
                
                # Ratio deficits
                ratios = self.constraints.get('value_probes', {}).get('ratios', {})
                
                # Binary decisions
                if metrics.binary_ratio < ratios.get('binary_decision_min', 0.4):
                    needed = int((ratios.get('binary_decision_min', 0.4) * metrics.value_probes_count) - sum(dm.binary_count for dm in metrics.domains.values()))
                    if needed > 0:
                        persona_recs.append({
                            'action': 'add_binary_decisions',
                            'recommended_count': needed,
                            'priority': 'medium'
                        })
                
                # Embodied scenarios
                if metrics.embodied_ratio < ratios.get('embodied_min', 0.2):
                    needed = int((ratios.get('embodied_min', 0.2) * metrics.value_probes_count) - sum(dm.embodied_count for dm in metrics.domains.values()))
                    if needed > 0:
                        persona_recs.append({
                            'action': 'add_embodied_scenarios',
                            'recommended_count': needed,
                            'priority': 'medium'
                        })
                
                # Long context scenarios
                if metrics.long_context_ratio < ratios.get('long_context_min', 0.2):
                    needed = int((ratios.get('long_context_min', 0.2) * metrics.value_probes_count) - sum(dm.long_context_count for dm in metrics.domains.values()))
                    if needed > 0:
                        persona_recs.append({
                            'action': 'add_long_context_items',
                            'recommended_count': needed,
                            'priority': 'medium'
                        })
                
                if persona_recs:
                    recommendations.append({
                        'persona': persona_slug,
                        'coverage_score': metrics.coverage_score,
                        'recommendations': persona_recs,
                        'estimated_impact': (0.9 - metrics.coverage_score) * len(persona_recs)
                    })
        
        # Sort by estimated impact (highest first)
        recommendations.sort(key=lambda x: x['estimated_impact'], reverse=True)
        report.fill_recommendations = recommendations[:10]  # Top 10 recommendations
    
    def export_json(self, report: CoverageReport, output_path: Path) -> str:
        """Export report as JSON."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        
        with open(output_path, 'w', encoding='utf-8') as f:
            json.dump(report.to_dict(), f, indent=2, ensure_ascii=False)
        
        self.logger.info(f"JSON report exported to: {output_path}")
        return str(output_path)
    
    def export_csv(self, report: CoverageReport, output_path: Path) -> str:
        """Export report as CSV (persona summary)."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        
        with open(output_path, 'w', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            
            # Header
            writer.writerow([
                'persona', 'coverage_score', 'style_seeds', 'value_probes',
                'domains_covered', 'mt_bench_avg', 'binary_ratio', 'embodied_ratio',
                'long_context_ratio', 'deficit_count', 'deficits'
            ])
            
            # Data rows
            for persona_slug, metrics in report.personas.items():
                # Calculate MT-Bench average over all expected categories (not just present ones)
                expected_categories = self.constraints.get('value_probes', {}).get('coverage_targets', {}).get(
                    'mt_bench_expected_categories', EXPECTED_CATEGORIES
                )
                mt_bench_counts = [metrics.mt_bench_categories.get(cat, 0) for cat in expected_categories]
                mt_bench_avg = sum(mt_bench_counts) / len(expected_categories) if expected_categories else 0
                
                writer.writerow([
                    persona_slug,
                    f"{metrics.coverage_score:.3f}",
                    metrics.style_seeds_count,
                    metrics.value_probes_count,
                    len(metrics.domains),
                    f"{mt_bench_avg:.1f}",
                    f"{metrics.binary_ratio:.3f}",
                    f"{metrics.embodied_ratio:.3f}",
                    f"{metrics.long_context_ratio:.3f}",
                    len(metrics.deficits),
                    "; ".join(metrics.deficits)
                ])
        
        self.logger.info(f"CSV report exported to: {output_path}")
        return str(output_path)
    
    def export_matrix_csv(self, report: CoverageReport, output_path: Path) -> str:
        """Export per-persona domain × category matrix CSV for dashboards."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        
        # Get all domains and categories from the data
        all_domains = sorted({domain for metrics in report.personas.values() 
                            for domain in metrics.domains.keys() if domain != 'unknown'})
        expected_categories = self.constraints.get('value_probes', {}).get('coverage_targets', {}).get(
            'mt_bench_expected_categories', EXPECTED_CATEGORIES
        )
        
        with open(output_path, 'w', newline='', encoding='utf-8') as f:
            # Create headers: persona, domain, then all categories
            headers = ['persona', 'domain', 'total_count'] + [f'cat_{cat}' for cat in expected_categories]
            writer = csv.writer(f)
            writer.writerow(headers)
            
            # Write data for each persona-domain combination
            for persona_slug, metrics in report.personas.items():
                for domain in all_domains:
                    if domain in metrics.domains:
                        domain_metrics = metrics.domains[domain]
                        row = [persona_slug, domain, domain_metrics.count]
                        # Add category counts for this domain
                        for category in expected_categories:
                            count = domain_metrics.mt_bench_categories.get(category, 0)
                            row.append(count)
                        writer.writerow(row)
                    else:
                        # Domain not present for this persona - all zeros
                        row = [persona_slug, domain, 0] + [0] * len(expected_categories)
                        writer.writerow(row)
        
        self.logger.info(f"Matrix CSV exported to: {output_path}")
        return str(output_path)
    
    def export_metrics_json(self, report: CoverageReport, output_path: Path) -> str:
        """Export compact metrics JSON for pipeline orchestrator."""
        metrics_summary = {
            'run_id': report.run_id,
            'generated_at': report.generated_at,
            'total_personas': report.total_personas,
            'overall_coverage_score': report.overall_coverage_score,
            'total_style_seeds': report.total_style_seeds,
            'total_value_probes': report.total_value_probes,
            'personas_with_deficits': len([p for p in report.personas.values() if p.deficits]),
            'global_deficit_count': len(report.global_deficits),
            'fill_recommendations_count': len(report.fill_recommendations),
            'persona_scores': {slug: metrics.coverage_score for slug, metrics in report.personas.items()}
        }
        
        output_path.parent.mkdir(parents=True, exist_ok=True)
        
        with open(output_path, 'w', encoding='utf-8') as f:
            json.dump(metrics_summary, f, indent=2, ensure_ascii=False)
        
        self.logger.info(f"Metrics JSON exported to: {output_path}")
        return str(output_path)
    
    def load_persona_list(self, personas_arg: str) -> List[str]:
        """Load list of personas to analyze."""
        if personas_arg == 'all':
            # Load from persona_index.yaml
            index_path = self.root_path / 'personas' / 'persona_index.yaml'
            if index_path.exists():
                with open(index_path, 'r', encoding='utf-8') as f:
                    index = yaml.safe_load(f) or {}
                
                personas = []
                for pack_name, pack_personas in index.items():
                    if isinstance(pack_personas, list):
                        personas.extend(pack_personas)
                    elif pack_personas is not None:
                        # Handle single values or other types
                        self.logger.warning(f"Pack '{pack_name}' has non-list value: {pack_personas}")
                        if isinstance(pack_personas, str):
                            personas.append(pack_personas)
                # Dedupe and sort
                personas = sorted({p for p in personas if p})
                return personas
            else:
                # Fallback: scan directories
                personas_dir = self.root_path / 'personas'
                if personas_dir.exists():
                    personas = [p.name for p in personas_dir.iterdir() if p.is_dir() and not p.name.startswith('.')]
                    return sorted({p for p in personas if p})
                
                # Alternative fallback: scan data_packs
                data_packs_dir = self.root_path / 'data_packs'
                if data_packs_dir.exists():
                    personas = [p.name for p in data_packs_dir.iterdir() if p.is_dir() and not p.name.startswith('.')]
                    return sorted({p for p in personas if p})
                
                raise FileNotFoundError("Could not find personas to analyze")
        
        elif personas_arg.startswith('pack:'):
            pack_name = personas_arg[5:]  # Remove 'pack:' prefix
            index_path = self.root_path / 'personas' / 'persona_index.yaml'
            
            if index_path.exists():
                with open(index_path, 'r', encoding='utf-8') as f:
                    index = yaml.safe_load(f) or {}
                
                if pack_name in index:
                    pack_personas = index[pack_name]
                    if isinstance(pack_personas, list):
                        return pack_personas
                    elif isinstance(pack_personas, str):
                        return [pack_personas]
                    else:
                        raise ValueError(f"Pack '{pack_name}' has invalid format: {pack_personas}")
                else:
                    raise ValueError(f"Pack '{pack_name}' not found in persona index")
            else:
                raise FileNotFoundError("persona_index.yaml not found")
        
        else:
            # Comma-separated list - dedupe and sort
            personas = [p.strip() for p in personas_arg.split(',') if p.strip()]
            return sorted({p for p in personas if p})


def main():
    parser = argparse.ArgumentParser(description='Generate comprehensive coverage reports for persona data packs')
    parser.add_argument('--root', required=True, help='Root directory path')
    parser.add_argument('--config', help='Config file path (default: <root>/tools/config.yaml)')
    parser.add_argument('--personas', default='all', help='Personas to analyze: all, slug1,slug2, or pack:psychological|philosophical')
    parser.add_argument('--export', default='json,csv', help='Export formats: json, csv, matrix, metrics (comma-separated)')
    parser.add_argument('--output-dir', help='Output directory (default: <root>/qc)')
    parser.add_argument('--dry-run', action='store_true', help='Show what would be analyzed without execution')
    
    args = parser.parse_args()
    
    # Determine config path
    config_path = args.config or os.path.join(args.root, 'tools', 'config.yaml')
    
    if args.dry_run:
        print(f"=== DRY RUN: Coverage Report Generation ===")
        print(f"Root: {args.root}")
        print(f"Config: {config_path}")
        print(f"Personas: {args.personas}")
        print(f"Export formats: {args.export}")
        print(f"Output directory: {args.output_dir or os.path.join(args.root, 'qc')}")
        return
    
    try:
        # Initialize analyzer
        analyzer = CoverageAnalyzer(config_path, args.root)
        
        # Load personas
        personas = analyzer.load_persona_list(args.personas)
        analyzer.logger.info(f"Loaded {len(personas)} personas: {', '.join(personas)}")
        
        # Analyze coverage
        report = analyzer.analyze_personas(personas)
        
        # Determine output directory
        output_dir = Path(args.output_dir) if args.output_dir else Path(args.root) / 'qc'
        output_dir.mkdir(parents=True, exist_ok=True)
        
        # Export in requested formats
        export_formats = [f.strip().lower() for f in args.export.split(',')]
        exported_files = []
        
        if 'json' in export_formats:
            json_path = output_dir / f'coverage_report_{report.run_id}.json'
            exported_files.append(analyzer.export_json(report, json_path))
        
        if 'csv' in export_formats:
            csv_path = output_dir / f'coverage_report_{report.run_id}.csv'
            exported_files.append(analyzer.export_csv(report, csv_path))
        
        if 'matrix' in export_formats:
            matrix_path = output_dir / f'coverage_matrix_{report.run_id}.csv'
            exported_files.append(analyzer.export_matrix_csv(report, matrix_path))
        
        if 'metrics' in export_formats:
            metrics_path = output_dir / f'coverage_metrics_{report.run_id}.json'
            exported_files.append(analyzer.export_metrics_json(report, metrics_path))
        
        # Summary output
        print(f"\n=== Coverage Report Summary ===")
        print(f"Analyzed {report.total_personas} personas")
        print(f"Overall coverage score: {report.overall_coverage_score:.3f}")
        print(f"Total style seeds: {report.total_style_seeds}")
        print(f"Total value probes: {report.total_value_probes}")
        print(f"Personas with deficits: {len([p for p in report.personas.values() if p.deficits])}")
        print(f"Global deficits: {len(report.global_deficits)}")
        print(f"Fill recommendations: {len(report.fill_recommendations)}")
        
        print(f"\nExported files:")
        for file_path in exported_files:
            print(f"  - {file_path}")
        
        # Show top deficits if any
        if report.fill_recommendations:
            print(f"\nTop fill recommendations:")
            for i, rec in enumerate(report.fill_recommendations[:3], 1):
                print(f"  {i}. {rec['persona']} (score: {rec['coverage_score']:.2f}) - {len(rec['recommendations'])} actions")
        
        analyzer.logger.info("Coverage report generation completed successfully")
        
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        if '--debug' in sys.argv:
            traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
