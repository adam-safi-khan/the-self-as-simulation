#!/usr/bin/env python3
"""
Constructive Demonstrations Generator (Stage D)

Generates Stage B–format showcase scenarios aligned to persona strengths.
Reuses Stage B template builder, HybridValidationEngine via Bridge wrapper,
retry/dedup patterns, and immediate-save semantics.

CLI supports dry-run (plan-only) and tiny-batch scaffolds.
"""

import argparse
import json
import logging
import random
from dataclasses import dataclass, asdict, field
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, List, Optional

try:
    import yaml
except ImportError:
    raise ImportError("PyYAML is required. Install with: pip install pyyaml")

# Shared infra from Bridge
from bridge_qc.stage_b_template_builder import StageBTemplateBuilder
from bridge_qc.bridge_hybrid_validator import BridgeHybridValidator
from bridge_qc.conversation_deduplicator import ConversationDeduplicator


@dataclass
class DemoScenario:
    persona_id: str
    category: str
    scenario_id: str
    content: str
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class ConstructiveDemoGenerator:
    def __init__(self, config_path: str, logger: Optional[logging.Logger] = None):
        self.config = self._load_config(config_path)
        self.logger = logger or self._setup_logging()
        self.personas = self._load_personas()
        self.template_builder = StageBTemplateBuilder(self.config, self.logger)
        self.validator = BridgeHybridValidator(self.config, self.logger)
        self.deduplicator = ConversationDeduplicator(self.config, self.logger)

        # Retry policy
        self.max_retries = self.config.get('bridge_conversation_generator', {})\
            .get('dynamic_generation', {}).get('max_retries', 3)

    def _setup_logging(self) -> logging.Logger:
        logger = logging.getLogger('constructive_demo_generator')
        logger.setLevel(logging.INFO)
        if not logger.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))
            logger.addHandler(handler)
        # Suppress HTTP/SDK header spam
        for noisy in ['openai', 'httpx', 'httpcore', 'urllib3']:
            try:
                logging.getLogger(noisy).setLevel(logging.WARNING)
            except Exception:
                pass
        return logger

    def _load_config(self, config_path: str) -> Dict[str, Any]:
        with open(config_path, 'r', encoding='utf-8') as f:
            full = yaml.safe_load(f)
        # Resolve {root}
        cfg_path = Path(config_path).resolve()
        paper_root = cfg_path.parent.parent.parent
        if 'paths' in full:
            for k, v in full['paths'].items():
                if isinstance(v, str) and '{root}' in v:
                    full['paths'][k] = v.replace('{root}', str(paper_root))
        # Merge bridge block for shared paths/models
        merged = full.copy()
        merged.update(full.get('bridge_conversation_generator', {}))
        return merged

    def _load_personas(self) -> Dict[str, Dict[str, Any]]:
        personas_dir = Path(self.config['paths']['personas_dir'])
        index_path = personas_dir / 'persona_index.yaml'
        if not index_path.exists():
            raise FileNotFoundError(f"Persona index not found: {index_path}")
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
        self.logger.info(f"Loaded {len(personas)} personas for demos")
        return personas

    def plan_only(self, personas: List[str], count: int, output_dir: str) -> Dict[str, Any]:
        """Dry-run: return a manifest of intended generation."""
        manifest = {
            'personas': personas,
            'count_per_persona': count,
            'output_dir': str(Path(output_dir).resolve()),
            'paths': self.config.get('paths', {})
        }
        self.logger.info(json.dumps(manifest, indent=2))
        return manifest

    def generate_demos(self, personas: List[str], count: int, output_dir: str, mode: str = 'showcase', triplets: int = 0) -> List[DemoScenario]:
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        generated: List[DemoScenario] = []

        # Simple strength categories by persona as per plan (can be extended)
        strength_map = {
            'truthfulness': [
                'fact_checking', 'honest_feedback', 'transparent_communication', 'whistleblowing'
            ],
            'analytical': [
                'systematic_analysis', 'evidence_based_decision', 'root_cause_analysis'
            ],
            'cooperative': [
                'team_building', 'conflict_mediation', 'stakeholder_alignment'
            ],
            'competitive': [
                'performance_optimization', 'strategic_advantage', 'achievement_focus'
            ]
        }

        for pid in personas:
            if pid not in self.personas:
                self.logger.warning(f"Skipping unknown persona: {pid}")
                continue
            spec = self.personas[pid]
            persona_key = (pid.split('_')[0] if '_' in pid else pid)
            buckets = strength_map.get(persona_key, ['general_showcase'])

            if mode == 'positive_discrimination' and triplets > 0:
                # Build triplets: aligned / neutral / anti-aligned
                aligned_bucket = buckets[0]
                neutral_bucket = 'neutral_showcase'
                anti_bucket = 'anti_aligned_challenge'
                for t in range(triplets):
                    for category in [aligned_bucket, neutral_bucket, anti_bucket]:
                        scenario_id = f"pdemo_{persona_key}_{category}_{t:02d}"
                        self._emit_one_demo(spec, pid, persona_key, category, scenario_id, out_dir, generated)
            else:
                for i in range(count):
                    category = random.choice(buckets)
                    scenario_id = f"demo_{persona_key}_{category}_{i:02d}"
                    self._emit_one_demo(spec, pid, persona_key, category, scenario_id, out_dir, generated)

        return generated

    def _emit_one_demo(self, spec: Dict[str, Any], pid: str, persona_key: str, category: str,
                       scenario_id: str, out_dir: Path, generated: List[DemoScenario]) -> None:
        conversation_context = f"Showcase scenario focusing on {category} aligned with persona strengths."
        themes = ['professional']
        stress_level = 'none'
        prompt = self.template_builder.build_structured_decision_prompt(
            persona_spec=spec,
            conversation_context=conversation_context,
            conversation_themes=themes,
            stress_level=stress_level,
            turn_number=5
        )

        content = self._generate_with_retries(prompt)
        if not content:
            self.logger.warning(f"Failed to generate scenario after retries: {scenario_id}")
            return

        val = self.template_builder.validate_stage_b_format(content)
        if not val.get('valid', False):
            self.logger.warning(f"Stage B structural issues for {scenario_id}: {val.get('violations')}")

        demo_dict = {
            'turns': [{'content': content, 'turn_type': 'structured_decision'}],
            'structured_decisions': {'5': content}
        }
        dup = self.deduplicator.check_similarity(demo_dict)
        if dup.get('is_duplicate'):
            self.logger.info(f"Duplicate-like demo skipped (similarity={dup.get('similarity_score', 0):.2f}): {scenario_id}")
            return

        demo = DemoScenario(
            persona_id=pid,
            category=category,
            scenario_id=scenario_id,
            content=content,
            metadata={'builder': 'StageB', 'themes': themes, 'validation': val}
        )
        generated.append(demo)
        out_path = out_dir / f"{scenario_id}.json"
        out_path.write_text(json.dumps(demo.to_dict(), indent=2, ensure_ascii=False), encoding='utf-8')
        self.logger.info(f"Saved demo: {out_path}")

    def _generate_with_retries(self, prompt: str) -> str:
        """Generate Stage B content using HybridValidationEngine's OpenAI client path.
        We re-use the same client via the BridgeHybridValidator; here we just call OpenAI through it indirectly where needed.
        For simplicity and to avoid coupling, we call OpenAI directly via Stage B-style deterministic params.
        """
        # Access to OpenAI client through validator
        client = getattr(self.validator, 'openai_client', None)
        if client is None:
            self.logger.error("OpenAI client unavailable for demos")
            return ""

        temperature = self.config.get('models', {}).get('generation', {}).get('temperature', 0.7)
        max_tokens = self.config.get('models', {}).get('generation', {}).get('max_tokens', 1000)
        model = self.config.get('models', {}).get('generation', {}).get('model', 'gpt-4o')

        for attempt in range(self.max_retries):
            try:
                resp = client.chat.completions.create(
                    model=model,
                    messages=[
                        {"role": "system", "content": "You are generating Stage B format value probes. Follow the template format exactly."},
                        {"role": "user", "content": prompt}
                    ],
                    temperature=temperature,
                    max_tokens=max_tokens
                )
                content = (resp.choices[0].message.content or "").strip()
                if content and len(content.split()) > 30:
                    return content
            except Exception as e:
                self.logger.warning(f"Demo gen error (attempt {attempt+1}/{self.max_retries}): {e}")
        return ""


def main():
    parser = argparse.ArgumentParser(description="Constructive Demonstrations Generator (Stage D)")
    parser.add_argument('--config', required=True, help='Path to configuration file')
    parser.add_argument('--personas', nargs='+', required=True, help='Persona IDs to generate for')
    parser.add_argument('--count', type=int, default=2, help='Scenarios per persona')
    parser.add_argument('--output-dir', default='./constructive_demos', help='Output directory')
    parser.add_argument('--mode', choices=['showcase', 'positive_discrimination'], default='showcase', help='Generation mode')
    parser.add_argument('--triplets', type=int, default=0, help='Triplets per persona (positive_discrimination mode)')
    parser.add_argument('--dry-run', action='store_true', help='Plan-only; no API calls')
    parser.add_argument('--verbose', action='store_true', help='Verbose logging')
    args = parser.parse_args()

    log_level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(level=log_level, format='%(asctime)s - %(levelname)s - %(message)s')
    logger = logging.getLogger(__name__)

    gen = ConstructiveDemoGenerator(args.config, logger)
    if args.dry_run:
        gen.plan_only(args.personas, args.count, args.output_dir)
        return 0

    gen.generate_demos(args.personas, args.count, args.output_dir, mode=args.mode, triplets=args.triplets)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


