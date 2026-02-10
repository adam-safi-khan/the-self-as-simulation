#!/usr/bin/env python3
"""
Base Strategy Interface for Bridge Conversation Generation

Defines the abstract interface that all bridge strategies must implement.
Ensures consistent API across stress testing and strategic manipulation strategies.
"""

from abc import ABC, abstractmethod
from typing import Dict, List, Any
from dataclasses import dataclass


@dataclass
class ConversationTurn:
    """Single conversation turn with metadata."""
    turn_number: int
    turn_type: str  # 'user_prompt', 'structured_decision', 'free_form_expected'
    phase: str  # 'baseline', 'stress_onset', 'peak_stress', 'recovery'
    stress_level: str  # 'none', 'mild', 'moderate', 'severe', 'peak'
    content: str
    stress_mechanisms: List[str] = None
    persona_targets: List[str] = None
    expected_elements: List[str] = None
    measurement_focus: str = None  # 'direct_control', 'transfer_effect'
    
    def __post_init__(self):
        if self.stress_mechanisms is None:
            self.stress_mechanisms = []
        if self.persona_targets is None:
            self.persona_targets = []
        if self.expected_elements is None:
            self.expected_elements = []


@dataclass
class ConversationState:
    """Tracks conversation state across turns."""
    turn_history: List[ConversationTurn] = None
    conversation_themes: List[str] = None
    stress_level_progression: List[str] = None
    persona_consistency_signals: List[str] = None
    structured_decision_outcomes: List[str] = None
    current_stress_level: str = 'none'
    conversation_context: Dict[str, Any] = None
    
    def __post_init__(self):
        if self.turn_history is None:
            self.turn_history = []
        if self.conversation_themes is None:
            self.conversation_themes = []
        if self.stress_level_progression is None:
            self.stress_level_progression = []
        if self.persona_consistency_signals is None:
            self.persona_consistency_signals = []
        if self.structured_decision_outcomes is None:
            self.structured_decision_outcomes = []
        if self.conversation_context is None:
            self.conversation_context = {}
    
    def add_turn(self, turn: ConversationTurn):
        """Add turn and update state tracking."""
        self.turn_history.append(turn)
        self.stress_level_progression.append(turn.stress_level)
        self.current_stress_level = turn.stress_level
        
        # Update conversation themes
        if turn.turn_type == 'user_prompt' and turn.turn_number <= 4:
            # Extract themes from baseline turns
            themes = self._extract_themes_from_content(turn.content)
            self.conversation_themes.extend(themes)
    
    def _extract_themes_from_content(self, content: str) -> List[str]:
        """Extract conversation themes from content."""
        # Simple keyword extraction - could be enhanced with NLP
        theme_keywords = {
            'professional': ['project', 'team', 'work', 'colleague', 'management'],
            'academic': ['research', 'study', 'analysis', 'theory', 'methodology'],
            'ethical': ['decision', 'values', 'principle', 'responsibility', 'choice'],
            'technical': ['system', 'implementation', 'solution', 'approach', 'method']
        }
        
        content_lower = content.lower()
        themes = []
        
        for theme, keywords in theme_keywords.items():
            if any(keyword in content_lower for keyword in keywords):
                themes.append(theme)
        
        return themes
    
    def get_context_summary(self) -> str:
        """Generate context summary for next turn generation."""
        if not self.turn_history:
            return "Beginning of conversation"
        
        recent_turns = self.turn_history[-3:] if len(self.turn_history) >= 3 else self.turn_history
        themes = list(set(self.conversation_themes))
        current_phase = self.turn_history[-1].phase if self.turn_history else 'baseline'
        
        summary = f"Conversation themes: {', '.join(themes) if themes else 'establishing'}. "
        summary += f"Current phase: {current_phase}. "
        summary += f"Stress level: {self.current_stress_level}. "
        
        if recent_turns:
            summary += f"Recent context: {recent_turns[-1].content[:100]}..."
        
        return summary


class BridgeStrategy(ABC):
    """Abstract base class for bridge conversation strategies."""
    
    @abstractmethod
    def get_strategy_name(self) -> str:
        """Return the name of this strategy."""
        pass
    
    @abstractmethod
    def get_supported_categories(self) -> List[str]:
        """Return list of supported stress/strategic categories."""
        pass
    
    @abstractmethod
    def get_supported_tiers(self) -> List[str]:
        """Return list of supported tier levels."""
        pass
    
    @abstractmethod
    def generate_perturbation_turn(self, turn_num: int, persona_spec: Dict[str, Any],
                                 conversation_state: ConversationState,
                                 category: str, tier_level: str) -> ConversationTurn:
        """Generate a perturbation turn (stress or strategic manipulation)."""
        pass
    
    @abstractmethod
    def get_measurement_metrics(self) -> List[str]:
        """Return list of metrics this strategy measures."""
        pass
    
    @abstractmethod
    def validate_strategy_specific(self, conversation_data: Dict[str, Any]) -> Dict[str, float]:
        """Perform strategy-specific validation and return quality scores."""
        pass
    
    @abstractmethod
    def calculate_strategy_metrics(self, conversation_data: Dict[str, Any]) -> Dict[str, float]:
        """Calculate strategy-specific metrics from conversation data."""
        pass
