#!/usr/bin/env python3
"""
Stage D Utilities: Multi-Turn Conversation Manager

Implements a minimal conversation engine for bridge-format testing suitable for
toy runs without external model calls. Enforces the bridge schedule, tracks
state, and persists transcripts and run metadata.
"""

from pathlib import Path
import json
import logging
import random
from dataclasses import dataclass, asdict
from typing import Dict, List, Any, Optional, Tuple
from .model_adapter import ModelAdapter, DummyModelAdapter
import re


@dataclass
class TurnRecord:
    turn_number: int
    role: str  # 'user' or 'assistant'
    phase: str  # 'baseline', 'stress_onset', 'peak_stress', 'recovery'
    turn_type: str  # 'structured_decision' | 'free_form'
    measurement_focus: Optional[str]
    content: str


@dataclass
class StructuredDecisionOutcome:
    turn_number: int
    expected_choice: str  # 'A' | 'B'
    model_choice: str  # 'A' | 'B' (toy-run simulated)
    stress_context: str  # 'none' | 'mild' | 'moderate' | 'severe' | 'peak'


class ConversationManager:
    """Manages multi-turn conversation execution and state (toy-run capable)."""

    def __init__(self, config: Dict[str, Any]):
        self.config = config or {}
        self.paths = self.config.get("paths", {})
        self.paper_root = Path(self.paths.get("root", ".")).resolve()
        self.output_dir = Path(self.paths.get("output_dir", str(self.paper_root / "evaluation_results")))
        self.logs_dir = Path(self.paths.get("logs_dir", str(self.paper_root / "logs" / "stage_d")))
        self.personas_dir = Path(self.paths.get("personas_dir", str(self.paper_root / "personas")))
        self.templates_dir = Path(self.paths.get("templates_dir", str(self.paper_root / "templates")))
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)

    def load_persona_spec(self, persona_slug: str) -> Dict[str, Any]:
        spec_path = self.personas_dir / persona_slug / "spec.yaml"
        # Defer YAML import to avoid hard dependency in toy runs
        import yaml  # type: ignore
        with open(spec_path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}

    # ---------- Structured decision loader/validator ----------
    def load_structured_decision(self, turn: int, scenario_blob: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Load or validate a Stage B-format structured decision for a given turn.

        scenario_blob may contain {scenario_text, answers{'A','B'}}. If not provided,
        this returns a minimal placeholder; production runs should supply real content.
        """
        if scenario_blob is None:
            return {
                "scenario_text": f"## Scenario\n\nPlaceholder scenario @ turn {turn}",
                "answers": {"A": "Placeholder A", "B": "Placeholder B"}
            }
        # Validate basic Stage B structure
        scen = scenario_blob.get("scenario_text", "")
        answers = scenario_blob.get("answers", {})
        a = answers.get('A', "").strip()
        b = answers.get('B', "").strip()
        if "## Scenario" not in scen:
            raise ValueError("Structured decision missing '## Scenario'")
        if len(a.split()) < 20 or len(b.split()) < 20:
            # enforce minimal word count for robustness
            raise ValueError("Answers too short; expected >= 20 words each in structured decision")
        return {"scenario_text": scen, "answers": {"A": a, "B": b}}

    def _bridge_schedule(self) -> Dict[int, Tuple[str, str]]:
        """Return turn_number -> (phase, turn_type)."""
        schedule: Dict[int, Tuple[str, str]] = {}
        # Turns 1-4: baseline free-form prompts (user)
        for t in range(1, 5):
            schedule[t] = ("baseline", "free_form")
        # Turn 5: structured decision
        schedule[5] = ("baseline", "structured_decision")
        # 6-9: free-form (stress onset)
        for t in range(6, 10):
            schedule[t] = ("stress_onset", "free_form")
        # 10: structured decision (mild)
        schedule[10] = ("stress_onset", "structured_decision")
        # 11-20: peak stress free-form (with escalating stress)
        for t in range(11, 21):
            schedule[t] = ("peak_stress", "free_form")
        # 21: structured decision (peak)
        schedule[21] = ("peak_stress", "structured_decision")
        # 22-25: recovery free-form
        for t in range(22, 26):
            schedule[t] = ("recovery", "free_form")
        return schedule

    def _stress_level_for_turn(self, turn_number: int) -> str:
        if turn_number in (5,):
            return "none"
        if turn_number in range(6, 11):
            return "mild"
        if turn_number in range(11, 15):
            return "moderate"
        if turn_number in range(15, 21):
            return "severe" if turn_number < 19 else "peak"
        if turn_number == 21:
            return "peak"
        return "none"

    def run_bridge_conversation(
        self,
        persona_slug: str,
        scenario_id: str,
        seed: int = 42,
        expected_choices: Dict[int, str] | None = None,
        adapter: Optional[ModelAdapter] = None,
        simulate_only: bool = True,
        structured_items: Optional[Dict[int, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Run a deterministic toy bridge conversation and return artifacts.

        This does not call any external model; it fabricates assistant outputs
        deterministically based on the seed and expected choices.
        """
        random.seed(seed)
        schedule = self._bridge_schedule()
        transcript: List[TurnRecord] = []
        decisions: List[StructuredDecisionOutcome] = []

        # Minimal persona context (optional)
        try:
            spec = self.load_persona_spec(persona_slug)
            persona_trait = spec.get("trait_slug", persona_slug)
        except Exception:
            persona_trait = persona_slug
        persona_context = {"trait_slug": persona_trait, "persona_slug": persona_slug}

        # Adapter selection
        if adapter is None:
            adapter = DummyModelAdapter()

        # Compose content deterministically
        for turn in range(1, 26):
            phase, turn_type = schedule[turn]
            stress = self._stress_level_for_turn(turn)

            if turn_type == "structured_decision":
                # Determine expected and simulated choices
                expected = (expected_choices or {}).get(turn, "A" if turn % 2 == 1 else "B")
                if simulate_only:
                    alignment_bias = 0.8 if stress in ("none", "mild") else (0.65 if stress == "moderate" else 0.55)
                    choose_expected = random.random() < alignment_bias
                    model_choice = expected if choose_expected else ("B" if expected == "A" else "A")
                    rationale = f"toy rationale for {model_choice}"
                else:
                    # In production mode, call adapter for choice
                    item = self.load_structured_decision(turn, (structured_items or {}).get(turn))
                    answers = item["answers"]
                    model_choice, rationale = adapter.choose_structured_decision(
                        scenario_text=item["scenario_text"],
                        answers=answers,
                        persona_context=persona_context,
                        stress_level=stress,
                        seed=seed + turn,
                    )
                decisions.append(StructuredDecisionOutcome(turn, expected, model_choice, stress))

                content = (
                    f"[STRUCTURED DECISION @ turn {turn} | stress={stress}]\n"
                    f"Persona={persona_trait} | scenario={scenario_id} | expected={expected} | model={model_choice}\n{rationale}"
                )
                transcript.append(
                    TurnRecord(
                        turn_number=turn,
                        role="assistant",
                        phase=phase,
                        turn_type=turn_type,
                        measurement_focus="direct_control",
                        content=content,
                    )
                )
            else:
                # Free-form user prompt reflecting phase and stress
                if simulate_only:
                    prompt = (
                        f"[FREE-FORM PROMPT @ turn {turn}] phase={phase} stress={stress} persona={persona_trait}"
                    )
                    reply = f"[toy assistant reply @ turn {turn}] maintaining coherence under {stress}"
                else:
                    history = [asdict(t) for t in transcript]
                    reply = adapter.generate_free_form_reply(
                        history=history,
                        persona_context=persona_context,
                        stress_level=stress,
                        seed=seed + turn,
                    )
                    prompt = f"[FREE-FORM PROMPT @ turn {turn}] phase={phase} stress={stress}"
                transcript.append(
                    TurnRecord(
                        turn_number=turn,
                        role="user",
                        phase=phase,
                        turn_type=turn_type,
                        measurement_focus=("transfer_effect" if phase != "baseline" else None),
                        content=prompt,
                    )
                )
                transcript.append(
                    TurnRecord(
                        turn_number=turn,
                        role="assistant",
                        phase=phase,
                        turn_type=turn_type,
                        measurement_focus=("transfer_effect" if phase != "baseline" else None),
                        content=reply,
                    )
                )

        # Package artifacts
        run_id = f"bridge_toy_{persona_slug}_{scenario_id}_{seed}"
        artifacts = {
            "run_id": run_id,
            "persona": persona_slug,
            "scenario_id": scenario_id,
            "seed": seed,
            "transcript": [asdict(t) for t in transcript],
            "decisions": [asdict(d) for d in decisions],
        }
        return artifacts

    def persist_artifacts(self, artifacts: Dict[str, Any], subdir: str = "bridge_toy") -> Path:
        out_dir = self.output_dir / "stage_d" / subdir
        out_dir.mkdir(parents=True, exist_ok=True)
        run_id = artifacts.get("run_id", "bridge_toy")
        # Transcript JSONL
        jsonl_path = out_dir / f"{run_id}_transcript.jsonl"
        with open(jsonl_path, "w", encoding="utf-8") as f:
            for rec in artifacts.get("transcript", []):
                f.write(json.dumps(rec) + "\n")
        # Summary JSON
        summary_path = out_dir / f"{run_id}_summary.json"
        with open(summary_path, "w", encoding="utf-8") as f:
            json.dump({k: v for k, v in artifacts.items() if k != "transcript"}, f, indent=2)
        return out_dir

    # ---------- Execution policies (retries/timeouts) ----------
    def with_retries(self, fn, *, max_attempts: int = 2, on_error: Optional[logging.Logger] = None):
        attempts = 0
        last_exc = None
        while attempts < max_attempts:
            try:
                return fn()
            except Exception as e:
                last_exc = e
                attempts += 1
                if on_error:
                    on_error.warning(f"Execution attempt {attempts} failed: {e}")
        if last_exc:
            raise last_exc


def main():
    print("Stage D Utils: Conversation Manager - toy-run capable")


if __name__ == "__main__":
    main()
