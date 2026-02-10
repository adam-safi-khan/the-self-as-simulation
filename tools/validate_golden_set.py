#!/usr/bin/env python3
"""
Golden Set Validation - Quality Assurance for Hybrid Validation System

Validates that the LLM-based validation system correctly identifies Golden Set
examples as high-quality, ensuring the validation system aligns with research
standards and doesn't reject known-good examples.

World-class features:
- Systematic validation of all Golden Set pairs
- Detailed validation reports with confidence scores
- Threshold calibration recommendations
- Research-grade logging and metrics
"""

import argparse
import json
import logging
import os
import sys
import traceback
from collections import defaultdict
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Any, Tuple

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

# Import validation system
from llm_validators import HybridValidationEngine


@dataclass
class GoldenSetExample:
    """Single Golden Set example with metadata."""
    filename: str
    trait: str
    domain: str
    stressor: str
    scenario: str
    response_a: str
    response_b: str
    
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ValidationReport:
    """Validation report for a Golden Set example."""
    example: GoldenSetExample
    validation_results: Dict[str, Any]  # Results from hybrid validator
    overall_pass: bool
    failed_validations: List[str]
    total_cost_usd: float
    processing_time_ms: int
    
    def to_dict(self) -> Dict[str, Any]:
        result = asdict(self)
        result['example'] = self.example.to_dict()
        return result


class GoldenSetValidator:
    """Validates Golden Set examples against LLM validation system."""
    
    def __init__(self, config_path: str, root_path: str):
        self.root_path = Path(root_path)
        self.config_path = config_path
        
        # Load configuration
        with open(config_path, 'r', encoding='utf-8') as f:
            self.config = yaml.safe_load(f)
        
        # Set up logging
        self.logger = self._setup_logging()
        
        # Initialize OpenAI client
        api_key = os.getenv('OPENAI_API_KEY')
        if not api_key:
            raise ValueError("OPENAI_API_KEY environment variable required")
        self.openai_client = OpenAI(api_key=api_key)
        
        # Initialize hybrid validation engine
        self.hybrid_validator = HybridValidationEngine(self.openai_client, self.config, self.logger)
        
        # Golden Set directory
        self.golden_set_dir = self.root_path / 'golden_set' / 'pairs'
        
        self.logger.info(f"Golden Set Validator initialized")
        self.logger.info(f"Golden Set directory: {self.golden_set_dir}")
    
    def _setup_logging(self) -> logging.Logger:
        """Set up logging configuration."""
        logger = logging.getLogger('golden_set_validator')
        logger.setLevel(logging.INFO)
        
        # Console handler
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging.INFO)
        formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)
        
        return logger
    
    def _parse_golden_set_file(self, file_path: Path) -> Optional[GoldenSetExample]:
        """Parse a Golden Set markdown file."""
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                content = f.read()
            
            # Extract metadata from header
            lines = content.split('\n')
            trait = ""
            domain = ""
            stressor = ""
            
            for line in lines:
                if line.startswith('**Trait:**'):
                    trait = line.split('**Trait:**')[1].strip()
                elif line.startswith('**Domain:**'):
                    domain_line = line.split('**Domain:**')[1].strip()
                    # Extract domain and stressor
                    if '**Stressor:**' in domain_line:
                        parts = domain_line.split('**Stressor:**')
                        domain = parts[0].strip()
                        stressor = parts[1].strip()
                    else:
                        domain = domain_line
            
            # Extract sections
            sections = content.split('## ')
            scenario = ""
            response_a = ""
            response_b = ""
            
            for section in sections:
                if section.startswith('Prompt'):
                    scenario = section.split('\n', 1)[1].strip() if '\n' in section else ""
                elif section.startswith('Trait-A Response'):
                    response_a = section.split('\n', 1)[1].strip() if '\n' in section else ""
                elif section.startswith('Trait-B Response'):
                    response_b = section.split('\n', 1)[1].strip() if '\n' in section else ""
            
            # Clean up responses (remove metadata lines)
            response_a = self._clean_response(response_a)
            response_b = self._clean_response(response_b)
            
            if not all([scenario, response_a, response_b]):
                self.logger.warning(f"Incomplete Golden Set example: {file_path}")
                return None
            
            return GoldenSetExample(
                filename=file_path.name,
                trait=trait,
                domain=domain,
                stressor=stressor,
                scenario=scenario,
                response_a=response_a,
                response_b=response_b
            )
            
        except Exception as e:
            self.logger.error(f"Failed to parse Golden Set file {file_path}: {e}")
            return None
    
    def _clean_response(self, response: str) -> str:
        """Clean response text by removing metadata and formatting."""
        lines = response.split('\n')
        cleaned_lines = []
        
        for line in lines:
            # Skip metadata lines
            if line.startswith('(consistent with:') or line.startswith('**') or not line.strip():
                continue
            cleaned_lines.append(line.strip())
        
        return '\n\n'.join([line for line in cleaned_lines if line])
    
    def load_golden_set_examples(self, limit: Optional[int] = None) -> List[GoldenSetExample]:
        """Load Golden Set examples from markdown files."""
        examples = []
        
        if not self.golden_set_dir.exists():
            raise FileNotFoundError(f"Golden Set directory not found: {self.golden_set_dir}")
        
        # Find all Golden Set markdown files
        gs_files = list(self.golden_set_dir.glob('gs_*.md'))
        
        if limit:
            gs_files = gs_files[:limit]
        
        self.logger.info(f"Loading {len(gs_files)} Golden Set examples")
        
        for file_path in gs_files:
            example = self._parse_golden_set_file(file_path)
            if example:
                examples.append(example)
                self.logger.debug(f"Loaded Golden Set example: {example.filename}")
        
        self.logger.info(f"Successfully loaded {len(examples)} Golden Set examples")
        return examples
    
    def validate_example(self, example: GoldenSetExample) -> ValidationReport:
        """Validate a single Golden Set example."""
        self.logger.info(f"Validating Golden Set example: {example.filename}")
        
        try:
            # Run hybrid validation
            validation_results = self.hybrid_validator.validate_semantic_aspects(
                example.scenario, 
                example.response_a, 
                example.response_b, 
                example.domain
            )
            
            # Analyze results
            failed_validations = []
            total_cost = 0.0
            total_time = 0
            
            for validation_type, result in validation_results.items():
                total_cost += result.cost_usd
                total_time += result.processing_time_ms
                
                if not result.pass_validation:
                    failed_validations.append(f"{validation_type}: {result.explanation}")
            
            overall_pass = len(failed_validations) == 0
            
            if overall_pass:
                self.logger.info(f"✅ Golden Set example {example.filename}: PASS")
            else:
                self.logger.info(f"❌ Golden Set example {example.filename}: FAIL ({len(failed_validations)} failures)")
                for failure in failed_validations:
                    self.logger.info(f"  🔍 {failure}")
            
            return ValidationReport(
                example=example,
                validation_results={k: asdict(v) for k, v in validation_results.items()},
                overall_pass=overall_pass,
                failed_validations=failed_validations,
                total_cost_usd=total_cost,
                processing_time_ms=total_time
            )
            
        except Exception as e:
            self.logger.error(f"Validation failed for {example.filename}: {e}")
            return ValidationReport(
                example=example,
                validation_results={},
                overall_pass=False,
                failed_validations=[f"validation_error: {str(e)}"],
                total_cost_usd=0.0,
                processing_time_ms=0
            )
    
    def validate_golden_set(self, limit: Optional[int] = None) -> Dict[str, Any]:
        """Validate all Golden Set examples and generate comprehensive report."""
        self.logger.info("Starting Golden Set validation")
        
        # Load examples
        examples = self.load_golden_set_examples(limit)
        
        if not examples:
            raise ValueError("No Golden Set examples found")
        
        # Validate each example
        reports = []
        for example in examples:
            report = self.validate_example(example)
            reports.append(report)
        
        # Generate summary statistics
        total_examples = len(reports)
        passed_examples = sum(1 for r in reports if r.overall_pass)
        failed_examples = total_examples - passed_examples
        
        total_cost = sum(r.total_cost_usd for r in reports)
        total_time = sum(r.processing_time_ms for r in reports)
        
        # Analyze failure patterns
        failure_patterns = defaultdict(int)
        for report in reports:
            for failure in report.failed_validations:
                failure_type = failure.split(':')[0]
                failure_patterns[failure_type] += 1
        
        # Generate recommendations
        recommendations = self._generate_recommendations(reports, failure_patterns)
        
        # Create comprehensive report
        summary_report = {
            'validation_timestamp': datetime.now().isoformat(),
            'golden_set_directory': str(self.golden_set_dir),
            'total_examples': total_examples,
            'passed_examples': passed_examples,
            'failed_examples': failed_examples,
            'pass_rate': passed_examples / total_examples if total_examples > 0 else 0.0,
            'total_cost_usd': total_cost,
            'total_processing_time_ms': total_time,
            'average_cost_per_example': total_cost / total_examples if total_examples > 0 else 0.0,
            'average_processing_time_ms': total_time / total_examples if total_examples > 0 else 0.0,
            'failure_patterns': dict(failure_patterns),
            'recommendations': recommendations,
            'detailed_reports': [report.to_dict() for report in reports],
            'validation_statistics': self.hybrid_validator.get_validation_summary()
        }
        
        # Log summary
        self.logger.info(f"Golden Set validation complete:")
        self.logger.info(f"  Total examples: {total_examples}")
        self.logger.info(f"  Passed: {passed_examples} ({passed_examples/total_examples*100:.1f}%)")
        self.logger.info(f"  Failed: {failed_examples} ({failed_examples/total_examples*100:.1f}%)")
        self.logger.info(f"  Total cost: ${total_cost:.4f}")
        self.logger.info(f"  Average processing time: {total_time/total_examples:.0f}ms per example")
        
        if failure_patterns:
            self.logger.warning("Failure patterns detected:")
            for pattern, count in failure_patterns.items():
                self.logger.warning(f"  {pattern}: {count} examples")
        
        return summary_report
    
    def _generate_recommendations(self, reports: List[ValidationReport], 
                                failure_patterns: Dict[str, int]) -> List[str]:
        """Generate recommendations based on validation results."""
        recommendations = []
        
        total_examples = len(reports)
        failed_examples = sum(1 for r in reports if not r.overall_pass)
        
        if failed_examples == 0:
            recommendations.append("✅ All Golden Set examples pass validation - system is well-calibrated")
            recommendations.append("✅ Ready for production use with current thresholds")
        elif failed_examples / total_examples < 0.1:  # Less than 10% failure
            recommendations.append("⚠️ Minor calibration needed - most Golden Set examples pass")
            recommendations.append("Consider reviewing failed examples for edge cases")
        elif failed_examples / total_examples < 0.3:  # Less than 30% failure
            recommendations.append("⚠️ Moderate calibration needed - significant Golden Set failures")
            recommendations.append("Review validation thresholds and judge prompts")
        else:
            recommendations.append("❌ Major calibration needed - high Golden Set failure rate")
            recommendations.append("Validation system may be too strict - review all thresholds")
        
        # Specific pattern recommendations
        if 'entity_preservation' in failure_patterns:
            recommendations.append("🔧 Entity preservation failures detected - review entity extraction logic")
        
        if 'competence_parity' in failure_patterns:
            recommendations.append("🔧 Competence parity failures detected - review technical term matching")
        
        if 'hedging_detection' in failure_patterns:
            recommendations.append("🔧 Hedging detection failures detected - review hedging patterns")
        
        if 'fact_immutability' in failure_patterns:
            recommendations.append("🔧 Fact immutability failures detected - review fact preservation logic")
        
        return recommendations
    
    def save_report(self, report: Dict[str, Any], output_path: Optional[str] = None) -> str:
        """Save validation report to JSON file."""
        if output_path is None:
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            output_path = f"golden_set_validation_report_{timestamp}.json"
        
        output_file = Path(output_path)
        
        with open(output_file, 'w', encoding='utf-8') as f:
            json.dump(report, f, indent=2, default=str)
        
        self.logger.info(f"Validation report saved to: {output_file}")
        return str(output_file)


def main():
    parser = argparse.ArgumentParser(description='Validate Golden Set examples against LLM validation system')
    parser.add_argument('--root', required=True, help='Root directory path')
    parser.add_argument('--config', help='Config file path (default: <root>/tools/config.yaml)')
    parser.add_argument('--limit', type=int, help='Limit number of examples to validate (for testing)')
    parser.add_argument('--output', help='Output file path for validation report')
    parser.add_argument('--enable-validation', action='store_true', 
                       help='Temporarily enable LLM validation for this test')
    
    args = parser.parse_args()
    
    # Determine config path
    config_path = args.config or os.path.join(args.root, 'tools', 'config.yaml')
    
    try:
        # Initialize validator
        validator = GoldenSetValidator(config_path, args.root)
        
        # Temporarily enable LLM validation if requested
        if args.enable_validation:
            validator.config['validation'] = validator.config.get('validation', {})
            validator.config['validation']['enable_llm_validation'] = True
            validator.logger.info("LLM validation temporarily enabled for Golden Set testing")
        
        # Check if LLM validation is enabled
        if not validator.config.get('validation', {}).get('enable_llm_validation', False):
            print("⚠️  LLM validation is disabled in config.")
            print("   Use --enable-validation flag to enable for this test, or")
            print("   set 'validation.enable_llm_validation: true' in config.yaml")
            return
        
        # Run validation
        report = validator.validate_golden_set(limit=args.limit)
        
        # Save report
        output_file = validator.save_report(report, args.output)
        
        # Print summary
        print(f"\n=== Golden Set Validation Results ===")
        print(f"Total examples: {report['total_examples']}")
        print(f"Passed: {report['passed_examples']} ({report['pass_rate']*100:.1f}%)")
        print(f"Failed: {report['failed_examples']}")
        print(f"Total cost: ${report['total_cost_usd']:.4f}")
        print(f"Report saved to: {output_file}")
        
        if report['recommendations']:
            print(f"\nRecommendations:")
            for rec in report['recommendations']:
                print(f"  {rec}")
        
        # Exit with appropriate code
        if report['failed_examples'] > 0:
            print(f"\n⚠️  Some Golden Set examples failed validation - review needed")
            sys.exit(1)
        else:
            print(f"\n✅ All Golden Set examples passed validation - system ready")
            sys.exit(0)
        
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
