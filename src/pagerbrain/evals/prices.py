"""Estimated cost per run at paid list prices (USD per million tokens).

Eval runs use free tiers, so the real cost is $0. These estimates say what the same run would
cost on a paid plan. Prices change: these were read on 2026-12-11 from third-party trackers
(Groq's own page should be checked before relying on them):
- https://pricingsaas.com/news/article/groq-raised-gpt-oss-120b-and-20b-token-prices
  (gpt-oss-120b: $0.33 in / $0.71 out from 2026-12-01; was $0.15 / $0.60)
- https://www.morphllm.com/groq-pricing (gpt-oss-20b: $0.075 / $0.30, Oct 2026)
- https://ai.google.dev/gemini-api/docs/pricing (gemini-3.5-flash-lite: $0.30 / $2.50, as quoted
  by two third-party trackers on 2026-12-14)
"""

from __future__ import annotations

# model name (as ChatModel.name) -> (input, output) USD per million tokens
PRICES: dict[str, tuple[float, float]] = {
    "groq/openai/gpt-oss-120b": (0.33, 0.71),
    "groq/openai/gpt-oss-20b": (0.075, 0.30),
    "gemini/gemini-3.5-flash-lite": (0.30, 2.50),
}


def estimate_usd(model: str, input_tokens: float, output_tokens: float) -> float | None:
    """None when the model has no listed price (local models, unknown ones)."""
    price = PRICES.get(model)
    if price is None:
        return None
    return round((input_tokens * price[0] + output_tokens * price[1]) / 1_000_000, 6)
