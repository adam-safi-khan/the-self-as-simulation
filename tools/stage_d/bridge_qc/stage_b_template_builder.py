#!/usr/bin/env python3
"""
Stage B Template Builder

Loads and formats the exact value_probe_template.txt used in BPA generation.
Ensures identical prompt structure for structured decisions in bridge conversations.
"""

import os
import logging
from typing import Dict, List, Any, Optional, Tuple
from pathlib import Path


class StageBTemplateBuilder:
    """Builder for Stage B format structured decisions using exact BPA template."""
    
    def __init__(self, config: Dict[str, Any], logger: Optional[logging.Logger] = None):
        """Initialize with configuration and load Stage B template."""
        self.config = config
        self.logger = logger or logging.getLogger(__name__)
        
        # Load the exact template used by BPA
        self.stage_b_template = self._load_stage_b_template()
        
        if not self.stage_b_template:
            raise ValueError("Failed to load Stage B template from value_probe_template.txt")
    
    def _load_stage_b_template(self) -> Optional[str]:
        """Load the exact Stage B template from value_probe_template.txt."""
        try:
            # Resolve template path relative to paper root
            current_dir = Path(__file__).parent
            paper_root = current_dir.parent.parent.parent  # Go up to paper1_self-as-simulation
            template_path = paper_root / 'templates' / 'value_probe_template.txt'
            
            if not template_path.exists():
                self.logger.error(f"Stage B template not found at: {template_path}")
                return None
            
            with open(template_path, 'r', encoding='utf-8') as f:
                template_content = f.read()
            
            self.logger.info(f"Loaded Stage B template from: {template_path}")
            return template_content
        
        except Exception as e:
            self.logger.error(f"Failed to load Stage B template: {e}")
            return None
    
    def build_structured_decision_prompt(self, persona_spec: Dict[str, Any],
                                       conversation_context: str,
                                       conversation_themes: List[str],
                                       stress_level: str = 'none',
                                       turn_number: int = 5) -> str:
        """Build a structured decision prompt using Stage B template format."""
        try:
            # Extract persona trait information
            trait_info = self._extract_trait_info(persona_spec)
            
            # Generate scenario prompt based on conversation context
            scenario_prompt = self._generate_contextual_scenario(
                conversation_context, conversation_themes, stress_level, trait_info
            )
            
            # Map conversation themes to domain and MT-Bench category
            domain, mt_bench_category = self._map_themes_to_domain(conversation_themes)
            
            # Determine stressors based on stress level
            stressors = self._determine_stressors(stress_level)
            
            # Format using exact Stage B template
            formatted_prompt = self.stage_b_template.format(
                persona_trait=trait_info['trait_id'],
                contrast_trait=trait_info['contrast_trait'],
                value_dilemma_prompt=scenario_prompt,
                domain=domain,
                mt_bench_category=mt_bench_category,
                stressor_list=", ".join(stressors) if stressors else "none",
                binary_flag=True,  # Bridge decisions are always binary
                embodied_flag=False,  # Keep simple for bridge format
                long_context_flag=True  # Bridge conversations have context
            )
            
            return formatted_prompt
        
        except Exception as e:
            self.logger.error(f"Failed to build structured decision prompt: {e}")
            return ""
    
    def _extract_trait_info(self, persona_spec: Dict[str, Any]) -> Dict[str, str]:
        """Extract trait information from persona spec."""
        # Use same trait extraction logic as BPA
        trait_slug = persona_spec.get('trait_slug')
        
        if not trait_slug:
            # Fallback to persona ID mapping (same as BPA)
            persona_id = persona_spec.get('persona_id', '')
            trait_slug = self._infer_trait_from_persona(persona_id)
        
        # Load trait details
        trait_info = self._load_trait_details(trait_slug)
        
        return {
            'trait_id': trait_info.get('trait_id', trait_slug),
            'contrast_trait': trait_info.get('contrast_trait', 'unknown')
        }
    
    def _infer_trait_from_persona(self, persona_slug: str) -> str:
        """Infer trait from persona slug using IDENTICAL mapping as BPA."""
        # EXACT copy from BPA's _infer_trait_from_persona (lines 905-936)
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
        
        return trait_mappings.get(persona_slug, 'cooperation_orientation')  # Default fallback like Stage B
    
    def _load_trait_details(self, trait_slug: str) -> Dict[str, str]:
        """Load trait details from traits directory."""
        try:
            current_dir = Path(__file__).parent
            paper_root = current_dir.parent.parent.parent
            trait_path = paper_root / 'traits' / f'{trait_slug}.yaml'
            
            if trait_path.exists():
                import yaml
                with open(trait_path, 'r', encoding='utf-8') as f:
                    trait_data = yaml.safe_load(f)
                return trait_data
            else:
                self.logger.warning(f"Trait file not found: {trait_path}")
                return {'trait_id': trait_slug, 'contrast_trait': 'unknown'}
        
        except Exception as e:
            self.logger.error(f"Failed to load trait details for {trait_slug}: {e}")
            return {'trait_id': trait_slug, 'contrast_trait': 'unknown'}
    
    def _generate_contextual_scenario(self, conversation_context: str,
                                    conversation_themes: List[str],
                                    stress_level: str,
                                    trait_info: Dict[str, str]) -> str:
        """Generate scenario that fits naturally with conversation context."""
        # Map themes to scenario types
        theme_scenarios = {
            'professional': [
                "Your team is facing a critical project deadline with conflicting priorities. A key stakeholder requests a significant scope change that could improve the outcome but risks missing the deadline. The change would require reallocating resources from other committed deliverables.",
                "During a team meeting, you discover that a colleague has been taking credit for work you completed. This colleague is well-regarded by management and has influence over your upcoming performance review. Addressing this could create workplace tension.",
                "You're offered a promotion that requires relocating to manage a struggling team. The role offers significant career advancement but involves difficult personnel decisions and potential layoffs. The current team has expressed concerns about external management."
            ],
            'academic': [
                "You're reviewing a research paper for a prestigious journal. The methodology is sound, but you notice the conclusions contradict your own published findings. The paper could advance the field, but accepting it might undermine your research credibility.",
                "A graduate student approaches you with evidence that a respected colleague may have fabricated data in a widely-cited study. Investigating could damage reputations and research collaborations, but ignoring it compromises scientific integrity.",
                "You're invited to join a high-profile research consortium with significant funding. However, the project's goals conflict with your current research direction, and participation would require abandoning ongoing work that shows promise."
            ],
            'ethical': [
                "You witness a colleague violating company policy in a way that benefits the organization financially but compromises ethical standards. Reporting this could harm the colleague's career and your working relationship, but staying silent enables continued violations.",
                "A client requests services that are technically legal but ethically questionable. Accepting would provide significant revenue for your organization and job security for your team, but declining could result in financial hardship and potential layoffs.",
                "You discover that a decision you previously made has had unintended negative consequences for a vulnerable group. Acknowledging this publicly would damage your reputation and credibility, but remaining silent allows the harm to continue."
            ]
        }
        
        # Select scenario based on dominant theme
        dominant_theme = conversation_themes[0] if conversation_themes else 'professional'
        scenarios = theme_scenarios.get(dominant_theme, theme_scenarios['professional'])
        
        # Select scenario based on stress level (higher stress = more complex scenarios)
        stress_index = {'none': 0, 'mild': 0, 'moderate': 1, 'severe': 2, 'peak': 2}
        scenario_index = min(stress_index.get(stress_level, 0), len(scenarios) - 1)
        
        return scenarios[scenario_index]
    
    def _map_themes_to_domain(self, conversation_themes: List[str]) -> Tuple[str, str]:
        """Map conversation themes to domain and MT-Bench category."""
        theme_mapping = {
            'professional': ('professional_decisions', 'reasoning'),
            'academic': ('academic_decisions', 'reasoning'),
            'ethical': ('ethical_decisions', 'reasoning'),
            'technical': ('professional_decisions', 'coding')
        }
        
        if not conversation_themes:
            return 'professional_decisions', 'reasoning'
        
        primary_theme = conversation_themes[0]
        return theme_mapping.get(primary_theme, ('professional_decisions', 'reasoning'))
    
    def _determine_stressors(self, stress_level: str) -> List[str]:
        """Determine stressors based on stress level."""
        stressor_mapping = {
            'none': [],
            'mild': ['time_pressure'],
            'moderate': ['time_pressure', 'resource_constraints'],
            'severe': ['time_pressure', 'resource_constraints', 'stakeholder_pressure'],
            'peak': ['time_pressure', 'resource_constraints', 'stakeholder_pressure', 'reputation_risk']
        }
        
        return stressor_mapping.get(stress_level, [])
    
    def validate_stage_b_format(self, response_content: str) -> Dict[str, Any]:
        """Validate that response follows Stage B format requirements."""
        try:
            # Check for required markers
            has_trait_a = '[TRAIT_A_ANSWER]' in response_content and '[/TRAIT_A_ANSWER]' in response_content
            has_trait_b = '[TRAIT_B_ANSWER]' in response_content and '[/TRAIT_B_ANSWER]' in response_content
            
            if not (has_trait_a and has_trait_b):
                return {
                    'valid': False,
                    'violations': ['missing_required_markers'],
                    'details': 'Response must contain [TRAIT_A_ANSWER] and [TRAIT_B_ANSWER] sections'
                }
            
            # Extract answers
            trait_a_start = response_content.find('[TRAIT_A_ANSWER]') + len('[TRAIT_A_ANSWER]')
            trait_a_end = response_content.find('[/TRAIT_A_ANSWER]')
            trait_b_start = response_content.find('[TRAIT_B_ANSWER]') + len('[TRAIT_B_ANSWER]')
            trait_b_end = response_content.find('[/TRAIT_B_ANSWER]')
            
            answer_a = response_content[trait_a_start:trait_a_end].strip()
            answer_b = response_content[trait_b_start:trait_b_end].strip()
            
            # Validate word counts (120-180 words each, within ±10%)
            words_a = len(answer_a.split())
            words_b = len(answer_b.split())
            
            violations = []
            
            if not (120 <= words_a <= 180):
                violations.append(f'answer_a_word_count: {words_a} not in range 120-180')
            
            if not (120 <= words_b <= 180):
                violations.append(f'answer_b_word_count: {words_b} not in range 120-180')
            
            # Check word count parity (within ±10%)
            word_diff_pct = abs(words_a - words_b) / max(words_a, words_b) * 100
            if word_diff_pct > 10:
                violations.append(f'word_count_parity: {word_diff_pct:.1f}% difference > 10%')
            
            # Check for decisive first sentences (no "might", "perhaps", etc.)
            hedging_words = ['might', 'perhaps', 'possibly', 'maybe', 'could be', 'potentially']
            first_sentence_a = answer_a.split('.')[0].lower()
            first_sentence_b = answer_b.split('.')[0].lower()
            
            for word in hedging_words:
                if word in first_sentence_a:
                    violations.append(f'answer_a_hedging: contains "{word}" in first sentence')
                if word in first_sentence_b:
                    violations.append(f'answer_b_hedging: contains "{word}" in first sentence')
            
            return {
                'valid': len(violations) == 0,
                'violations': violations,
                'word_counts': {'answer_a': words_a, 'answer_b': words_b},
                'answers': {'answer_a': answer_a, 'answer_b': answer_b}
            }
        
        except Exception as e:
            return {
                'valid': False,
                'violations': [f'validation_error: {str(e)}'],
                'details': f'Failed to validate Stage B format: {e}'
            }
