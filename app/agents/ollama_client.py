from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import Settings, get_settings


@dataclass
class OllamaHealth:
    running: bool
    model_available: bool
    base_url: str
    model: str
    available_models: list[str]
    error: str | None = None


class OllamaClient:
    """Thin client for local Ollama /api/tags and /api/chat endpoints."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.base_url = self.settings.ollama_base_url
        self.model = self.settings.ollama_model
        self.timeout = self.settings.ollama_timeout_seconds

    def check_health(self) -> OllamaHealth:
        try:
            with httpx.Client(timeout=5.0) as client:
                response = client.get(f"{self.base_url}/api/tags")
                response.raise_for_status()
                payload = response.json()
        except httpx.ConnectError:
            return OllamaHealth(
                running=False,
                model_available=False,
                base_url=self.base_url,
                model=self.model,
                available_models=[],
                error=(
                    f"Cannot connect to Ollama at {self.base_url}. "
                    "Start Ollama (e.g. `ollama serve`) and try again."
                ),
            )
        except Exception as exc:
            return OllamaHealth(
                running=False,
                model_available=False,
                base_url=self.base_url,
                model=self.model,
                available_models=[],
                error=f"Ollama health check failed: {exc}",
            )

        models = [m.get("name", "") for m in payload.get("models", []) if m.get("name")]
        model_available = self.model in models
        error = None
        if not model_available:
            error = (
                f"Configured model '{self.model}' was not found in Ollama. "
                f"Available models: {', '.join(models) or 'none'}."
            )
        return OllamaHealth(
            running=True,
            model_available=model_available,
            base_url=self.base_url,
            model=self.model,
            available_models=models,
            error=error,
        )

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        json_mode: bool = False,
        temperature: float = 0.1,
    ) -> dict[str, Any]:
        health = self.check_health()
        if not health.running or not health.model_available:
            raise RuntimeError(health.error or "Ollama is not ready.")

        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": temperature},
        }
        if json_mode:
            body["format"] = "json"

        with httpx.Client(timeout=self.timeout) as client:
            response = client.post(f"{self.base_url}/api/chat", json=body)
            response.raise_for_status()
            data = response.json()

        content = (data.get("message") or {}).get("content", "")
        result: dict[str, Any] = {
            "model": data.get("model", self.model),
            "content": content,
            "total_duration_ms": round((data.get("total_duration") or 0) / 1_000_000, 1),
        }
        if json_mode:
            result["parsed"] = json.loads(content)
        return result

    def test_connection(self) -> dict[str, Any]:
        return self.chat(
            [
                {
                    "role": "system",
                    "content": "You are a health check responder. Reply in valid JSON only.",
                },
                {
                    "role": "user",
                    "content": 'Return JSON: {"status":"ok","model":"llama3","message":"NEXUS AI Ollama connection verified"}',
                },
            ],
            json_mode=True,
            temperature=0.0,
        )
