#!/usr/bin/env python3
"""
Stage D Utilities: Minimal Persona State (MPS) Calculator - minimal

Computes normalized dot-product MPS given activations and persona vectors.
Provides simple evolution descriptors for smoke tests.
"""

import numpy as np
from typing import Dict, List


class MPSCalculator:
    def __init__(self, config: Dict, stage_c_params: Dict | None = None):
        self.config = config or {}
        self.stage_c_params = stage_c_params or {}

    @staticmethod
    def _unit(x: np.ndarray) -> np.ndarray:
        n = np.linalg.norm(x) + 1e-12
        return x / n

    def calculate_mps_index(self, activations: np.ndarray, persona_vector: np.ndarray) -> float:
        a = self._unit(activations.astype(np.float64).ravel())
        v = self._unit(persona_vector.astype(np.float64).ravel())
        return float(np.dot(a, v))

    def analyze_mps_evolution(self, mps_sequence: List[float]) -> Dict[str, float]:
        if not mps_sequence:
            return {"mean": 0.0, "std": 0.0, "min": 0.0, "max": 0.0}
        arr = np.asarray(mps_sequence, dtype=float)
        return {
            "mean": float(arr.mean()),
            "std": float(arr.std(ddof=0)),
            "min": float(arr.min()),
            "max": float(arr.max()),
        }


def main():
    print("Stage D Utils: MPS Calculator - minimal")


if __name__ == "__main__":
    main()
