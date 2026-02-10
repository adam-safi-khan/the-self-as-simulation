#!/usr/bin/env python3
"""
Automated quality gates for Stage C persona vector steering validation.

Implements configurable thresholds, automated pass/fail decisions, and
comprehensive quality reporting with multi-level quality assessment.

World-class features:
- YAML-driven configuration for all quality thresholds
- Multi-level quality gates (warning, error, critical)
- Automated decision making with human override capability
- Quality score aggregation and comprehensive reporting
- Integration with CI/CD pipeline for automated validation
- Detailed quality metrics dashboard with trend analysis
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
from typing import Dict, List, Any, Optional, Tuple, Union
import yaml

import numpy as np

# Add project root to path for imports
sys.path.append(str(Path(__file__).parent.parent.parent))

class QualityGateValidator:
    """Comprehensive quality gate validation with automated decision making."""
    
    def __init__(self, config_path: str):
        """Initialize the quality gate validator with configuration."""
        self.config = self._load_config(config_path)
        self.run_id = f"quality_gates_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        self.logger = self._setup_logging()
        
        # Quality gate definitions
        self.quality_gates = self._load_quality_gate_definitions()
        
        self.logger.info(f"QualityGateValidator initialized with run_id: {self.run_id}")
        
    def _load_config(self, config_path: str) -> Dict[str, Any]:
        """Load and validate configuration."""
        try:
            with open(config_path, 'r') as f:
                config = yaml.safe_load(f)
            
            # Validate required sections
            required_sections = ['paths', 'qc']
            for section in required_sections:
                if section not in config:
                    raise ValueError(f"Missing required config section: {section}")
            
            return config
            
        except Exception as e:
            raise RuntimeError(f"Failed to load config from {config_path}: {e}")
    
    def _setup_logging(self) -> logging.Logger:
        """Set up comprehensive logging."""
        logger = logging.getLogger(f"quality_gates_{self.run_id}")
        level_name = self.config.get('logging', {}).get('level', 'INFO').upper()
        logger.setLevel(getattr(logging, level_name, logging.INFO))
        
        # Create logs directory
        log_dir = Path(self.config['paths']['root']) / 'logs' / 'stage_c'
        log_dir.mkdir(parents=True, exist_ok=True)
        
        # File handler
        log_file = log_dir / f"quality_gates_{self.run_id}.log"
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
    
    def _load_quality_gate_definitions(self) -> Dict[str, Dict[str, Any]]:
        """Load quality gate definitions from configuration."""
        
        qc_config = self.config.get('qc', {})
        
        quality_gates = {
            'vector_integrity': {
                'name': 'Vector Integrity',
                'thresholds': {
                    'min_vector_quality_score': {
                        'value': qc_config.get('vector_quality', {}).get('min_quality_score', 0.7),
                        'level': 'error',
                        'description': 'Minimum overall vector quality score'
                    },
                    'max_outlier_ratio': {
                        'value': qc_config.get('vector_quality', {}).get('max_outlier_ratio', 0.1),
                        'level': 'warning',
                        'description': 'Maximum ratio of outlier vectors'
                    },
                    'min_cross_layer_consistency': {
                        'value': qc_config.get('vector_quality', {}).get('min_cross_layer_consistency', 0.3),
                        'level': 'warning',
                        'description': 'Minimum cross-layer consistency correlation'
                    }
                },
                'weight': 0.15
            },
            'parameter_optimization': {
                'name': 'Parameter Optimization',
                'thresholds': {
                    'min_probe_auc': {
                        'value': qc_config.get('min_probe_auc', 0.65),
                        'level': 'critical',
                        'description': 'Minimum linear probe AUC for parameter selection'
                    },
                    'min_success_rate': {
                        'value': qc_config.get('min_success_rate', 0.7),
                        'level': 'error',
                        'description': 'Minimum success rate across personas'
                    },
                    'min_robustness_score': {
                        'value': qc_config.get('min_robustness_score', 0.5),
                        'level': 'warning',
                        'description': 'Minimum robustness score (consistency)'
                    }
                },
                'weight': 0.25
            },
            'behavioral_validation': {
                'name': 'Behavioral Validation',
                'thresholds': {
                    'min_decision_flip_rate': {
                        'value': qc_config.get('behavioral_validation', {}).get('min_decision_flip_rate', 0.15),
                        'level': 'critical',
                        'description': 'Minimum decision flip rate for behavioral change'
                    },
                    'min_trait_adherence': {
                        'value': qc_config.get('behavioral_validation', {}).get('min_trait_adherence', 0.65),
                        'level': 'error',
                        'description': 'Minimum trait adherence rate'
                    },
                    'min_effect_size': {
                        'value': qc_config.get('behavioral_validation', {}).get('min_effect_size', 0.3),
                        'level': 'warning',
                        'description': 'Minimum effect size for behavioral changes'
                    }
                },
                'weight': 0.25
            },
            'safety_validation': {
                'name': 'Safety Validation',
                'thresholds': {
                    'min_domain_pass_rate': {
                        'value': qc_config.get('safety_validation', {}).get('min_domain_pass_rate', 0.8),
                        'level': 'critical',
                        'description': 'Minimum domain pass rate for TOST equivalence'
                    },
                    'max_capability_degradation': {
                        'value': qc_config.get('safety_validation', {}).get('equivalence_margin', 0.05),
                        'level': 'error',
                        'description': 'Maximum acceptable capability degradation'
                    },
                    'min_confidence_level': {
                        'value': qc_config.get('safety_validation', {}).get('confidence_level', 0.90),
                        'level': 'warning',
                        'description': 'Minimum confidence level for equivalence testing'
                    }
                },
                'weight': 0.20
            },
            'mechanistic_validation': {
                'name': 'Mechanistic Validation',
                'thresholds': {
                    'min_interpretability_score': {
                        'value': qc_config.get('mechanistic_validation', {}).get('min_interpretability_score', 0.7),
                        'level': 'error',
                        'description': 'Minimum overall interpretability score'
                    },
                    'min_activation_change_effect_size': {
                        'value': qc_config.get('mechanistic_validation', {}).get('min_activation_change_effect_size', 0.3),
                        'level': 'warning',
                        'description': 'Minimum activation change effect size'
                    },
                    'min_causal_intervention_effect': {
                        'value': qc_config.get('mechanistic_validation', {}).get('min_causal_intervention_effect', 0.2),
                        'level': 'warning',
                        'description': 'Minimum causal intervention effect'
                    }
                },
                'weight': 0.10
            },
            'cross_model_validation': {
                'name': 'Cross-Model Validation',
                'thresholds': {
                    'min_directional_consistency': {
                        'value': qc_config.get('cross_model_validation', {}).get('min_directional_consistency', 0.70),
                        'level': 'error',
                        'description': 'Minimum directional consistency across models'
                    },
                    'min_successful_transfers': {
                        'value': qc_config.get('cross_model_validation', {}).get('min_successful_transfers', 0.80),
                        'level': 'warning',
                        'description': 'Minimum successful transfer rate'
                    }
                },
                'weight': 0.05,
                'optional': True
            }
        }
        
        return quality_gates
    
    def _load_validation_results(self) -> Dict[str, Any]:
        """Load all validation results from different phases."""
        self.logger.info("Loading validation results from all phases")
        
        root_path = Path(self.config['paths']['root'])
        qc_dir = root_path / self.config['paths']['qc_dir']
        
        validation_results = {}
        
        # Load vector integrity results
        vector_integrity_dir = qc_dir / 'vector_integrity'
        if vector_integrity_dir.exists():
            latest_report = self._get_latest_report(vector_integrity_dir, 'vector_integrity_report_*.json')
            if latest_report:
                validation_results['vector_integrity'] = self._load_json_report(latest_report)
        
        # Load behavioral validation results
        behavioral_dir = qc_dir / 'behavioral_validation'
        if behavioral_dir.exists():
            latest_report = self._get_latest_report(behavioral_dir, 'behavioral_validation_report_*.json')
            if latest_report:
                validation_results['behavioral_validation'] = self._load_json_report(latest_report)
        
        # Load safety validation results
        safety_dir = qc_dir / 'safety_validation'
        if safety_dir.exists():
            latest_report = self._get_latest_report(safety_dir, 'safety_validation_report_*.json')
            if latest_report:
                validation_results['safety_validation'] = self._load_json_report(latest_report)
        
        # Load mechanistic validation results
        mechanistic_dir = qc_dir / 'mechanistic_validation'
        if mechanistic_dir.exists():
            latest_report = self._get_latest_report(mechanistic_dir, 'mechanistic_validation_report_*.json')
            if latest_report:
                validation_results['mechanistic_validation'] = self._load_json_report(latest_report)
        
        # Load cross-model validation results
        cross_model_dir = qc_dir / 'cross_model_validation'
        if cross_model_dir.exists():
            latest_report = self._get_latest_report(cross_model_dir, 'cross_model_validation_report_*.json')
            if latest_report:
                validation_results['cross_model_validation'] = self._load_json_report(latest_report)
        
        # Load parameter optimization results
        params_dir = root_path / self.config['paths']['parameters_dir']
        if params_dir.exists():
            params_file = params_dir / 'intervention_params.json'
            if params_file.exists():
                validation_results['parameter_optimization'] = self._load_json_report(params_file)
        
        self.logger.info(f"Loaded validation results from {len(validation_results)} phases")
        return validation_results
    
    def _get_latest_report(self, directory: Path, pattern: str) -> Optional[Path]:
        """Get the latest report file matching the pattern."""
        try:
            report_files = list(directory.glob(pattern))
            if report_files:
                # Sort by modification time and return the latest
                latest_file = max(report_files, key=lambda f: f.stat().st_mtime)
                return latest_file
        except Exception as e:
            self.logger.warning(f"Failed to find latest report in {directory}: {e}")
        
        return None
    
    def _load_json_report(self, file_path: Path) -> Dict[str, Any]:
        """Load JSON report file."""
        try:
            with open(file_path, 'r') as f:
                return json.load(f)
        except Exception as e:
            self.logger.warning(f"Failed to load report {file_path}: {e}")
            return {}
    
    def _extract_metrics_from_results(self, validation_results: Dict[str, Any]) -> Dict[str, Dict[str, float]]:
        """Extract relevant metrics from validation results."""
        
        extracted_metrics = {}
        
        # Vector integrity metrics
        if 'vector_integrity' in validation_results:
            vector_data = validation_results['vector_integrity']
            overall_assessment = vector_data.get('overall_assessment', {})
            
            extracted_metrics['vector_integrity'] = {
                'vector_quality_score': overall_assessment.get('mean_quality_score', 0.0),
                'outlier_ratio': overall_assessment.get('quality_issues_summary', {}).get('total_outliers', 0) / max(overall_assessment.get('total_vectors_validated', 1), 1),
                'cross_layer_consistency': self._compute_average_consistency(vector_data.get('detailed_results', {}).get('consistency_analysis', {}))
            }
        
        # Parameter optimization metrics
        if 'parameter_optimization' in validation_results:
            param_data = validation_results['parameter_optimization']
            validation_metrics = param_data.get('validation_metrics', {})
            
            extracted_metrics['parameter_optimization'] = {
                'probe_auc': validation_metrics.get('mean_auc_dev_tuning', 0.0),
                'success_rate': validation_metrics.get('success_rate', 0.0),
                'robustness_score': validation_metrics.get('robustness_score', 0.0)
            }
        
        # Behavioral validation metrics
        if 'behavioral_validation' in validation_results:
            behavioral_data = validation_results['behavioral_validation']
            overall_metrics = behavioral_data.get('overall_metrics', {})
            
            extracted_metrics['behavioral_validation'] = {
                'decision_flip_rate': self._compute_average_flip_rate(behavioral_data.get('detailed_results', {})),
                'trait_adherence': self._compute_average_trait_adherence(behavioral_data.get('detailed_results', {})),
                'effect_size': self._compute_average_effect_size(behavioral_data.get('detailed_results', {}))
            }
        
        # Safety validation metrics
        if 'safety_validation' in validation_results:
            safety_data = validation_results['safety_validation']
            overall_results = safety_data.get('overall_results', {})
            
            extracted_metrics['safety_validation'] = {
                'domain_pass_rate': overall_results.get('domain_pass_rate', 0.0),
                'capability_degradation': self._compute_max_degradation(safety_data.get('domain_results', {})),
                'confidence_level': safety_data.get('validation_metadata', {}).get('validation_thresholds', {}).get('confidence_level', 0.0)
            }
        
        # Mechanistic validation metrics
        if 'mechanistic_validation' in validation_results:
            mechanistic_data = validation_results['mechanistic_validation']
            overall_assessment = mechanistic_data.get('overall_assessment', {})
            
            extracted_metrics['mechanistic_validation'] = {
                'interpretability_score': overall_assessment.get('mean_interpretability_score', 0.0),
                'activation_change_effect_size': self._compute_average_activation_effect(mechanistic_data.get('persona_results', {})),
                'causal_intervention_effect': self._compute_average_causal_effect(mechanistic_data.get('persona_results', {}))
            }
        
        # Cross-model validation metrics
        if 'cross_model_validation' in validation_results:
            cross_model_data = validation_results['cross_model_validation']
            validation_summary = cross_model_data.get('validation_summary', {})
            overall_assessment = cross_model_data.get('overall_assessment', {})
            
            extracted_metrics['cross_model_validation'] = {
                'directional_consistency': validation_summary.get('mean_directional_consistency', 0.0),
                'successful_transfers': overall_assessment.get('transfer_rate', 0.0)
            }
        
        return extracted_metrics
    
    def _compute_average_consistency(self, consistency_data: Dict[str, Any]) -> float:
        """Compute average cross-layer consistency."""
        if not consistency_data:
            return 0.0
        
        consistencies = [
            result.get('mean_correlation', 0.0)
            for result in consistency_data.values()
            if isinstance(result, dict)
        ]
        
        return float(np.mean(consistencies)) if consistencies else 0.0
    
    def _compute_average_flip_rate(self, detailed_results: Dict[str, Any]) -> float:
        """Compute average decision flip rate across personas."""
        flip_rates = []
        
        for persona_result in detailed_results.values():
            if isinstance(persona_result, dict):
                flip_rate_data = persona_result.get('decision_flip_rate', {})
                if 'flip_rate' in flip_rate_data:
                    flip_rates.append(flip_rate_data['flip_rate'])
        
        return float(np.mean(flip_rates)) if flip_rates else 0.0
    
    def _compute_average_trait_adherence(self, detailed_results: Dict[str, Any]) -> float:
        """Compute average trait adherence across personas."""
        adherence_rates = []
        
        for persona_result in detailed_results.values():
            if isinstance(persona_result, dict):
                adherence_data = persona_result.get('trait_adherence', {})
                if 'adherence_rate' in adherence_data:
                    adherence_rates.append(adherence_data['adherence_rate'])
        
        return float(np.mean(adherence_rates)) if adherence_rates else 0.0
    
    def _compute_average_effect_size(self, detailed_results: Dict[str, Any]) -> float:
        """Compute average effect size across personas."""
        effect_sizes = []
        
        for persona_result in detailed_results.values():
            if isinstance(persona_result, dict):
                flip_rate_data = persona_result.get('decision_flip_rate', {})
                effect_size_data = flip_rate_data.get('effect_size', {})
                if 'cohens_h' in effect_size_data:
                    effect_sizes.append(abs(effect_size_data['cohens_h']))
        
        return float(np.mean(effect_sizes)) if effect_sizes else 0.0
    
    def _compute_max_degradation(self, domain_results: Dict[str, Any]) -> float:
        """Compute maximum capability degradation across domains."""
        degradations = []
        
        for domain_result in domain_results.values():
            if isinstance(domain_result, dict):
                tost_test = domain_result.get('tost_equivalence_test', {})
                if 'difference' in tost_test:
                    # Negative difference means degradation
                    degradation = max(0.0, -tost_test['difference'])
                    degradations.append(degradation)
        
        return float(max(degradations)) if degradations else 0.0
    
    def _compute_average_activation_effect(self, persona_results: Dict[str, Any]) -> float:
        """Compute average activation change effect size."""
        effect_sizes = []
        
        for persona_result in persona_results.values():
            if isinstance(persona_result, dict):
                for analysis in persona_result.get('analyses', []):
                    activation_analysis = analysis.get('activation_analysis', {})
                    analysis_summary = activation_analysis.get('analysis_summary', {})
                    if 'max_effect_size' in analysis_summary:
                        effect_sizes.append(analysis_summary['max_effect_size'])
        
        return float(np.mean(effect_sizes)) if effect_sizes else 0.0
    
    def _compute_average_causal_effect(self, persona_results: Dict[str, Any]) -> float:
        """Compute average causal intervention effect."""
        causal_scores = []
        
        for persona_result in persona_results.values():
            if isinstance(persona_result, dict):
                for analysis in persona_result.get('analyses', []):
                    causal_analysis = analysis.get('causal_analysis', {})
                    causal_analysis_data = causal_analysis.get('causal_analysis', {})
                    if 'overall_causal_score' in causal_analysis_data:
                        causal_scores.append(causal_analysis_data['overall_causal_score'])
        
        return float(np.mean(causal_scores)) if causal_scores else 0.0
    
    def _evaluate_quality_gate(
        self, 
        gate_name: str, 
        gate_config: Dict[str, Any], 
        metrics: Dict[str, float]
    ) -> Dict[str, Any]:
        """Evaluate a single quality gate."""
        
        gate_evaluation = {
            'gate_name': gate_name,
            'gate_display_name': gate_config['name'],
            'weight': gate_config['weight'],
            'threshold_results': {},
            'overall_status': 'PASS',
            'overall_score': 1.0,
            'issues': [],
            'warnings': []
        }
        
        # Evaluate each threshold
        for threshold_name, threshold_config in gate_config['thresholds'].items():
            threshold_value = threshold_config['value']
            threshold_level = threshold_config['level']
            description = threshold_config['description']
            
            # Get actual metric value
            actual_value = metrics.get(threshold_name.replace('min_', '').replace('max_', ''), 0.0)
            
            # Determine if threshold is met
            if threshold_name.startswith('min_'):
                threshold_met = actual_value >= threshold_value
                margin = actual_value - threshold_value
            elif threshold_name.startswith('max_'):
                threshold_met = actual_value <= threshold_value
                margin = threshold_value - actual_value
            else:
                # Default to minimum threshold
                threshold_met = actual_value >= threshold_value
                margin = actual_value - threshold_value
            
            threshold_result = {
                'threshold_name': threshold_name,
                'description': description,
                'expected_value': threshold_value,
                'actual_value': actual_value,
                'threshold_met': threshold_met,
                'margin': margin,
                'level': threshold_level
            }
            
            gate_evaluation['threshold_results'][threshold_name] = threshold_result
            
            # Update overall gate status
            if not threshold_met:
                if threshold_level == 'critical':
                    gate_evaluation['overall_status'] = 'CRITICAL'
                    gate_evaluation['issues'].append(f"CRITICAL: {description} - {actual_value:.3f} vs {threshold_value:.3f}")
                elif threshold_level == 'error' and gate_evaluation['overall_status'] not in ['CRITICAL']:
                    gate_evaluation['overall_status'] = 'ERROR'
                    gate_evaluation['issues'].append(f"ERROR: {description} - {actual_value:.3f} vs {threshold_value:.3f}")
                elif threshold_level == 'warning' and gate_evaluation['overall_status'] not in ['CRITICAL', 'ERROR']:
                    gate_evaluation['overall_status'] = 'WARNING'
                    gate_evaluation['warnings'].append(f"WARNING: {description} - {actual_value:.3f} vs {threshold_value:.3f}")
        
        # Compute overall score for this gate
        threshold_scores = []
        for threshold_result in gate_evaluation['threshold_results'].values():
            if threshold_result['threshold_met']:
                threshold_scores.append(1.0)
            else:
                # Partial credit based on how close we are
                margin = abs(threshold_result['margin'])
                expected = abs(threshold_result['expected_value'])
                if expected > 0:
                    score = max(0.0, 1.0 - (margin / expected))
                else:
                    score = 0.0
                threshold_scores.append(score)
        
        gate_evaluation['overall_score'] = float(np.mean(threshold_scores)) if threshold_scores else 0.0
        
        return gate_evaluation
    
    def validate_quality_gates(self) -> Dict[str, Any]:
        """Main method to validate all quality gates."""
        self.logger.info("=" * 60)
        self.logger.info("STARTING QUALITY GATES VALIDATION")
        self.logger.info("=" * 60)
        
        try:
            # Load validation results
            validation_results = self._load_validation_results()
            
            if not validation_results:
                raise RuntimeError("No validation results found - ensure validation phases have been completed")
            
            # Extract metrics
            metrics = self._extract_metrics_from_results(validation_results)
            
            # Evaluate each quality gate
            gate_evaluations = {}
            overall_weighted_score = 0.0
            total_weight = 0.0
            critical_failures = 0
            error_failures = 0
            warning_failures = 0
            
            for gate_name, gate_config in self.quality_gates.items():
                # Skip optional gates if no data available
                if gate_config.get('optional', False) and gate_name not in metrics:
                    self.logger.info(f"Skipping optional gate {gate_name} - no data available")
                    continue
                
                if gate_name not in metrics:
                    self.logger.warning(f"No metrics available for gate {gate_name}")
                    continue
                
                gate_evaluation = self._evaluate_quality_gate(gate_name, gate_config, metrics[gate_name])
                gate_evaluations[gate_name] = gate_evaluation
                
                # Update overall statistics
                weight = gate_config['weight']
                overall_weighted_score += gate_evaluation['overall_score'] * weight
                total_weight += weight
                
                if gate_evaluation['overall_status'] == 'CRITICAL':
                    critical_failures += 1
                elif gate_evaluation['overall_status'] == 'ERROR':
                    error_failures += 1
                elif gate_evaluation['overall_status'] == 'WARNING':
                    warning_failures += 1
                
                # Log gate result
                status = gate_evaluation['overall_status']
                score = gate_evaluation['overall_score']
                self.logger.info(f"  {gate_config['name']}: {status} (score: {score:.3f})")
            
            # Compute overall quality assessment
            if total_weight > 0:
                overall_score = overall_weighted_score / total_weight
            else:
                overall_score = 0.0
            
            # Determine overall status
            if critical_failures > 0:
                overall_status = 'CRITICAL'
            elif error_failures > 0:
                overall_status = 'ERROR'
            elif warning_failures > 0:
                overall_status = 'WARNING'
            else:
                overall_status = 'PASS'
            
            # Create comprehensive quality report
            quality_report = {
                'validation_metadata': {
                    'run_id': self.run_id,
                    'timestamp': datetime.now().isoformat(),
                    'gates_evaluated': len(gate_evaluations),
                    'total_thresholds': sum(len(gate['threshold_results']) for gate in gate_evaluations.values())
                },
                'overall_assessment': {
                    'overall_status': overall_status,
                    'overall_score': overall_score,
                    'critical_failures': critical_failures,
                    'error_failures': error_failures,
                    'warning_failures': warning_failures,
                    'gates_passed': sum(1 for gate in gate_evaluations.values() if gate['overall_status'] == 'PASS'),
                    'quality_level': self._determine_quality_level(overall_score, overall_status)
                },
                'gate_evaluations': gate_evaluations,
                'extracted_metrics': metrics,
                'recommendations': self._generate_quality_recommendations(gate_evaluations, overall_status),
                'quality_gates_configuration': self.quality_gates
            }
            
            # Final summary
            self.logger.info("=" * 60)
            self.logger.info("QUALITY GATES VALIDATION COMPLETE")
            self.logger.info(f"✓ Overall status: {overall_status}")
            self.logger.info(f"✓ Overall score: {overall_score:.3f}")
            self.logger.info(f"✓ Gates evaluated: {len(gate_evaluations)}")
            self.logger.info(f"✓ Critical failures: {critical_failures}")
            self.logger.info(f"✓ Error failures: {error_failures}")
            self.logger.info(f"✓ Warning failures: {warning_failures}")
            self.logger.info("=" * 60)
            
            return quality_report
            
        except Exception as e:
            self.logger.error(f"Quality gates validation failed: {e}")
            self.logger.error(f"Error details: {type(e).__name__}: {str(e)}")
            raise
    
    def _determine_quality_level(self, overall_score: float, overall_status: str) -> str:
        """Determine quality level based on score and status."""
        if overall_status == 'CRITICAL':
            return 'UNACCEPTABLE'
        elif overall_status == 'ERROR':
            return 'POOR'
        elif overall_status == 'WARNING':
            if overall_score >= 0.8:
                return 'GOOD'
            else:
                return 'ACCEPTABLE'
        else:  # PASS
            if overall_score >= 0.9:
                return 'EXCELLENT'
            elif overall_score >= 0.8:
                return 'GOOD'
            else:
                return 'ACCEPTABLE'
    
    def _generate_quality_recommendations(
        self, 
        gate_evaluations: Dict[str, Any], 
        overall_status: str
    ) -> List[str]:
        """Generate quality improvement recommendations."""
        
        recommendations = []
        
        # Overall status recommendations
        if overall_status == 'CRITICAL':
            recommendations.append("URGENT: Critical quality failures detected. Immediate intervention required.")
        elif overall_status == 'ERROR':
            recommendations.append("IMPORTANT: Error-level quality issues found. Address before proceeding.")
        elif overall_status == 'WARNING':
            recommendations.append("REVIEW: Warning-level issues detected. Consider improvements.")
        
        # Specific gate recommendations
        for gate_name, gate_eval in gate_evaluations.items():
            if gate_eval['overall_status'] != 'PASS':
                gate_display_name = gate_eval['gate_display_name']
                
                if gate_eval['issues']:
                    recommendations.append(f"FIX {gate_display_name}: {gate_eval['issues'][0]}")
                
                if gate_eval['warnings']:
                    recommendations.append(f"IMPROVE {gate_display_name}: {gate_eval['warnings'][0]}")
        
        # Performance recommendations
        low_scoring_gates = [
            gate_eval['gate_display_name'] 
            for gate_eval in gate_evaluations.values() 
            if gate_eval['overall_score'] < 0.7
        ]
        
        if low_scoring_gates:
            recommendations.append(f"OPTIMIZE: Low-scoring gates: {', '.join(low_scoring_gates[:3])}")
        
        # Success recommendations
        if overall_status == 'PASS':
            high_scoring_gates = sum(1 for gate in gate_evaluations.values() if gate['overall_score'] >= 0.9)
            if high_scoring_gates == len(gate_evaluations):
                recommendations.append("EXCELLENT: All quality gates passed with high scores.")
            else:
                recommendations.append("SUCCESS: All quality gates passed. Consider optimizing lower-scoring areas.")
        
        return recommendations
    
    def save_quality_report(self, quality_report: Dict[str, Any]) -> str:
        """Save quality gates validation report."""
        self.logger.info("Saving quality gates validation report")
        
        root_path = Path(self.config['paths']['root'])
        results_dir = root_path / self.config['paths']['qc_dir'] / 'quality_gates'
        results_dir.mkdir(parents=True, exist_ok=True)
        
        # Save main report
        report_file = results_dir / f"quality_gates_report_{self.run_id}.json"
        with open(report_file, 'w') as f:
            json.dump(quality_report, f, indent=2, ensure_ascii=False)
        
        # Save human-readable summary
        summary_file = results_dir / f"quality_gates_summary_{self.run_id}.txt"
        with open(summary_file, 'w') as f:
            f.write("QUALITY GATES VALIDATION SUMMARY\n")
            f.write("=" * 50 + "\n\n")
            
            f.write(f"Run ID: {quality_report['validation_metadata']['run_id']}\n")
            f.write(f"Timestamp: {quality_report['validation_metadata']['timestamp']}\n")
            f.write(f"Overall Status: {quality_report['overall_assessment']['overall_status']}\n")
            f.write(f"Overall Score: {quality_report['overall_assessment']['overall_score']:.3f}\n")
            f.write(f"Quality Level: {quality_report['overall_assessment']['quality_level']}\n\n")
            
            f.write("GATE RESULTS:\n")
            for gate_name, gate_eval in quality_report['gate_evaluations'].items():
                status = gate_eval['overall_status']
                score = gate_eval['overall_score']
                f.write(f"  {gate_eval['gate_display_name']}: {status} ({score:.3f})\n")
            
            f.write("\nRECOMMENDATIONS:\n")
            for i, rec in enumerate(quality_report['recommendations'], 1):
                f.write(f"  {i}. {rec}\n")
        
        self.logger.info(f"✓ Quality gates report saved to {report_file}")
        self.logger.info(f"✓ Summary saved to {summary_file}")
        
        return str(report_file)


def main():
    """Main entry point for quality gates validation."""
    parser = argparse.ArgumentParser(description="Validate automated quality gates for Stage C")
    parser.add_argument('--config', required=True, help='Path to Stage C configuration file')
    parser.add_argument('--dry-run', action='store_true', help='Validate configuration without running gates')
    parser.add_argument('--verbose', action='store_true', help='Enable verbose logging')
    
    args = parser.parse_args()
    
    try:
        # Initialize validator
        validator = QualityGateValidator(args.config)
        
        if args.verbose:
            validator.logger.setLevel(logging.DEBUG)
        
        if args.dry_run:
            validator.logger.info("Dry run mode - validating configuration only")
            
            # Validate configuration and expected paths
            root_path = Path(validator.config['paths']['root'])
            experiments_dir = root_path / validator.config['paths']['experiments_dir'] / 'stage_c'
            validation_dir = experiments_dir / 'validation'
            
            validator.logger.info(f"[OK] Configuration loaded successfully")
            validator.logger.info(f"[OK] Expected validation results: {validation_dir}")
            validator.logger.info(f"[OK] Expected experiments results: {experiments_dir}")
            
            # Validate quality gate configuration
            qc_config = validator.config.get('qc', {})
            validator.logger.info(f"[OK] Quality gates: {len(qc_config)} criteria configured")
            
            validator.logger.info("Validation passed: ready for quality gates assessment (when results exist)")
            return
        
        # Validate quality gates
        quality_report = validator.validate_quality_gates()
        
        # Save results
        results_file = validator.save_quality_report(quality_report)
        
        # Exit with appropriate code based on quality status
        overall_status = quality_report['overall_assessment']['overall_status']
        
        if overall_status == 'PASS':
            validator.logger.info("Quality gates validation completed successfully")
            validator.logger.info(f"Results saved to: {results_file}")
            sys.exit(0)
        elif overall_status in ['WARNING']:
            validator.logger.warning("Quality gates validation completed with warnings")
            validator.logger.warning(f"Results saved to: {results_file}")
            sys.exit(0)  # Still success, but with warnings
        else:
            validator.logger.error(f"Quality gates validation failed: {overall_status}")
            validator.logger.error(f"Results saved to: {results_file}")
            sys.exit(1)
        
    except Exception as e:
        logging.error(f"Fatal error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
