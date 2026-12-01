"""Model choices shared by local development and attested runs."""
MODEL_CHOICES = [
    {"name": name, "label": label, "family": family,
     "efforts": ["low", "medium", "high", "xhigh", "max"], "default_effort": default}
    for name, label, family, default in (
        ("gpt-6.2-sol", "GPT-6.2 Sol", "OpenAI", "medium"),
        ("gpt-6.2-astra", "GPT-6.2 Astra", "OpenAI", "medium"),
        ("gpt-6.1-sol", "GPT-6.1 Sol", "OpenAI", "medium"),
        ("gpt-6.1-terra", "GPT-6.1 Terra", "OpenAI", "medium"),
        ("gpt-6-astra", "GPT-6 Astra", "OpenAI", "medium"),
        ("gpt-6-sol", "GPT-6 Sol", "OpenAI", "medium"),
        ("gpt-6-luna", "GPT-6 Luna", "OpenAI", "medium"),
        ("gpt-5.6-sol", "GPT-5.6 Sol", "OpenAI", "medium"),
        ("gpt-5.6-terra", "GPT-5.6 Terra", "OpenAI", "medium"),
        ("gpt-5.6-luna", "GPT-5.6 Luna", "OpenAI", "medium"),
        ("claude-opus-5-5", "Claude Opus 5.5", "Anthropic", "medium"),
        ("claude-sonnet-5-5", "Claude Sonnet 5.5", "Anthropic", "high"),
        ("claude-fable-5-2", "Claude Fable 5.2", "Anthropic", "high"),
        ("claude-opus-5", "Claude Opus 5", "Anthropic", "high"),
    )
]
