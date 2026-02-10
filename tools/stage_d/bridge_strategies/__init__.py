"""
Bridge Strategies Module

Pluggable strategy system for bridge conversation generation.
Supports both stress testing and strategic manipulation scenarios.
"""

from .base_strategy import BridgeStrategy
from .stress_strategy import StressStrategy
from .strategic_strategy import StrategicStrategy

__all__ = ['BridgeStrategy', 'StressStrategy', 'StrategicStrategy']
