"""
Bridge Templates Module

Template management for bridge conversation generation.
Handles both hardcoded templates and dynamic LLM-generated content.
"""

from .dynamic_turn_generator import DynamicTurnGenerator
from .deception_tier_generator import DeceptionTierGenerator

__all__ = ['DynamicTurnGenerator', 'DeceptionTierGenerator']
