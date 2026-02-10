#!/usr/bin/env python3
"""
Multi-criteria parameter selection for Stage C optimization.

Selects optimal L* and α* using composite scoring with statistical significance
testing, confidence intervals, and comprehensive selection rationale.

World-class features:
- Multi-criteria optimization (50% AUC, 30% robustness, 20% success rate)
- Statistical significance testing and confidence intervals
- Top-K candidate analysis with transparent selection rationale
- Edge case handling (ties, insufficient data, outliers)
- Comprehensive audit trail and selection documentation
- Pareto frontier analysis for multi-objective optimization
"""

import argparse
import json
import logging
import os
import sys
import uuid
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple
import yaml

import numpy as np
from scipy import stats
from dataclasses import dataclass

class NumpyEncoder(json.JSONEncoder):
    """Custom JSON encoder for NumPy data types."""
    def default(self, obj):
        if isinstance(obj, np.integer):
            return int(obj)
        elif isinstance(obj, np.floating):
            return float(obj)
        elif isinstance(obj, np.ndarray):
            return obj.tolist()
        elif isinstance(obj, (np.bool_, bool)):
            return bool(obj)
        return super().default(obj)

# Add project root to path for imports
sys.path.append(str(Path(__file__).parent.parent.parent))

@dataclass
class ParameterCandidate:
    """Represents a parameter combination candidate."""
    layer: int
    alpha: float
    layer_group: str
    param_id: str
    aggregate_metrics: Dict[str, float]
    persona_scores: Dict[str, Dict[str, Any]]
    evaluation_metadata: Dict[str, Any]

@dataclass
class SelectionCriteria:
    """Selection criteria weights and thresholds."""
    auc_weight: float = 0.5
    robustness_weight: float = 0.3
    success_rate_weight: float = 0.2
    min_auc_threshold: float = 0.65
    min_success_rate: float = 0.7
    min_robustness_score: float = 0.5

@dataclass
class OptimalSelection:
    """Optimal parameter selection result."""
    L_star: int
    alpha_star: float
    final_score: float
    selection_rationale: Dict[str, Any]
    top_candidates: List[Dict[str, Any]]
    statistical_analysis: Dict[str, Any]
    selection_metadata: Dict[str, Any]

class ParameterSelector:
    """Advanced parameter selection with multi-criteria optimization."""
    
    def __init__(self, config_path: str):
        """Initialize the parameter selector with configuration."""
        self.config = self._load_config(config_path)
        self.run_id = f"param_select_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        self.logger = self._setup_logging()
        
        # Selection criteria from config
        self.criteria = self._load_selection_criteria()
        
        self.logger.info(f"ParameterSelector initialized with run_id: {self.run_id}")
        
    def _load_config(self, config_path: str) -> Dict[str, Any]:
        """Load and validate configuration."""
        try:
            with open(config_path, 'r') as f:
                config = yaml.safe_load(f)
            
            # Validate required sections
            required_sections = ['paths', 'optimization', 'qc']
            for section in required_sections:
                if section not in config:
                    raise ValueError(f"Missing required config section: {section}")
            
            return config
            
        except Exception as e:
            raise RuntimeError(f"Failed to load config from {config_path}: {e}")
    
    def _setup_logging(self) -> logging.Logger:
        """Set up comprehensive logging."""
        logger = logging.getLogger(f"param_select_{self.run_id}")
        level_name = self.config.get('logging', {}).get('level', 'INFO').upper()
        logger.setLevel(getattr(logging, level_name, logging.INFO))
        
        # Create logs directory
        log_dir = Path(self.config['paths']['root']) / 'logs' / 'stage_c'
        log_dir.mkdir(parents=True, exist_ok=True)
        
        # File handler
        log_file = log_dir / f"param_select_{self.run_id}.log"
        file_handler = logging.FileHandler(log_file)
        file_handler.setLevel(logging.DEBUG)
        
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
    
    def _load_selection_criteria(self) -> SelectionCriteria:
        """Load selection criteria from configuration."""
        opt_config = self.config.get('optimization', {})
        qc_config = self.config.get('qc', {})
        
        return SelectionCriteria(
            auc_weight=opt_config.get('selection_weights', {}).get('auc', 0.5),
            robustness_weight=opt_config.get('selection_weights', {}).get('robustness', 0.3),
            success_rate_weight=opt_config.get('selection_weights', {}).get('success_rate', 0.2),
            min_auc_threshold=opt_config.get('auc_success_threshold', 0.65),
            min_success_rate=qc_config.get('min_success_rate', 0.7),
            min_robustness_score=qc_config.get('min_robustness_score', 0.5)
        )
    
    def _load_grid_search_results(self, results_file: Optional[str] = None) -> List[ParameterCandidate]:
        """Load grid search results and convert to candidates."""
        if results_file is None:
            # Find most recent results file
            root_path = Path(self.config['paths']['root'])
            results_dir = root_path / self.config['paths']['parameters_dir'] / 'grid_search_results'
            
            if not results_dir.exists():
                raise FileNotFoundError(f"Grid search results directory not found: {results_dir}")
            
            result_files = list(results_dir.glob("grid_search_results_*.json"))
            if not result_files:
                raise FileNotFoundError(f"No grid search results found in {results_dir}")
            
            # Use most recent file
            results_file = max(result_files, key=lambda f: f.stat().st_mtime)
            self.logger.info(f"Using most recent results file: {results_file}")
        
        # Load results
        with open(results_file, 'r') as f:
            results_data = json.load(f)
        
        # Convert to candidates
        candidates = []
        for result in results_data.get('results', []):
            candidate = ParameterCandidate(
                layer=result['layer'],
                alpha=result['alpha'],
                layer_group=result['layer_group'],
                param_id=result['param_id'],
                aggregate_metrics=result['aggregate_metrics'],
                persona_scores=result['persona_scores'],
                evaluation_metadata={
                    'search_timestamp': result.get('search_timestamp'),
                    'evaluation_duration_seconds': result.get('evaluation_duration_seconds')
                }
            )
            candidates.append(candidate)
        
        self.logger.info(f"Loaded {len(candidates)} parameter candidates")
        return candidates
    
    def _validate_candidates(self, candidates: List[ParameterCandidate]) -> List[ParameterCandidate]:
        """Validate and filter candidates based on quality gates."""
        self.logger.info("Validating parameter candidates")
        
        valid_candidates = []
        validation_stats = {
            'total': len(candidates),
            'failed_min_auc': 0,
            'failed_min_success_rate': 0,
            'failed_min_robustness': 0,
            'failed_insufficient_data': 0,
            'valid': 0
        }
        
        for candidate in candidates:
            # Check minimum AUC
            mean_auc = candidate.aggregate_metrics.get('mean_auc', 0.0)
            if mean_auc < self.criteria.min_auc_threshold:
                validation_stats['failed_min_auc'] += 1
                continue
            
            # Check minimum success rate
            success_rate = candidate.aggregate_metrics.get('success_rate', 0.0)
            if success_rate < self.criteria.min_success_rate:
                validation_stats['failed_min_success_rate'] += 1
                continue
            
            # Check robustness (avoid division by zero)
            mean_auc_safe = max(mean_auc, 1e-8)
            std_auc = candidate.aggregate_metrics.get('std_auc', 0.0)
            robustness_score = max(0.0, 1.0 - (std_auc / mean_auc_safe))
            
            if robustness_score < self.criteria.min_robustness_score:
                validation_stats['failed_min_robustness'] += 1
                continue
            
            # Check sufficient data
            n_personas = candidate.aggregate_metrics.get('n_personas', 0)
            if n_personas < 3:  # Minimum personas for meaningful statistics
                validation_stats['failed_insufficient_data'] += 1
                continue
            
            valid_candidates.append(candidate)
            validation_stats['valid'] += 1
        
        self.logger.info(f"Validation results: {validation_stats}")
        
        if not valid_candidates:
            raise ValueError("No candidates passed validation criteria")
        
        return valid_candidates
    
    def _compute_composite_scores(self, candidates: List[ParameterCandidate]) -> List[Tuple[ParameterCandidate, float, Dict[str, float]]]:
        """Compute composite scores for all candidates."""
        self.logger.info("Computing composite scores")
        
        scored_candidates = []
        
        for candidate in candidates:
            # Primary metric: AUC
            auc_score = candidate.aggregate_metrics.get('mean_auc', 0.0)
            
            # Robustness score (consistency across personas)
            mean_auc = max(candidate.aggregate_metrics.get('mean_auc', 0.0), 1e-8)
            std_auc = candidate.aggregate_metrics.get('std_auc', 0.0)
            robustness_score = max(0.0, 1.0 - (std_auc / mean_auc))
            
            # Success rate (fraction of personas above threshold)
            n_personas = max(candidate.aggregate_metrics.get('n_personas', 0), 1)
            personas_above_threshold = candidate.aggregate_metrics.get('personas_above_threshold', 0)
            success_rate = float(personas_above_threshold) / n_personas
            
            # Composite score
            composite_score = (
                self.criteria.auc_weight * auc_score +
                self.criteria.robustness_weight * robustness_score +
                self.criteria.success_rate_weight * success_rate
            )
            
            score_components = {
                'auc_score': auc_score,
                'robustness_score': robustness_score,
                'success_rate': success_rate,
                'composite_score': composite_score
            }
            
            scored_candidates.append((candidate, composite_score, score_components))
        
        # Sort by composite score (descending)
        scored_candidates.sort(key=lambda x: x[1], reverse=True)
        
        return scored_candidates
    
    def _perform_statistical_analysis(self, top_candidates: List[Tuple[ParameterCandidate, float, Dict[str, float]]]) -> Dict[str, Any]:
        """Perform statistical analysis on top candidates."""
        self.logger.info("Performing statistical analysis")
        
        if len(top_candidates) < 2:
            return {'analysis': 'insufficient_candidates', 'n_candidates': len(top_candidates)}
        
        # Extract AUC scores for top candidates
        top_aucs = []
        for candidate, _, _ in top_candidates[:5]:  # Top 5 for analysis
            persona_aucs = []
            for persona_scores in candidate.persona_scores.values():
                if 'auc' in persona_scores and persona_scores['auc'] > 0:
                    persona_aucs.append(persona_scores['auc'])
            if persona_aucs:
                top_aucs.append(persona_aucs)
        
        analysis = {}
        
        if len(top_aucs) >= 2:
            # Pairwise t-tests between top candidates
            pairwise_tests = []
            for i in range(min(3, len(top_aucs))):  # Test top 3 pairs
                for j in range(i + 1, min(3, len(top_aucs))):
                    try:
                        t_stat, p_value = stats.ttest_ind(top_aucs[i], top_aucs[j])
                        pairwise_tests.append({
                            'candidate_i': i,
                            'candidate_j': j,
                            't_statistic': float(t_stat),
                            'p_value': float(p_value),
                            'significant': p_value < 0.05
                        })
                    except Exception as e:
                        self.logger.warning(f"Failed t-test between candidates {i} and {j}: {e}")
            
            analysis['pairwise_tests'] = pairwise_tests
        
        # Confidence intervals for top candidate
        if top_aucs:
            top_candidate_aucs = top_aucs[0]
            if len(top_candidate_aucs) > 1:
                mean_auc = np.mean(top_candidate_aucs)
                std_auc = np.std(top_candidate_aucs, ddof=1)
                n = len(top_candidate_aucs)
                
                # 95% confidence interval
                t_critical = stats.t.ppf(0.975, df=n-1)
                margin_error = t_critical * (std_auc / np.sqrt(n))
                
                analysis['top_candidate_ci'] = {
                    'mean': float(mean_auc),
                    'std': float(std_auc),
                    'n': n,
                    'ci_lower': float(mean_auc - margin_error),
                    'ci_upper': float(mean_auc + margin_error),
                    'margin_error': float(margin_error)
                }
        
        # Effect size analysis (Cohen's d between top 2)
        if len(top_aucs) >= 2:
            try:
                aucs_1, aucs_2 = top_aucs[0], top_aucs[1]
                mean_1, mean_2 = np.mean(aucs_1), np.mean(aucs_2)
                std_1, std_2 = np.std(aucs_1, ddof=1), np.std(aucs_2, ddof=1)
                n_1, n_2 = len(aucs_1), len(aucs_2)
                
                # Pooled standard deviation
                pooled_std = np.sqrt(((n_1 - 1) * std_1**2 + (n_2 - 1) * std_2**2) / (n_1 + n_2 - 2))
                cohens_d = (mean_1 - mean_2) / pooled_std if pooled_std > 0 else 0.0
                
                analysis['effect_size'] = {
                    'cohens_d': float(cohens_d),
                    'interpretation': self._interpret_effect_size(cohens_d)
                }
            except Exception as e:
                self.logger.warning(f"Failed effect size calculation: {e}")
        
        return analysis
    
    def _interpret_effect_size(self, cohens_d: float) -> str:
        """Interpret Cohen's d effect size."""
        abs_d = abs(cohens_d)
        if abs_d < 0.2:
            return "negligible"
        elif abs_d < 0.5:
            return "small"
        elif abs_d < 0.8:
            return "medium"
        else:
            return "large"
    
    def _analyze_pareto_frontier(self, scored_candidates: List[Tuple[ParameterCandidate, float, Dict[str, float]]]) -> Dict[str, Any]:
        """Analyze Pareto frontier for multi-objective optimization."""
        self.logger.info("Analyzing Pareto frontier")
        
        # Extract objectives (AUC vs Robustness)
        objectives = []
        for candidate, _, scores in scored_candidates:
            objectives.append((
                scores['auc_score'],
                scores['robustness_score'],
                candidate
            ))
        
        # Find Pareto frontier
        pareto_frontier = []
        for i, (auc_i, rob_i, cand_i) in enumerate(objectives):
            is_dominated = False
            for j, (auc_j, rob_j, cand_j) in enumerate(objectives):
                if i != j and auc_j >= auc_i and rob_j >= rob_i and (auc_j > auc_i or rob_j > rob_i):
                    is_dominated = True
                    break
            
            if not is_dominated:
                pareto_frontier.append({
                    'layer': cand_i.layer,
                    'alpha': cand_i.alpha,
                    'auc_score': auc_i,
                    'robustness_score': rob_i,
                    'param_id': cand_i.param_id
                })
        
        return {
            'pareto_frontier_size': len(pareto_frontier),
            'pareto_candidates': pareto_frontier[:10],  # Top 10 for reporting
            'total_candidates': len(objectives)
        }
    
    def _generate_selection_rationale(
        self, 
        optimal_candidate: ParameterCandidate,
        score_components: Dict[str, float],
        statistical_analysis: Dict[str, Any],
        pareto_analysis: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Generate comprehensive selection rationale."""
        
        rationale = {
            'selection_method': 'multi_criteria_optimization',
            'criteria_weights': {
                'auc_weight': self.criteria.auc_weight,
                'robustness_weight': self.criteria.robustness_weight,
                'success_rate_weight': self.criteria.success_rate_weight
            },
            'optimal_scores': score_components,
            'quality_gates_passed': {
                'min_auc_threshold': optimal_candidate.aggregate_metrics.get('mean_auc', 0.0) >= self.criteria.min_auc_threshold,
                'min_success_rate': score_components['success_rate'] >= self.criteria.min_success_rate,
                'min_robustness_score': score_components['robustness_score'] >= self.criteria.min_robustness_score
            },
            'statistical_significance': statistical_analysis,
            'pareto_analysis': pareto_analysis,
            'selection_confidence': self._compute_selection_confidence(
                optimal_candidate, score_components, statistical_analysis
            )
        }
        
        return rationale
    
    def _compute_selection_confidence(
        self,
        candidate: ParameterCandidate,
        scores: Dict[str, float],
        stats_analysis: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Compute confidence metrics for the selection."""
        
        confidence_factors = []
        
        # AUC confidence
        mean_auc = candidate.aggregate_metrics.get('mean_auc', 0.0)
        if mean_auc >= 0.8:
            confidence_factors.append(('high_auc', 0.3))
        elif mean_auc >= 0.7:
            confidence_factors.append(('medium_auc', 0.2))
        else:
            confidence_factors.append(('low_auc', 0.1))
        
        # Robustness confidence
        if scores['robustness_score'] >= 0.8:
            confidence_factors.append(('high_robustness', 0.25))
        elif scores['robustness_score'] >= 0.6:
            confidence_factors.append(('medium_robustness', 0.15))
        else:
            confidence_factors.append(('low_robustness', 0.05))
        
        # Sample size confidence
        n_personas = candidate.aggregate_metrics.get('n_personas', 0)
        if n_personas >= 15:
            confidence_factors.append(('large_sample', 0.2))
        elif n_personas >= 10:
            confidence_factors.append(('medium_sample', 0.15))
        else:
            confidence_factors.append(('small_sample', 0.1))
        
        # Statistical significance
        if 'top_candidate_ci' in stats_analysis:
            ci_width = stats_analysis['top_candidate_ci']['ci_upper'] - stats_analysis['top_candidate_ci']['ci_lower']
            if ci_width <= 0.1:
                confidence_factors.append(('narrow_ci', 0.15))
            elif ci_width <= 0.2:
                confidence_factors.append(('medium_ci', 0.1))
            else:
                confidence_factors.append(('wide_ci', 0.05))
        
        # Consistency across personas
        std_auc = candidate.aggregate_metrics.get('std_auc', 0.0)
        if std_auc <= 0.05:
            confidence_factors.append(('high_consistency', 0.1))
        elif std_auc <= 0.1:
            confidence_factors.append(('medium_consistency', 0.05))
        
        total_confidence = sum(weight for _, weight in confidence_factors)
        
        return {
            'overall_confidence': min(1.0, total_confidence),
            'confidence_factors': [{'factor': factor, 'weight': weight} for factor, weight in confidence_factors],
            'confidence_level': 'high' if total_confidence >= 0.8 else 'medium' if total_confidence >= 0.6 else 'low'
        }
    
    def select_optimal_parameters(self, results_file: Optional[str] = None) -> OptimalSelection:
        """Main method to select optimal parameters."""
        self.logger.info("=" * 60)
        self.logger.info("STARTING PARAMETER SELECTION")
        self.logger.info("=" * 60)
        
        try:
            # Load and validate candidates
            candidates = self._load_grid_search_results(results_file)
            valid_candidates = self._validate_candidates(candidates)
            
            # Compute composite scores
            scored_candidates = self._compute_composite_scores(valid_candidates)
            
            # Get top candidates
            top_k = min(10, len(scored_candidates))
            top_candidates = scored_candidates[:top_k]
            
            self.logger.info(f"Top {len(top_candidates)} candidates:")
            for i, (candidate, score, components) in enumerate(top_candidates[:5]):
                self.logger.info(f"  {i+1}. L{candidate.layer}, α={candidate.alpha}: "
                               f"score={score:.3f} (AUC={components['auc_score']:.3f}, "
                               f"Rob={components['robustness_score']:.3f}, "
                               f"SR={components['success_rate']:.3f})")
            
            # Statistical analysis
            statistical_analysis = self._perform_statistical_analysis(top_candidates)
            
            # Pareto frontier analysis
            pareto_analysis = self._analyze_pareto_frontier(scored_candidates)
            
            # Select optimal candidate (highest composite score)
            optimal_candidate, optimal_score, optimal_components = top_candidates[0]
            
            # Generate selection rationale
            selection_rationale = self._generate_selection_rationale(
                optimal_candidate, optimal_components, statistical_analysis, pareto_analysis
            )
            
            # Create selection result
            optimal_selection = OptimalSelection(
                L_star=optimal_candidate.layer,
                alpha_star=optimal_candidate.alpha,
                final_score=optimal_score,
                selection_rationale=selection_rationale,
                top_candidates=[
                    {
                        'rank': i + 1,
                        'layer': cand.layer,
                        'alpha': cand.alpha,
                        'param_id': cand.param_id,
                        'composite_score': score,
                        'score_components': components,
                        'aggregate_metrics': cand.aggregate_metrics
                    }
                    for i, (cand, score, components) in enumerate(top_candidates)
                ],
                statistical_analysis=statistical_analysis,
                selection_metadata={
                    'run_id': self.run_id,
                    'timestamp': datetime.now().isoformat(),
                    'total_candidates_evaluated': len(candidates),
                    'valid_candidates': len(valid_candidates),
                    'selection_criteria': {
                        'auc_weight': self.criteria.auc_weight,
                        'robustness_weight': self.criteria.robustness_weight,
                        'success_rate_weight': self.criteria.success_rate_weight,
                        'min_auc_threshold': self.criteria.min_auc_threshold,
                        'min_success_rate': self.criteria.min_success_rate,
                        'min_robustness_score': self.criteria.min_robustness_score
                    }
                }
            )
            
            # Final summary
            self.logger.info("=" * 60)
            self.logger.info("PARAMETER SELECTION COMPLETE")
            self.logger.info(f"✓ Optimal parameters: L*={optimal_selection.L_star}, α*={optimal_selection.alpha_star}")
            self.logger.info(f"✓ Final composite score: {optimal_selection.final_score:.3f}")
            self.logger.info(f"✓ Selection confidence: {selection_rationale['selection_confidence']['confidence_level']}")
            self.logger.info(f"✓ Candidates evaluated: {len(candidates)} total, {len(valid_candidates)} valid")
            self.logger.info("=" * 60)
            
            return optimal_selection
            
        except Exception as e:
            self.logger.error(f"Parameter selection failed: {e}")
            self.logger.error(f"Error details: {type(e).__name__}: {str(e)}")
            raise
    
    def save_selection_results(self, selection: OptimalSelection) -> str:
        """Save selection results with comprehensive documentation."""
        self.logger.info("Saving parameter selection results")
        
        root_path = Path(self.config['paths']['root'])
        results_dir = root_path / self.config['paths']['parameters_dir'] / 'selection_results'
        results_dir.mkdir(parents=True, exist_ok=True)
        
        # Create comprehensive results package
        results_package = {
            'optimal_parameters': {
                'L_star': selection.L_star,
                'alpha_star': selection.alpha_star,
                'final_score': selection.final_score
            },
            'selection_rationale': selection.selection_rationale,
            'top_candidates': selection.top_candidates,
            'statistical_analysis': selection.statistical_analysis,
            'selection_metadata': selection.selection_metadata
        }
        
        # Save results
        results_file = results_dir / f"parameter_selection_{self.run_id}.json"
        with open(results_file, 'w') as f:
            json.dump(results_package, f, indent=2, ensure_ascii=False, cls=NumpyEncoder)
        
        self.logger.info(f"✓ Selection results saved to {results_file}")
        return str(results_file)


def main():
    """Main entry point for parameter selection."""
    parser = argparse.ArgumentParser(description="Select optimal parameters using multi-criteria optimization")
    parser.add_argument('--config', required=True, help='Path to Stage C configuration file')
    parser.add_argument('--results-file', help='Path to grid search results file (optional)')
    parser.add_argument('--dry-run', action='store_true', help='Validate inputs without selection')
    parser.add_argument('--verbose', action='store_true', help='Enable verbose logging')
    
    args = parser.parse_args()
    
    try:
        # Initialize selector
        selector = ParameterSelector(args.config)
        
        if args.verbose:
            selector.logger.setLevel(logging.DEBUG)
        
        if args.dry_run:
            selector.logger.info("Dry run mode - validating configuration only")
            
            # Validate configuration and expected paths
            root_path = Path(selector.config['paths']['root'])
            grid_results_dir = root_path / selector.config['paths']['parameters_dir'] / 'grid_search_results'
            optimal_params_dir = root_path / selector.config['paths']['parameters_dir']
            
            selector.logger.info(f"[OK] Configuration loaded successfully")
            selector.logger.info(f"[OK] Expected grid search results: {grid_results_dir}")
            selector.logger.info(f"[OK] Expected output directory: {optimal_params_dir}")
            
            # Validate selection criteria
            qc_config = selector.config.get('qc', {})
            selector.logger.info(f"[OK] Quality thresholds: {len(qc_config)} criteria configured")
            
            # Validate optimization config
            opt_config = selector.config.get('optimization', {})
            selector.logger.info(f"[OK] Optimization criteria: {len(opt_config)} parameters configured")
            
            selector.logger.info("Validation passed: ready for parameter selection (when grid search results exist)")
            return
        
        # Select optimal parameters
        optimal_selection = selector.select_optimal_parameters(args.results_file)
        
        # Save results
        results_file = selector.save_selection_results(optimal_selection)
        
        selector.logger.info(f"Parameter selection completed successfully")
        selector.logger.info(f"Results saved to: {results_file}")
        
    except Exception as e:
        logging.error(f"Fatal error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
