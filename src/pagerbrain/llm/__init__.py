"""Model providers behind one interface (base.ChatModel), chosen by configuration."""

from __future__ import annotations

from pagerbrain.config import LlmProvider, Settings
from pagerbrain.llm.base import ChatModel, Completion, LlmError, Message, Usage
from pagerbrain.llm.http import AnthropicModel, OpenAICompatibleModel
from pagerbrain.llm.offline import OfflineModel

__all__ = ["ChatModel", "Completion", "LlmError", "Message", "Usage", "build_chat_model"]

# Defaults when LLM_MODEL is empty. Gemini: Google's alias for its current Flash model (model
# ids change often; pin one with LLM_MODEL). Groq: what this account's free tier serves.
DEFAULT_MODELS: dict[LlmProvider, str] = {
    LlmProvider.GEMINI: "gemini-flash-latest",
    LlmProvider.GROQ: "openai/gpt-oss-120b",
    LlmProvider.ANTHROPIC: "claude-sonnet-5-5",
    LlmProvider.OLLAMA: "qwen3:8b",
    LlmProvider.FAKE: "offline",
}
_OPENAI_COMPATIBLE = {
    LlmProvider.GEMINI: "https://generativelanguage.googleapis.com/v1beta/openai",
    LlmProvider.GROQ: "https://api.groq.com/openai/v1",
}


def build_chat_model(
    settings: Settings, provider: LlmProvider | None = None, model: str | None = None
) -> ChatModel:
    """The configured model (or `provider`/`model`, e.g. for the judge)."""
    provider = provider or settings.llm_provider
    model = model or (settings.llm_model if provider is settings.llm_provider else None)
    model = model or DEFAULT_MODELS[provider]
    if provider is LlmProvider.FAKE:
        return OfflineModel()
    if provider is LlmProvider.OLLAMA:
        base = settings.ollama_base_url.rstrip("/") + "/v1"
        return OpenAICompatibleModel(provider="ollama", base_url=base, model=model, api_key=None)
    key = settings.api_key_for(provider)
    if key is None:
        raise LlmError(f"{provider.value} needs an API key ({provider.value.upper()}_API_KEY)")
    if provider is LlmProvider.ANTHROPIC:
        return AnthropicModel(model=model, api_key=key.get_secret_value())
    return OpenAICompatibleModel(
        provider=provider.value,
        base_url=_OPENAI_COMPATIBLE[provider],
        model=model,
        api_key=key.get_secret_value(),
        reasoning_effort=settings.llm_reasoning_effort,
    )
