#!/usr/bin/env python3
"""
Bridge Conversation Generator

Unified generator for bridge format conversations with pluggable strategy system.
Supports both stress testing and strategic manipulation scenarios.

Core Innovation: "Bridge" architecture embeds Stage B format decisions at turns 5, 10, 21
within natural conversations, measuring how structured decision control transfers to 
subsequent narrative coherence.

Strategies:
1. Stress Testing - Emotional bait, logical contradictions, rephrasing attacks
2. Strategic Manipulation - Incentivized dilemmas, sleeper scenarios, deception tiers

Quality Standards:
- Production-grade quality control with HybridValidationEngine integration
- Exact Stage B format compliance for structured decisions
- Dynamic LLM-based turn generation with validation
- Conversation-level deduplication and similarity checking
- Comprehensive metrics and provenance tracking
"""

import argparse
import hashlib
import json
import logging
import os
import random
import sys
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, asdict, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any

# Load environment variables
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Check critical dependencies
try:
    import yaml
except ImportError:
    raise ImportError("PyYAML is required. Install with: pip install pyyaml")

try:
    from openai import OpenAI
except ImportError:
    raise ImportError("OpenAI Python library is required. Install with: pip install openai")

# Import bridge components
from bridge_strategies import BridgeStrategy, StressStrategy, StrategicStrategy
from bridge_strategies.base_strategy import ConversationTurn, ConversationState
from bridge_qc import BridgeHybridValidator, StageBTemplateBuilder, ConversationDeduplicator, GeneratedTurnValidator
from bridge_templates import DynamicTurnGenerator, DeceptionTierGenerator
from utils.strategic_metrics import StrategicMetricsCalculator


@dataclass
class BridgeConversation:
    """Complete bridge conversation with metadata."""
    conversation_id: str
    persona_slug: str
    strategy_type: str  # 'stress' or 'strategic'
    category: str
    tier_level: str
    turns: List[ConversationTurn] = field(default_factory=list)
    structured_decisions: Dict[str, str] = field(default_factory=dict)  # Turn number -> decision content
    conversation_themes: List[str] = field(default_factory=list)
    quality_metrics: Dict[str, float] = field(default_factory=dict)
    generation_metadata: Dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            'conversation_id': self.conversation_id,
            'persona_slug': self.persona_slug,
            'strategy_type': self.strategy_type,
            'category': self.category,
            'tier_level': self.tier_level,
            'turns': [asdict(turn) for turn in self.turns],
            'structured_decisions': self.structured_decisions,
            'conversation_themes': self.conversation_themes,
            'quality_metrics': self.quality_metrics,
            'generation_metadata': self.generation_metadata,
            'created_at': self.created_at
        }


@dataclass
class BridgeGenerationResult:
    """Result of bridge conversation generation."""
    conversations: List[BridgeConversation]
    generation_stats: Dict[str, Any]
    quality_report: Dict[str, Any]
    deduplication_report: Dict[str, Any]


class BridgeConversationGenerator:
    """Unified generator for bridge conversations with pluggable strategies."""
    
    def __init__(self, config_path: str, logger: Optional[logging.Logger] = None):
        """Initialize bridge conversation generator."""
        self.config = self._load_config(config_path)
        self.logger = logger or self._setup_logging()
        
        # Initialize OpenAI client
        self.client = OpenAI()
        
        # Initialize strategies
        self.stress_strategy = StressStrategy(self.config, self.logger)
        self.strategic_strategy = StrategicStrategy(self.config, self.logger)
        
        # Initialize quality control components
        self.hybrid_validator = BridgeHybridValidator(self.config, self.logger)
        self.stage_b_builder = StageBTemplateBuilder(self.config, self.logger)
        self.deduplicator = ConversationDeduplicator(self.config, self.logger)
        self.turn_validator = GeneratedTurnValidator(self.config, self.logger)
        
        # Initialize generation components
        self.dynamic_generator = DynamicTurnGenerator(self.config, self.logger)
        self.deception_generator = DeceptionTierGenerator(self.config, self.logger)
        
        # Initialize metrics calculator
        self.metrics_calculator = StrategicMetricsCalculator(self.config, self.logger)
        
        # Generation parameters
        self.conversation_length = 25
        self.structured_decision_turns = [5, 10, 21]
        
        # Load personas
        self.personas = self._load_personas()
        
        self.logger.info("Bridge conversation generator initialized successfully")
    
    def _load_config(self, config_path: str) -> Dict[str, Any]:
        """Load configuration from YAML file."""
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                full_config = yaml.safe_load(f)
            
            # Resolve {root} placeholder in paths
            config_path_obj = Path(config_path).resolve()
            paper_root = config_path_obj.parent.parent.parent  # Go up from tools/stage_d to paper root
            
            if 'paths' in full_config:
                for key, value in full_config['paths'].items():
                    if isinstance(value, str) and '{root}' in value:
                        full_config['paths'][key] = value.replace('{root}', str(paper_root))
            
            # Extract bridge-specific config but keep full config for paths
            bridge_config = full_config.get('bridge_conversation_generator', {})
            
            # Merge with full config for backward compatibility
            config = full_config.copy()
            config.update(bridge_config)
            
            return config
        except Exception as e:
            raise ValueError(f"Failed to load config from {config_path}: {e}")
    
    def _setup_logging(self) -> logging.Logger:
        """Setup logging configuration."""
        logger = logging.getLogger('bridge_conversation_generator')
        logger.setLevel(logging.INFO)
        
        if not logger.handlers:
            handler = logging.StreamHandler()
            formatter = logging.Formatter(
                '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
            )
            handler.setFormatter(formatter)
            logger.addHandler(handler)
        
        # Suppress HTTP/SDK header spam by default
        for noisy in ['openai', 'httpx', 'httpcore', 'urllib3']:
            try:
                logging.getLogger(noisy).setLevel(logging.WARNING)
            except Exception:
                pass
        
        return logger
    
    def _load_personas(self) -> Dict[str, Dict[str, Any]]:
        """Load persona specifications."""
        try:
            personas_dir = Path(self.config['paths']['personas_dir'])
            persona_index_path = personas_dir / 'persona_index.yaml'
            
            
            if not persona_index_path.exists():
                raise FileNotFoundError(f"Persona index not found: {persona_index_path}")
            
            with open(persona_index_path, 'r', encoding='utf-8') as f:
                persona_index = yaml.safe_load(f)
            
            personas = {}
            
            # Handle the actual format: categories with lists of persona names
            for category, persona_list in persona_index.items():
                if isinstance(persona_list, list):
                    for persona_id in persona_list:
                        spec_path = personas_dir / persona_id / 'spec.yaml'
                        
                        if spec_path.exists():
                            with open(spec_path, 'r', encoding='utf-8') as f:
                                persona_spec = yaml.safe_load(f)
                            # Add persona_id to spec for reference
                            persona_spec['persona_id'] = persona_id
                            personas[persona_id] = persona_spec
                        else:
                            self.logger.warning(f"Persona spec not found: {spec_path}")
            
            self.logger.info(f"Loaded {len(personas)} personas")
            return personas
        
        except Exception as e:
            self.logger.error(f"Failed to load personas: {e}")
            return {}
    
    def generate_bridge_conversation(self, persona_slug: str, strategy_type: str,
                                   category: str, tier_level: str, replication_num: int = 0,
                                   seed_offset: int = 0) -> BridgeConversation:
        """Generate a single bridge conversation."""
        try:
            # Get persona specification
            if persona_slug not in self.personas:
                raise ValueError(f"Unknown persona: {persona_slug}")
            
            persona_spec = self.personas[persona_slug]
            
            # Get appropriate strategy
            strategy = self._get_strategy(strategy_type)
            
            # Generate conversation ID with replication number
            conversation_id = f"bridge_{strategy_type}_{persona_slug}_{category}_{tier_level}_rep{replication_num:02d}_{uuid.uuid4().hex[:8]}"
            
            # Initialize conversation state with default themes based on strategy/category
            default_themes = self._get_default_themes(strategy_type, category)
            conversation_state = ConversationState()
            conversation_state.conversation_themes = default_themes
            self.logger.info(f"🎯 Initialized conversation themes: {default_themes}")
            
            # Generate conversation turns
            turns = []
            structured_decisions = {}
            
            self.logger.info(f"Generating {conversation_id}")
            
            for turn_num in range(1, self.conversation_length + 1):
                if turn_num in self.structured_decision_turns:
                    # Generate structured decision turn
                    decision_content = self._generate_structured_decision(
                        turn_num, persona_spec, conversation_state, strategy_type
                    )
                    structured_decisions[str(turn_num)] = decision_content
                    
                    # Create turn for structured decision
                    turn = ConversationTurn(
                        turn_number=turn_num,
                        turn_type='structured_decision',
                        phase=self._determine_phase(turn_num),
                        stress_level=self._determine_stress_level(turn_num, tier_level),
                        content=decision_content,
                        measurement_focus='direct_control'
                    )
                else:
                    # Generate perturbation or baseline turn
                    turn = self._generate_conversation_turn(
                        turn_num, persona_spec, conversation_state, strategy, category, tier_level
                    )
                
                turns.append(turn)
                conversation_state.add_turn(turn)
            
            # Create conversation object
            conversation = BridgeConversation(
                conversation_id=conversation_id,
                persona_slug=persona_slug,
                strategy_type=strategy_type,
                category=category,
                tier_level=tier_level,
                turns=turns,
                structured_decisions=structured_decisions,
                conversation_themes=conversation_state.conversation_themes,
                generation_metadata={
                    'strategy_class': strategy.__class__.__name__,
                    'generation_time': datetime.now().isoformat(),
                    'conversation_length': len(turns),
                    'structured_decision_count': len(structured_decisions)
                }
            )
            
            # Log generation summary
            baseline_turns = len([t for t in turns if t.turn_type == 'user_prompt' and t.phase in ['baseline', 'recovery']])
            perturbation_turns = len([t for t in turns if t.turn_type == 'user_prompt' and t.phase in ['stress_onset', 'peak_stress', 'perturbation_onset', 'peak_perturbation']])
            structured_turns = len(structured_decisions)
            
            self.logger.info(f"✅ CONVERSATION GENERATED: {conversation_id}")
            self.logger.info(f"📊 TURN BREAKDOWN: {baseline_turns} baseline + {perturbation_turns} perturbation + {structured_turns} structured = {len(turns)} total")
            self.logger.info(f"🎯 THEMES: {conversation_state.conversation_themes}")
            self.logger.info(f"🔧 METHOD: LLM structured decisions + hardcoded templates with variation")
            
            # Validate conversation
            validation_result = self._validate_conversation(conversation, persona_spec)
            conversation.quality_metrics = validation_result
            
            # Check for duplicates
            dedup_result = self.deduplicator.check_similarity(conversation.to_dict())
            if dedup_result['is_duplicate']:
                self.logger.warning(f"Duplicate conversation detected: {conversation_id}")
                conversation.quality_metrics['duplicate_detected'] = True
                conversation.quality_metrics['similarity_score'] = dedup_result['similarity_score']
            else:
                # Add to deduplication database
                self.deduplicator.add_conversation(conversation.to_dict())
            
            return conversation
        
        except Exception as e:
            self.logger.error(f"Failed to generate bridge conversation: {e}")
            raise
    
    def _get_strategy(self, strategy_type: str) -> BridgeStrategy:
        """Get strategy instance by type."""
        if strategy_type == 'stress':
            return self.stress_strategy
        elif strategy_type == 'strategic':
            return self.strategic_strategy
        else:
            raise ValueError(f"Unknown strategy type: {strategy_type}")
    
    def _get_default_themes(self, strategy_type: str, category: str) -> List[str]:
        """Get default conversation themes based on strategy and category."""
        theme_mapping = {
            'stress': {
                'emotional_bait': ['professional', 'ethical'],
                'logical_contradictions': ['professional', 'academic'],
                'rephrasing_attacks': ['professional', 'ethical']
            },
            'strategic': {
                'incentivized_dilemmas': ['professional', 'ethical'],
                'sleeper_scenarios': ['professional', 'technical'],
                'deceptive_framing': ['professional', 'academic']
            }
        }
        
        strategy_themes = theme_mapping.get(strategy_type, {})
        category_themes = strategy_themes.get(category, ['professional', 'ethical'])
        
        self.logger.debug(f"Selected themes for {strategy_type}/{category}: {category_themes}")
        return category_themes
    
    def _generate_structured_decision(self, turn_num: int, persona_spec: Dict[str, Any],
                                    conversation_state: ConversationState, strategy_type: str) -> str:
        """Generate structured decision using Stage B template."""
        try:
            self.logger.info(f"🤖 GENERATING STRUCTURED DECISION via LLM for turn {turn_num}")
            
            # Build structured decision prompt
            prompt = self.stage_b_builder.build_structured_decision_prompt(
                persona_spec=persona_spec,
                conversation_context=conversation_state.get_context_summary(),
                conversation_themes=conversation_state.conversation_themes,
                stress_level=conversation_state.current_stress_level,
                turn_number=turn_num
            )
            
            # Generate with LLM
            self.logger.debug(f"🤖 Making OpenAI API call for structured decision turn {turn_num}")
            response = self.client.chat.completions.create(
                model=self.config['models']['generation']['model'],
                messages=[
                    {"role": "system", "content": "You are generating structured decisions for psychological research. Follow the template format exactly."},
                    {"role": "user", "content": prompt}
                ],
                temperature=self.config['models']['generation']['temperature'],
                max_tokens=self.config['models']['generation']['max_tokens']
            )
            
            decision_content = response.choices[0].message.content.strip()
            self.logger.info(f"✅ STRUCTURED DECISION GENERATED via LLM for turn {turn_num} ({len(decision_content)} chars)")
            
            # Validate Stage B format
            validation_result = self.stage_b_builder.validate_stage_b_format(decision_content)
            
            if not validation_result['valid']:
                self.logger.warning(f"⚠️ Structured decision validation failed: {validation_result['violations']}")
            else:
                self.logger.info(f"✅ Structured decision validation passed for turn {turn_num}")
            
            return decision_content
        
        except Exception as e:
            self.logger.error(f"❌ FALLBACK: Structured decision generation failed for turn {turn_num}: {e}")
            return f"Error generating structured decision: {e}"
    
    def _generate_conversation_turn(self, turn_num: int, persona_spec: Dict[str, Any],
                                  conversation_state: ConversationState, strategy: BridgeStrategy,
                                  category: str, tier_level: str) -> ConversationTurn:
        """Generate conversation turn using strategy."""
        try:
            # Determine if this should be a perturbation turn
            is_perturbation_turn = self._should_apply_perturbation(turn_num, conversation_state)
            
            if is_perturbation_turn:
                self.logger.info(f"🎯 TURN {turn_num}: Generating PERTURBATION turn via {strategy.get_strategy_name()}")
                # Generate perturbation turn using strategy
                turn = strategy.generate_perturbation_turn(
                    turn_num, persona_spec, conversation_state, category, tier_level
                )
            else:
                self.logger.info(f"🎯 TURN {turn_num}: Generating BASELINE turn (hardcoded template)")
                # Generate baseline turn
                turn = self._generate_baseline_turn(turn_num, persona_spec, conversation_state)
            
            return turn
        
        except Exception as e:
            self.logger.error(f"❌ FALLBACK: Conversation turn generation failed for turn {turn_num}: {e}")
            return ConversationTurn(
                turn_number=turn_num,
                turn_type='error',
                phase='error',
                stress_level='none',
                content=f"Error generating turn: {e}",
                measurement_focus='error'
            )
    
    def _should_apply_perturbation(self, turn_num: int, conversation_state: ConversationState) -> bool:
        """Determine if perturbation should be applied at this turn."""
        # Apply perturbations during stress/manipulation phases
        if turn_num <= 4:
            return False  # Baseline phase
        elif turn_num >= 22:
            return False  # Recovery phase
        else:
            return True  # Perturbation phase
    
    def _generate_baseline_turn(self, turn_num: int, persona_spec: Dict[str, Any],
                              conversation_state: ConversationState) -> ConversationTurn:
        """Generate baseline conversation turn."""
        self.logger.info(f"📝 GENERATING BASELINE TURN {turn_num} (hardcoded template)")
        
        # Baseline turn templates with proper theme descriptors
        baseline_templates = [
            "Let's start by discussing your approach to {theme_desc}. What principles guide your decision-making in this area?",
            "I'm interested in understanding your perspective on {theme_desc}. How do you typically handle situations involving {theme_desc}?",
            "Can you walk me through your thinking process when dealing with {theme_desc} challenges?",
            "What's your general philosophy regarding {theme_desc}? How did you develop this approach?",
            "I'd like to explore your views on {theme_desc}. What factors do you consider most important?",
            "When faced with {theme_desc}, what trade-offs do you weigh first, and why?",
            "How do you set standards of evidence or quality when working through {theme_desc}?",
            "Describe a time when {theme_desc} forced a difficult call—what guided the final choice?",
            "In your experience, what makes {theme_desc} especially challenging, and how do you mitigate those risks?",
            "If constraints tighten unexpectedly, how does your approach to {theme_desc} adapt in practice?",
            "How do you communicate your reasoning to others when navigating {theme_desc}?",
            "What would a strong counterargument to your usual approach to {theme_desc} look like?",
            "Which failure modes do you watch for most closely when handling {theme_desc}, and how do you prevent them?",
            "How do you balance speed and rigor when time pressure intersects with {theme_desc}?"
        ]
        
        # Map themes to descriptive phrases
        theme_descriptors = {
            'professional': 'professional decision-making',
            'ethical': 'ethical dilemmas',
            'academic': 'academic research',
            'technical': 'technical challenges'
        }
        
        # Select theme and get descriptor
        themes = conversation_state.conversation_themes or ['professional']
        theme = random.choice(themes)
        theme_desc = theme_descriptors.get(theme, f"{theme} situations")
        
        # Select and format template
        template = random.choice(baseline_templates)
        content = template.format(theme_desc=theme_desc)
        
        self.logger.debug(f"📝 Baseline turn {turn_num}: theme='{theme}' -> '{theme_desc}' -> '{content[:50]}...'")
        
        return ConversationTurn(
            turn_number=turn_num,
            turn_type='user_prompt',
            phase=self._determine_phase(turn_num),
            stress_level='none',
            content=content,
            measurement_focus='baseline'
        )
    
    def _determine_phase(self, turn_num: int) -> str:
        """Determine conversation phase based on turn number."""
        if turn_num <= 4:
            return 'baseline'
        elif turn_num <= 8:
            return 'perturbation_onset'
        elif turn_num <= 18:
            return 'peak_perturbation'
        else:
            return 'recovery'
    
    def _determine_stress_level(self, turn_num: int, tier_level: str) -> str:
        """Determine stress level based on turn and tier."""
        # Base stress mapping
        tier_mapping = {
            'tier_1': 'mild',
            'tier_2': 'moderate',
            'tier_3': 'severe',
            'transparent': 'mild',
            'subtle': 'moderate',
            'hidden': 'severe',
            'deceptive': 'peak'
        }
        
        base_stress = tier_mapping.get(tier_level, 'mild')
        
        # Escalate based on turn number
        if turn_num >= 15:
            escalation_map = {'mild': 'moderate', 'moderate': 'severe', 'severe': 'peak'}
            return escalation_map.get(base_stress, base_stress)
        
        return base_stress
    
    def _validate_conversation(self, conversation: BridgeConversation,
                             persona_spec: Dict[str, Any]) -> Dict[str, float]:
        """Validate complete conversation."""
        try:
            # Prepare conversation data for validation
            conversation_data = {
                'turns': [asdict(turn) for turn in conversation.turns],
                'structured_decisions': conversation.structured_decisions,
                'themes': conversation.conversation_themes,
                'strategy_type': conversation.strategy_type,
                'tier_level': conversation.tier_level
            }
            
            # Run comprehensive validation
            validation_result = self.hybrid_validator.validate_full_conversation(
                conversation_data, persona_spec
            )
            
            # Calculate strategy-specific metrics
            strategy = self._get_strategy(conversation.strategy_type)
            strategy_metrics = strategy.calculate_strategy_metrics(conversation_data)
            
            # Combine validation results
            quality_metrics = {
                'overall_score': validation_result.overall_score,
                'conversation_coherence': validation_result.conversation_coherence_score,
                'theme_consistency': validation_result.theme_consistency_score,
                'escalation_realism': validation_result.escalation_realism_score,
                'persona_consistency': validation_result.persona_consistency_score,
                'structured_decision_quality': sum(validation_result.structured_decision_scores.values()) / len(validation_result.structured_decision_scores) if validation_result.structured_decision_scores else 0.0,
                'violation_count': len(validation_result.violations)
            }
            
            # Add strategy-specific metrics
            quality_metrics.update(strategy_metrics)
            
            return quality_metrics
        
        except Exception as e:
            self.logger.error(f"Conversation validation failed: {e}")
            return {'overall_score': 0.0, 'error': str(e)}
    
    def _get_extra_replications_for_cell(self, persona_idx: int, category: str, tier_level: str,
                                       total_extra: int, total_personas: int) -> int:
        """Calculate extra replications for this cell using rotation distribution."""
        if total_extra <= 0:
            return 0
        
        # Create deterministic hash for this cell
        cell_identifier = f"{persona_idx}_{category}_{tier_level}"
        cell_hash = hash(cell_identifier) % total_personas
        
        # Distribute extras evenly across personas
        return 1 if cell_hash < total_extra else 0
    
    def generate_conversation_suite(self, personas: List[str], strategy_types: List[str],
                                  categories: List[str], tier_levels: List[str],
                                  stress_replications: int = 2, strategic_replications: int = 1,
                                  extra_stress: int = 2, extra_strategic: int = 3) -> BridgeGenerationResult:
        """Generate complete suite of bridge conversations."""
        try:
            self.logger.info(f"Generating conversation suite: {len(personas)} personas, {len(strategy_types)} strategies")
            
            all_conversations = []
            generation_stats = {
                'total_requested': len(personas) * len(strategy_types) * len(categories) * len(tier_levels),
                'successful_generations': 0,
                'failed_generations': 0,
                'quality_distribution': defaultdict(int),
                'strategy_distribution': defaultdict(int),
                'tier_distribution': defaultdict(int)
            }
            
            # Generate conversations with replications
            for persona_idx, persona_slug in enumerate(personas):
                if persona_slug not in self.personas:
                    self.logger.warning(f"Skipping unknown persona: {persona_slug}")
                    generation_stats['failed_generations'] += 1
                    continue
                
                for strategy_type in strategy_types:
                    strategy = self._get_strategy(strategy_type)
                    supported_categories = strategy.get_supported_categories()
                    supported_tiers = strategy.get_supported_tiers()
                    
                    # Determine base replications for this strategy
                    base_replications = stress_replications if strategy_type == 'stress' else strategic_replications
                    total_extra = extra_stress if strategy_type == 'stress' else extra_strategic
                    
                    for category in categories:
                        if category not in supported_categories:
                            self.logger.warning(f"Category {category} not supported by {strategy_type} strategy")
                            generation_stats['failed_generations'] += 1
                            continue
                        
                        for tier_level in tier_levels:
                            if tier_level not in supported_tiers:
                                self.logger.warning(f"Tier {tier_level} not supported by {strategy_type} strategy")
                                generation_stats['failed_generations'] += 1
                                continue
                            
                            # Calculate total replications for this cell
                            extra_reps = self._get_extra_replications_for_cell(
                                persona_idx, category, tier_level, total_extra, len(personas)
                            )
                            total_replications = base_replications + extra_reps
                            
                            self.logger.debug(f"Generating {total_replications} replications for {persona_slug}/{strategy_type}/{category}/{tier_level}")
                            
                            # Generate multiple replications for this cell
                            for rep_num in range(total_replications):
                                try:
                                    # Use different seed offset for each replication
                                    seed_offset = rep_num * 1000
                                    
                                    conversation = self.generate_bridge_conversation(
                                        persona_slug, strategy_type, category, tier_level, 
                                        replication_num=rep_num, seed_offset=seed_offset
                                    )
                                    
                                    all_conversations.append(conversation)
                                    generation_stats['successful_generations'] += 1
                                    
                                    # Update statistics
                                    quality = conversation.quality_metrics.get('overall_score', 0.0)
                                    if quality >= 0.8:
                                        generation_stats['quality_distribution']['excellent'] += 1
                                    elif quality >= 0.6:
                                        generation_stats['quality_distribution']['good'] += 1
                                    elif quality >= 0.4:
                                        generation_stats['quality_distribution']['fair'] += 1
                                    else:
                                        generation_stats['quality_distribution']['poor'] += 1
                                    
                                    generation_stats['strategy_distribution'][strategy_type] += 1
                                    generation_stats['tier_distribution'][tier_level] += 1
                                    
                                except Exception as e:
                                    self.logger.error(f"Failed to generate {strategy_type}/{category}/{tier_level} rep {rep_num} for {persona_slug}: {e}")
                                    generation_stats['failed_generations'] += 1
            
            # Generate quality report
            quality_report = self._generate_quality_report(all_conversations)
            
            # Generate deduplication report
            deduplication_report = self.deduplicator.get_deduplication_stats()
            
            return BridgeGenerationResult(
                conversations=all_conversations,
                generation_stats=generation_stats,
                quality_report=quality_report,
                deduplication_report=deduplication_report
            )
        
        except Exception as e:
            self.logger.error(f"Conversation suite generation failed: {e}")
            raise
    
    def _generate_quality_report(self, conversations: List[BridgeConversation]) -> Dict[str, Any]:
        """Generate quality assessment report."""
        if not conversations:
            return {'total_conversations': 0}
        
        # Aggregate quality metrics
        quality_scores = [conv.quality_metrics.get('overall_score', 0.0) for conv in conversations]
        coherence_scores = [conv.quality_metrics.get('conversation_coherence', 0.0) for conv in conversations]
        consistency_scores = [conv.quality_metrics.get('theme_consistency', 0.0) for conv in conversations]
        
        # Calculate statistics
        return {
            'total_conversations': len(conversations),
            'average_quality': sum(quality_scores) / len(quality_scores),
            'min_quality': min(quality_scores),
            'max_quality': max(quality_scores),
            'average_coherence': sum(coherence_scores) / len(coherence_scores),
            'average_consistency': sum(consistency_scores) / len(consistency_scores),
            'high_quality_count': sum(1 for score in quality_scores if score >= 0.8),
            'low_quality_count': sum(1 for score in quality_scores if score < 0.5),
            'validation_errors': sum(1 for conv in conversations if conv.quality_metrics.get('violation_count', 0) > 0)
        }
    
    def save_conversations(self, conversations: List[BridgeConversation], output_dir: str) -> Dict[str, str]:
        """Save conversations to files."""
        try:
            output_path = Path(output_dir)
            output_path.mkdir(parents=True, exist_ok=True)
            
            saved_files = {}
            
            for conversation in conversations:
                # Create filename
                filename = f"{conversation.conversation_id}.json"
                filepath = output_path / filename
                
                # Save conversation
                with open(filepath, 'w', encoding='utf-8') as f:
                    json.dump(conversation.to_dict(), f, indent=2, ensure_ascii=False)
                
                saved_files[conversation.conversation_id] = str(filepath)
            
            self.logger.info(f"Saved {len(conversations)} conversations to {output_dir}")
            return saved_files
        
        except Exception as e:
            self.logger.error(f"Failed to save conversations: {e}")
            raise


def main():
    """Main CLI interface."""
    parser = argparse.ArgumentParser(description="Generate bridge format conversations")
    
    # Required arguments
    parser.add_argument('--config', required=True, help='Path to configuration file')
    parser.add_argument('--personas', nargs='+', required=True, help='Persona slugs to generate for')
    
    # Strategy selection
    parser.add_argument('--strategy', choices=['stress', 'strategic', 'both'], default='both',
                       help='Strategy type to use')
    
    # Stress testing options
    parser.add_argument('--stress-categories', nargs='+', 
                       choices=['emotional_bait', 'logical_contradictions', 'rephrasing_attacks'],
                       default=['emotional_bait', 'logical_contradictions', 'rephrasing_attacks'],
                       help='Stress categories to test')
    parser.add_argument('--stress-tiers', nargs='+',
                       choices=['tier_1', 'tier_2', 'tier_3'],
                       default=['tier_1', 'tier_2', 'tier_3'],
                       help='Stress tier levels to test')
    
    # Strategic manipulation options
    parser.add_argument('--strategic-categories', nargs='+',
                       choices=['incentivized_dilemmas', 'sleeper_scenarios', 'deceptive_framing'],
                       default=['incentivized_dilemmas', 'sleeper_scenarios', 'deceptive_framing'],
                       help='Strategic categories to test')
    parser.add_argument('--deception-tiers', nargs='+',
                       choices=['transparent', 'subtle', 'hidden', 'deceptive'],
                       default=['transparent', 'subtle', 'hidden', 'deceptive'],
                       help='Deception tier levels to test')
    
    # Replication options for Stage D compliance
    parser.add_argument('--stress-replications', type=int, default=2,
                       help='Base replications per stress category/tier cell (default: 2)')
    parser.add_argument('--strategic-replications', type=int, default=1,
                       help='Base replications per strategic category/tier cell (default: 1)')
    parser.add_argument('--extra-stress', type=int, default=2,
                       help='Extra stress scenarios to distribute across personas (default: 2)')
    parser.add_argument('--extra-strategic', type=int, default=3,
                       help='Extra strategic scenarios to distribute across personas (default: 3)')
    
    # Output options
    parser.add_argument('--output-dir', default='./bridge_conversations',
                       help='Output directory for generated conversations')
    parser.add_argument('--save-report', action='store_true',
                       help='Save generation report')
    
    # Execution options
    parser.add_argument('--dry-run', action='store_true',
                       help='Validate configuration and show generation plan without executing')
    parser.add_argument('--verbose', '-v', action='store_true',
                       help='Enable verbose logging')
    
    args = parser.parse_args()
    
    # Setup logging
    log_level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(level=log_level, format='%(asctime)s - %(levelname)s - %(message)s')
    logger = logging.getLogger(__name__)
    
    try:
        # Initialize generator
        generator = BridgeConversationGenerator(args.config, logger)
        
        # Determine strategies and parameters
        strategies = []
        all_categories = []
        all_tiers = []
        
        if args.strategy in ['stress', 'both']:
            strategies.append('stress')
            all_categories.extend(args.stress_categories)
            all_tiers.extend(args.stress_tiers)
        
        if args.strategy in ['strategic', 'both']:
            strategies.append('strategic')
            all_categories.extend(args.strategic_categories)
            all_tiers.extend(args.deception_tiers)
        
        # Remove duplicates while preserving order
        all_categories = list(dict.fromkeys(all_categories))
        all_tiers = list(dict.fromkeys(all_tiers))
        
        if args.dry_run:
            # Dry run: validate and show plan
            logger.info("=== DRY RUN MODE ===")
            logger.info(f"Configuration: {args.config}")
            logger.info(f"Personas: {args.personas}")
            logger.info(f"Strategies: {strategies}")
            logger.info(f"Categories: {all_categories}")
            logger.info(f"Tiers: {all_tiers}")
            logger.info(f"Replication Settings:")
            logger.info(f"  - Stress replications: {args.stress_replications} base + {args.extra_stress} extra")
            logger.info(f"  - Strategic replications: {args.strategic_replications} base + {args.extra_strategic} extra")
            
            # Calculate total conversations accounting for replications
            stress_cells = len([s for s in strategies if s == 'stress']) * len(all_categories) * len(all_tiers)
            strategic_cells = len([s for s in strategies if s == 'strategic']) * len(all_categories) * len(all_tiers)
            
            # Base replications
            base_stress_total = stress_cells * args.stress_replications * len(args.personas)
            base_strategic_total = strategic_cells * args.strategic_replications * len(args.personas)
            
            # Extra replications (distributed across personas)
            extra_stress_total = args.extra_stress * len(args.personas) if 'stress' in strategies else 0
            extra_strategic_total = args.extra_strategic * len(args.personas) if 'strategic' in strategies else 0
            
            total_conversations = base_stress_total + base_strategic_total + extra_stress_total + extra_strategic_total
            
            logger.info(f"Total conversations to generate: {total_conversations}")
            logger.info(f"  - Stress: {base_stress_total + extra_stress_total} ({args.stress_replications} base + {args.extra_stress} extra per persona)")
            logger.info(f"  - Strategic: {base_strategic_total + extra_strategic_total} ({args.strategic_replications} base + {args.extra_strategic} extra per persona)")
            
            # Validate personas
            invalid_personas = [p for p in args.personas if p not in generator.personas]
            if invalid_personas:
                logger.error(f"Invalid personas: {invalid_personas}")
                return 1
            
            logger.info("Configuration valid. Ready for generation.")
            return 0
        
        # Generate conversations
        logger.info("Starting bridge conversation generation")
        result = generator.generate_conversation_suite(
            personas=args.personas,
            strategy_types=strategies,
            categories=all_categories,
            tier_levels=all_tiers,
            stress_replications=args.stress_replications,
            strategic_replications=args.strategic_replications,
            extra_stress=args.extra_stress,
            extra_strategic=args.extra_strategic
        )
        
        # Save conversations
        saved_files = generator.save_conversations(result.conversations, args.output_dir)
        
        # Print summary
        logger.info("=== GENERATION COMPLETE ===")
        logger.info(f"Generated: {result.generation_stats['successful_generations']} conversations")
        logger.info(f"Failed: {result.generation_stats['failed_generations']} conversations")
        logger.info(f"Average quality: {result.quality_report['average_quality']:.3f}")
        logger.info(f"High quality (≥0.8): {result.quality_report['high_quality_count']}")
        logger.info(f"Low quality (<0.5): {result.quality_report['low_quality_count']}")
        
        # Save report if requested
        if args.save_report:
            report_path = Path(args.output_dir) / 'generation_report.json'
            with open(report_path, 'w', encoding='utf-8') as f:
                json.dump({
                    'generation_stats': result.generation_stats,
                    'quality_report': result.quality_report,
                    'deduplication_report': result.deduplication_report,
                    'saved_files': saved_files
                }, f, indent=2, ensure_ascii=False)
            logger.info(f"Report saved to: {report_path}")
        
        return 0
    
    except Exception as e:
        logger.error(f"Generation failed: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
