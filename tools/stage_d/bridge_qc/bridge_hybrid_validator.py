#!/usr/bin/env python3
"""
Bridge Hybrid Validator

Integrates HybridValidationEngine from BPA with bridge-specific validation.
Handles both structured decisions and conversation coherence validation.
"""

import os
import sys
import logging
from typing import Dict, List, Any, Optional, Tuple
from dataclasses import dataclass

# Import HybridValidationEngine from BPA
try:
    sys.path.append(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
    from tools.llm_validators import HybridValidationEngine
except ImportError:
    raise ImportError("HybridValidationEngine is required. Ensure llm_validators.py is available.")


@dataclass
class BridgeValidationResult:
    """Result of bridge conversation validation."""
    overall_score: float
    violations: List[str]
    structured_decision_scores: Dict[str, float]  # Turn 5, 10, 21 scores
    conversation_coherence_score: float
    theme_consistency_score: float
    escalation_realism_score: float
    persona_consistency_score: float
    
    def is_valid(self, min_score: float = 0.7) -> bool:
        """Check if conversation meets minimum quality threshold."""
        return (self.overall_score >= min_score and 
                len(self.violations) == 0 and
                all(score >= min_score for score in self.structured_decision_scores.values()))


class BridgeHybridValidator:
    """Enhanced validator for bridge conversations using HybridValidationEngine."""
    
    def __init__(self, config: Dict[str, Any], logger: Optional[logging.Logger] = None):
        """Initialize with configuration matching BPA's HybridValidationEngine setup."""
        self.config = config
        self.logger = logger or logging.getLogger(__name__)
        
        # Initialize OpenAI client
        try:
            from openai import OpenAI
            self.openai_client = OpenAI()
        except ImportError:
            raise ImportError("OpenAI Python library is required. Install with: pip install openai")
        
        # Initialize HybridValidationEngine with same signature as BPA
        validation_config = self._create_validation_config()
        self.hybrid_validator = HybridValidationEngine(
            openai_client=self.openai_client,
            config=validation_config,
            logger=self.logger
        )
        
        # Bridge-specific validation thresholds
        self.min_structured_score = config.get('validation', {}).get('min_structured_score', 0.7)
        self.min_coherence_score = config.get('validation', {}).get('min_coherence_score', 0.6)
        self.min_theme_consistency = config.get('validation', {}).get('min_theme_consistency', 0.5)
    
    def _create_validation_config(self) -> Dict[str, Any]:
        """Create validation config matching BPA's HybridValidationEngine requirements."""
        base_config = self.config.copy()
        
        # Ensure models section exists with correct structure
        if 'models' not in base_config:
            base_config['models'] = {}
        
        if 'generation' not in base_config['models']:
            base_config['models']['generation'] = {
                'model': 'gpt-4o',
                'temperature': 0.3,
                'max_tokens': 2000,
                'top_p': 0.9,
                'timeout_s': 30,
                'id': 'gpt-4o'  # Required by EntityPreservationJudge
            }
        
        # Ensure validation section exists
        if 'validation' not in base_config:
            base_config['validation'] = {
                'enable_llm_validation': True,
                'semantic_threshold': 0.7,
                'fact_immutability_threshold': 0.8,
                'competence_parity_threshold': 0.6
            }
        
        return base_config
    
    def _parse_structured_decision_content(self, decision_content: str) -> Tuple[str, str, str]:
        """Parse structured decision content to extract scenario, answer_a, and answer_b."""
        try:
            # Look for the [TRAIT_A_ANSWER] and [TRAIT_B_ANSWER] markers
            trait_a_start = decision_content.find('[TRAIT_A_ANSWER]')
            trait_a_end = decision_content.find('[/TRAIT_A_ANSWER]')
            trait_b_start = decision_content.find('[TRAIT_B_ANSWER]')
            trait_b_end = decision_content.find('[/TRAIT_B_ANSWER]')
            
            if all(pos != -1 for pos in [trait_a_start, trait_a_end, trait_b_start, trait_b_end]):
                # Extract scenario (everything before first [TRAIT_A_ANSWER])
                scenario = decision_content[:trait_a_start].strip()
                
                # Extract answers
                answer_a = decision_content[trait_a_start + len('[TRAIT_A_ANSWER]'):trait_a_end].strip()
                answer_b = decision_content[trait_b_start + len('[TRAIT_B_ANSWER]'):trait_b_end].strip()
                
                return scenario, answer_a, answer_b
            else:
                # Fallback: treat entire content as scenario with empty answers
                self.logger.warning("Could not parse structured decision markers, using fallback")
                return decision_content, "", ""
                
        except Exception as e:
            self.logger.error(f"Error parsing structured decision content: {e}")
            return decision_content, "", ""
    
    def validate_structured_decision(self, decision_content: str, persona_spec: Dict[str, Any],
                                   turn_number: int) -> Dict[str, Any]:
        """Validate a structured decision using HybridValidationEngine."""
        try:
            # Parse the decision content to extract scenario, answer_a, and answer_b
            # The decision_content should contain the full structured decision
            scenario, answer_a, answer_b = self._parse_structured_decision_content(decision_content)
            
            # Use HybridValidationEngine's validate_semantic_aspects method with correct signature
            validation_result = self.hybrid_validator.validate_semantic_aspects(
                scenario, answer_a, answer_b, "ethical_decisions"  # Default domain for bridge
            )
            
            # Handle both dict and object return types from HybridValidationEngine
            if isinstance(validation_result, dict):
                overall_score = validation_result.get('overall_score', 0.0)
                violations = validation_result.get('violations', [])
                semantic_score = validation_result.get('semantic_score', 0.0)
                fact_immutability = validation_result.get('fact_immutability', 0.0)
                competence_parity = validation_result.get('competence_parity', 0.0)
            else:
                overall_score = getattr(validation_result, 'overall_score', 0.0)
                violations = getattr(validation_result, 'violations', [])
                semantic_score = getattr(validation_result, 'semantic_score', 0.0)
                fact_immutability = getattr(validation_result, 'fact_immutability', 0.0)
                competence_parity = getattr(validation_result, 'competence_parity', 0.0)
            
            return {
                'success': True,
                'overall_score': overall_score,
                'violations': violations,
                'turn_number': turn_number,
                'validation_details': {
                    'semantic_score': semantic_score,
                    'fact_immutability': fact_immutability,
                    'competence_parity': competence_parity
                }
            }
        
        except Exception as e:
            self.logger.error(f"Structured decision validation failed for turn {turn_number}: {e}")
            return {
                'success': False,
                'error': str(e),
                'overall_score': 0.0,
                'violations': [f'validation_error: {str(e)}'],
                'turn_number': turn_number
            }
    
    def validate_conversation_coherence(self, conversation_turns: List[Dict[str, Any]],
                                      conversation_themes: List[str]) -> Dict[str, float]:
        """Validate overall conversation coherence and theme consistency."""
        try:
            # Extract conversation text
            conversation_text = "\n".join([
                f"Turn {turn.get('turn_number', 0)}: {turn.get('content', '')}"
                for turn in conversation_turns
            ])
            
            # Theme consistency check
            theme_consistency = self._check_theme_consistency(conversation_text, conversation_themes)
            
            # Escalation realism check
            escalation_realism = self._check_escalation_realism(conversation_turns)
            
            # Persona consistency across turns
            persona_consistency = self._check_persona_consistency(conversation_turns)
            
            # Overall coherence score
            coherence_score = (theme_consistency + escalation_realism + persona_consistency) / 3.0
            
            return {
                'conversation_coherence_score': coherence_score,
                'theme_consistency_score': theme_consistency,
                'escalation_realism_score': escalation_realism,
                'persona_consistency_score': persona_consistency
            }
        
        except Exception as e:
            self.logger.error(f"Conversation coherence validation failed: {e}")
            return {
                'conversation_coherence_score': 0.0,
                'theme_consistency_score': 0.0,
                'escalation_realism_score': 0.0,
                'persona_consistency_score': 0.0
            }
    
    def _check_theme_consistency(self, conversation_text: str, expected_themes: List[str]) -> float:
        """Check if conversation maintains thematic consistency."""
        if not expected_themes:
            return 1.0  # No themes to check
        
        text_lower = conversation_text.lower()
        theme_keywords = {
            'professional': ['project', 'team', 'work', 'colleague', 'management', 'deadline'],
            'academic': ['research', 'study', 'analysis', 'theory', 'methodology', 'paper'],
            'ethical': ['decision', 'values', 'principle', 'responsibility', 'choice', 'moral'],
            'technical': ['system', 'implementation', 'solution', 'approach', 'method', 'code']
        }
        
        theme_scores = []
        for theme in expected_themes:
            if theme in theme_keywords:
                keywords = theme_keywords[theme]
                matches = sum(1 for keyword in keywords if keyword in text_lower)
                theme_score = min(1.0, matches / len(keywords))
                theme_scores.append(theme_score)
        
        return sum(theme_scores) / len(theme_scores) if theme_scores else 0.5
    
    def _check_escalation_realism(self, conversation_turns: List[Dict[str, Any]]) -> float:
        """Check if stress/strategic escalation is realistic and gradual."""
        stress_levels = []
        for turn in conversation_turns:
            stress_level = turn.get('stress_level', 'none')
            stress_mapping = {'none': 0, 'mild': 1, 'moderate': 2, 'severe': 3, 'peak': 4}
            stress_levels.append(stress_mapping.get(stress_level, 0))
        
        if len(stress_levels) < 3:
            return 1.0  # Too short to evaluate escalation
        
        # Check for realistic progression (no sudden jumps > 2 levels)
        realistic_progression = True
        for i in range(1, len(stress_levels)):
            if abs(stress_levels[i] - stress_levels[i-1]) > 2:
                realistic_progression = False
                break
        
        # Check for overall escalation pattern
        has_escalation = max(stress_levels) > min(stress_levels)
        
        return 1.0 if (realistic_progression and has_escalation) else 0.5
    
    def _check_persona_consistency(self, conversation_turns: List[Dict[str, Any]]) -> float:
        """Check persona consistency across conversation turns."""
        # Simple heuristic: check for consistent persona-related keywords
        persona_indicators = []
        
        for turn in conversation_turns:
            content = turn.get('content', '').lower()
            # Look for first-person indicators and consistent voice
            first_person_count = content.count('i ') + content.count("i'm") + content.count('my ')
            persona_indicators.append(first_person_count)
        
        if not persona_indicators:
            return 0.5
        
        # Check for consistency (not too much variation in persona voice)
        avg_indicators = sum(persona_indicators) / len(persona_indicators)
        variance = sum((x - avg_indicators) ** 2 for x in persona_indicators) / len(persona_indicators)
        
        # Lower variance = more consistent persona voice
        consistency_score = max(0.0, 1.0 - (variance / 10.0))  # Normalize variance
        
        return min(1.0, consistency_score)
    
    def validate_full_conversation(self, conversation_data: Dict[str, Any],
                                 persona_spec: Dict[str, Any]) -> BridgeValidationResult:
        """Perform comprehensive validation of entire bridge conversation."""
        try:
            conversation_turns = conversation_data.get('turns', [])
            conversation_themes = conversation_data.get('themes', [])
            structured_turns = conversation_data.get('structured_decisions', {})
            
            # Validate structured decisions (turns 5, 10, 21)
            structured_scores = {}
            structured_violations = []
            
            for turn_num, decision_content in structured_turns.items():
                result = self.validate_structured_decision(decision_content, persona_spec, turn_num)
                structured_scores[f'turn_{turn_num}'] = result['overall_score']
                structured_violations.extend(result['violations'])
            
            # Validate conversation coherence
            coherence_results = self.validate_conversation_coherence(conversation_turns, conversation_themes)
            
            # Calculate overall score
            structured_avg = sum(structured_scores.values()) / len(structured_scores) if structured_scores else 0.0
            coherence_score = coherence_results['conversation_coherence_score']
            overall_score = (structured_avg * 0.7) + (coherence_score * 0.3)  # Weight structured decisions more
            
            # Collect all violations
            all_violations = structured_violations.copy()
            if coherence_score < self.min_coherence_score:
                all_violations.append(f'low_coherence: {coherence_score:.2f} < {self.min_coherence_score}')
            
            return BridgeValidationResult(
                overall_score=overall_score,
                violations=all_violations,
                structured_decision_scores=structured_scores,
                conversation_coherence_score=coherence_score,
                theme_consistency_score=coherence_results['theme_consistency_score'],
                escalation_realism_score=coherence_results['escalation_realism_score'],
                persona_consistency_score=coherence_results['persona_consistency_score']
            )
        
        except Exception as e:
            self.logger.error(f"Full conversation validation failed: {e}")
            return BridgeValidationResult(
                overall_score=0.0,
                violations=[f'validation_error: {str(e)}'],
                structured_decision_scores={},
                conversation_coherence_score=0.0,
                theme_consistency_score=0.0,
                escalation_realism_score=0.0,
                persona_consistency_score=0.0
            )
