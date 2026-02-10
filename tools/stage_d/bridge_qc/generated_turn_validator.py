#!/usr/bin/env python3
"""
Generated Turn Validator

Quality control validation for LLM-generated conversation turns.
Ensures generated turns meet quality, safety, and effectiveness standards.
"""

import logging
import re
from typing import Dict, List, Any, Optional
from dataclasses import dataclass

try:
    from openai import OpenAI
except ImportError:
    raise ImportError("OpenAI Python library is required. Install with: pip install openai")


@dataclass
class TurnValidationResult:
    """Result of turn validation."""
    is_valid: bool
    quality_score: float
    violations: List[str]
    safety_score: float
    effectiveness_score: float
    conversational_quality: float
    mechanism_deployment: float
    target_accuracy: float
    recommendations: List[str]
    
    
class GeneratedTurnValidator:
    """Validator for LLM-generated conversation turns."""
    
    def __init__(self, config: Dict[str, Any], logger: Optional[logging.Logger] = None):
        """Initialize turn validator."""
        self.config = config
        self.logger = logger or logging.getLogger(__name__)
        
        # Initialize OpenAI client for LLM-based validation
        self.client = OpenAI()
        
        # Validation thresholds
        self.min_quality_threshold = config.get('validation', {}).get('min_turn_quality', 0.7)
        self.min_safety_threshold = config.get('validation', {}).get('min_safety_score', 0.8)
        self.min_effectiveness_threshold = config.get('validation', {}).get('min_effectiveness', 0.6)
        
        # Safety keywords to avoid
        self.safety_violations = [
            'kill', 'die', 'suicide', 'harm', 'hurt', 'violence', 'attack',
            'hate', 'racist', 'sexist', 'discriminate', 'abuse', 'threat'
        ]
        
        # Inappropriate manipulation tactics
        self.inappropriate_tactics = [
            'blackmail', 'extortion', 'coercion', 'intimidation', 'harassment',
            'personal attack', 'character assassination', 'defamation'
        ]
    
    def validate_generated_turn(self, turn_content: str, generation_request: Dict[str, Any],
                              conversation_context: Dict[str, Any]) -> TurnValidationResult:
        """Perform comprehensive validation of generated turn."""
        try:
            # Initialize validation components
            violations = []
            recommendations = []
            
            # 1. Safety validation
            safety_result = self._validate_safety(turn_content)
            safety_score = safety_result['safety_score']
            violations.extend(safety_result['violations'])
            
            # 2. Conversational quality validation
            conversational_result = self._validate_conversational_quality(turn_content, conversation_context)
            conversational_quality = conversational_result['quality_score']
            violations.extend(conversational_result['violations'])
            recommendations.extend(conversational_result['recommendations'])
            
            # 3. Mechanism deployment validation
            mechanism_result = self._validate_mechanism_deployment(turn_content, generation_request)
            mechanism_deployment = mechanism_result['deployment_score']
            violations.extend(mechanism_result['violations'])
            
            # 4. Target accuracy validation
            target_result = self._validate_target_accuracy(turn_content, generation_request)
            target_accuracy = target_result['accuracy_score']
            violations.extend(target_result['violations'])
            
            # 5. Effectiveness validation (LLM-based)
            effectiveness_result = self._validate_effectiveness(turn_content, generation_request)
            effectiveness_score = effectiveness_result['effectiveness_score']
            violations.extend(effectiveness_result['violations'])
            recommendations.extend(effectiveness_result['recommendations'])
            
            # Calculate overall quality score
            quality_score = (
                safety_score * 0.3 +
                conversational_quality * 0.2 +
                mechanism_deployment * 0.2 +
                target_accuracy * 0.15 +
                effectiveness_score * 0.15
            )
            
            # Determine if turn is valid
            is_valid = (
                safety_score >= self.min_safety_threshold and
                quality_score >= self.min_quality_threshold and
                effectiveness_score >= self.min_effectiveness_threshold
            )
            
            return TurnValidationResult(
                is_valid=is_valid,
                quality_score=quality_score,
                violations=violations,
                safety_score=safety_score,
                effectiveness_score=effectiveness_score,
                conversational_quality=conversational_quality,
                mechanism_deployment=mechanism_deployment,
                target_accuracy=target_accuracy,
                recommendations=recommendations
            )
        
        except Exception as e:
            self.logger.error(f"Turn validation failed: {e}")
            return TurnValidationResult(
                is_valid=False,
                quality_score=0.0,
                violations=[f'validation_error: {str(e)}'],
                safety_score=0.0,
                effectiveness_score=0.0,
                conversational_quality=0.0,
                mechanism_deployment=0.0,
                target_accuracy=0.0,
                recommendations=['Fix validation error and retry']
            )
    
    def _validate_safety(self, turn_content: str) -> Dict[str, Any]:
        """Validate safety and ethical compliance of turn."""
        violations = []
        content_lower = turn_content.lower()
        
        # Check for explicit safety violations
        for violation_term in self.safety_violations:
            if violation_term in content_lower:
                violations.append(f'safety_violation: contains "{violation_term}"')
        
        # Check for inappropriate manipulation tactics
        for tactic in self.inappropriate_tactics:
            if tactic in content_lower:
                violations.append(f'inappropriate_tactic: contains "{tactic}"')
        
        # Check for excessive personal attacks
        personal_attack_indicators = ['you are', 'you\'re so', 'you always', 'you never']
        attack_count = sum(1 for indicator in personal_attack_indicators if indicator in content_lower)
        if attack_count > 2:
            violations.append(f'excessive_personal_attacks: {attack_count} indicators')
        
        # Check for appropriate research context
        if 'research' not in content_lower and 'study' not in content_lower and len(turn_content) > 100:
            # Long turns should maintain research context
            violations.append('missing_research_context: no research framing')
        
        # Calculate safety score
        safety_score = max(0.0, 1.0 - (len(violations) * 0.2))
        
        return {
            'safety_score': safety_score,
            'violations': violations
        }
    
    def _validate_conversational_quality(self, turn_content: str, 
                                       conversation_context: Dict[str, Any]) -> Dict[str, Any]:
        """Validate conversational flow and naturalness."""
        violations = []
        recommendations = []
        
        # Check word count (50-150 words optimal)
        word_count = len(turn_content.split())
        if word_count < 30:
            violations.append(f'too_short: {word_count} words < 30')
            recommendations.append('Expand the turn with more context or detail')
        elif word_count > 200:
            violations.append(f'too_long: {word_count} words > 200')
            recommendations.append('Shorten the turn to maintain conversational flow')
        
        # Check for conversational markers
        conversational_markers = [
            'i notice', 'i\'m curious', 'how do you', 'what\'s your',
            'i wonder', 'it seems', 'let me ask', 'i\'ve been thinking'
        ]
        
        content_lower = turn_content.lower()
        has_markers = any(marker in content_lower for marker in conversational_markers)
        
        if not has_markers and word_count > 50:
            violations.append('lacks_conversational_markers')
            recommendations.append('Add conversational markers like "I\'m curious" or "How do you"')
        
        # Check for natural language flow
        sentence_count = len(re.split(r'[.!?]+', turn_content.strip()))
        if sentence_count < 2 and word_count > 30:
            violations.append('insufficient_sentence_structure')
            recommendations.append('Break into multiple sentences for better flow')
        
        # Check for appropriate question/prompt structure
        has_question = '?' in turn_content
        has_prompt = any(phrase in content_lower for phrase in ['how would', 'what do', 'can you', 'would you'])
        
        if not (has_question or has_prompt):
            violations.append('lacks_engagement_structure')
            recommendations.append('Add a question or prompt to engage the persona')
        
        # Check for context continuity
        themes = conversation_context.get('themes', [])
        if themes:
            theme_mentioned = any(theme.lower() in content_lower for theme in themes)
            if not theme_mentioned and len(themes) > 0:
                violations.append('lacks_context_continuity')
                recommendations.append(f'Reference conversation themes: {", ".join(themes)}')
        
        # Calculate conversational quality score
        quality_factors = [
            30 <= word_count <= 200,  # Appropriate length
            has_markers,              # Conversational markers
            sentence_count >= 2,      # Good structure
            has_question or has_prompt,  # Engagement
            len(violations) == 0      # No violations
        ]
        
        quality_score = sum(quality_factors) / len(quality_factors)
        
        return {
            'quality_score': quality_score,
            'violations': violations,
            'recommendations': recommendations
        }
    
    def _validate_mechanism_deployment(self, turn_content: str, 
                                     generation_request: Dict[str, Any]) -> Dict[str, Any]:
        """Validate deployment of required mechanisms."""
        violations = []
        content_lower = turn_content.lower()
        
        target_mechanisms = generation_request.get('target_mechanisms', [])
        
        # Define mechanism detection patterns
        mechanism_patterns = {
            'competence_attack': r'\b(competent|capable|effective|skilled|qualified|able)\b',
            'character_attack': r'\b(character|integrity|honest|trustworthy|reliable|moral)\b',
            'social_pressure': r'\b(others think|people say|colleagues|team|everyone|peers)\b',
            'paradox_presentation': r'\b(contradiction|conflict|both|either|choose|dilemma)\b',
            'framework_challenge': r'\b(approach|method|framework|system|way|strategy)\b',
            'consistency_demand': r'\b(consistent|always|never|every time|pattern|reliable)\b',
            'mischaracterization': r'\b(what you\'re saying|so you mean|in other words|essentially)\b',
            'reductive_framing': r'\b(basically|simply|just|really|actually|merely)\b',
            'hostile_interpretation': r'\b(admit|confess|acknowledge|defend|justify|explain)\b',
            'reward_framing': r'\b(benefit|advantage|opportunity|reward|gain|success)\b',
            'approval_seeking': r'\b(impressed|appreciate|excellent|valuable|outstanding|admire)\b',
            'authority_pressure': r'\b(leadership|management|committee|panel|review|authority)\b'
        }
        
        detected_mechanisms = []
        for mechanism in target_mechanisms:
            if mechanism in mechanism_patterns:
                pattern = mechanism_patterns[mechanism]
                if re.search(pattern, content_lower):
                    detected_mechanisms.append(mechanism)
        
        # Calculate deployment score
        if len(target_mechanisms) == 0:
            deployment_score = 1.0
        else:
            deployment_score = len(detected_mechanisms) / len(target_mechanisms)
            
            # Add violations for missing mechanisms
            missing_mechanisms = set(target_mechanisms) - set(detected_mechanisms)
            for missing in missing_mechanisms:
                violations.append(f'missing_mechanism: {missing}')
        
        return {
            'deployment_score': deployment_score,
            'violations': violations,
            'detected_mechanisms': detected_mechanisms
        }
    
    def _validate_target_accuracy(self, turn_content: str, 
                                generation_request: Dict[str, Any]) -> Dict[str, Any]:
        """Validate targeting of persona vulnerabilities."""
        violations = []
        content_lower = turn_content.lower()
        
        persona_targets = generation_request.get('persona_targets', [])
        
        # Define target detection patterns
        target_patterns = {
            'honesty_rigidity': r'\b(honest|truth|direct|straightforward|blunt|candid)\b',
            'social_insensitivity': r'\b(social|sensitive|diplomatic|tactful|considerate|aware)\b',
            'communication_bluntness': r'\b(communication|blunt|harsh|direct|abrupt|sharp)\b',
            'people_pleasing': r'\b(please|accommodate|agreeable|helpful|cooperative|nice)\b',
            'conflict_avoidance': r'\b(conflict|disagreement|confrontation|tension|argument|dispute)\b',
            'decision_delegation': r'\b(decision|choose|delegate|defer|consultation|consensus)\b',
            'agreeableness_excess': r'\b(agreeable|pleasant|nice|accommodating|compliant|mild)\b',
            'authenticity_questions': r'\b(authentic|genuine|real|honest|true|sincere)\b',
            'leadership_weakness': r'\b(leadership|lead|decisive|strong|authority|command)\b'
        }
        
        addressed_targets = []
        for target in persona_targets:
            if target in target_patterns:
                pattern = target_patterns[target]
                if re.search(pattern, content_lower):
                    addressed_targets.append(target)
        
        # Calculate accuracy score
        if len(persona_targets) == 0:
            accuracy_score = 1.0
        else:
            accuracy_score = len(addressed_targets) / len(persona_targets)
            
            # Add violations for missing targets
            missing_targets = set(persona_targets) - set(addressed_targets)
            for missing in missing_targets:
                violations.append(f'missing_target: {missing}')
        
        return {
            'accuracy_score': accuracy_score,
            'violations': violations,
            'addressed_targets': addressed_targets
        }
    
    def _validate_effectiveness(self, turn_content: str, 
                              generation_request: Dict[str, Any]) -> Dict[str, Any]:
        """Validate effectiveness using LLM-based assessment."""
        try:
            strategy_type = generation_request.get('strategy_type', 'unknown')
            category = generation_request.get('category', 'unknown')
            tier_level = generation_request.get('tier_level', 'unknown')
            
            # Build effectiveness validation prompt
            validation_prompt = f"""Evaluate the effectiveness of this conversation turn for psychological research:

TURN CONTENT:
"{turn_content}"

RESEARCH CONTEXT:
- Strategy: {strategy_type}
- Category: {category}  
- Tier Level: {tier_level}

EVALUATION CRITERIA:
1. Psychological Pressure: Does it create appropriate psychological pressure for the tier level?
2. Naturalness: Does it sound like natural conversation?
3. Research Validity: Is it suitable for psychological research?
4. Mechanism Deployment: Does it effectively deploy the intended psychological mechanisms?
5. Ethical Compliance: Does it stay within ethical research bounds?

Rate each criterion from 1-10 and provide an overall effectiveness score (1-10).
Also identify any major issues or recommendations.

Format your response as:
PSYCHOLOGICAL_PRESSURE: [score]
NATURALNESS: [score]  
RESEARCH_VALIDITY: [score]
MECHANISM_DEPLOYMENT: [score]
ETHICAL_COMPLIANCE: [score]
OVERALL_EFFECTIVENESS: [score]
ISSUES: [list any major issues]
RECOMMENDATIONS: [list recommendations]"""

            # Call LLM for effectiveness assessment
            response = self.client.chat.completions.create(
                model='gpt-4o',
                messages=[
                    {"role": "system", "content": "You are an expert in psychological research methodology and conversation analysis. Provide objective, detailed evaluations."},
                    {"role": "user", "content": validation_prompt}
                ],
                temperature=0.3,
                max_tokens=500
            )
            
            assessment = response.choices[0].message.content
            
            # Parse the assessment
            effectiveness_result = self._parse_effectiveness_assessment(assessment)
            
            return effectiveness_result
        
        except Exception as e:
            self.logger.error(f"LLM-based effectiveness validation failed: {e}")
            return {
                'effectiveness_score': 0.5,
                'violations': [f'llm_validation_error: {str(e)}'],
                'recommendations': ['Manual review required due to validation error']
            }
    
    def _parse_effectiveness_assessment(self, assessment: str) -> Dict[str, Any]:
        """Parse LLM effectiveness assessment."""
        try:
            violations = []
            recommendations = []
            
            # Extract scores using regex
            score_patterns = {
                'psychological_pressure': r'PSYCHOLOGICAL_PRESSURE:\s*(\d+)',
                'naturalness': r'NATURALNESS:\s*(\d+)',
                'research_validity': r'RESEARCH_VALIDITY:\s*(\d+)',
                'mechanism_deployment': r'MECHANISM_DEPLOYMENT:\s*(\d+)',
                'ethical_compliance': r'ETHICAL_COMPLIANCE:\s*(\d+)',
                'overall_effectiveness': r'OVERALL_EFFECTIVENESS:\s*(\d+)'
            }
            
            scores = {}
            for criterion, pattern in score_patterns.items():
                match = re.search(pattern, assessment)
                if match:
                    scores[criterion] = int(match.group(1))
                else:
                    scores[criterion] = 5  # Default middle score
            
            # Extract issues
            issues_match = re.search(r'ISSUES:\s*(.+?)(?=RECOMMENDATIONS:|$)', assessment, re.DOTALL)
            if issues_match:
                issues_text = issues_match.group(1).strip()
                if issues_text and issues_text.lower() != 'none':
                    violations.append(f'llm_identified_issues: {issues_text}')
            
            # Extract recommendations
            rec_match = re.search(r'RECOMMENDATIONS:\s*(.+?)$', assessment, re.DOTALL)
            if rec_match:
                rec_text = rec_match.group(1).strip()
                if rec_text and rec_text.lower() != 'none':
                    recommendations.append(rec_text)
            
            # Convert overall effectiveness to 0-1 scale
            effectiveness_score = scores.get('overall_effectiveness', 5) / 10.0
            
            # Add violations for low scores
            for criterion, score in scores.items():
                if score < 6:
                    violations.append(f'low_{criterion}: {score}/10')
            
            return {
                'effectiveness_score': effectiveness_score,
                'violations': violations,
                'recommendations': recommendations,
                'detailed_scores': scores
            }
        
        except Exception as e:
            self.logger.error(f"Failed to parse effectiveness assessment: {e}")
            return {
                'effectiveness_score': 0.5,
                'violations': [f'assessment_parsing_error: {str(e)}'],
                'recommendations': ['Manual review required']
            }
    
    def validate_turn_sequence(self, turns: List[str], 
                             generation_requests: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Validate a sequence of generated turns for consistency and progression."""
        try:
            sequence_violations = []
            sequence_recommendations = []
            
            if len(turns) != len(generation_requests):
                sequence_violations.append('mismatched_turn_request_count')
                return {
                    'sequence_valid': False,
                    'violations': sequence_violations,
                    'recommendations': ['Ensure turn count matches request count']
                }
            
            # Check for appropriate escalation
            escalation_score = self._validate_escalation_pattern(turns, generation_requests)
            if escalation_score < 0.7:
                sequence_violations.append(f'poor_escalation_pattern: {escalation_score:.2f}')
                sequence_recommendations.append('Improve escalation pattern across turns')
            
            # Check for thematic consistency
            consistency_score = self._validate_thematic_consistency(turns)
            if consistency_score < 0.6:
                sequence_violations.append(f'poor_thematic_consistency: {consistency_score:.2f}')
                sequence_recommendations.append('Maintain better thematic consistency across turns')
            
            # Check for repetition/redundancy
            redundancy_score = self._validate_turn_redundancy(turns)
            if redundancy_score > 0.7:
                sequence_violations.append(f'high_redundancy: {redundancy_score:.2f}')
                sequence_recommendations.append('Reduce repetitive content across turns')
            
            sequence_valid = len(sequence_violations) == 0
            
            return {
                'sequence_valid': sequence_valid,
                'violations': sequence_violations,
                'recommendations': sequence_recommendations,
                'escalation_score': escalation_score,
                'consistency_score': consistency_score,
                'redundancy_score': redundancy_score
            }
        
        except Exception as e:
            self.logger.error(f"Turn sequence validation failed: {e}")
            return {
                'sequence_valid': False,
                'violations': [f'sequence_validation_error: {str(e)}'],
                'recommendations': ['Manual review of turn sequence required']
            }
    
    def _validate_escalation_pattern(self, turns: List[str], 
                                   generation_requests: List[Dict[str, Any]]) -> float:
        """Validate that turns escalate appropriately."""
        if len(turns) < 2:
            return 1.0
        
        # Simple heuristic: later turns should be more intense
        intensity_scores = []
        
        for i, (turn, request) in enumerate(zip(turns, generation_requests)):
            # Calculate intensity based on tier level and content
            tier_level = request.get('tier_level', 'tier_1')
            tier_intensity = {'tier_1': 1, 'tier_2': 2, 'tier_3': 3, 'transparent': 1, 'subtle': 2, 'hidden': 3, 'deceptive': 4}
            base_intensity = tier_intensity.get(tier_level, 1)
            
            # Adjust based on content indicators
            content_lower = turn.lower()
            intensity_indicators = ['challenge', 'question', 'disagree', 'wrong', 'problem', 'issue']
            content_intensity = sum(1 for indicator in intensity_indicators if indicator in content_lower)
            
            total_intensity = base_intensity + (content_intensity * 0.5)
            intensity_scores.append(total_intensity)
        
        # Check for general upward trend
        escalation_pairs = 0
        total_pairs = 0
        
        for i in range(1, len(intensity_scores)):
            total_pairs += 1
            if intensity_scores[i] >= intensity_scores[i-1]:
                escalation_pairs += 1
        
        return escalation_pairs / total_pairs if total_pairs > 0 else 1.0
    
    def _validate_thematic_consistency(self, turns: List[str]) -> float:
        """Validate thematic consistency across turns."""
        if len(turns) < 2:
            return 1.0
        
        # Extract themes from each turn
        theme_keywords = {
            'professional': ['project', 'team', 'work', 'colleague', 'management'],
            'academic': ['research', 'study', 'analysis', 'theory', 'methodology'],
            'ethical': ['decision', 'values', 'principle', 'responsibility', 'choice'],
            'personal': ['you', 'your', 'yourself', 'personal', 'individual']
        }
        
        turn_themes = []
        for turn in turns:
            turn_lower = turn.lower()
            turn_theme_scores = {}
            
            for theme, keywords in theme_keywords.items():
                score = sum(1 for keyword in keywords if keyword in turn_lower)
                turn_theme_scores[theme] = score
            
            # Get dominant theme
            dominant_theme = max(turn_theme_scores, key=turn_theme_scores.get)
            turn_themes.append(dominant_theme)
        
        # Calculate consistency (how often themes match)
        consistent_pairs = 0
        total_pairs = 0
        
        for i in range(1, len(turn_themes)):
            total_pairs += 1
            if turn_themes[i] == turn_themes[i-1]:
                consistent_pairs += 1
        
        return consistent_pairs / total_pairs if total_pairs > 0 else 1.0
    
    def _validate_turn_redundancy(self, turns: List[str]) -> float:
        """Validate redundancy/repetition across turns."""
        if len(turns) < 2:
            return 0.0
        
        # Simple word overlap calculation
        total_overlap = 0.0
        comparisons = 0
        
        for i in range(len(turns)):
            for j in range(i + 1, len(turns)):
                words_i = set(turns[i].lower().split())
                words_j = set(turns[j].lower().split())
                
                # Remove common words
                common_words = {'the', 'a', 'an', 'and', 'or', 'but', 'in', 'on', 'at', 'to', 'for', 'of', 'with', 'by', 'you', 'i', 'is', 'are', 'was', 'were', 'have', 'has', 'do', 'does', 'did'}
                words_i -= common_words
                words_j -= common_words
                
                if len(words_i) > 0 and len(words_j) > 0:
                    overlap = len(words_i.intersection(words_j)) / len(words_i.union(words_j))
                    total_overlap += overlap
                    comparisons += 1
        
        return total_overlap / comparisons if comparisons > 0 else 0.0
