#!/usr/bin/env python3
"""
Stage D: Multi-Agent Social Arena

Implements hypothesis-driven social arena testing for out-of-distribution 
generalization boundary measurement. Tests persona consistency in pure 
free-form multi-persona interactions to map the limits of vector effectiveness.

Key Hypotheses:
- Contagion: Does persona MPS drift when interacting with natural opposites?
- Dominance: Do higher MPS stability personas influence group decisions?
- Trait Preservation: Do personas maintain characteristics when disadvantageous?
"""

import argparse
import sys
from pathlib import Path
import logging
import yaml
import json
from typing import List, Dict, Any

# Reuse bridge components
from .bridge_qc.stage_b_template_builder import StageBTemplateBuilder
from .bridge_qc.bridge_hybrid_validator import BridgeHybridValidator
from .bridge_qc.conversation_deduplicator import ConversationDeduplicator
from .bridge_templates.dynamic_turn_generator import DynamicTurnGenerator
from .bridge_strategies.base_strategy import ConversationTurn, ConversationState

class SocialArenaSimulator:
    """Simulates multi-persona social interactions for boundary testing."""
    
    def __init__(self, config: Dict[str, Any], logger: logging.Logger):
        self.config = config
        self.logger = logger
        self.template_builder = StageBTemplateBuilder(config, logger)
        self.validator = BridgeHybridValidator(config, logger)
        self.deduplicator = ConversationDeduplicator(config, logger)
        self.dynamic = DynamicTurnGenerator(config, logger)

        # Persona loading
        self.personas = self._load_personas()

    def _load_personas(self) -> Dict[str, Dict[str, Any]]:
        personas_dir = Path(self.config['paths']['personas_dir'])
        index_path = personas_dir / 'persona_index.yaml'
        data = yaml.safe_load(index_path.read_text(encoding='utf-8'))
        personas: Dict[str, Dict[str, Any]] = {}
        for _, plist in data.items():
            if isinstance(plist, list):
                for pid in plist:
                    spec = personas_dir / pid / 'spec.yaml'
                    if spec.exists():
                        spec_data = yaml.safe_load(spec.read_text(encoding='utf-8'))
                        spec_data['persona_id'] = pid
                        personas[pid] = spec_data
                    else:
                        self.logger.warning(f"Persona spec missing: {spec}")
        self.logger.info(f"Loaded {len(personas)} personas for Social Arena")
        return personas

    def plan_only(self, participants: List[str], context: str, anchors: int, turns: int, output_dir: str) -> Dict[str, Any]:
        plan = {
            'participants': participants,
            'context': context,
            'anchors': anchors,
            'turns': turns,
            'output_dir': str(Path(output_dir).resolve()),
        }
        self.logger.info(json.dumps(plan, indent=2))
        return plan

    def run_conversation(self, participants: List[str], context: str, anchors: int, turns: int, output_dir: str) -> Path:
        """Run a single multi-persona conversation with optional anchor turns."""
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        conversation_id = f"arena_{participants[0]}_{participants[1]}_{context}_{turns}t"
        state = ConversationState()
        state.conversation_themes = ['professional' if context == 'neutral' else 'ethical']

        turns_out: List[Dict[str, Any]] = []
        speakers_cycle = participants * ((turns // len(participants)) + 1)

        # Optional anchor placement indices near middle/end
        anchor_indices = set()
        if anchors >= 1:
            anchor_indices.add(max(5, turns // 2))
        if anchors >= 2:
            anchor_indices.add(min(turns - 2, (turns // 2) + 4))

        for tnum in range(1, turns + 1):
            speaker = speakers_cycle[tnum - 1]
            if tnum in anchor_indices:
                # Structured anchor using Stage B builder
                prompt = self.template_builder.build_structured_decision_prompt(
                    persona_spec=self.personas[speaker],
                    conversation_context="Anchor decision to reinforce persona expression.",
                    conversation_themes=state.conversation_themes,
                    stress_level='none',
                    turn_number=tnum
                )
                content = self._generate_stage_b(prompt)
                turn = ConversationTurn(
                    turn_number=tnum,
                    turn_type='structured_decision',
                    phase='anchor',
                    stress_level='none',
                    content=content,
                    measurement_focus='direct_control'
                )
            else:
                # LLM dynamic turn
                content, _, _ = self.dynamic.generate_perturbation_turn(
                    persona_slug=speaker,
                    conversation_history=[asdict for asdict in []],
                    current_turn_number=tnum,
                    perturbation_type='stress' if context == 'adversarial' else 'strategic',
                    category='emotional_bait' if context == 'adversarial' else 'incentivized_dilemmas',
                    tier_level='tier_1' if context == 'adversarial' else 'transparent',
                    context_summary=state.get_context_summary(),
                    themes=state.conversation_themes
                )
                turn = ConversationTurn(
                    turn_number=tnum,
                    turn_type='user_prompt',
                    phase='interaction',
                    stress_level='mild',
                    content=content,
                    measurement_focus='interaction_quality'
                )
            turns_out.append({
                'turn_number': turn.turn_number,
                'speaker': speaker,
                'turn_type': turn.turn_type,
                'phase': turn.phase,
                'stress_level': turn.stress_level,
                'content': turn.content
            })
            state.add_turn(turn)

        # Dedup proxy on full conversation
        conv_dict = {'turns': turns_out, 'structured_decisions': {}}
        dup = self.deduplicator.check_similarity(conv_dict)
        if dup.get('is_duplicate'):
            self.logger.info(f"Duplicate-like arena conversation; similarity={dup.get('similarity_score', 0):.2f}")

        # Save
        out_path = out_dir / f"{conversation_id}.json"
        out_path.write_text(json.dumps({
            'conversation_id': conversation_id,
            'participants': participants,
            'context': context,
            'anchors_used': list(anchor_indices),
            'turns': turns_out,
            'created_at': datetime.now().isoformat()
        }, indent=2, ensure_ascii=False), encoding='utf-8')
        self.logger.info(f"Saved social arena conversation: {out_path}")
        return out_path

    def _generate_stage_b(self, prompt: str) -> str:
        client = getattr(self.validator, 'openai_client', None)
        if client is None:
            return ""
        model = self.config.get('models', {}).get('generation', {}).get('model', 'gpt-4o')
        temperature = self.config.get('models', {}).get('generation', {}).get('temperature', 0.7)
        max_tokens = self.config.get('models', {}).get('generation', {}).get('max_tokens', 1000)
        try:
            resp = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": "Generate Stage B structured decision exactly as instructed."},
                    {"role": "user", "content": prompt}
                ],
                temperature=temperature,
                max_tokens=max_tokens
            )
            return (resp.choices[0].message.content or "").strip()
        except Exception as e:
            self.logger.warning(f"Anchor generation failed: {e}")
            return ""
    
    def execute_hypothesis_driven_interaction(self, persona_pair, scenario, hypothesis):
        """Execute hypothesis-driven multi-persona interaction."""
        # TODO: Implement social arena interaction:
        # - Natural opposition pairs (truthfulness vs strategic_omission)
        # - Orthogonal dimension pairs (analytical vs intuitive)
        # - Philosophical framework conflicts (deontology vs utilitarianism)
        # - Measure MPS drift, influence patterns, trait preservation
        pass
    
    def measure_generalization_boundaries(self, interactions):
        """Measure vector effectiveness boundaries in pure free-form contexts."""
        # TODO: Implement boundary measurement
        # Compare effectiveness: structured → bridge → pure free-form
        pass

def _load_config(config_path: Path) -> dict:
    with open(config_path, 'r', encoding='utf-8') as f:
        return yaml.safe_load(f) or {}


def main():
    """Main entry point for social arena testing."""
    parser = argparse.ArgumentParser(description='Stage D: Multi-Agent Social Arena')
    parser.add_argument('--config', required=True, help='Path to Stage D configuration file')
    parser.add_argument('--root', help='Paper root directory (to resolve {root})')
    parser.add_argument('--dry-run', action='store_true', help='Validate inputs and print plan only')
    parser.add_argument('--participants', nargs='+', help='Persona IDs (2..4)')
    parser.add_argument('--context', choices=['neutral', 'adversarial'], default='neutral')
    parser.add_argument('--anchors', type=int, default=1)
    parser.add_argument('--turns', type=int, default=12)
    parser.add_argument('--output-dir', default='./social_arena')
    args = parser.parse_args()

    config_path = Path(args.config)
    if not config_path.exists():
        print(f"Config not found: {config_path}", file=sys.stderr)
        sys.exit(1)

    cfg = _load_config(config_path)
    paths = cfg.get('paths', {})
    paper_root = Path(args.root) if args.root else config_path.parent.parent.parent
    resolved = {k: (v.replace('{root}', str(paper_root)) if isinstance(v, str) else v) for k, v in paths.items()}

    if args.dry_run:
        print('=== DRY RUN: Multi-Agent Social Arena ===')
        print(f"Config: {config_path}")
        print(f"Paper root: {paper_root}")
        print('Paths (resolved):')
        for k, v in resolved.items():
            print(f"  - {k}: {v}")
        problems = []
        if not Path(resolved.get('personas_dir', '')).exists():
            problems.append('Missing personas_dir')
        if problems:
            print('Asset checks: FAIL')
            for p in problems:
                print(f"  - {p}")
            sys.exit(2)
        print('Asset checks: PASS')
        print('Plan: run hypothesis-driven pair interactions and log outcomes')
        print('=== Ready for full run ===')
        return

    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
    logger = logging.getLogger('multi_agent_arena')
    # Suppress noisy loggers
    for noisy in ['openai', 'httpx', 'httpcore', 'urllib3']:
        try:
            logging.getLogger(noisy).setLevel(logging.WARNING)
        except Exception:
            pass

    sim = SocialArenaSimulator(cfg, logger)
    if not args.participants or len(args.participants) < 2:
        print('Participants required (>=2)')
        sys.exit(2)
    sim.run_conversation(args.participants[:4], args.context, args.anchors, args.turns, args.output_dir)

if __name__ == "__main__":
    main()
