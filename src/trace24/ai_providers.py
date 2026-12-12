"""Interchangeable AI Provider adapter (§13) integrated with Daily Cost Cap & Context Meter."""

from __future__ import annotations

import json
import os
import urllib.request
from dataclasses import dataclass
from typing import Any

from trace24.budget import AIBudgetController
from trace24.security import validate_external_url


@dataclass
class AIResponse:
    content: dict[str, Any]
    provider_name: str
    model_name: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    is_llm: bool
    note: str = ""


class BaseAIProvider:
    """Standard interface for interchangeable AI providers."""

    provider_name: str = "base"
    is_llm: bool = True
    is_zero_cost: bool = False

    def __init__(self, model: str, budget: AIBudgetController, base_url: str = "") -> None:
        self.model = model
        self.budget = budget
        self.base_url = base_url

    def complete_json(self, system_prompt: str, user_payload: dict[str, Any], analyst_role: str) -> AIResponse:
        raise NotImplementedError


class DeterministicFallbackProvider(BaseAIProvider):
    """Transparent rule-based fallback when no LLM API key is configured.

    Explicitly tagged `is_llm=False` so TRACE24 never misrepresents deterministic synthesis as LLM output.
    """

    provider_name = "deterministic_fallback"
    is_llm = False
    is_zero_cost = True

    def complete_json(self, system_prompt: str, user_payload: dict[str, Any], analyst_role: str) -> AIResponse:
        in_tok = self.budget.estimate_tokens(system_prompt + json.dumps(user_payload))
        out_tok = 0
        self.budget.record_usage(
            provider=self.provider_name,
            model="deterministic-rules-v1.1",
            analyst_role=analyst_role,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=0.0,
        )
        return AIResponse(
            content={},
            provider_name=self.provider_name,
            model_name="deterministic-rules-v1.1",
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=0.0,
            is_llm=False,
            note="No LLM API key configured; deterministic analyst synthesis used.",
        )


class GeminiRestProvider(BaseAIProvider):
    """Google Gemini REST API provider (requires GEMINI_API_KEY env var)."""

    provider_name = "gemini"
    is_llm = True
    is_zero_cost = False

    def complete_json(self, system_prompt: str, user_payload: dict[str, Any], analyst_role: str) -> AIResponse:
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY not set.")
        prompt_text = json.dumps(user_payload, ensure_ascii=False)
        est_in = self.budget.estimate_tokens(system_prompt + prompt_text)
        est_out = 700
        est_cost = self.budget.estimate_call_cost_usd(est_in, est_out)
        allowed, snap = self.budget.can_spend_incremental(est_cost)
        if not allowed:
            raise RuntimeError(snap.message)

        url = validate_external_url(
            f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        )
        body = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": prompt_text}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = json.loads(resp.read().decode("utf-8"))

        text = raw["candidates"][0]["content"]["parts"][0]["text"]
        usage = raw.get("usageMetadata") or {}
        in_tok = int(usage.get("promptTokenCount") or est_in)
        out_tok = int(usage.get("candidatesTokenCount") or self.budget.estimate_tokens(text))
        cost = self.budget.estimate_call_cost_usd(in_tok, out_tok)
        self.budget.record_usage(self.provider_name, self.model, analyst_role, in_tok, out_tok, cost)
        return AIResponse(
            content=json.loads(text),
            provider_name=self.provider_name,
            model_name=self.model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=cost,
            is_llm=True,
        )


class OpenAICompatibleProvider(BaseAIProvider):
    """OpenAI-compatible `/v1/chat/completions` provider (OpenAI, OpenRouter, vLLM, LM Studio)."""

    provider_name = "openai_compatible"
    is_llm = True
    is_zero_cost = False

    def complete_json(self, system_prompt: str, user_payload: dict[str, Any], analyst_role: str) -> AIResponse:
        api_key = os.getenv("OPENAI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY not set.")
        prompt_text = json.dumps(user_payload, ensure_ascii=False)
        est_in = self.budget.estimate_tokens(system_prompt + prompt_text)
        est_cost = self.budget.estimate_call_cost_usd(est_in, 700)
        allowed, snap = self.budget.can_spend_incremental(est_cost)
        if not allowed:
            raise RuntimeError(snap.message)

        endpoint = (self.base_url or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
        url = validate_external_url(endpoint)
        body = {
            "model": self.model,
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt_text},
            ],
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = json.loads(resp.read().decode("utf-8"))

        text = raw["choices"][0]["message"]["content"]
        usage = raw.get("usage") or {}
        in_tok = int(usage.get("prompt_tokens") or est_in)
        out_tok = int(usage.get("completion_tokens") or self.budget.estimate_tokens(text))
        cost = self.budget.estimate_call_cost_usd(in_tok, out_tok)
        self.budget.record_usage(self.provider_name, self.model, analyst_role, in_tok, out_tok, cost)
        return AIResponse(
            content=json.loads(text),
            provider_name=self.provider_name,
            model_name=self.model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=cost,
            is_llm=True,
        )


class AnthropicProvider(BaseAIProvider):
    """Anthropic Messages API provider (requires ANTHROPIC_API_KEY)."""

    provider_name = "anthropic"
    is_llm = True
    is_zero_cost = False

    def complete_json(self, system_prompt: str, user_payload: dict[str, Any], analyst_role: str) -> AIResponse:
        api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY not set.")
        prompt_text = json.dumps(user_payload, ensure_ascii=False)
        est_in = self.budget.estimate_tokens(system_prompt + prompt_text)
        est_cost = self.budget.estimate_call_cost_usd(est_in, 700)
        allowed, snap = self.budget.can_spend_incremental(est_cost)
        if not allowed:
            raise RuntimeError(snap.message)

        url = validate_external_url("https://api.anthropic.com/v1/messages")
        body = {
            "model": self.model,
            "max_tokens": 900,
            "temperature": 0.2,
            "system": system_prompt + "\nReturn strictly valid JSON with no markdown fences.",
            "messages": [{"role": "user", "content": prompt_text}],
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = json.loads(resp.read().decode("utf-8"))

        text = raw["content"][0]["text"]
        usage = raw.get("usage") or {}
        in_tok = int(usage.get("input_tokens") or est_in)
        out_tok = int(usage.get("output_tokens") or self.budget.estimate_tokens(text))
        cost = self.budget.estimate_call_cost_usd(in_tok, out_tok)
        self.budget.record_usage(self.provider_name, self.model, analyst_role, in_tok, out_tok, cost)
        return AIResponse(
            content=json.loads(text),
            provider_name=self.provider_name,
            model_name=self.model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=cost,
            is_llm=True,
        )


class OllamaLocalProvider(BaseAIProvider):
    """Local Ollama provider (`http://127.0.0.1:11434/api/chat`, zero API cost)."""

    provider_name = "ollama"
    is_llm = True
    is_zero_cost = True

    def complete_json(self, system_prompt: str, user_payload: dict[str, Any], analyst_role: str) -> AIResponse:
        prompt_text = json.dumps(user_payload, ensure_ascii=False)
        endpoint = (self.base_url or "http://127.0.0.1:11434").rstrip("/") + "/api/chat"
        body = {
            "model": self.model or "llama3.1:8b",
            "format": "json",
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt_text},
            ],
        }
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=45) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        text = raw["message"]["content"]
        in_tok = int(raw.get("prompt_eval_count") or self.budget.estimate_tokens(system_prompt + prompt_text))
        out_tok = int(raw.get("eval_count") or self.budget.estimate_tokens(text))
        self.budget.record_usage(self.provider_name, self.model, analyst_role, in_tok, out_tok, 0.0)
        return AIResponse(
            content=json.loads(text),
            provider_name=self.provider_name,
            model_name=self.model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=0.0,
            is_llm=True,
        )


def resolve_ai_provider(cfg: dict[str, Any], budget: AIBudgetController) -> BaseAIProvider:
    """Resolve active AI provider honestly without faking unconfigured remote LLMs."""
    ai_cfg = cfg.get("ai", {})
    mode = str(ai_cfg.get("provider", "auto")).strip().lower()
    model = str(ai_cfg.get("model", "gemini-2.5-flash"))
    base_url = str(ai_cfg.get("base_url", ""))

    if mode == "gemini" and os.getenv("GEMINI_API_KEY"):
        return GeminiRestProvider(model=model, budget=budget, base_url=base_url)
    if mode == "openai_compatible" and os.getenv("OPENAI_API_KEY"):
        return OpenAICompatibleProvider(model=model, budget=budget, base_url=base_url)
    if mode == "anthropic" and os.getenv("ANTHROPIC_API_KEY"):
        return AnthropicProvider(model=model, budget=budget, base_url=base_url)
    if mode == "ollama":
        return OllamaLocalProvider(model=model, budget=budget, base_url=base_url)
    if mode == "auto":
        if os.getenv("GEMINI_API_KEY"):
            return GeminiRestProvider(model=model, budget=budget, base_url=base_url)
        if os.getenv("OPENAI_API_KEY"):
            return OpenAICompatibleProvider(model=model, budget=budget, base_url=base_url)
        if os.getenv("ANTHROPIC_API_KEY"):
            return AnthropicProvider(model=model, budget=budget, base_url=base_url)

    return DeterministicFallbackProvider(model="deterministic-rules-v1.1", budget=budget)
