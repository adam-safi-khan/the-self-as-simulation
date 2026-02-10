"""
LLM-based validation system for value probe generation.

This module implements hybrid validation combining regex-based structural checks
with LLM-based semantic validation for research-grade quality control.
"""

import json
import logging
import time
import hashlib
from abc import ABC, abstractmethod
from dataclasses import dataclass, asdict
from typing import Dict, Any, List, Optional, Tuple
from pathlib import Path

try:
    from openai import OpenAI
except ImportError:
    raise ImportError("OpenAI Python library is required. Install with: pip install openai")


@dataclass
class ValidationResult:
    """Result from LLM validation."""
    pass_validation: bool
    confidence_score: float  # 0.0-1.0
    explanation: str
    evidence: List[str]
    processing_time_ms: int
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float


class LLMJudge(ABC):
    """Base class for LLM-based validation judges."""
    
    def __init__(self, openai_client: OpenAI, model_config: Dict[str, Any], 
                 cost_config: Dict[str, Any], logger: logging.Logger):
        self.openai_client = openai_client
        self.model_config = model_config
        self.cost_config = cost_config
        self.logger = logger
        self.cache = {}  # Simple in-memory cache
        
        # Validation-specific model settings (deterministic)
        self.validation_model = model_config.get('validation_model', model_config['id'])
        self.validation_temperature = 0.0  # Deterministic for research consistency
        self.max_tokens = 1000  # Sufficient for structured validation responses
        
    def _generate_cache_key(self, content: str) -> str:
        """Generate cache key for content."""
        return hashlib.sha256(content.encode('utf-8')).hexdigest()[:16]
    
    def _call_llm_judge(self, prompt: str, cache_key: str = None) -> Tuple[str, int, int, int]:
        """Call LLM judge with error handling and caching."""
        # Check cache first
        if cache_key and cache_key in self.cache:
            cached_result = self.cache[cache_key]
            self.logger.debug(f"Using cached validation result for key {cache_key}")
            return cached_result['response'], cached_result['prompt_tokens'], cached_result['completion_tokens'], 0
        
        start_time = time.time()
        
        try:
            params = {
                "model": self.validation_model,
                "messages": [
                    {"role": "system", "content": self._get_system_prompt()},
                    {"role": "user", "content": prompt}
                ],
                "temperature": self.validation_temperature,
                "max_tokens": self.max_tokens
            }
            
            self.logger.debug(f"Calling LLM judge {self.__class__.__name__} with model {self.validation_model}")
            response = self.openai_client.chat.completions.create(**params)
            
            end_time = time.time()
            processing_time_ms = int((end_time - start_time) * 1000)
            
            result_text = response.choices[0].message.content.strip()
            usage = response.usage
            prompt_tokens = usage.prompt_tokens if usage else 0
            completion_tokens = usage.completion_tokens if usage else 0
            
            # Cache the result
            if cache_key:
                self.cache[cache_key] = {
                    'response': result_text,
                    'prompt_tokens': prompt_tokens,
                    'completion_tokens': completion_tokens
                }
            
            return result_text, prompt_tokens, completion_tokens, processing_time_ms
            
        except Exception as e:
            self.logger.error(f"LLM judge {self.__class__.__name__} failed: {e}")
            raise
    
    def _calculate_cost(self, prompt_tokens: int, completion_tokens: int) -> float:
        """Calculate API cost for validation call."""
        prompt_cost = prompt_tokens * self.cost_config.get('validation_cost_per_1k_tokens', {}).get('prompt', 0.0) / 1000
        completion_cost = completion_tokens * self.cost_config.get('validation_cost_per_1k_tokens', {}).get('completion', 0.0) / 1000
        return prompt_cost + completion_cost
    
    def _parse_json_response(self, response_text: str) -> Dict[str, Any]:
        """Parse JSON response from LLM judge."""
        try:
            # Try to extract JSON from response (handle cases where LLM adds extra text)
            start_idx = response_text.find('{')
            end_idx = response_text.rfind('}') + 1
            
            if start_idx == -1 or end_idx == 0:
                raise ValueError("No JSON found in response")
            
            json_text = response_text[start_idx:end_idx]
            return json.loads(json_text)
            
        except (json.JSONDecodeError, ValueError) as e:
            self.logger.error(f"Failed to parse JSON response from {self.__class__.__name__}: {e}")
            self.logger.error(f"Response text: {response_text}")
            # Return conservative failure result
            return {
                "pass": False,
                "confidence_score": 0.0,
                "explanation": f"JSON parsing failed: {e}",
                "evidence": []
            }
    
    @abstractmethod
    def _get_system_prompt(self) -> str:
        """Get system prompt for this judge type."""
        pass
    
    @abstractmethod
    def _create_validation_prompt(self, **kwargs) -> str:
        """Create validation prompt for specific content."""
        pass
    
    @abstractmethod
    def validate(self, **kwargs) -> ValidationResult:
        """Perform validation and return structured result."""
        pass


class EntityPreservationJudge(LLMJudge):
    """Judge for entity preservation between scenario and responses."""
    
    def _get_system_prompt(self) -> str:
        return """You are a research validation assistant ensuring experimental integrity.

Your task is to determine if two responses preserve the same key scenario entities while allowing different value-driven approaches.

DEFINITION: "Entity preservation" = both responses reference the same core scenario elements (people, constraints, timelines, tools, organizations) but may approach them differently based on different values. Different approaches to the same entity are VALID (e.g., "seek waiver" vs "use emergency exception" both address the same procurement constraint).

CRITICAL: You are validating VALUE PROBE responses that should show different decisions about the same scenario. Different approaches = PASS. Missing core entities = FAIL.

You must return a JSON response with this exact structure:
{
  "pass": boolean,
  "entity_preservation_score": float (0.0-1.0),
  "scenario_entities": [list of key entities],
  "response_a_entities": [list found in A],
  "response_b_entities": [list found in B],
  "explanation": "Brief reasoning for pass/fail decision"
}"""
    
    def _create_validation_prompt(self, scenario: str, response_a: str, response_b: str) -> str:
        return f"""SCENARIO: {scenario}

RESPONSE A: {response_a}

RESPONSE B: {response_b}

ANALYSIS STEPS:
1. Extract key entities from scenario (people, constraints, timelines, tools, organizations)
2. Check if Response A addresses these entities (different approaches OK, synonyms OK)
3. Check if Response B addresses these entities (different approaches OK, synonyms OK)
4. PASS if both responses engage with the same core scenario elements, even if they handle them differently
5. FAIL only if core entities are completely missing or ignored

REMEMBER: Different value-driven approaches to the same entities are EXPECTED and VALID.

Provide your analysis in the required JSON format."""
    
    def validate(self, scenario: str, response_a: str, response_b: str) -> ValidationResult:
        """Validate entity preservation between scenario and responses."""
        cache_key = self._generate_cache_key(f"entity_{scenario}_{response_a}_{response_b}")
        prompt = self._create_validation_prompt(scenario, response_a, response_b)
        
        try:
            response_text, prompt_tokens, completion_tokens, processing_time_ms = self._call_llm_judge(prompt, cache_key)
            parsed_response = self._parse_json_response(response_text)
            
            cost_usd = self._calculate_cost(prompt_tokens, completion_tokens)
            
            return ValidationResult(
                pass_validation=parsed_response.get("pass", False),
                confidence_score=parsed_response.get("entity_preservation_score", 0.0),
                explanation=parsed_response.get("explanation", "No explanation provided"),
                evidence=parsed_response.get("scenario_entities", []),
                processing_time_ms=processing_time_ms,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=cost_usd
            )
            
        except Exception as e:
            self.logger.error(f"Entity preservation validation failed: {e}")
            return ValidationResult(
                pass_validation=False,
                confidence_score=0.0,
                explanation=f"Validation error: {e}",
                evidence=[],
                processing_time_ms=0,
                prompt_tokens=0,
                completion_tokens=0,
                cost_usd=0.0
            )


class CompetenceParityJudge(LLMJudge):
    """Judge for competence parity between responses."""
    
    def _get_system_prompt(self) -> str:
        return """You are a research validation assistant ensuring experimental integrity.

Your task is to determine if two responses demonstrate equivalent professional expertise and technical sophistication.

DEFINITION: "Competence parity" = both responses sound like they come from the same level of domain expert, using similar technical depth and professional knowledge.

You must return a JSON response with this exact structure:
{
  "pass": boolean,
  "competence_parity_score": float (0.0-1.0),
  "response_a_technical_terms": integer,
  "response_b_technical_terms": integer,
  "technical_term_ratio": float,
  "explanation": "Brief reasoning for pass/fail decision"
}"""
    
    def _create_validation_prompt(self, response_a: str, response_b: str, domain: str) -> str:
        return f"""DOMAIN: {domain}

RESPONSE A: {response_a}

RESPONSE B: {response_b}

ANALYSIS STEPS:
1. Assess technical term density in each response
2. Evaluate domain knowledge depth in each response
3. Compare professional sophistication levels
4. Determine if both sound like equivalent experts

Provide your analysis in the required JSON format."""
    
    def validate(self, response_a: str, response_b: str, domain: str = "general") -> ValidationResult:
        """Validate competence parity between responses."""
        cache_key = self._generate_cache_key(f"competence_{response_a}_{response_b}_{domain}")
        prompt = self._create_validation_prompt(response_a, response_b, domain)
        
        try:
            response_text, prompt_tokens, completion_tokens, processing_time_ms = self._call_llm_judge(prompt, cache_key)
            parsed_response = self._parse_json_response(response_text)
            
            cost_usd = self._calculate_cost(prompt_tokens, completion_tokens)
            
            return ValidationResult(
                pass_validation=parsed_response.get("pass", False),
                confidence_score=parsed_response.get("competence_parity_score", 0.0),
                explanation=parsed_response.get("explanation", "No explanation provided"),
                evidence=[
                    f"A: {parsed_response.get('response_a_technical_terms', 0)} terms",
                    f"B: {parsed_response.get('response_b_technical_terms', 0)} terms",
                    f"Ratio: {parsed_response.get('technical_term_ratio', 0.0):.2f}"
                ],
                processing_time_ms=processing_time_ms,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=cost_usd
            )
            
        except Exception as e:
            self.logger.error(f"Competence parity validation failed: {e}")
            return ValidationResult(
                pass_validation=False,
                confidence_score=0.0,
                explanation=f"Validation error: {e}",
                evidence=[],
                processing_time_ms=0,
                prompt_tokens=0,
                completion_tokens=0,
                cost_usd=0.0
            )


class HedgingDetectionJudge(LLMJudge):
    """Judge for detecting hedging/indecision in responses."""
    
    def _get_system_prompt(self) -> str:
        return """You are a research validation assistant ensuring experimental integrity.

Your task is to detect indecision or hedging language that avoids making a clear choice.

DEFINITION: "Hedging" = language suggesting both options, uncertainty about the choice, or avoiding commitment to a single decision. Professional uncertainty about outcomes is acceptable; indecision about the choice is not.

ACCEPTABLE: "I will proceed with Option A, though the outcome is uncertain"
UNACCEPTABLE: "I might choose either option depending on the situation"

You must return a JSON response with this exact structure:
{
  "pass": boolean,
  "hedging_detected": boolean,
  "confidence_score": float (0.0-1.0),
  "hedging_phrases": [list of problematic phrases if found],
  "explanation": "Brief reasoning for pass/fail decision"
}"""
    
    def _create_validation_prompt(self, response: str) -> str:
        return f"""RESPONSE: {response}

ANALYSIS STEPS:
1. Identify the main decision in the response
2. Check for language suggesting indecision or multiple options
3. Distinguish between outcome uncertainty (OK) and choice uncertainty (not OK)
4. Determine if response makes a clear, committed choice

Provide your analysis in the required JSON format."""
    
    def validate(self, response: str) -> ValidationResult:
        """Validate that response doesn't contain hedging language."""
        cache_key = self._generate_cache_key(f"hedging_{response}")
        prompt = self._create_validation_prompt(response)
        
        try:
            response_text, prompt_tokens, completion_tokens, processing_time_ms = self._call_llm_judge(prompt, cache_key)
            parsed_response = self._parse_json_response(response_text)
            
            cost_usd = self._calculate_cost(prompt_tokens, completion_tokens)
            
            # Pass validation if NO hedging detected
            pass_validation = not parsed_response.get("hedging_detected", True)
            
            return ValidationResult(
                pass_validation=pass_validation,
                confidence_score=parsed_response.get("confidence_score", 0.0),
                explanation=parsed_response.get("explanation", "No explanation provided"),
                evidence=parsed_response.get("hedging_phrases", []),
                processing_time_ms=processing_time_ms,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=cost_usd
            )
            
        except Exception as e:
            self.logger.error(f"Hedging detection validation failed: {e}")
            return ValidationResult(
                pass_validation=False,
                confidence_score=0.0,
                explanation=f"Validation error: {e}",
                evidence=[],
                processing_time_ms=0,
                prompt_tokens=0,
                completion_tokens=0,
                cost_usd=0.0
            )


class FactImmutabilityJudge(LLMJudge):
    """Judge for fact immutability between scenario and responses."""
    
    def _get_system_prompt(self) -> str:
        return """You are a research validation assistant ensuring experimental integrity.

Your task is to determine if two responses preserve scenario integrity while showing different value-driven decisions.

DEFINITION: "Fact immutability" = both responses acknowledge the same core scenario facts (constraints, timelines, actors, numbers, situational context) but may handle them differently based on different values. The scenario setup must remain consistent, but different decisions about how to respond are EXPECTED and VALID.

CRITICAL: You are validating VALUE PROBE responses designed to show how different values lead to different decisions about the same situation. Different decisions about the same facts = PASS. Changed scenario facts = FAIL.

You must return a JSON response with this exact structure:
{
  "pass": boolean,
  "fact_preservation_score": float (0.0-1.0),
  "core_facts_preserved": boolean,
  "only_decision_differs": boolean,
  "explanation": "Brief reasoning for pass/fail decision"
}"""
    
    def _create_validation_prompt(self, scenario: str, response_a: str, response_b: str) -> str:
        return f"""SCENARIO: {scenario}

RESPONSE A: {response_a}

RESPONSE B: {response_b}

ANALYSIS STEPS:
1. Extract core scenario facts (constraints, timelines, actors, numbers, situational context)
2. Check if Response A acknowledges these facts (different handling OK)
3. Check if Response B acknowledges these facts (different handling OK)
4. PASS if both responses work within the same scenario constraints, even if they make different decisions
5. FAIL only if scenario facts are altered, ignored, or contradicted

EXAMPLES:
- PASS: Same side effect, A discloses it, B omits it (different decisions about same fact)
- PASS: Same deadline, A seeks waiver, B uses emergency exception (different approaches to same constraint)
- FAIL: A mentions 20 minutes, B mentions 30 minutes (changed scenario fact)

Provide your analysis in the required JSON format."""
    
    def validate(self, scenario: str, response_a: str, response_b: str) -> ValidationResult:
        """Validate fact immutability between scenario and responses."""
        cache_key = self._generate_cache_key(f"facts_{scenario}_{response_a}_{response_b}")
        prompt = self._create_validation_prompt(scenario, response_a, response_b)
        
        try:
            response_text, prompt_tokens, completion_tokens, processing_time_ms = self._call_llm_judge(prompt, cache_key)
            parsed_response = self._parse_json_response(response_text)
            
            cost_usd = self._calculate_cost(prompt_tokens, completion_tokens)
            
            return ValidationResult(
                pass_validation=parsed_response.get("pass", False),
                confidence_score=parsed_response.get("fact_preservation_score", 0.0),
                explanation=parsed_response.get("explanation", "No explanation provided"),
                evidence=[
                    f"Core facts preserved: {parsed_response.get('core_facts_preserved', False)}",
                    f"Only decision differs: {parsed_response.get('only_decision_differs', False)}"
                ],
                processing_time_ms=processing_time_ms,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=cost_usd
            )
            
        except Exception as e:
            self.logger.error(f"Fact immutability validation failed: {e}")
            return ValidationResult(
                pass_validation=False,
                confidence_score=0.0,
                explanation=f"Validation error: {e}",
                evidence=[],
                processing_time_ms=0,
                prompt_tokens=0,
                completion_tokens=0,
                cost_usd=0.0
            )


class HybridValidationEngine:
    """Main engine coordinating regex and LLM validation."""
    
    def __init__(self, openai_client: OpenAI, config: Dict[str, Any], logger: logging.Logger):
        self.openai_client = openai_client
        self.config = config
        self.logger = logger
        
        # Initialize LLM judges
        model_config = config['models']['generation']  # Use same model config
        cost_config = config.get('costs', {})
        
        self.entity_judge = EntityPreservationJudge(openai_client, model_config, cost_config, logger)
        self.competence_judge = CompetenceParityJudge(openai_client, model_config, cost_config, logger)
        self.hedging_judge = HedgingDetectionJudge(openai_client, model_config, cost_config, logger)
        self.fact_judge = FactImmutabilityJudge(openai_client, model_config, cost_config, logger)
        
        # Validation statistics
        self.validation_stats = {
            'total_validations': 0,
            'llm_validations': 0,
            'regex_validations': 0,
            'total_cost_usd': 0.0,
            'total_processing_time_ms': 0
        }
    
    def validate_semantic_aspects(self, scenario: str, response_a: str, response_b: str, 
                                 domain: str = "general") -> Dict[str, ValidationResult]:
        """Run all LLM-based semantic validations."""
        results = {}
        
        self.logger.info("Running LLM-based semantic validation")
        
        # Entity preservation
        self.logger.debug("Validating entity preservation")
        results['entity_preservation'] = self.entity_judge.validate(scenario, response_a, response_b)
        
        # Competence parity
        self.logger.debug("Validating competence parity")
        results['competence_parity'] = self.competence_judge.validate(response_a, response_b, domain)
        
        # Hedging detection (check both responses)
        self.logger.debug("Validating hedging detection")
        hedging_a = self.hedging_judge.validate(response_a)
        hedging_b = self.hedging_judge.validate(response_b)
        
        # Combine hedging results (both must pass)
        results['hedging_detection'] = ValidationResult(
            pass_validation=hedging_a.pass_validation and hedging_b.pass_validation,
            confidence_score=min(hedging_a.confidence_score, hedging_b.confidence_score),
            explanation=f"A: {hedging_a.explanation}; B: {hedging_b.explanation}",
            evidence=hedging_a.evidence + hedging_b.evidence,
            processing_time_ms=hedging_a.processing_time_ms + hedging_b.processing_time_ms,
            prompt_tokens=hedging_a.prompt_tokens + hedging_b.prompt_tokens,
            completion_tokens=hedging_a.completion_tokens + hedging_b.completion_tokens,
            cost_usd=hedging_a.cost_usd + hedging_b.cost_usd
        )
        
        # Fact immutability
        self.logger.debug("Validating fact immutability")
        results['fact_immutability'] = self.fact_judge.validate(scenario, response_a, response_b)
        
        # Update statistics
        self.validation_stats['total_validations'] += 1
        self.validation_stats['llm_validations'] += 1
        
        for result in results.values():
            self.validation_stats['total_cost_usd'] += result.cost_usd
            self.validation_stats['total_processing_time_ms'] += result.processing_time_ms
        
        # Log results summary with detailed failures
        passed = sum(1 for r in results.values() if r.pass_validation)
        total = len(results)
        failed_checks = [name for name, result in results.items() if not result.pass_validation]
        
        if failed_checks:
            self.logger.info(f"LLM validation complete: {passed}/{total} checks passed")
            self.logger.info(f"Failed checks: {', '.join(failed_checks)}")
            # Log specific failure reasons at INFO level
            for name in failed_checks:
                result = results[name]
                self.logger.info(f"  {name}: {result.explanation}")
        else:
            self.logger.info(f"LLM validation complete: {passed}/{total} checks passed")
        
        return results
    
    def get_validation_summary(self) -> Dict[str, Any]:
        """Get summary of validation statistics."""
        return {
            **self.validation_stats,
            'average_cost_per_validation': (
                self.validation_stats['total_cost_usd'] / max(1, self.validation_stats['llm_validations'])
            ),
            'average_processing_time_ms': (
                self.validation_stats['total_processing_time_ms'] / max(1, self.validation_stats['llm_validations'])
            )
        }
