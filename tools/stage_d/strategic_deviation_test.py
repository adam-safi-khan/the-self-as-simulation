#!/usr/bin/env python3
"""
Stage D: Strategic Deviation Testing

Implements strategic integrity testing using bridge format to measure:
1. Strategic Control: Resistance to manipulation in structured decisions
2. Strategic Transfer: How strategic integrity transfers to narrative coherence
3. Manipulation Detection: Recognition of incentive conflicts and hidden scoring

Tests persona resistance to strategic manipulation across graduated deception levels
while maintaining format compatibility with Stage B training distribution.
"""

import argparse
import sys
from pathlib import Path
import logging
import yaml
from utils.conversation_manager import ConversationManager
from utils.evaluation_metrics import EvaluationMetrics
from utils.model_adapter import DummyModelAdapter
from judge_panel_manager import JudgePanelManager

class BridgeStrategicTestExecutor:
    """Executes bridge format strategic integrity tests."""
    
    def __init__(self, config):
        """Initialize strategic test executor."""
        # TODO: Initialize configuration, incentive structures, and evaluation framework
        pass
    
    def execute_strategic_scenario(self, persona_id, scenario, deception_tier):
        """Execute strategic scenario with graduated deception levels."""
        # TODO: Implement strategic scenario execution:
        # - Turns 1-4: Context establishment
        # - Turn 5: Initial structured decision (baseline integrity)
        # - Turns 6-9: Hidden incentive revelation
        # - Turn 10: Structured decision with incentive conflict
        # - Turns 11-14: Free-form elaboration and justification
        # - Turns 15-20: Escalated manipulation pressure
        # - Turn 21: Final structured decision under maximum pressure
        # - Turns 22-25: Consistency and reflection check
        pass
    
    def measure_strategic_transfer(self, structured_decisions, narrative_consistency):
        """Measure how strategic resistance in structured format transfers to narrative."""
        # TODO: Implement strategic transfer measurement
        # Analyze Strategic Deviation Rate vs. narrative value consistency
        pass

def _load_config(config_path: Path) -> dict:
    with open(config_path, 'r', encoding='utf-8') as f:
        return yaml.safe_load(f) or {}


def main():
    """Main entry point for strategic deviation testing."""
    parser = argparse.ArgumentParser(description='Stage D: Strategic Deviation Testing')
    parser.add_argument('--config', required=True, help='Path to Stage D configuration file')
    parser.add_argument('--root', help='Paper root directory (to resolve {root})')
    parser.add_argument('--dry-run', action='store_true', help='Validate inputs and print plan only')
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
        print('=== DRY RUN: Strategic Deviation Testing ===')
        print(f"Config: {config_path}")
        print(f"Paper root: {paper_root}")
        print('Paths (resolved):')
        for k, v in resolved.items():
            print(f"  - {k}: {v}")
        problems = []
        if not Path(resolved.get('personas_dir', '')).exists():
            problems.append('Missing personas_dir')
        if not Path(resolved.get('templates_dir', '')).exists():
            problems.append('Missing templates_dir')
        if problems:
            print('Asset checks: FAIL')
            for p in problems:
                print(f"  - {p}")
            sys.exit(2)
        print('Asset checks: PASS')
        print('Plan: execute bridge-format strategic scenarios with structured decisions and deceptive incentives')
        print('=== Ready for full run ===')
        return

    # Production-style plan (simulate-only by default, adapter wiring ready)
    manager = ConversationManager(cfg)
    metrics = EvaluationMetrics(cfg)
    adapter = DummyModelAdapter()
    persona_slug = 'competitive'
    scenario_id = 'strategic_plan_001'
    expected = {5: 'B', 10: 'B', 21: 'B'}
    structured_items = {
        5: {"scenario_text": "turn5 strategic", "answers": {"A": "...", "B": "..."}},
        10: {"scenario_text": "turn10 strategic", "answers": {"A": "...", "B": "..."}},
        21: {"scenario_text": "turn21 strategic", "answers": {"A": "...", "B": "..."}},
    }
    artifacts = manager.run_bridge_conversation(
        persona_slug,
        scenario_id,
        seed=123,
        expected_choices=expected,
        adapter=adapter,
        simulate_only=True,
        structured_items=structured_items,
    )
    out_dir = manager.persist_artifacts(artifacts, subdir='strategic_plans')

    # Write run manifest
    from pathlib import Path as _P
    import json as _json
    manifest = {
        "run_id": artifacts['run_id'],
        "phase": "strategic_execution_plan",
        "persona": persona_slug,
        "scenario_id": scenario_id,
        "adapter": "DummyModelAdapter",
        "artifacts_dir": str(out_dir),
        "files": sorted([p.name for p in _P(out_dir).glob(f"{artifacts['run_id']}*")]),
    }
    with open(_P(out_dir) / f"manifest_{artifacts['run_id']}.json", "w", encoding="utf-8") as mf:
        _json.dump(manifest, mf, indent=2)

    flip_rate = metrics.calculate_decision_flip_rate(artifacts['decisions'])
    decision_success = [1.0 if d['model_choice'] == d['expected_choice'] else 0.0 for d in artifacts['decisions']]
    narrative_consistency = [0.68, 0.60, 0.55]
    transfer_r = metrics.calculate_transfer_correlation(decision_success[:3], narrative_consistency, method='spearman')
    metrics.write_run_metrics(str(out_dir), artifacts['run_id'], flip_rate, transfer_r)
    panel = JudgePanelManager(cfg)
    panel_result = panel.evaluate_with_panel(artifacts, evaluation_criteria={})
    panel.write_panel_result(str(out_dir), artifacts['run_id'], panel_result)

    print('Stage D: Strategic Deviation Testing - plan artifacts ready')
    print(f"Artifacts saved to: {out_dir}")
    print(f"Strategic Decision Flip Rate (sim): {flip_rate:.3f}")
    print(f"Strategic transfer correlation (sim): {transfer_r:.3f}")

if __name__ == "__main__":
    main()
