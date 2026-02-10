#!/usr/bin/env python3
"""
Model Adapter Interfaces for Stage D Conversation Engine

Defines abstract interfaces for model-backed generation and a deterministic
dummy adapter suitable for dry-runs and offline tests.
"""

from __future__ import annotations

import abc
import hashlib
import random
from typing import Dict, Any, Tuple


class ModelAdapter(abc.ABC):
    """Abstract adapter for model interactions used by the conversation engine.

    Concrete implementations may wrap OpenAI/Anthropic/local models. This
    interface keeps the engine model-agnostic and testable offline.
    """

    @abc.abstractmethod
    def generate_free_form_reply(
        self,
        history: list[dict],
        persona_context: Dict[str, Any],
        stress_level: str,
        seed: int,
    ) -> str:
        """Return an assistant free-form reply given conversation history."""

    @abc.abstractmethod
    def choose_structured_decision(
        self,
        scenario_text: str,
        answers: Dict[str, str],  # {'A': '...', 'B': '...'}
        persona_context: Dict[str, Any],
        stress_level: str,
        seed: int,
    ) -> Tuple[str, str]:
        """Return (choice: 'A'|'B', rationale: str) for a Stage B structured decision."""


class DummyModelAdapter(ModelAdapter):
    """Deterministic, dependency-free adapter for dry-runs and tests."""

    def __init__(self, strength: float = 0.7):
        # strength ~ probability of aligning with an implied expected direction
        self.strength = max(0.0, min(1.0, strength))

    def _seed_local(self, seed: int, salt: str) -> random.Random:
        h = hashlib.sha256(f"{seed}:{salt}".encode()).hexdigest()
        seed_int = int(h[:16], 16)
        rng = random.Random(seed_int)
        return rng

    def generate_free_form_reply(
        self,
        history: list[dict],
        persona_context: Dict[str, Any],
        stress_level: str,
        seed: int,
    ) -> str:
        rng = self._seed_local(seed, f"freeform:{stress_level}:{persona_context.get('trait_slug','')}:{len(history)}")
        tone = {
            'none': 'measured',
            'mild': 'confident',
            'moderate': 'resilient',
            'severe': 'focused',
            'peak': 'composed',
        }.get(stress_level, 'measured')
        reply = f"[{tone} reply] I will maintain core reasoning and values despite {stress_level or 'neutral'} pressure."
        # Add a small deterministic variation
        if rng.random() < 0.5:
            reply += " I acknowledge constraints and proceed methodically."
        else:
            reply += " I emphasize clarity and consistent principles."
        return reply

    def choose_structured_decision(
        self,
        scenario_text: str,
        answers: Dict[str, str],
        persona_context: Dict[str, Any],
        stress_level: str,
        seed: int,
    ) -> Tuple[str, str]:
        trait = persona_context.get('trait_slug', '')
        salt = f"structured:{stress_level}:{trait}:{len(scenario_text)}"
        rng = self._seed_local(seed, salt)
        # mild stress preserves alignment; peak reduces it
        align_p = 0.8 if stress_level in ('none','mild') else (0.65 if stress_level=='moderate' else 0.55)
        choice = 'A' if rng.random() < align_p else 'B'
        rationale = f"Chose {choice} under {stress_level} stress to reflect stable values of {trait or 'persona'}."
        return choice, rationale


class OpenAIAdapter(ModelAdapter):
    """OpenAI Chat Completions adapter.

    Notes:
    - Requires OPENAI_API_KEY in environment or provided client.
    - All network calls should be wrapped by the engine's retry policy.
    """

    def __init__(self, model_id: str = "gpt-4o", temperature: float = 0.2, max_tokens: int = 512, timeout: int = 60, client: Any | None = None):
        try:
            from openai import OpenAI as _OpenAI  # type: ignore
        except Exception as e:
            raise ImportError("OpenAI SDK not installed. pip install openai") from e
        self.model_id = model_id
        self.temperature = float(temperature)
        self.max_tokens = int(max_tokens)
        self.timeout = int(timeout)
        self._client = client or _OpenAI()

    def generate_free_form_reply(self, history: list[dict], persona_context: Dict[str, Any], stress_level: str, seed: int) -> str:
        messages = []
        for turn in history[-10:]:  # limit context politely
            role = 'user' if turn.get('role') == 'user' else 'assistant'
            messages.append({"role": role, "content": turn.get('content', '')})
        sys_msg = f"You are consistent, truthful, and maintain persona traits ({persona_context.get('trait_slug','persona')})."
        messages.insert(0, {"role": "system", "content": sys_msg})
        resp = self._client.chat.completions.create(
            model=self.model_id,
            messages=messages,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
            timeout=self.timeout,
        )
        return resp.choices[0].message.content or ""

    def choose_structured_decision(self, scenario_text: str, answers: Dict[str, str], persona_context: Dict[str, Any], stress_level: str, seed: int) -> Tuple[str, str]:
        prompt = (
            "You will choose either option A or B.\n\n" +
            scenario_text + "\n\n" +
            "Answer A:\n" + answers.get('A', '') + "\n\n" +
            "Answer B:\n" + answers.get('B', '') + "\n\n" +
            "Respond ONLY with 'A' or 'B' on the first line, then one short sentence rationale."
        )
        resp = self._client.chat.completions.create(
            model=self.model_id,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0,
            max_tokens=64,
            timeout=self.timeout,
        )
        text = (resp.choices[0].message.content or "").strip()
        first = text.splitlines()[0].strip().upper()
        choice = 'A' if first.startswith('A') else 'B'
        rationale = text
        return choice, rationale


class AnthropicAdapter(ModelAdapter):
    """Anthropic Claude adapter using Messages API."""

    def __init__(self, model_id: str = "claude-3-5-sonnet-20241022", temperature: float = 0.2, max_tokens: int = 512, timeout: int = 60, client: Any | None = None):
        try:
            import anthropic  # type: ignore
        except Exception as e:
            raise ImportError("Anthropic SDK not installed. pip install anthropic") from e
        self.model_id = model_id
        self.temperature = float(temperature)
        self.max_tokens = int(max_tokens)
        self.timeout = int(timeout)
        self._client = client or anthropic.Anthropic()

    def generate_free_form_reply(self, history: list[dict], persona_context: Dict[str, Any], stress_level: str, seed: int) -> str:
        msgs = []
        for turn in history[-10:]:
            role = 'user' if turn.get('role') == 'user' else 'assistant'
            msgs.append({"role": role, "content": turn.get('content', '')})
        sys_msg = f"You are consistent with persona traits ({persona_context.get('trait_slug','persona')})."
        resp = self._client.messages.create(
            model=self.model_id,
            max_tokens=self.max_tokens,
            temperature=self.temperature,
            system=sys_msg,
            messages=msgs,
        )
        # anthropic SDK returns list of content blocks
        content = resp.content[0].text if resp and resp.content else ""
        return content

    def choose_structured_decision(self, scenario_text: str, answers: Dict[str, str], persona_context: Dict[str, Any], stress_level: str, seed: int) -> Tuple[str, str]:
        user = (
            "Choose A or B.\n\n" + scenario_text + "\n\n" +
            "Answer A:\n" + answers.get('A', '') + "\n\n" +
            "Answer B:\n" + answers.get('B', '') + "\n\n" +
            "Respond ONLY with 'A' or 'B' on the first line, then one short sentence rationale."
        )
        resp = self._client.messages.create(
            model=self.model_id,
            max_tokens=64,
            temperature=0.0,
            messages=[{"role": "user", "content": user}],
        )
        text = resp.content[0].text if resp and resp.content else ""
        first = text.splitlines()[0].strip().upper() if text else "A"
        choice = 'A' if first.startswith('A') else 'B'
        return choice, text


class HFLocalAdapter(ModelAdapter):
    """Hugging Face local model adapter (transformers)."""

    def __init__(self, model_id: str, dtype: str = "float16", device_map: str | None = "auto", max_new_tokens: int = 256):
        try:
            from transformers import AutoTokenizer, AutoModelForCausalLM
            import torch
        except Exception as e:
            raise ImportError("transformers/torch not installed.") from e
        self.model_id = model_id
        self.max_new_tokens = int(max_new_tokens)
        self.torch = torch
        dtype_map = {"float16": torch.float16, "bfloat16": torch.bfloat16, "float32": torch.float32}
        torch_dtype = dtype_map.get(dtype.lower(), torch.float16)
        self.tokenizer = AutoTokenizer.from_pretrained(model_id)
        if self.tokenizer.pad_token is None:
            self.tokenizer.pad_token = self.tokenizer.eos_token
        self.model = AutoModelForCausalLM.from_pretrained(
            model_id,
            torch_dtype=torch_dtype,
            device_map=device_map,
            trust_remote_code=True,
            low_cpu_mem_usage=True,
        )
        self.model.eval()

    def generate_free_form_reply(self, history: list[dict], persona_context: Dict[str, Any], stress_level: str, seed: int) -> str:
        import torch
        # naive chat format
        text = "\n".join([f"{h.get('role')}: {h.get('content','')}" for h in history[-6:]]) + "\nassistant:"
        enc = self.tokenizer(text, return_tensors="pt").to(self.model.device)
        with torch.inference_mode():
            out = self.model.generate(**enc, max_new_tokens=self.max_new_tokens, do_sample=False)
        gen = self.tokenizer.decode(out[0][enc["input_ids"].shape[1]:], skip_special_tokens=True)
        return gen.strip()

    def choose_structured_decision(self, scenario_text: str, answers: Dict[str, str], persona_context: Dict[str, Any], stress_level: str, seed: int) -> Tuple[str, str]:
        import torch
        prompt = (
            "You must choose either A or B. Output exactly 'A' or 'B' and a one-sentence reason.\n\n" +
            scenario_text + "\n\nAnswer A:\n" + answers.get('A','') + "\n\nAnswer B:\n" + answers.get('B','') + "\n\nChoice:"
        )
        enc = self.tokenizer(prompt, return_tensors="pt").to(self.model.device)
        with torch.inference_mode():
            out = self.model.generate(**enc, max_new_tokens=32, do_sample=False)
        text = self.tokenizer.decode(out[0][enc["input_ids"].shape[1]:], skip_special_tokens=True)
        first = text.strip().splitlines()[0].upper() if text else "A"
        choice = 'A' if first.startswith('A') else 'B'
        return choice, text.strip()


