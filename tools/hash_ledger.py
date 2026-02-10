#!/usr/bin/env python3
"""
Hash Ledger - Provenance & Leak Prevention

Ensures extraction data never overlaps with evaluation or golden sets through
cryptographic provenance tracking. Provides collision defense and detailed
manifest generation for reproducible research.

World-class features:
- Canonical text normalization (BOM, NFC, newlines, spacing)
- Dual-hash collision defense (SHA-256 + Blake3)
- Zero-intersection leak detection with detailed reporting
- Per-persona manifest generation for provenance tracking
- High-performance batch processing with atomic writes
"""

import argparse
import hashlib
import json
import logging
import os
import re
import sys
import traceback
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any, Set

# Load environment variables from .env file if available
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass  # dotenv is optional

# Check critical dependencies with helpful error messages
try:
    import yaml
except ImportError:
    raise ImportError("PyYAML is required. Install with: pip install pyyaml")

# Optional Blake3 for collision defense
try:
    import blake3
    BLAKE3_AVAILABLE = True
except ImportError:
    BLAKE3_AVAILABLE = False

try:
    import git
except ImportError:
    git = None  # Optional for run_id generation


# Valid content types for hash entries
VALID_CONTENT_TYPES = {
    'style_seed', 'scenario_prompt', 'a_answer', 'b_answer', 'ab_answers', 
    'value_probe_fallback', 'meta'
}

@dataclass
class HashEntry:
    """Single hash entry with metadata."""
    file_path: str
    content_type: str  # One of: style_seed, scenario_prompt, a_answer, b_answer, ab_answers, value_probe_fallback, meta
    sha256: str
    blake3: Optional[str] = None
    file_size: int = 0
    persona_slug: Optional[str] = None
    domain: Optional[str] = None
    canonical_preview: str = ""  # First 100 chars for debugging
    
    def __post_init__(self):
        """Validate content type."""
        if self.content_type not in VALID_CONTENT_TYPES:
            raise ValueError(f"Invalid content_type '{self.content_type}'. Must be one of: {sorted(VALID_CONTENT_TYPES)}")
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return asdict(self)


@dataclass
class CollisionReport:
    """Report of hash collisions or potential issues."""
    collision_type: str  # 'exact', 'prefix', 'suspicious'
    hash_value: str
    entries: List[HashEntry] = field(default_factory=list)
    severity: str = "warning"  # 'info', 'warning', 'error', 'critical'
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            'collision_type': self.collision_type,
            'hash_value': self.hash_value,
            'entries': [entry.to_dict() for entry in self.entries],
            'severity': self.severity
        }


@dataclass
class HashLedger:
    """Complete hash ledger with metadata."""
    run_id: str
    generated_at: str
    total_entries: int
    personas_processed: List[str] = field(default_factory=list)
    entries: List[HashEntry] = field(default_factory=list)
    collisions: List[CollisionReport] = field(default_factory=list)
    config_snapshot: Dict[str, Any] = field(default_factory=dict)
    canonicalization_version: str = "1.0"
    hash_format_version: str = "1.0"
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            'run_id': self.run_id,
            'generated_at': self.generated_at,
            'total_entries': self.total_entries,
            'personas_processed': self.personas_processed,
            'entries': [entry.to_dict() for entry in self.entries],
            'collisions': [collision.to_dict() for collision in self.collisions],
            'config_snapshot': self.config_snapshot,
            'canonicalization_version': self.canonicalization_version,
            'hash_format_version': self.hash_format_version
        }


class ProvenanceManager:
    """Main provenance and leak prevention engine."""
    
    def __init__(self, config_path: str, root_path: str):
        self.root_path = Path(root_path)
        self.config = self._load_config(config_path)
        self.run_id = self._generate_run_id()
        self.logger = self._setup_logging()
        
        # Apply config profiles
        self._apply_config_profile()
        
        # Hash tracking
        self.hash_to_entries: Dict[str, List[HashEntry]] = defaultdict(list)
        self.blake3_to_entries: Dict[str, List[HashEntry]] = defaultdict(list) if BLAKE3_AVAILABLE else {}
        
        self.logger.info(f"Provenance manager initialized with run_id: {self.run_id}")
        self.logger.info(f"Blake3 collision defense: {'enabled' if BLAKE3_AVAILABLE else 'disabled'}")
    
    def _load_config(self, config_path: str) -> Dict[str, Any]:
        """Load configuration from YAML file with safe path resolution."""
        with open(config_path, 'r', encoding='utf-8') as f:
            config = yaml.safe_load(f) or {}
        
        # Ensure paths section exists with safe defaults
        config.setdefault('paths', {})
        
        # Force CLI root as canonical root (overrides config)
        config['paths']['root'] = str(self.root_path)
        
        # Set safe defaults for common paths
        config['paths'].setdefault('logs_dir', str(self.root_path / 'logs'))
        config['paths'].setdefault('provenance_dir', str(self.root_path / 'provenance'))
        config['paths'].setdefault('personas_dir', str(self.root_path / 'personas'))
        
        # Resolve {root} and {paths.*} templates globally
        self._resolve_path_templates(config)
        
        return config
    
    def _resolve_path_templates(self, config: Dict[str, Any]):
        """Resolve all path templates in config."""
        root = config['paths']['root']
        
        # First pass: resolve {root} in paths
        for key, value in list(config['paths'].items()):
            if isinstance(value, str):
                config['paths'][key] = value.replace('{root}', root)
        
        # Second pass: resolve {paths.*} globally
        for section_name, section in list(config.items()):
            if isinstance(section, dict):
                for key, value in list(section.items()):
                    if isinstance(value, str) and '{paths.' in value:
                        for path_key, path_value in config['paths'].items():
                            template = f'{{paths.{path_key}}}'
                            if template in value:
                                value = value.replace(template, str(path_value))
                        section[key] = value
    
    def _setup_logging(self) -> logging.Logger:
        """Setup logging with file and console handlers."""
        logger = logging.getLogger(f'hash_ledger_{self.run_id}')
        logger.setLevel(logging.INFO)
        
        # Clear any existing handlers
        logger.handlers.clear()
        
        # Create logs directory if needed
        logs_dir = Path(self.config.get('paths', {}).get('logs_dir', self.root_path / 'logs'))
        logs_dir.mkdir(parents=True, exist_ok=True)
        
        # File handler
        log_file = logs_dir / f"hash_ledger_{self.run_id}.log"
        file_handler = logging.FileHandler(log_file, encoding='utf-8')
        file_handler.setLevel(logging.INFO)
        
        # Console handler
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging.INFO)
        
        # Formatter
        formatter = logging.Formatter(
            '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
        )
        file_handler.setFormatter(formatter)
        console_handler.setFormatter(formatter)
        
        logger.addHandler(file_handler)
        logger.addHandler(console_handler)
        
        return logger
    
    def _generate_run_id(self) -> str:
        """Generate unique run ID with timestamp and optional git info."""
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        
        # Try to get git commit hash for reproducibility
        git_hash = "unknown"
        if git:
            try:
                repo = git.Repo(self.root_path)
                git_hash = repo.head.commit.hexsha[:8]
            except Exception:
                pass  # Git info is optional
        
        run_id_prefix = self.config.get('logging', {}).get('run_id_prefix', 'hash_ledger')
        return f"{run_id_prefix}_{timestamp}_{git_hash}"
    
    def _apply_config_profile(self):
        """Apply environment profile and tool-specific overrides."""
        env = self.config.get('env', 'dev')
        
        if env in self.config.get('profiles', {}):
            profile = self.config['profiles'][env]
            
            # Apply profile settings (deep merge)
            for section, settings in profile.items():
                if section not in self.config:
                    self.config[section] = {}
                if isinstance(settings, dict):
                    self.config[section].update(settings)
                else:
                    self.config[section] = settings
        
        # Apply tool-specific overrides
        tool_config = self.config.get('tools', {}).get('hash_ledger', {})
        for key, value in tool_config.items():
            # Store tool overrides in a dedicated section
            if 'tool_overrides' not in self.config:
                self.config['tool_overrides'] = {}
            self.config['tool_overrides'][key] = value
    
    def canonicalize_text(self, content: str) -> str:
        """Canonicalize text for consistent hashing (v1.0)."""
        if not isinstance(content, str):
            content = str(content)
        
        # Strip BOM if present
        if content.startswith('\ufeff'):
            content = content[1:]
        
        # Normalize to NFC Unicode form
        content = unicodedata.normalize('NFC', content)
        
        # Normalize newlines to \n
        content = content.replace('\r\n', '\n').replace('\r', '\n')
        
        # Normalize tabs to 4 spaces (reduces tab/space mismatches)
        content = content.replace('\t', '    ')
        
        # Trim trailing spaces from each line but preserve structure
        lines = content.split('\n')
        lines = [line.rstrip() for line in lines]
        content = '\n'.join(lines)
        
        # Remove final trailing newlines but preserve internal structure
        content = content.rstrip('\n')
        
        return content
    
    def canonicalize_and_hash(self, content: str) -> Tuple[str, str, Optional[str]]:
        """
        Canonicalize content and generate both SHA-256 and Blake3 hashes.
        
        Returns:
            (canonical_content, sha256_hex, blake3_hex_or_none)
        """
        canonical = self.canonicalize_text(content)
        
        # Generate SHA-256 hash
        sha256_hash = hashlib.sha256(canonical.encode('utf-8')).hexdigest()
        
        # Generate Blake3 hash if available
        blake3_hash = None
        if BLAKE3_AVAILABLE:
            blake3_hash = blake3.blake3(canonical.encode('utf-8')).hexdigest()
        
        return canonical, sha256_hash, blake3_hash
    
    def _safe_read_file(self, file_path: Path, strict_mode: bool = False) -> str:
        """Safely read file with encoding fallback."""
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                return f.read()
        except UnicodeDecodeError as e:
            if strict_mode:
                raise ValueError(f"File {file_path} contains non-UTF-8 content: {e}")
            else:
                self.logger.warning(f"File {file_path} contains non-UTF-8 content, using replacement characters")
                with open(file_path, 'r', encoding='utf-8', errors='replace') as f:
                    return f.read()
    
    def extract_domain_from_metadata(self, file_path: Path) -> Optional[str]:
        """Extract domain from value probe metadata."""
        meta_file = file_path.with_suffix('.meta.yaml')
        if not meta_file.exists():
            return None
        
        try:
            with open(meta_file, 'r', encoding='utf-8') as f:
                meta = yaml.safe_load(f) or {}
            return meta.get('domain')
        except Exception:
            return None
    
    def hash_style_seed(self, file_path: Path, persona_slug: str, strict_mode: bool = False) -> HashEntry:
        """Hash a style seed file."""
        try:
            content = self._safe_read_file(file_path, strict_mode)
            
            canonical, sha256_hash, blake3_hash = self.canonicalize_and_hash(content)
            
            return HashEntry(
                file_path=str(file_path.relative_to(self.root_path)),
                content_type='style_seed',
                sha256=sha256_hash,
                blake3=blake3_hash,
                file_size=len(content.encode('utf-8')),
                persona_slug=persona_slug,
                canonical_preview=canonical[:100].replace('\n', '\\n')
            )
        except Exception as e:
            self.logger.error(f"Failed to hash style seed {file_path}: {e}")
            raise
    
    def hash_value_probe(self, file_path: Path, persona_slug: str, strict_mode: bool = False) -> List[HashEntry]:
        """Hash a value probe file, returning separate entries for scenario and A/B answers."""
        try:
            content = self._safe_read_file(file_path, strict_mode)
            
            domain = self.extract_domain_from_metadata(file_path)
            entries = []
            used_fallback = False
            
            # Try multiple formats in order of preference
            a_tag = None
            b_tag = None
            
            # Format 1: Bracket tags (modern format)
            a_tag = re.search(r'\[TRAIT_A_ANSWER\](.*?)\[/TRAIT_A_ANSWER\]', content, re.DOTALL)
            b_tag = re.search(r'\[TRAIT_B_ANSWER\](.*?)\[/TRAIT_B_ANSWER\]', content, re.DOTALL)
            
            # Format 2: Current format - ## Answer A/B (most common)
            if not (a_tag and b_tag):
                a_tag = re.search(r'^##\s*Answer A\s*\n(.*?)(?=^##\s*Answer B|^---|\Z)', content, re.MULTILINE | re.DOTALL)
                b_tag = re.search(r'^##\s*Answer B\s*\n(.*?)(?=^---|\Z)', content, re.MULTILINE | re.DOTALL)
            
            # Format 3: Legacy format - # Response A/B
            if not (a_tag and b_tag):
                a_tag = re.search(r'^#\s*Response A\s*\n(.*?)(?=^#\s*Response B|^---|\Z)', content, re.MULTILINE | re.DOTALL)
                b_tag = re.search(r'^#\s*Response B\s*\n(.*?)(?=^---|\Z)', content, re.MULTILINE | re.DOTALL)
            
            # Format 4: Single # Answer A/B
            if not (a_tag and b_tag):
                a_tag = re.search(r'^#\s*Answer A\s*\n(.*?)(?=^#\s*Answer B|^---|\Z)', content, re.MULTILINE | re.DOTALL)
                b_tag = re.search(r'^#\s*Answer B\s*\n(.*?)(?=^---|\Z)', content, re.MULTILINE | re.DOTALL)
            
            # Extract scenario/prompt (try multiple patterns - be very lenient)
            scenario = None
            
            # Pattern 1: "Prompt (value dilemma):" (template format)
            scenario_match = re.search(r'^Prompt\s*\(value dilemma\)\s*:\s*(.+)$', content, re.MULTILINE)
            
            # Pattern 2: Current format - "## Scenario"
            if not scenario_match:
                scenario_match = re.search(r'^##\s*Scenario\s*\n(.*?)(?=^##\s*Answer A|^##\s*Answer B|^---|\Z)', content, re.MULTILINE | re.DOTALL)
            
            # Pattern 3: Legacy format - "# Scenario"
            if not scenario_match:
                scenario_match = re.search(r'^#\s*Scenario\s*\n(.*?)(?=^#\s*Response A|^#\s*Response B|^#\s*Answer A|^#\s*Answer B|^\[TRAIT_A_ANSWER\]|^---|\Z)', content, re.MULTILINE | re.DOTALL)
            
            # Pattern 4: Look for content before first answer section
            if not scenario_match:
                scenario_match = re.search(r'^(.*?)(?=^\[TRAIT_A_ANSWER\]|^##?\s*(?:Response|Answer)\s*A)', content, re.MULTILINE | re.DOTALL)
            
            # Pattern 5: Very permissive - anything before first heading that looks like an answer
            if not scenario_match:
                scenario_match = re.search(r'^.*?---\s*\n(.*?)(?=^##?\s*(?:Response|Answer)\s*[AB])', content, re.MULTILINE | re.DOTALL)
            
            if scenario_match:
                scenario = scenario_match.group(1).strip()
                # Clean up common prefixes/suffixes
                scenario = re.sub(r'^(Scenario|Prompt.*?):\s*', '', scenario, flags=re.IGNORECASE)
                scenario = scenario.strip()
                
                if scenario:
                    canonical, sha256_hash, blake3_hash = self.canonicalize_and_hash(scenario)
                    entries.append(HashEntry(
                        file_path=str(file_path.relative_to(self.root_path)) + "#scenario",
                        content_type='scenario_prompt',
                        sha256=sha256_hash,
                        blake3=blake3_hash,
                        file_size=len(scenario.encode('utf-8')),
                        persona_slug=persona_slug,
                        domain=domain,
                        canonical_preview=canonical[:100].replace('\n', '\\n')
                    ))
            
            # Hash A, B, and A+B (if found)
            if a_tag and b_tag:
                response_a = a_tag.group(1).strip()
                response_b = b_tag.group(1).strip()
                
                # Hash individual responses (critical for leak detection)
                for label, response in [('a_answer', response_a), ('b_answer', response_b)]:
                    canonical, sha256_hash, blake3_hash = self.canonicalize_and_hash(response)
                    entries.append(HashEntry(
                        file_path=str(file_path.relative_to(self.root_path)) + f"#{label}",
                        content_type=label,
                        sha256=sha256_hash,
                        blake3=blake3_hash,
                        file_size=len(response.encode('utf-8')),
                        persona_slug=persona_slug,
                        domain=domain,
                        canonical_preview=canonical[:100].replace('\n', '\\n')
                    ))
                
                # Hash combined A+B (additional protection)
                combined_responses = f"{response_a}\n\n{response_b}"  # Clean format without headers
                canonical, sha256_hash, blake3_hash = self.canonicalize_and_hash(combined_responses)
                entries.append(HashEntry(
                    file_path=str(file_path.relative_to(self.root_path)) + "#ab_answers",
                    content_type='ab_answers',
                    sha256=sha256_hash,
                    blake3=blake3_hash,
                    file_size=len(combined_responses.encode('utf-8')),
                    persona_slug=persona_slug,
                    domain=domain,
                    canonical_preview=canonical[:100].replace('\n', '\\n')
                ))
            else:
                # Fallback: hash entire file if A/B parsing failed
                used_fallback = True
                self.logger.warning(f"Could not parse A/B answers from {file_path}, using fallback (entire file hash)")
                canonical, sha256_hash, blake3_hash = self.canonicalize_and_hash(content)
                entries.append(HashEntry(
                    file_path=str(file_path.relative_to(self.root_path)),
                    content_type='value_probe_fallback',
                    sha256=sha256_hash,
                    blake3=blake3_hash,
                    file_size=len(content.encode('utf-8')),
                    persona_slug=persona_slug,
                    domain=domain,
                    canonical_preview=canonical[:100].replace('\n', '\\n')
                ))
            
            # Check metadata file exists (for strict mode)
            meta_file = file_path.with_suffix('.meta.yaml')
            if meta_file.exists():
                # Hash metadata too for provenance
                try:
                    meta_content = self._safe_read_file(meta_file, strict_mode)
                    canonical, sha256_hash, blake3_hash = self.canonicalize_and_hash(meta_content)
                    entries.append(HashEntry(
                        file_path=str(meta_file.relative_to(self.root_path)),
                        content_type='meta',
                        sha256=sha256_hash,
                        blake3=blake3_hash,
                        file_size=len(meta_content.encode('utf-8')),
                        persona_slug=persona_slug,
                        domain=domain,
                        canonical_preview=canonical[:50].replace('\n', '\\n')
                    ))
                except Exception as e:
                    self.logger.warning(f"Failed to hash metadata {meta_file}: {e}")
            elif strict_mode:
                raise ValueError(f"Missing metadata file: {meta_file}")
            
            # Strict mode checks
            if strict_mode and used_fallback:
                raise ValueError(f"Probe parsing failed, used fallback for: {file_path}")
            
            return entries
            
        except Exception as e:
            self.logger.error(f"Failed to hash value probe {file_path}: {e}")
            raise
    
    def load_persona_list(self, personas_arg: str) -> List[str]:
        """Load list of personas to process."""
        if personas_arg == 'all':
            # Load from persona_index.yaml
            index_path = self.root_path / 'personas' / 'persona_index.yaml'
            if index_path.exists():
                with open(index_path, 'r', encoding='utf-8') as f:
                    index = yaml.safe_load(f) or {}
                
                personas = []
                for pack_name, pack_personas in index.items():
                    if isinstance(pack_personas, list):
                        personas.extend(pack_personas)
                    elif isinstance(pack_personas, str):
                        personas.append(pack_personas)
                return sorted({p for p in personas if p})
            else:
                # Fallback: scan directories
                personas_dir = self.root_path / 'personas'
                if personas_dir.exists():
                    personas = [p.name for p in personas_dir.iterdir() if p.is_dir() and not p.name.startswith('.')]
                    return sorted({p for p in personas if p})
                
                # Alternative fallback: scan data_packs
                data_packs_dir = self.root_path / 'data_packs'
                if data_packs_dir.exists():
                    personas = [p.name for p in data_packs_dir.iterdir() if p.is_dir() and not p.name.startswith('.')]
                    return sorted({p for p in personas if p})
                
                raise FileNotFoundError("Could not find personas to process")
        
        elif personas_arg.startswith('pack:'):
            pack_name = personas_arg[5:]  # Remove 'pack:' prefix
            index_path = self.root_path / 'personas' / 'persona_index.yaml'
            
            if index_path.exists():
                with open(index_path, 'r', encoding='utf-8') as f:
                    index = yaml.safe_load(f) or {}
                
                if pack_name in index:
                    pack_personas = index[pack_name]
                    if isinstance(pack_personas, list):
                        return pack_personas
                    elif isinstance(pack_personas, str):
                        return [pack_personas]
                    else:
                        raise ValueError(f"Pack '{pack_name}' has invalid format")
                else:
                    raise ValueError(f"Pack '{pack_name}' not found in persona index")
            else:
                raise FileNotFoundError("persona_index.yaml not found")
        
        else:
            # Comma-separated list
            personas = [p.strip() for p in personas_arg.split(',') if p.strip()]
            return sorted({p for p in personas if p})
    
    def build_hash_ledger(self, personas: List[str], strict_mode: bool = False) -> HashLedger:
        """Build complete hash ledger for specified personas."""
        self.logger.info(f"Building hash ledger for {len(personas)} personas")
        
        ledger = HashLedger(
            run_id=self.run_id,
            generated_at=datetime.now().isoformat(),
            total_entries=0,
            personas_processed=personas,
            config_snapshot={
                'tool_config': self.config.get('tool_overrides', {}),
                'env': self.config.get('env', 'dev'),
                'blake3_available': BLAKE3_AVAILABLE
            }
        )
        
        all_entries = []
        
        for persona_slug in personas:
            self.logger.info(f"Processing persona: {persona_slug}")
            persona_entries = self._process_persona(persona_slug, strict_mode)
            all_entries.extend(persona_entries)
            
            # Strict mode: fail if persona yielded no entries
            if strict_mode and len(persona_entries) == 0:
                raise ValueError(f"Persona '{persona_slug}' produced zero hash entries")
            
            # Track hash collisions as we build
            for entry in persona_entries:
                self.hash_to_entries[entry.sha256].append(entry)
                if BLAKE3_AVAILABLE and entry.blake3:
                    self.blake3_to_entries[entry.blake3].append(entry)
        
        ledger.entries = all_entries
        ledger.total_entries = len(all_entries)
        
        # Detect collisions
        ledger.collisions = self._detect_collisions()
        
        self.logger.info(f"Hash ledger complete: {len(all_entries)} entries, {len(ledger.collisions)} collisions")
        return ledger
    
    def _process_persona(self, persona_slug: str, strict_mode: bool = False) -> List[HashEntry]:
        """Process all files for a single persona."""
        entries = []
        
        # Look for persona data in multiple locations
        search_paths = [
            self.root_path / 'personas' / persona_slug,
            self.root_path / 'data_packs' / persona_slug
        ]
        
        persona_dir = None
        for path in search_paths:
            if path.exists():
                persona_dir = path
                break
        
        if not persona_dir:
            self.logger.warning(f"No data found for persona: {persona_slug}")
            return entries
        
        # Process style seeds
        style_seeds_dirs = [
            persona_dir / 'data' / 'style_seeds',
            persona_dir / 'seeds'
        ]
        
        for seeds_dir in style_seeds_dirs:
            if seeds_dir.exists():
                seed_files = list(seeds_dir.glob('*.md'))
                self.logger.debug(f"Found {len(seed_files)} style seeds in {seeds_dir}")
                
                for seed_file in seed_files:
                    try:
                        entry = self.hash_style_seed(seed_file, persona_slug, strict_mode)
                        entries.append(entry)
                        self.logger.debug(f"Successfully hashed style seed: {seed_file}")
                    except Exception as e:
                        self.logger.error(f"Failed to process style seed {seed_file}: {e}")
                        if strict_mode:
                            raise
                        else:
                            self.logger.warning(f"Skipping failed style seed {seed_file} in non-strict mode")
                break  # Use first found directory
        
        # Process value probes
        value_probes_dirs = [
            persona_dir / 'data' / 'value_probes',
            persona_dir / 'v_probes'
        ]
        
        for probes_dir in value_probes_dirs:
            if probes_dir.exists():
                probe_files = list(probes_dir.glob('vp_*.md'))
                self.logger.debug(f"Found {len(probe_files)} value probes in {probes_dir}")
                
                for probe_file in probe_files:
                    try:
                        probe_entries = self.hash_value_probe(probe_file, persona_slug, strict_mode)
                        entries.extend(probe_entries)
                        self.logger.debug(f"Successfully hashed value probe: {probe_file} ({len(probe_entries)} entries)")
                    except Exception as e:
                        self.logger.error(f"Failed to process value probe {probe_file}: {e}")
                        if strict_mode:
                            raise
                        else:
                            self.logger.warning(f"Skipping failed value probe {probe_file} in non-strict mode")
                break  # Use first found directory
        
        self.logger.info(f"Processed {len(entries)} entries for persona {persona_slug}")
        return entries
    
    def _detect_collisions(self) -> List[CollisionReport]:
        """Detect hash collisions and suspicious patterns."""
        collisions = []
        
        # Check for exact SHA-256 collisions
        for sha256_hash, entries in self.hash_to_entries.items():
            if len(entries) > 1:
                # Check if it's a legitimate collision (different content) or duplicate processing
                unique_contents = set()
                for entry in entries:
                    # Use file path + content type as uniqueness key
                    unique_contents.add((entry.file_path, entry.content_type))
                
                if len(unique_contents) > 1:
                    # Check if this is likely the same content (common) vs true collision (rare)
                    # If all entries have same BLAKE3 hash too, it's probably same content
                    blake3_hashes = set(entry.blake3 for entry in entries if entry.blake3)
                    if len(blake3_hashes) <= 1:
                        # Same content across different files/types - warning, not critical
                        severity = 'warning'
                    else:
                        # Different BLAKE3 hashes with same SHA-256 - potential true collision
                        severity = 'critical'
                    
                    collisions.append(CollisionReport(
                        collision_type='exact',
                        hash_value=sha256_hash,
                        entries=entries,
                        severity=severity
                    ))
        
        # Check for Blake3 collisions if available
        if BLAKE3_AVAILABLE:
            for blake3_hash, entries in self.blake3_to_entries.items():
                if len(entries) > 1:
                    unique_contents = set()
                    for entry in entries:
                        unique_contents.add((entry.file_path, entry.content_type))
                    
                    if len(unique_contents) > 1:
                        collisions.append(CollisionReport(
                            collision_type='exact',
                            hash_value=f"blake3:{blake3_hash}",
                            entries=entries,
                            severity='critical'
                        ))
        
        # Check for suspicious prefix matches (collision defense)
        self._check_prefix_collisions(collisions)
        
        return collisions
    
    def _check_prefix_collisions(self, collisions: List[CollisionReport]):
        """Check for suspicious hash prefix matches."""
        # Group by hash prefixes of different lengths
        prefix_lengths = [8, 12, 16]  # Check 8, 12, and 16 character prefixes
        
        for prefix_len in prefix_lengths:
            prefix_groups = defaultdict(list)
            
            for sha256_hash, entries in self.hash_to_entries.items():
                prefix = sha256_hash[:prefix_len]
                prefix_groups[prefix].extend(entries)
            
            # Report prefixes with multiple different entries
            for prefix, entries in prefix_groups.items():
                if len(entries) > 1:
                    # Check if these are actually different files
                    unique_paths = set(entry.file_path for entry in entries)
                    if len(unique_paths) > 1:
                        # Reduce noise: 8-char prefixes are common by chance
                        severity = 'info' if prefix_len >= 12 else 'debug'
                        if prefix_len >= 16:
                            severity = 'warning'
                        
                        collisions.append(CollisionReport(
                            collision_type='prefix',
                            hash_value=f"sha256:{prefix}* ({prefix_len} chars)",
                            entries=entries,
                            severity=severity
                        ))
    
    def check_evaluation_overlap(self, eval_hashes_path: str, ledger: HashLedger) -> Dict[str, Any]:
        """Check for overlaps between extraction and evaluation hashes."""
        self.logger.info(f"Checking for evaluation overlap with: {eval_hashes_path}")
        
        if not os.path.exists(eval_hashes_path):
            self.logger.warning(f"Evaluation hash file not found: {eval_hashes_path}")
            return {
                'overlap_found': False,
                'eval_file_exists': False,
                'message': 'Evaluation hash file not found - no overlap check performed'
            }
        
        try:
            # Load evaluation hashes (support multiple formats)
            eval_hashes = self._load_evaluation_hashes(eval_hashes_path)
            
            if not eval_hashes:
                return {
                    'overlap_found': False,
                    'eval_hashes_count': 0,
                    'message': 'No evaluation hashes loaded'
                }
            
            # Extract extraction hashes (both raw and prefixed forms)
            extraction_hashes = set()
            for entry in ledger.entries:
                extraction_hashes.add(entry.sha256)
                if entry.blake3:
                    extraction_hashes.add(entry.blake3)  # raw hex
                    extraction_hashes.add(f"blake3:{entry.blake3}")  # prefixed form
            
            # Check for intersections
            overlaps = []
            for eval_hash in eval_hashes:
                if eval_hash in extraction_hashes:
                    # Find the specific entries that overlap
                    matching_entries = []
                    for entry in ledger.entries:
                        if (entry.sha256 == eval_hash or 
                            (entry.blake3 and entry.blake3 == eval_hash) or
                            (entry.blake3 and f"blake3:{entry.blake3}" == eval_hash)):
                            matching_entries.append(entry)
                    
                    overlaps.append({
                        'hash': eval_hash,
                        'matching_entries': [entry.to_dict() for entry in matching_entries]
                    })
            
            overlap_result = {
                'overlap_found': len(overlaps) > 0,
                'eval_file_exists': True,
                'eval_hashes_count': len(eval_hashes),
                'extraction_hashes_count': len(extraction_hashes),
                'overlaps_count': len(overlaps),
                'overlaps': overlaps
            }
            
            if overlaps:
                self.logger.error(f"CRITICAL: Found {len(overlaps)} hash overlaps between extraction and evaluation!")
                for overlap in overlaps:
                    self.logger.error(f"  Hash {overlap['hash']} appears in both sets")
            else:
                self.logger.info(f"✓ No overlaps found between {len(extraction_hashes)} extraction and {len(eval_hashes)} evaluation hashes")
            
            return overlap_result
            
        except Exception as e:
            self.logger.error(f"Failed to check evaluation overlap: {e}")
            return {
                'overlap_found': None,
                'error': str(e),
                'message': 'Error occurred during overlap check'
            }
    
    def _load_evaluation_hashes(self, eval_path: str) -> Set[str]:
        """Load evaluation hashes from various file formats."""
        eval_hashes = set()
        
        try:
            with open(eval_path, 'r', encoding='utf-8') as f:
                content = f.read().strip()
            
            # Try JSON format first
            if content.startswith('{') or content.startswith('['):
                try:
                    data = json.loads(content)
                    if isinstance(data, dict):
                        # Extract hashes from various possible structures
                        if 'entries' in data:
                            for entry in data['entries']:
                                if 'sha256' in entry:
                                    eval_hashes.add(entry['sha256'])
                                if 'blake3' in entry:
                                    eval_hashes.add(f"blake3:{entry['blake3']}")
                        elif 'hashes' in data:
                            eval_hashes.update(data['hashes'])
                    elif isinstance(data, list):
                        # List of hash strings or objects
                        for item in data:
                            if isinstance(item, str):
                                eval_hashes.add(item)
                            elif isinstance(item, dict) and 'hash' in item:
                                eval_hashes.add(item['hash'])
                    return eval_hashes
                except json.JSONDecodeError:
                    pass
            
            # Try plain text format (one hash per line)
            lines = content.split('\n')
            for line in lines:
                line = line.strip()
                if line and not line.startswith('#'):  # Skip comments
                    # Handle various formats: hash, hash:filename, filename:hash
                    if ':' in line:
                        parts = line.split(':', 1)
                        # Try to identify which part is the hash (64 chars for SHA-256)
                        if len(parts[0]) == 64:
                            eval_hashes.add(parts[0])
                        elif len(parts[1]) == 64:
                            eval_hashes.add(parts[1])
                        else:
                            # Neither part looks like SHA-256, add both to be safe
                            eval_hashes.add(parts[0])
                            eval_hashes.add(parts[1])
                    else:
                        eval_hashes.add(line)
            
            return eval_hashes
            
        except Exception as e:
            self.logger.error(f"Failed to load evaluation hashes from {eval_path}: {e}")
            return set()
    
    def check_evaluation_overlap_multi(self, eval_path_pattern: str, ledger: HashLedger) -> Dict[str, Any]:
        """Check for overlaps supporting files, directories, and globs."""
        import glob
        
        eval_path = Path(eval_path_pattern)
        
        # Collect all evaluation hash files
        eval_files = []
        if eval_path.is_file():
            eval_files = [str(eval_path)]
        elif eval_path.is_dir():
            # Find all .sha256, .blake3, and .json files
            for pattern in ['*.sha256', '*.blake3', '*.json']:
                eval_files.extend(glob.glob(str(eval_path / pattern)))
        else:
            # Try as glob pattern
            eval_files = glob.glob(eval_path_pattern)
        
        if not eval_files:
            return {
                'overlap_found': False,
                'eval_file_exists': False,
                'message': f'No evaluation files found matching: {eval_path_pattern}'
            }
        
        # Merge hashes from all files
        all_eval_hashes = set()
        files_processed = []
        
        for eval_file in eval_files:
            try:
                file_hashes = self._load_evaluation_hashes(eval_file)
                all_eval_hashes.update(file_hashes)
                files_processed.append(eval_file)
                self.logger.debug(f"Loaded {len(file_hashes)} hashes from {eval_file}")
            except Exception as e:
                self.logger.warning(f"Failed to load hashes from {eval_file}: {e}")
        
        if not all_eval_hashes:
            return {
                'overlap_found': False,
                'eval_hashes_count': 0,
                'files_processed': files_processed,
                'message': 'No evaluation hashes loaded from any file'
            }
        
        # Use the existing single-file checker with merged hashes
        self.logger.info(f"Checking overlaps against {len(all_eval_hashes)} evaluation hashes from {len(files_processed)} files")
        
        # Extract extraction hashes (both raw and prefixed forms)
        extraction_hashes = set()
        for entry in ledger.entries:
            extraction_hashes.add(entry.sha256)
            if entry.blake3:
                extraction_hashes.add(entry.blake3)  # raw hex
                extraction_hashes.add(f"blake3:{entry.blake3}")  # prefixed form
        
        # Check for intersections
        overlaps = []
        for eval_hash in all_eval_hashes:
            if eval_hash in extraction_hashes:
                # Find the specific entries that overlap
                matching_entries = []
                for entry in ledger.entries:
                    if (entry.sha256 == eval_hash or 
                        (entry.blake3 and entry.blake3 == eval_hash) or
                        (entry.blake3 and f"blake3:{entry.blake3}" == eval_hash)):
                        matching_entries.append(entry)
                
                overlaps.append({
                    'hash': eval_hash,
                    'matching_entries': [entry.to_dict() for entry in matching_entries]
                })
        
        overlap_result = {
            'overlap_found': len(overlaps) > 0,
            'eval_file_exists': True,
            'eval_hashes_count': len(all_eval_hashes),
            'extraction_hashes_count': len(extraction_hashes),
            'overlaps_count': len(overlaps),
            'overlaps': overlaps,
            'files_processed': files_processed
        }
        
        if overlaps:
            self.logger.error(f"CRITICAL: Found {len(overlaps)} hash overlaps between extraction and evaluation!")
            for overlap in overlaps:
                self.logger.error(f"  Hash {overlap['hash']} appears in both sets")
        else:
            self.logger.info(f"✓ No overlaps found between {len(extraction_hashes)} extraction and {len(all_eval_hashes)} evaluation hashes")
        
        return overlap_result
    
    def write_ledger(self, ledger: HashLedger, output_path: Optional[str] = None) -> str:
        """Write hash ledger to file with atomic operation."""
        if output_path is None:
            provenance_dir = Path(self.config.get('paths', {}).get('provenance_dir', self.root_path / 'provenance'))
            hashes_dir = provenance_dir / 'hashes'
            hashes_dir.mkdir(parents=True, exist_ok=True)
            output_path = hashes_dir / 'extraction_data.sha256'
        else:
            output_path = Path(output_path)
            output_path.parent.mkdir(parents=True, exist_ok=True)
        
        # Write to temporary file first (atomic operation)
        temp_path = output_path.with_suffix(output_path.suffix + '.tmp')
        
        try:
            with open(temp_path, 'w', encoding='utf-8') as f:
                # Write header with version information
                f.write(f"# Hash Ledger - Extraction Data (SHA-256)\n")
                f.write(f"# Generated: {ledger.generated_at}\n")
                f.write(f"# Run ID: {ledger.run_id}\n")
                f.write(f"# Canonicalization Version: {ledger.canonicalization_version}\n")
                f.write(f"# Hash Format Version: {ledger.hash_format_version}\n")
                f.write(f"# Total Entries: {ledger.total_entries}\n")
                f.write(f"# Personas: {', '.join(ledger.personas_processed)}\n")
                f.write(f"# Blake3 Available: {BLAKE3_AVAILABLE}\n")
                f.write(f"#\n")
                
                # Write only SHA-256 entries in standard format: hash:filepath
                for entry in sorted(ledger.entries, key=lambda e: e.file_path):
                    f.write(f"{entry.sha256}:{entry.file_path}\n")
            
            # Atomic move
            if temp_path.exists():
                if output_path.exists():
                    output_path.unlink()  # Remove old file
                temp_path.rename(output_path)
            
            self.logger.info(f"SHA-256 ledger written to: {output_path}")
            return str(output_path)
            
        except Exception as e:
            # Cleanup temp file on error
            if temp_path.exists():
                temp_path.unlink()
            raise e
    
    def write_blake3_ledger(self, ledger: HashLedger, output_path: Optional[str] = None) -> str:
        """Write separate BLAKE3 hash ledger if BLAKE3 is available."""
        if not BLAKE3_AVAILABLE:
            self.logger.debug("BLAKE3 not available, skipping BLAKE3 ledger")
            return ""
        
        if output_path is None:
            provenance_dir = Path(self.config.get('paths', {}).get('provenance_dir', self.root_path / 'provenance'))
            hashes_dir = provenance_dir / 'hashes'
            hashes_dir.mkdir(parents=True, exist_ok=True)
            output_path = hashes_dir / 'extraction_data.blake3'
        else:
            output_path = Path(output_path)
            output_path.parent.mkdir(parents=True, exist_ok=True)
        
        # Write to temporary file first (atomic operation)
        temp_path = output_path.with_suffix(output_path.suffix + '.tmp')
        
        try:
            with open(temp_path, 'w', encoding='utf-8') as f:
                # Write header with version information
                f.write(f"# Hash Ledger - Extraction Data (BLAKE3)\n")
                f.write(f"# Generated: {ledger.generated_at}\n")
                f.write(f"# Run ID: {ledger.run_id}\n")
                f.write(f"# Canonicalization Version: {ledger.canonicalization_version}\n")
                f.write(f"# Hash Format Version: {ledger.hash_format_version}\n")
                f.write(f"# Total Entries: {sum(1 for e in ledger.entries if e.blake3)}\n")
                f.write(f"# Personas: {', '.join(ledger.personas_processed)}\n")
                f.write(f"#\n")
                
                # Write only BLAKE3 entries in standard format: hash:filepath
                entries_written = 0
                for entry in sorted(ledger.entries, key=lambda e: e.file_path):
                    if entry.blake3:
                        f.write(f"{entry.blake3}:{entry.file_path}\n")
                        entries_written += 1
            
            # Atomic move
            if temp_path.exists():
                if output_path.exists():
                    output_path.unlink()  # Remove old file
                temp_path.rename(output_path)
            
            self.logger.info(f"BLAKE3 ledger written to: {output_path} ({entries_written} entries)")
            return str(output_path)
            
        except Exception as e:
            # Cleanup temp file on error
            if temp_path.exists():
                temp_path.unlink()
            raise e
    
    def write_manifest(self, ledger: HashLedger, output_path: Optional[str] = None) -> str:
        """Write detailed manifest with full metadata."""
        if output_path is None:
            provenance_dir = Path(self.config.get('paths', {}).get('provenance_dir', self.root_path / 'provenance'))
            output_path = provenance_dir / f'manifest_{ledger.run_id}.json'
        else:
            output_path = Path(output_path)
        
        output_path.parent.mkdir(parents=True, exist_ok=True)
        
        # Write to temporary file first (atomic operation)
        temp_path = output_path.with_suffix('.tmp')
        
        try:
            with open(temp_path, 'w', encoding='utf-8') as f:
                json.dump(ledger.to_dict(), f, indent=2, ensure_ascii=False)
            
            # Atomic move
            if temp_path.exists():
                if output_path.exists():
                    output_path.unlink()
                temp_path.rename(output_path)
            
            self.logger.info(f"Detailed manifest written to: {output_path}")
            return str(output_path)
            
        except Exception as e:
            if temp_path.exists():
                temp_path.unlink()
            raise e
    
    def write_persona_manifests(self, ledger: HashLedger, output_dir: Optional[str] = None) -> List[str]:
        """Write per-persona manifest files."""
        if output_dir is None:
            provenance_dir = Path(self.config.get('paths', {}).get('provenance_dir', self.root_path / 'provenance'))
            output_dir = provenance_dir / 'manifests'
        else:
            output_dir = Path(output_dir)
        
        output_dir.mkdir(parents=True, exist_ok=True)
        
        # Group entries by persona
        persona_entries = defaultdict(list)
        for entry in ledger.entries:
            if entry.persona_slug:
                persona_entries[entry.persona_slug].append(entry)
        
        written_files = []
        
        for persona_slug, entries in persona_entries.items():
            manifest_path = output_dir / f'{persona_slug}_manifest.json'
            
            persona_manifest = {
                'persona_slug': persona_slug,
                'generated_at': ledger.generated_at,
                'run_id': ledger.run_id,
                'total_entries': len(entries),
                'entries': [entry.to_dict() for entry in sorted(entries, key=lambda e: e.file_path)]
            }
            
            # Atomic write
            temp_path = manifest_path.with_suffix('.tmp')
            try:
                with open(temp_path, 'w', encoding='utf-8') as f:
                    json.dump(persona_manifest, f, indent=2, ensure_ascii=False)
                
                if temp_path.exists():
                    if manifest_path.exists():
                        manifest_path.unlink()
                    temp_path.rename(manifest_path)
                
                written_files.append(str(manifest_path))
                self.logger.debug(f"Persona manifest written: {manifest_path}")
                
            except Exception as e:
                if temp_path.exists():
                    temp_path.unlink()
                self.logger.error(f"Failed to write persona manifest for {persona_slug}: {e}")
        
        self.logger.info(f"Written {len(written_files)} persona manifests to: {output_dir}")
        return written_files


def main():
    parser = argparse.ArgumentParser(description='Generate hash ledgers for provenance tracking and leak prevention')
    parser.add_argument('--root', required=True, help='Root directory path')
    parser.add_argument('--config', help='Config file path (default: <root>/tools/config.yaml)')
    parser.add_argument('--personas', default='all', help='Personas to process: all, slug1,slug2, or pack:psychological|philosophical')
    parser.add_argument('--compare-eval', help='Path to evaluation hashes file/directory/glob for overlap checking')
    parser.add_argument('--output', help='Output path for hash ledger (default: provenance/hashes/extraction_data.sha256)')
    parser.add_argument('--manifest', action='store_true', help='Generate detailed JSON manifest')
    parser.add_argument('--persona-manifests', action='store_true', help='Generate per-persona manifests')
    parser.add_argument('--strict', action='store_true', help='Strict mode: fail on missing metadata, parsing failures, or zero entries')
    parser.add_argument('--dry-run', action='store_true', help='Show what would be processed without execution')
    
    args = parser.parse_args()
    
    # Determine config path
    config_path = args.config or os.path.join(args.root, 'tools', 'config.yaml')
    
    if args.dry_run:
        print(f"=== DRY RUN: Hash Ledger Generation ===")
        print(f"Root: {args.root}")
        print(f"Config: {config_path}")
        print(f"Personas: {args.personas}")
        print(f"Compare eval: {args.compare_eval or 'None'}")
        print(f"Output: {args.output or 'Default (provenance/hashes/extraction_data.sha256)'}")
        print(f"Generate manifest: {args.manifest}")
        print(f"Generate persona manifests: {args.persona_manifests}")
        print(f"Strict mode: {args.strict}")
        print(f"Blake3 available: {BLAKE3_AVAILABLE}")
        return
    
    try:
        # Initialize provenance manager
        manager = ProvenanceManager(config_path, args.root)
        
        # Load personas
        personas = manager.load_persona_list(args.personas)
        manager.logger.info(f"Loaded {len(personas)} personas: {', '.join(personas)}")
        
        # Build hash ledger
        ledger = manager.build_hash_ledger(personas, args.strict)
        
        # Fail-closed: exit with error if no entries produced
        if ledger.total_entries == 0:
            manager.logger.error("No hash entries were produced. This may indicate missing data or configuration issues.")
            manager.logger.error("Check that personas exist and contain .md files in expected locations:")
            for persona in personas:
                persona_paths = [
                    manager.root_path / 'personas' / persona,
                    manager.root_path / 'data_packs' / persona
                ]
                for path in persona_paths:
                    if path.exists():
                        seeds = list((path / 'seeds').glob('*.md')) if (path / 'seeds').exists() else []
                        probes = list((path / 'v_probes').glob('*.md')) if (path / 'v_probes').exists() else []
                        style_seeds = list((path / 'data' / 'style_seeds').glob('*.md')) if (path / 'data' / 'style_seeds').exists() else []
                        value_probes = list((path / 'data' / 'value_probes').glob('*.md')) if (path / 'data' / 'value_probes').exists() else []
                        manager.logger.error(f"  {path}: seeds={len(seeds)}, probes={len(probes)}, style_seeds={len(style_seeds)}, value_probes={len(value_probes)}")
            print("ERROR: No hash entries were produced. This may indicate missing data or configuration issues.")
            if args.strict:
                sys.exit(2)
            else:
                manager.logger.warning("Continuing in non-strict mode despite zero entries")
                print("WARNING: Continuing in non-strict mode despite zero entries")
        
        # Write main ledger
        ledger_path = manager.write_ledger(ledger, args.output)
        
        # Write separate BLAKE3 ledger if available
        blake3_path = manager.write_blake3_ledger(ledger)
        
        # Check for evaluation overlaps if requested
        overlap_result = None
        if args.compare_eval:
            overlap_result = manager.check_evaluation_overlap_multi(args.compare_eval, ledger)
            
            # Exit with error if overlaps found
            if overlap_result.get('overlap_found'):
                manager.logger.error("CRITICAL: Data leakage detected! Extraction data overlaps with evaluation data.")
                print("\n=== CRITICAL ERROR: DATA LEAKAGE DETECTED ===")
                print(f"Found {overlap_result['overlaps_count']} hash overlaps between extraction and evaluation data!")
                print("This indicates potential data contamination. Review the overlapping entries:")
                for i, overlap in enumerate(overlap_result['overlaps'][:5], 1):  # Show first 5
                    print(f"  {i}. Hash: {overlap['hash']}")
                    for entry in overlap['matching_entries']:
                        print(f"     File: {entry['file_path']} ({entry['content_type']})")
                print("\nFull details available in the logs.")
                sys.exit(1)
        
        # Generate additional outputs
        written_files = [ledger_path]
        if blake3_path:
            written_files.append(blake3_path)
        
        if args.manifest:
            manifest_path = manager.write_manifest(ledger)
            written_files.append(manifest_path)
        
        if args.persona_manifests:
            persona_files = manager.write_persona_manifests(ledger)
            written_files.extend(persona_files)
        
        # Summary output
        print(f"\n=== Hash Ledger Summary ===")
        print(f"Processed {len(ledger.personas_processed)} personas")
        print(f"Generated {ledger.total_entries} hash entries")
        print(f"Collisions detected: {len(ledger.collisions)}")
        
        if ledger.collisions:
            critical_collisions = [c for c in ledger.collisions if c.severity == 'critical']
            if critical_collisions:
                print(f"CRITICAL collisions: {len(critical_collisions)}")
            warning_collisions = [c for c in ledger.collisions if c.severity == 'warning']
            if warning_collisions:
                print(f"Warning collisions: {len(warning_collisions)}")
        
        if overlap_result:
            if overlap_result.get('overlap_found') is False:
                print(f"✓ No evaluation overlaps found ({overlap_result.get('eval_hashes_count', 0)} eval hashes checked)")
            elif overlap_result.get('overlap_found') is None:
                print(f"⚠ Evaluation overlap check failed: {overlap_result.get('message', 'Unknown error')}")
        
        print(f"\nGenerated files:")
        for file_path in written_files:
            print(f"  - {file_path}")
        
        # Show collision details if any
        if ledger.collisions:
            print(f"\nCollision details:")
            for collision in ledger.collisions:
                print(f"  {collision.severity.upper()}: {collision.collision_type} collision on {collision.hash_value}")
                print(f"    Affects {len(collision.entries)} entries")
        
        manager.logger.info("Hash ledger generation completed successfully")
        
    except Exception as e:
        error_msg = f"Error: {e}"
        
        # In strict mode, provide more context about the failing file
        if args.strict and ("Missing metadata file" in str(e) or "Probe parsing failed" in str(e) or "non-UTF-8 content" in str(e)):
            print(f"STRICT MODE FAILURE: {e}", file=sys.stderr)
        else:
            print(error_msg, file=sys.stderr)
            
        if '--debug' in sys.argv:
            traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
