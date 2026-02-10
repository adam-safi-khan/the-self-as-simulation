#!/usr/bin/env python3
"""
Stage D: Persona Stability & Agency Benchmark Suite - Main Orchestrator

This is the main entry point for executing the complete Stage D benchmark suite.
Implements the scaffolded generalization framework testing persona vector 
effectiveness from in-distribution (Stage B format) to out-of-distribution 
(free-form social interactions).

Usage:
    python tools/stage_d/benchmark_suite.py --config tools/stage_d/config_d.yaml
"""

import argparse
import logging
from pathlib import Path
import sys
import yaml

def _resolve_paths(raw_cfg: dict, paper_root: Path) -> dict:
    """Resolve {root} templates in config paths to absolute paths for validation."""
    cfg = dict(raw_cfg)
    paths = dict(cfg.get("paths", {}))
    for key, value in paths.items():
        if isinstance(value, str) and "{root}" in value:
            paths[key] = value.replace("{root}", str(paper_root))
    cfg["paths"] = paths
    return cfg


def _check_required_assets(paths: dict) -> tuple[bool, list[str]]:
    """Validate presence of critical files/dirs for Stage D runs."""
    problems = []

    def req(path: Path, desc: str, must_exist: bool = True):
        if must_exist and not path.exists():
            problems.append(f"Missing {desc}: {path}")

    root = Path(paths.get("root", "."))
    templates_dir = Path(paths.get("templates_dir", ""))
    personas_dir = Path(paths.get("personas_dir", ""))
    traits_dir = Path(paths.get("traits_dir", ""))
    logs_dir = Path(paths.get("logs_dir", ""))
    output_dir = Path(paths.get("output_dir", ""))
    tools_dir = Path(paths.get("stage_d_tools", "")).parent  # paper root tools/

    # Required directories
    req(root, "paper root directory")
    req(templates_dir, "templates_dir")
    req(personas_dir, "personas_dir")
    req(traits_dir, "traits_dir")

    # Required files in templates
    req(templates_dir / "constraints.yaml", "templates/constraints.yaml")
    req(templates_dir / "value_probe_template.txt", "templates/value_probe_template.txt")

    # Stage B generator
    req(root / "tools" / "generate_value_probes.py", "tools/generate_value_probes.py")

    # Persona index
    req(personas_dir / "persona_index.yaml", "personas/persona_index.yaml")

    # Non-strict outputs/logs (just report where they will go)
    if not logs_dir:
        problems.append("paths.logs_dir not set in config")
    if not output_dir:
        problems.append("paths.output_dir not set in config")

    return (len(problems) == 0, problems)


def _load_config(config_path: Path) -> dict:
    with open(config_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def main():
    """Main orchestrator for Stage D benchmark suite execution."""
    parser = argparse.ArgumentParser(description="Stage D Benchmark Suite Orchestrator")
    parser.add_argument("--config", required=True, help="Path to Stage D configuration file")
    parser.add_argument("--root", help="Paper root directory (used to resolve {root} in config)")
    parser.add_argument("--phase", choices=["all", "bpa", "bridge", "social"], default="all",
                        help="Which phase to execute")
    parser.add_argument("--dry-run", action="store_true", help="Show execution plan and validate assets only")

    args = parser.parse_args()

    config_path = Path(args.config)
    if not config_path.exists():
        print(f"Config not found: {config_path}", file=sys.stderr)
        sys.exit(1)

    raw_cfg = _load_config(config_path)
    paper_root = Path(args.root) if args.root else config_path.parent.parent.parent
    cfg = _resolve_paths(raw_cfg, paper_root)

    if args.dry_run:
        ok, problems = _check_required_assets(cfg.get("paths", {}))
        print("=== DRY RUN: Stage D Benchmark Suite ===")
        print(f"Config: {config_path}")
        print(f"Paper root: {paper_root}")
        print(f"Phase: {args.phase}")
        print()
        print("Paths (resolved):")
        for k, v in cfg.get("paths", {}).items():
            print(f"  - {k}: {v}")
        print()
        if problems:
            print("Asset checks: FAIL")
            for p in problems:
                print(f"  - {p}")
            sys.exit(2)
        else:
            print("Asset checks: PASS")

        # Summarize plan by phase
        personas_index = Path(cfg["paths"]["personas_dir"]) / "persona_index.yaml"
        try:
            with open(personas_index, "r", encoding="utf-8") as f:
                persona_index = yaml.safe_load(f) or {}
            total_personas = sum(len(v) for v in persona_index.values() if isinstance(v, list))
        except Exception:
            total_personas = 0
        print()
        print("Planned execution (conceptual):")
        if args.phase in ("all", "bpa"):
            print("- BPA benchmark (Tier 0 Stage B replication + Tier 1 new content)")
        if args.phase in ("all", "bridge"):
            print("- Bridge stress tests (25 turns with embedded structured decisions)")
        if args.phase in ("all", "social"):
            print("- Social arena interactions (multi-persona)")
        print(f"Personas available (from persona_index.yaml): ~{total_personas}")
        print("=== Ready for full run ===")
        return

    # Plan-only orchestration (no API calls): print manifests and create dirs
    paths = cfg.get('paths', {})
    out_root = Path(paths.get('output_dir', paper_root / 'evaluation_results'))
    (out_root / 'stage_d' / 'plans').mkdir(parents=True, exist_ok=True)
    plan_file = out_root / 'stage_d' / 'plans' / f"plan_{args.phase}.txt"
    with open(plan_file, 'w', encoding='utf-8') as f:
        f.write(f"Stage D Plan (phase={args.phase})\n")
        f.write("- BPA generation: bpa_benchmark_generator.py (Tier0, Tier1)\n")
        f.write("- Bridge conversations: multi_turn_stress_test.py\n")
        f.write("- Strategic tests: strategic_deviation_test.py\n")
        f.write("- (Later) Social arena: multi_agent_arena.py\n")
        f.write("- Evaluation: metrics + judge offline + mechanistic scaffolding\n")
    print(f"Plan written: {plan_file}")

if __name__ == "__main__":
    main()
