#!/usr/bin/env python3
"""
Activation extraction helpers for transformer model analysis.

Provides utilities for extracting and processing transformer activations,
implementing hooks, batch processing, and memory-efficient operations.
Supports multiple model architectures and extraction strategies.

World-class features (now actually robust in practice):
- Dtype/device-safe activation steering (bf16/fp16/fp32)
- Content-only steering with either precomputed masks or per-batch suppliers
- Memory-safe extraction via inference_mode() and no_cache paths
- Multi-arch layer resolution (Llama/Mistral/Qwen/NeoX/Gemma/Phi/generic)
- Robust hook management with automatic cleanup and safety fallbacks
"""

from __future__ import annotations
import torch
import torch.nn as nn
from transformers import PreTrainedModel
from typing import Dict, List, Any, Optional, Tuple, Callable
import logging
from contextlib import contextmanager
import numpy as np

EPS = 1e-12

class ActivationSteeringHook:
    """
    Hook for applying persona-vector steering during the forward pass.

    Notes
    -----
    - Accepts either a *static* token_mask tensor with shape (B, S),
      or a supplier callable that will be invoked at forward-time to
      produce a (B, S) mask on the correct device/shape.
    - Persona vector must be 1D of size hidden_dim.
    - All math happens in the module's output dtype (e.g., bf16/fp16).
    """

    def __init__(
        self,
        persona_vector: torch.Tensor,
        alpha: float,
        target_layer: int,
        token_mask: Optional[torch.Tensor] = None,
        token_mask_supplier: Optional[Callable[[int, int, torch.device, torch.dtype], torch.Tensor]] = None,
        logger: Optional[logging.Logger] = None,
    ):
        self.persona_vector = persona_vector  # cast later to match residual dtype/device
        self.alpha = float(alpha)
        self.target_layer = int(target_layer)
        self.token_mask = token_mask
        self._token_mask_supplier = token_mask_supplier
        self.logger = logger or logging.getLogger(__name__)
        self.activations_log: List[Dict[str, float]] = []
        self.intervention_applied = False

        # Validate persona vector dims
        if self.persona_vector.ndim != 1:
            raise ValueError(f"Persona vector must be 1D, got {tuple(self.persona_vector.shape)}")

    def set_token_mask(self, token_mask: Optional[torch.Tensor] = None) -> None:
        """Optional: update the mask after constructing the hook."""
        self.token_mask = token_mask

    def set_token_mask_supplier(
        self,
        supplier: Optional[Callable[[int, int, torch.device, torch.dtype], torch.Tensor]]
    ) -> None:
        """Optional: provide a callable to create (B,S) masks at forward time."""
        self._token_mask_supplier = supplier

    def __call__(
        self,
        module: nn.Module,
        inputs: Tuple[torch.Tensor, ...],
        output: Tuple[torch.Tensor, ...] | torch.Tensor,
    ) -> Tuple[torch.Tensor, ...] | torch.Tensor:
        """Apply steering intervention during forward pass."""
        try:
            residual_stream = output[0] if isinstance(output, tuple) else output
            # Expect (B, S, D)
            if residual_stream.ndim != 3:
                # Be maximally defensive; if the model doesn't match expectations, do nothing.
                self.logger.error(f"Unexpected tensor rank at L{self.target_layer}: {residual_stream.shape}")
                return output

            B, S, D = residual_stream.shape
            out_dev, out_dtype = residual_stream.device, residual_stream.dtype

            if self.persona_vector.numel() != D:
                raise ValueError(f"Persona dim {self.persona_vector.numel()} != hidden dim {D}")

            # Prepare intervention vector in correct dtype/device
            pvec = self.persona_vector.to(device=out_dev, dtype=out_dtype)
            intervention_vec = pvec * self.alpha  # (D,)

            # Get or build token mask
            steering_mask: torch.Tensor
            if self.token_mask is not None:
                if self.token_mask.shape != (B, S):
                    self.logger.warning(
                        f"Token mask shape {tuple(self.token_mask.shape)} != expected {(B, S)}. "
                        "Falling back to all-ones mask."
                    )
                    steering_mask = torch.ones((B, S), device=out_dev, dtype=out_dtype)
                else:
                    steering_mask = self.token_mask.to(device=out_dev, dtype=out_dtype)
            elif self._token_mask_supplier is not None:
                # Supplier builds the right-shape mask lazily
                steering_mask = self._token_mask_supplier(B, S, out_dev, out_dtype)
                if steering_mask.shape != (B, S):
                    self.logger.warning(
                        f"Supplier produced mask {tuple(steering_mask.shape)} != {(B, S)}. "
                        "Falling back to all-ones mask."
                    )
                    steering_mask = torch.ones((B, S), device=out_dev, dtype=out_dtype)
            else:
                steering_mask = torch.ones((B, S), device=out_dev, dtype=out_dtype)

            # Broadcast and add
            intervention = intervention_vec.view(1, 1, D) * steering_mask.view(B, S, 1)
            steered = residual_stream + intervention

            # Log small stats safely
            self._log_intervention_stats(residual_stream, intervention, steered)

            self.intervention_applied = True
            if isinstance(output, tuple):
                return (steered,) + output[1:]
            return steered

        except Exception as e:
            self.logger.error(f"Error in steering hook at L{self.target_layer}: {e}")
            return output  # never break the forward

    def _log_intervention_stats(
        self,
        original: torch.Tensor,
        intervention: torch.Tensor,
        steered: torch.Tensor,
    ) -> None:
        with torch.no_grad():
            o_norm = torch.norm(original, dim=-1).mean().float().item()
            i_norm = torch.norm(intervention, dim=-1).mean().float().item()
            s_norm = torch.norm(steered, dim=-1).mean().float().item()
            delta = torch.norm(steered - original).float().item()
            denom = max(torch.norm(original).float().item(), EPS)
            rel = float(delta / denom)

            stats = {
                "layer": self.target_layer,
                "alpha": float(self.alpha),
                "original_norm": float(o_norm),
                "intervention_norm": float(i_norm),
                "steered_norm": float(s_norm),
                "intervention_magnitude": float(torch.norm(intervention).float().item()),
                "relative_change": rel,
            }
            self.activations_log.append(stats)

            if len(self.activations_log) <= 5:
                self.logger.debug(
                    f"Steering L{self.target_layer}: α={self.alpha}, relΔ={rel:.4f}, "
                    f"‖intv‖={i_norm:.4f}"
                )

    def get_intervention_stats(self) -> List[Dict[str, float]]:
        return list(self.activations_log)

    def reset_stats(self) -> None:
        self.activations_log.clear()
        self.intervention_applied = False


class ActivationExtractor:
    """Efficient activation extraction system for transformer models."""

    def __init__(
        self,
        model: PreTrainedModel,
        tokenizer,
        device: torch.device,
        logger: Optional[logging.Logger] = None,
    ):
        self.model = model
        self.tokenizer = tokenizer
        self.device = device
        self.logger = logger or logging.getLogger(__name__)

        # Detect and index layers
        self.model_type = self._detect_model_architecture()
        self.layer_modules = self._get_layer_modules()

        self.logger.info(f"ActivationExtractor initialized for {self.model_type}")
        self.logger.info(f"Detected {len(self.layer_modules)} layers")

    def _detect_model_architecture(self) -> str:
        name = self.model.__class__.__name__.lower()
        if "llama" in name or "gemma" in name or "phi" in name or "mixtral" in name or "mistral" in name:
            # All use model.layers in HF
            return "model.layers"
        if "qwen" in name:
            # Qwen2 uses model.layers, original Qwen uses transformer.h
            if hasattr(self.model, 'model') and hasattr(self.model.model, 'layers'):
                return "model.layers"
            else:
                return "transformer.h"
        if "gptneox" in name or "neox" in name:
            return "gpt_neox.layers"
        # try generics later
        return "generic"

    def _get_layer_modules(self) -> List[nn.Module]:
        patterns_by_type = {
            "model.layers": ["model.layers"],
            "transformer.h": ["transformer.h"],
            "gpt_neox.layers": ["gpt_neox.layers"],
            "generic": ["transformer.h", "model.layers", "layers", "h", "encoder.layers"],
        }
        patterns = patterns_by_type.get(self.model_type, patterns_by_type["generic"])
        for pattern in patterns:
            try:
                module = self.model
                for attr in pattern.split("."):
                    module = getattr(module, attr)
                if hasattr(module, "__len__") and len(module) > 0:
                    return list(module)
            except AttributeError:
                continue
        raise ValueError(f"Could not find layer list for model type '{self.model_type}'")

    def extract_layer_activations(
        self,
        input_ids: torch.Tensor,
        attention_mask: Optional[torch.Tensor],
        target_layer: int,
    ) -> torch.Tensor:
        """Extract (B, S, D) activations at the output of a specific layer."""
        if target_layer >= len(self.layer_modules):
            raise ValueError(f"Target layer {target_layer} >= num layers {len(self.layer_modules)}")

        activations: Optional[torch.Tensor] = None
        hook_handle: Optional[Any] = None

        def activation_hook(_module, _inputs, output):
            nonlocal activations
            out = output[0] if isinstance(output, tuple) else output
            activations = out.detach().clone()

        try:
            target_module = self.layer_modules[target_layer]
            hook_handle = target_module.register_forward_hook(activation_hook)

            was_training = self.model.training
            self.model.eval()
            with torch.inference_mode():
                _ = self.model(
                    input_ids=input_ids,
                    attention_mask=attention_mask,
                    use_cache=False,
                    output_hidden_states=False,
                )
            if was_training:
                self.model.train()

            if activations is None:
                raise RuntimeError(f"No activations captured from layer {target_layer}")
            return activations
        finally:
            if hook_handle is not None:
                hook_handle.remove()

    @contextmanager
    def steering_context(
        self,
        steering_hooks: List[ActivationSteeringHook],
        token_masks: Optional[List[Optional[torch.Tensor]]] = None,
    ):
        """
        Context manager that registers all steering hooks, optionally updating their masks.

        Parameters
        ----------
        steering_hooks : list of ActivationSteeringHook
        token_masks    : optional list of (B,S) tensors to assign to hooks before forward
        """
        hook_handles = []
        try:
            # Optionally update masks
            if token_masks is not None:
                for h, m in zip(steering_hooks, token_masks):
                    h.set_token_mask(m)

            for h in steering_hooks:
                if h.target_layer >= len(self.layer_modules):
                    self.logger.warning(f"Skipping invalid layer {h.target_layer}")
                    continue
                target_module = self.layer_modules[h.target_layer]
                handle = target_module.register_forward_hook(h)
                hook_handles.append(handle)
            yield
        finally:
            for handle in hook_handles:
                handle.remove()


def create_content_token_mask(
    tokenizer,
    input_text: Optional[str] = None,
    system_prompt: str = "",
    messages: Optional[List[Dict[str, str]]] = None,
) -> Callable[[torch.Tensor], torch.Tensor]:
    """
    Build a callable mask_fn that returns a (B,S) float mask with 1s ONLY on generated content.

    Two ways to define the prompt boundary, in order of preference:
    1) Provide `messages` and rely on tokenizer.apply_chat_template(..., add_generation_prompt=True)
    2) Fallback: naive sum of tokenized system + user text (+ BOS/SEP if present)

    Returns
    -------
    mask_fn(input_ids) -> (B,S) on input_ids.device
    """
    if messages is not None and hasattr(tokenizer, "apply_chat_template"):
        prompt_ids = tokenizer.apply_chat_template(
            messages,
            add_generation_prompt=True,
            tokenize=True,
        )
        if isinstance(prompt_ids, list):
            prompt_len = len(prompt_ids)
        else:
            # some tokenizers return tensors
            prompt_len = int(prompt_ids.shape[-1])
    else:
        sys_ids = tokenizer.encode(system_prompt, add_special_tokens=False) if system_prompt else []
        usr_ids = tokenizer.encode(input_text or "", add_special_tokens=False)
        prompt_len = len(sys_ids) + len(usr_ids)
        if getattr(tokenizer, "bos_token_id", None) is not None:
            prompt_len += 1
        if system_prompt and getattr(tokenizer, "sep_token_id", None) is not None:
            prompt_len += 1

    def mask_fn(input_ids: torch.Tensor) -> torch.Tensor:
        B, S = input_ids.shape
        m = torch.zeros((B, S), device=input_ids.device, dtype=torch.float32)
        # Guard if S < prompt_len
        boundary = min(prompt_len, S)
        if S > boundary:
            m[:, boundary:] = 1
        return m

    return mask_fn


def extract_layer_activations(
    model: PreTrainedModel,
    input_ids: torch.Tensor,
    attention_mask: Optional[torch.Tensor],
    layer: int,
) -> torch.Tensor:
    """Convenience wrapper for single-layer extraction."""
    extractor = ActivationExtractor(model, tokenizer=None, device=input_ids.device)
    return extractor.extract_layer_activations(input_ids, attention_mask, layer)
