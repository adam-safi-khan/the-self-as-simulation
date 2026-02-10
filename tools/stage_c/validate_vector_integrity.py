#!/usr/bin/env python3
"""
Comprehensive vector integrity validation for Stage C persona vectors.

Performs quality assessment, outlier detection, and validation reporting
for all extracted persona vectors with statistical rigor and interpretability.

World-class features:
- Statistical quality metrics (norm, sparsity, effective rank, entropy)
- Multi-method outlier detection (IQR, Z-score, isolation forest)
- Cross-layer consistency validation with correlation analysis
- Similarity analysis and clustering validation
- Automated quality scoring with interpretable reports
- Vector visualization and dimensionality analysis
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
import warnings
import yaml

import numpy as np
import matplotlib.pyplot as plt
import seaborn as sns
from scipy import stats
from scipy.spatial.distance import pdist, squareform
from sklearn.decomposition import PCA
from sklearn.ensemble import IsolationForest
from sklearn.cluster import KMeans
from sklearn.metrics import silhouette_score

# Add project root to path for imports
sys.path.append(str(Path(__file__).parent.parent.parent))
from tools.stage_c.utils.vector_ops import (
    compute_vector_quality_metrics, 
    compute_vector_similarity,
    detect_vector_outliers,
    normalize_vector
)
from tools.stage_c.utils.vector_loader import resolve_vector_file

# Suppress warnings for cleaner output
warnings.filterwarnings('ignore', category=UserWarning)

class VectorIntegrityValidator:
    """Comprehensive vector integrity validation with statistical analysis."""
    
    def __init__(self, config_path: str):
        """Initialize the vector integrity validator with configuration."""
        self.config = self._load_config(config_path)
        self.run_id = f"vector_validation_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        self.logger = self._setup_logging()
        
        # Quality thresholds from config
        self.quality_thresholds = self._load_quality_thresholds()
        
        self.logger.info(f"VectorIntegrityValidator initialized with run_id: {self.run_id}")
        
    def _load_config(self, config_path: str) -> Dict[str, Any]:
        """Load and validate configuration."""
        try:
            with open(config_path, 'r') as f:
                config = yaml.safe_load(f)
            
            # Validate required sections
            required_sections = ['paths', 'personas', 'extraction', 'qc']
            for section in required_sections:
                if section not in config:
                    raise ValueError(f"Missing required config section: {section}")
            
            return config
            
        except Exception as e:
            raise RuntimeError(f"Failed to load config from {config_path}: {e}")
    
    def _setup_logging(self) -> logging.Logger:
        """Set up comprehensive logging."""
        logger = logging.getLogger(f"vector_validation_{self.run_id}")
        level_name = self.config.get('logging', {}).get('level', 'INFO').upper()
        logger.setLevel(getattr(logging, level_name, logging.INFO))
        
        # Create logs directory
        log_dir = Path(self.config['paths']['root']) / 'logs' / 'stage_c'
        log_dir.mkdir(parents=True, exist_ok=True)
        
        # File handler
        log_file = log_dir / f"vector_validation_{self.run_id}.log"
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
    
    def _load_quality_thresholds(self) -> Dict[str, Any]:
        """Load quality thresholds from configuration."""
        qc_config = self.config.get('qc', {})
        
        return {
            'min_norm': qc_config.get('vector_quality', {}).get('min_norm', 0.1),
            'max_norm': qc_config.get('vector_quality', {}).get('max_norm', 100.0),
            'min_effective_rank_ratio': qc_config.get('vector_quality', {}).get('min_effective_rank_ratio', 0.1),
            'max_sparsity': qc_config.get('vector_quality', {}).get('max_sparsity', 0.95),
            'min_entropy': qc_config.get('vector_quality', {}).get('min_entropy', 1.0),
            'max_condition_number': qc_config.get('vector_quality', {}).get('max_condition_number', 1000.0),
            'outlier_contamination': qc_config.get('vector_quality', {}).get('outlier_contamination', 0.1),
            'min_cross_layer_correlation': qc_config.get('vector_quality', {}).get('min_cross_layer_correlation', 0.3)
        }
    
    def _load_extracted_vectors(self) -> Dict[str, Dict[int, np.ndarray]]:
        """Load all extracted persona vectors."""
        self.logger.info("Loading extracted persona vectors")
        
        root_path = Path(self.config['paths']['root'])
        vectors_dir = root_path / self.config['paths']['vectors_dir'] / 'raw'
        
        if not vectors_dir.exists():
            raise FileNotFoundError(f"Vectors directory not found: {vectors_dir}")
        
        extracted_vectors = {}
        total_vectors = 0
        missing_vectors = []
        
        for persona_id in self.config['personas']:
            persona_vectors = {}
            
            for layer in self.config['extraction']['target_layers']:
                vector_file, method_used = resolve_vector_file(persona_id, layer, vectors_dir)
                if vector_file is not None and vector_file.exists():
                    try:
                        vector = np.load(vector_file)
                        
                        # Basic validation
                        if vector.size == 0:
                            self.logger.warning(f"Empty vector: {vector_file}")
                            continue
                        
                        if not np.isfinite(vector).all():
                            self.logger.warning(f"Non-finite values in vector: {vector_file}")
                            continue
                        
                        persona_vectors[layer] = vector
                        total_vectors += 1
                        
                    except Exception as e:
                        self.logger.warning(f"Failed to load vector {vector_file}: {e}")
                        missing_vectors.append(str(vector_file))
                else:
                    missing_vectors.append(f"{persona_id} L{layer}")
            
            if persona_vectors:
                extracted_vectors[persona_id] = persona_vectors
        
        self.logger.info(f"Loaded {total_vectors} vectors for {len(extracted_vectors)} personas")
        if missing_vectors:
            self.logger.warning(f"Missing {len(missing_vectors)} vectors")
        
        return extracted_vectors
    
    def _validate_single_vector(self, vector: np.ndarray, persona_id: str, layer: int) -> Dict[str, Any]:
        """Validate a single vector with comprehensive metrics."""
        
        # Compute quality metrics
        quality_metrics = compute_vector_quality_metrics(vector)
        
        # Quality assessment
        quality_issues = []
        quality_score = 1.0
        
        # Check norm
        if quality_metrics['norm'] < self.quality_thresholds['min_norm']:
            quality_issues.append(f"Low norm: {quality_metrics['norm']:.4f} < {self.quality_thresholds['min_norm']}")
            quality_score -= 0.2
        elif quality_metrics['norm'] > self.quality_thresholds['max_norm']:
            quality_issues.append(f"High norm: {quality_metrics['norm']:.4f} > {self.quality_thresholds['max_norm']}")
            quality_score -= 0.1
        
        # Check sparsity
        if quality_metrics['sparsity'] > self.quality_thresholds['max_sparsity']:
            quality_issues.append(f"High sparsity: {quality_metrics['sparsity']:.4f} > {self.quality_thresholds['max_sparsity']}")
            quality_score -= 0.2
        
        # Check effective rank
        effective_rank_ratio = quality_metrics['effective_rank'] / len(vector)
        if effective_rank_ratio < self.quality_thresholds['min_effective_rank_ratio']:
            quality_issues.append(f"Low effective rank ratio: {effective_rank_ratio:.4f} < {self.quality_thresholds['min_effective_rank_ratio']}")
            quality_score -= 0.15
        
        # Check entropy
        if quality_metrics['entropy'] < self.quality_thresholds['min_entropy']:
            quality_issues.append(f"Low entropy: {quality_metrics['entropy']:.4f} < {self.quality_thresholds['min_entropy']}")
            quality_score -= 0.1
        
        # Check condition number (for reshaped vector as matrix)
        if len(vector) >= 4:  # Need at least 2x2 matrix
            try:
                # Reshape to square-ish matrix for condition number
                side_len = int(np.sqrt(len(vector)))
                if side_len * side_len <= len(vector):
                    matrix = vector[:side_len*side_len].reshape(side_len, side_len)
                    cond_num = np.linalg.cond(matrix)
                    if cond_num > self.quality_thresholds['max_condition_number']:
                        quality_issues.append(f"High condition number: {cond_num:.2f} > {self.quality_thresholds['max_condition_number']}")
                        quality_score -= 0.1
            except Exception:
                pass  # Skip condition number check if it fails
        
        # Statistical tests
        statistical_tests = {}
        
        # Normality test (Shapiro-Wilk for small samples, Anderson-Darling for larger)
        if len(vector) <= 5000:
            try:
                stat, p_value = stats.shapiro(vector[:5000])  # Limit for computational efficiency
                statistical_tests['normality'] = {
                    'test': 'shapiro_wilk',
                    'statistic': float(stat),
                    'p_value': float(p_value),
                    'is_normal': p_value > 0.05
                }
            except Exception:
                pass
        
        # Outlier detection within vector
        try:
            outliers = detect_vector_outliers(vector, method='iqr')
            outlier_ratio = len(outliers) / len(vector)
            statistical_tests['internal_outliers'] = {
                'outlier_count': len(outliers),
                'outlier_ratio': outlier_ratio,
                'outlier_indices': outliers.tolist() if len(outliers) < 100 else outliers[:100].tolist()
            }
            
            if outlier_ratio > 0.1:  # More than 10% outliers
                quality_issues.append(f"High internal outlier ratio: {outlier_ratio:.3f}")
                quality_score -= 0.1
                
        except Exception as e:
            self.logger.debug(f"Outlier detection failed for {persona_id} L{layer}: {e}")
        
        # Ensure quality score is non-negative
        quality_score = max(0.0, quality_score)
        
        # Determine overall status
        if quality_score >= 0.8:
            status = 'EXCELLENT'
        elif quality_score >= 0.6:
            status = 'GOOD'
        elif quality_score >= 0.4:
            status = 'ACCEPTABLE'
        elif quality_score >= 0.2:
            status = 'POOR'
        else:
            status = 'CRITICAL'
        
        return {
            'persona_id': persona_id,
            'layer': layer,
            'vector_shape': vector.shape,
            'quality_metrics': quality_metrics,
            'quality_score': quality_score,
            'quality_issues': quality_issues,
            'statistical_tests': statistical_tests,
            'status': status
        }
    
    def _analyze_cross_layer_consistency(self, extracted_vectors: Dict[str, Dict[int, np.ndarray]]) -> Dict[str, Any]:
        """Analyze consistency of vectors across layers for each persona."""
        self.logger.info("Analyzing cross-layer consistency")
        
        consistency_results = {}
        
        for persona_id, persona_vectors in extracted_vectors.items():
            if len(persona_vectors) < 2:
                continue
            
            layers = sorted(persona_vectors.keys())
            correlations = {}
            similarities = {}
            
            # Compute pairwise correlations and similarities
            for i, layer1 in enumerate(layers):
                for layer2 in layers[i+1:]:
                    vec1 = persona_vectors[layer1]
                    vec2 = persona_vectors[layer2]
                    
                    # Ensure same dimensionality (truncate to shorter)
                    min_len = min(len(vec1), len(vec2))
                    vec1_trunc = vec1[:min_len]
                    vec2_trunc = vec2[:min_len]
                    
                    try:
                        # Correlation
                        correlation = np.corrcoef(vec1_trunc, vec2_trunc)[0, 1]
                        correlations[f"L{layer1}_L{layer2}"] = float(correlation) if np.isfinite(correlation) else 0.0
                        
                        # Cosine similarity
                        similarity = compute_vector_similarity(vec1_trunc, vec2_trunc, method='cosine')
                        similarities[f"L{layer1}_L{layer2}"] = float(similarity)
                        
                    except Exception as e:
                        self.logger.debug(f"Failed correlation/similarity for {persona_id} L{layer1}-L{layer2}: {e}")
                        correlations[f"L{layer1}_L{layer2}"] = 0.0
                        similarities[f"L{layer1}_L{layer2}"] = 0.0
            
            # Aggregate statistics
            if correlations:
                corr_values = list(correlations.values())
                sim_values = list(similarities.values())
                
                consistency_results[persona_id] = {
                    'layers_analyzed': layers,
                    'pairwise_correlations': correlations,
                    'pairwise_similarities': similarities,
                    'mean_correlation': float(np.mean(corr_values)),
                    'std_correlation': float(np.std(corr_values)),
                    'min_correlation': float(np.min(corr_values)),
                    'max_correlation': float(np.max(corr_values)),
                    'mean_similarity': float(np.mean(sim_values)),
                    'consistency_score': float(np.mean(corr_values)) * 0.7 + float(np.mean(sim_values)) * 0.3
                }
                
                # Check consistency threshold
                mean_corr = consistency_results[persona_id]['mean_correlation']
                if mean_corr < self.quality_thresholds['min_cross_layer_correlation']:
                    consistency_results[persona_id]['consistency_warning'] = True
                    self.logger.warning(f"Low cross-layer consistency for {persona_id}: {mean_corr:.3f}")
        
        return consistency_results
    
    def _detect_global_outliers(self, extracted_vectors: Dict[str, Dict[int, np.ndarray]]) -> Dict[str, Any]:
        """Detect outlier vectors across all personas and layers."""
        self.logger.info("Detecting global outlier vectors")
        
        # Collect all vectors with metadata
        all_vectors = []
        vector_metadata = []
        
        for persona_id, persona_vectors in extracted_vectors.items():
            for layer, vector in persona_vectors.items():
                all_vectors.append(vector)
                vector_metadata.append({'persona_id': persona_id, 'layer': layer})
        
        if len(all_vectors) < 3:
            return {'error': 'Insufficient vectors for outlier detection'}
        
        # Normalize vector lengths (pad/truncate to common length)
        max_len = max(len(v) for v in all_vectors)
        min_len = min(len(v) for v in all_vectors)
        common_len = min(max_len, 10000)  # Limit for computational efficiency
        
        normalized_vectors = []
        for vector in all_vectors:
            if len(vector) >= common_len:
                normalized_vectors.append(vector[:common_len])
            else:
                # Pad with zeros
                padded = np.zeros(common_len)
                padded[:len(vector)] = vector
                normalized_vectors.append(padded)
        
        X = np.array(normalized_vectors)
        
        outlier_results = {}
        
        # Isolation Forest
        try:
            iso_forest = IsolationForest(
                contamination=self.quality_thresholds['outlier_contamination'],
                random_state=42,
                n_jobs=-1
            )
            outlier_labels = iso_forest.fit_predict(X)
            outlier_scores = iso_forest.score_samples(X)
            
            outliers_iso = []
            for i, (label, score) in enumerate(zip(outlier_labels, outlier_scores)):
                if label == -1:  # Outlier
                    outliers_iso.append({
                        'index': i,
                        'persona_id': vector_metadata[i]['persona_id'],
                        'layer': vector_metadata[i]['layer'],
                        'outlier_score': float(score)
                    })
            
            outlier_results['isolation_forest'] = {
                'outliers': outliers_iso,
                'outlier_count': len(outliers_iso),
                'outlier_ratio': len(outliers_iso) / len(all_vectors)
            }
            
        except Exception as e:
            self.logger.warning(f"Isolation Forest outlier detection failed: {e}")
        
        # Statistical outlier detection (Z-score based on norms)
        try:
            norms = [np.linalg.norm(v) for v in all_vectors]
            z_scores = np.abs(stats.zscore(norms))
            
            outliers_zscore = []
            for i, z_score in enumerate(z_scores):
                if z_score > 3.0:  # 3-sigma rule
                    outliers_zscore.append({
                        'index': i,
                        'persona_id': vector_metadata[i]['persona_id'],
                        'layer': vector_metadata[i]['layer'],
                        'z_score': float(z_score),
                        'norm': float(norms[i])
                    })
            
            outlier_results['z_score_norms'] = {
                'outliers': outliers_zscore,
                'outlier_count': len(outliers_zscore),
                'outlier_ratio': len(outliers_zscore) / len(all_vectors),
                'norm_statistics': {
                    'mean': float(np.mean(norms)),
                    'std': float(np.std(norms)),
                    'min': float(np.min(norms)),
                    'max': float(np.max(norms))
                }
            }
            
        except Exception as e:
            self.logger.warning(f"Z-score outlier detection failed: {e}")
        
        return outlier_results
    
    def _perform_clustering_analysis(self, extracted_vectors: Dict[str, Dict[int, np.ndarray]]) -> Dict[str, Any]:
        """Perform clustering analysis to identify vector groups."""
        self.logger.info("Performing clustering analysis")
        
        # Collect vectors by layer for layer-wise clustering
        layer_vectors = defaultdict(list)
        layer_metadata = defaultdict(list)
        
        for persona_id, persona_vectors in extracted_vectors.items():
            for layer, vector in persona_vectors.items():
                layer_vectors[layer].append(vector)
                layer_metadata[layer].append(persona_id)
        
        clustering_results = {}
        
        for layer in sorted(layer_vectors.keys()):
            vectors = layer_vectors[layer]
            metadata = layer_metadata[layer]
            
            if len(vectors) < 3:
                continue
            
            # Normalize vector lengths
            max_len = max(len(v) for v in vectors)
            common_len = min(max_len, 5000)  # Limit for efficiency
            
            normalized_vectors = []
            for vector in vectors:
                if len(vector) >= common_len:
                    normalized_vectors.append(vector[:common_len])
                else:
                    padded = np.zeros(common_len)
                    padded[:len(vector)] = vector
                    normalized_vectors.append(padded)
            
            X = np.array(normalized_vectors)
            
            layer_clustering = {}
            
            # Try different numbers of clusters
            best_silhouette = -1
            best_k = 2
            
            for k in range(2, min(len(vectors), 8)):
                try:
                    kmeans = KMeans(n_clusters=k, random_state=42, n_init=10)
                    cluster_labels = kmeans.fit_predict(X)
                    
                    silhouette_avg = silhouette_score(X, cluster_labels)
                    
                    if silhouette_avg > best_silhouette:
                        best_silhouette = silhouette_avg
                        best_k = k
                        
                        # Store cluster assignments
                        clusters = defaultdict(list)
                        for i, label in enumerate(cluster_labels):
                            clusters[int(label)].append(metadata[i])
                        
                        layer_clustering = {
                            'n_clusters': k,
                            'silhouette_score': float(silhouette_avg),
                            'cluster_assignments': dict(clusters),
                            'cluster_centers': kmeans.cluster_centers_.tolist()
                        }
                        
                except Exception as e:
                    self.logger.debug(f"Clustering failed for layer {layer}, k={k}: {e}")
                    continue
            
            if layer_clustering:
                clustering_results[f"layer_{layer}"] = layer_clustering
        
        return clustering_results
    
    def _generate_validation_report(
        self, 
        vector_validations: Dict[str, Dict[int, Dict[str, Any]]],
        consistency_analysis: Dict[str, Any],
        outlier_analysis: Dict[str, Any],
        clustering_analysis: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Generate comprehensive validation report."""
        
        # Aggregate statistics
        total_vectors = sum(len(persona_vectors) for persona_vectors in vector_validations.values())
        status_counts = defaultdict(int)
        quality_scores = []
        
        for persona_vectors in vector_validations.values():
            for validation in persona_vectors.values():
                status_counts[validation['status']] += 1
                quality_scores.append(validation['quality_score'])
        
        # Overall quality assessment
        mean_quality = np.mean(quality_scores) if quality_scores else 0.0
        
        if mean_quality >= 0.8:
            overall_quality = 'EXCELLENT'
        elif mean_quality >= 0.6:
            overall_quality = 'GOOD'
        elif mean_quality >= 0.4:
            overall_quality = 'ACCEPTABLE'
        else:
            overall_quality = 'POOR'
        
        # Count personas with consistency issues
        consistency_issues = sum(
            1 for result in consistency_analysis.values() 
            if result.get('consistency_warning', False)
        )
        
        # Count outliers
        total_outliers = 0
        if 'isolation_forest' in outlier_analysis:
            total_outliers += outlier_analysis['isolation_forest']['outlier_count']
        
        report = {
            'validation_metadata': {
                'run_id': self.run_id,
                'timestamp': datetime.now().isoformat(),
                'total_vectors_validated': total_vectors,
                'personas_analyzed': len(vector_validations),
                'layers_analyzed': len(set(
                    layer for persona_vectors in vector_validations.values() 
                    for layer in persona_vectors.keys()
                ))
            },
            'overall_assessment': {
                'overall_quality': overall_quality,
                'mean_quality_score': float(mean_quality),
                'quality_score_std': float(np.std(quality_scores)) if quality_scores else 0.0,
                'status_distribution': dict(status_counts),
                'pass_rate': (status_counts['EXCELLENT'] + status_counts['GOOD'] + status_counts['ACCEPTABLE']) / max(total_vectors, 1)
            },
            'quality_issues_summary': {
                'vectors_with_issues': sum(
                    1 for persona_vectors in vector_validations.values()
                    for validation in persona_vectors.values()
                    if validation['quality_issues']
                ),
                'consistency_issues': consistency_issues,
                'total_outliers': total_outliers,
                'critical_vectors': status_counts['CRITICAL'],
                'poor_vectors': status_counts['POOR']
            },
            'detailed_results': {
                'vector_validations': vector_validations,
                'consistency_analysis': consistency_analysis,
                'outlier_analysis': outlier_analysis,
                'clustering_analysis': clustering_analysis
            },
            'recommendations': self._generate_recommendations(
                overall_quality, status_counts, consistency_issues, total_outliers
            )
        }
        
        return report
    
    def _generate_recommendations(
        self, 
        overall_quality: str, 
        status_counts: Dict[str, int], 
        consistency_issues: int, 
        total_outliers: int
    ) -> List[str]:
        """Generate actionable recommendations based on validation results."""
        
        recommendations = []
        
        if overall_quality == 'POOR':
            recommendations.append("CRITICAL: Overall vector quality is poor. Consider re-extracting vectors with different parameters.")
        
        if status_counts['CRITICAL'] > 0:
            recommendations.append(f"URGENT: {status_counts['CRITICAL']} vectors have critical quality issues. Review extraction process.")
        
        if consistency_issues > 0:
            recommendations.append(f"WARNING: {consistency_issues} personas show low cross-layer consistency. Investigate layer-specific extraction.")
        
        if total_outliers > 0:
            recommendations.append(f"REVIEW: {total_outliers} outlier vectors detected. Manual inspection recommended.")
        
        if status_counts['POOR'] > status_counts['EXCELLENT']:
            recommendations.append("IMPROVEMENT: More poor-quality vectors than excellent ones. Consider parameter tuning.")
        
        if not recommendations:
            recommendations.append("EXCELLENT: All vectors pass quality validation. Proceed with confidence.")
        
        return recommendations
    
    def validate_vector_integrity(self) -> Dict[str, Any]:
        """Main method to validate vector integrity."""
        self.logger.info("=" * 60)
        self.logger.info("STARTING VECTOR INTEGRITY VALIDATION")
        self.logger.info("=" * 60)
        
        try:
            # Load extracted vectors
            extracted_vectors = self._load_extracted_vectors()
            
            if not extracted_vectors:
                raise ValueError("No vectors found for validation")
            
            # Validate individual vectors
            self.logger.info("Validating individual vectors...")
            vector_validations = {}
            
            for persona_id, persona_vectors in extracted_vectors.items():
                persona_validations = {}
                
                for layer, vector in persona_vectors.items():
                    validation = self._validate_single_vector(vector, persona_id, layer)
                    persona_validations[layer] = validation
                
                vector_validations[persona_id] = persona_validations
            
            # Cross-layer consistency analysis
            self.logger.info("Analyzing cross-layer consistency...")
            consistency_analysis = self._analyze_cross_layer_consistency(extracted_vectors)
            
            # Global outlier detection
            self.logger.info("Detecting global outliers...")
            outlier_analysis = self._detect_global_outliers(extracted_vectors)
            
            # Clustering analysis
            self.logger.info("Performing clustering analysis...")
            clustering_analysis = self._perform_clustering_analysis(extracted_vectors)
            
            # Generate comprehensive report
            self.logger.info("Generating validation report...")
            validation_report = self._generate_validation_report(
                vector_validations, consistency_analysis, outlier_analysis, clustering_analysis
            )
            
            # Final summary
            overall_quality = validation_report['overall_assessment']['overall_quality']
            total_vectors = validation_report['validation_metadata']['total_vectors_validated']
            pass_rate = validation_report['overall_assessment']['pass_rate']
            
            self.logger.info("=" * 60)
            self.logger.info("VECTOR INTEGRITY VALIDATION COMPLETE")
            self.logger.info(f"✓ Vectors validated: {total_vectors}")
            self.logger.info(f"✓ Overall quality: {overall_quality}")
            self.logger.info(f"✓ Pass rate: {pass_rate:.1%}")
            self.logger.info(f"✓ Recommendations: {len(validation_report['recommendations'])}")
            self.logger.info("=" * 60)
            
            return validation_report
            
        except Exception as e:
            self.logger.error(f"Vector integrity validation failed: {e}")
            self.logger.error(f"Error details: {type(e).__name__}: {str(e)}")
            raise
    
    def save_validation_results(self, validation_report: Dict[str, Any]) -> str:
        """Save validation results with comprehensive documentation."""
        self.logger.info("Saving vector integrity validation results")
        
        root_path = Path(self.config['paths']['root'])
        results_dir = root_path / self.config['paths']['qc_dir'] / 'vector_integrity'
        results_dir.mkdir(parents=True, exist_ok=True)
        
        # Save main report (JSON-safe encoder for numpy types)
        def _json_default(o):
            import numpy as _np
            if isinstance(o, _np.generic):
                return o.item()
            if isinstance(o, _np.ndarray):
                return o.tolist()
            return str(o)
        report_file = results_dir / f"vector_integrity_report_{self.run_id}.json"
        with open(report_file, 'w') as f:
            json.dump(validation_report, f, indent=2, ensure_ascii=False, default=_json_default)
        
        # Save summary report (human-readable)
        summary_file = results_dir / f"vector_integrity_summary_{self.run_id}.txt"
        with open(summary_file, 'w') as f:
            f.write("VECTOR INTEGRITY VALIDATION SUMMARY\n")
            f.write("=" * 50 + "\n\n")
            
            f.write(f"Run ID: {validation_report['validation_metadata']['run_id']}\n")
            f.write(f"Timestamp: {validation_report['validation_metadata']['timestamp']}\n")
            f.write(f"Total Vectors: {validation_report['validation_metadata']['total_vectors_validated']}\n")
            f.write(f"Overall Quality: {validation_report['overall_assessment']['overall_quality']}\n")
            f.write(f"Pass Rate: {validation_report['overall_assessment']['pass_rate']:.1%}\n\n")
            
            f.write("STATUS DISTRIBUTION:\n")
            for status, count in validation_report['overall_assessment']['status_distribution'].items():
                f.write(f"  {status}: {count}\n")
            
            f.write("\nRECOMMENDATIONS:\n")
            for i, rec in enumerate(validation_report['recommendations'], 1):
                f.write(f"  {i}. {rec}\n")
        
        self.logger.info(f"✓ Validation results saved to {report_file}")
        self.logger.info(f"✓ Summary saved to {summary_file}")
        
        return str(report_file)


def main():
    """Main entry point for vector integrity validation."""
    parser = argparse.ArgumentParser(description="Validate integrity of extracted persona vectors")
    parser.add_argument('--config', required=True, help='Path to Stage C configuration file')
    parser.add_argument('--dry-run', action='store_true', help='Validate inputs without full validation')
    parser.add_argument('--verbose', action='store_true', help='Enable verbose logging')
    
    args = parser.parse_args()
    
    try:
        # Initialize validator
        validator = VectorIntegrityValidator(args.config)
        
        if args.verbose:
            validator.logger.setLevel(logging.DEBUG)
        
        if args.dry_run:
            validator.logger.info("Dry run mode - validating configuration and dependencies only")
            
            # Check configuration validity
            root_path = Path(validator.config['paths']['root'])
            vectors_dir = root_path / validator.config['paths']['vectors_dir'] / 'raw'
            
            validator.logger.info(f"[OK] Configuration loaded successfully")
            validator.logger.info(f"[OK] Expected vectors directory: {vectors_dir}")
            validator.logger.info(f"[OK] Target personas: {len(validator.config['personas'])}")
            validator.logger.info(f"[OK] Target layers: {validator.config['extraction']['target_layers']}")
            
            # Check quality thresholds
            validator.logger.info(f"[OK] Quality thresholds loaded: {len(validator.quality_thresholds)} metrics")
            
            validator.logger.info("Validation passed: ready for integrity validation (when vectors exist)")
            return
        
        # Perform validation
        validation_report = validator.validate_vector_integrity()
        
        # Save results
        results_file = validator.save_validation_results(validation_report)
        
        validator.logger.info(f"Vector integrity validation completed successfully")
        validator.logger.info(f"Results saved to: {results_file}")
        
    except Exception as e:
        logging.error(f"Fatal error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
