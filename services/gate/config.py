"""Settings, read once from the environment at start-up.

There is no endpoint that changes them: a limit that can be raised at run time is a limit an
attacker can raise.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from .pricing import LONG_PROMPT_TOKENS, PRICES, nano

# One byte is at most one token, so a body below this size stays in the lower price tier.
MAX_BODY_CEILING = LONG_PROMPT_TOKENS - 1_000


@dataclass(frozen=True)
class Config:
    daily_limit: int  # nano-dollars
    monthly_limit: int
    models: frozenset[str]
    api_key: str = field(default="", repr=False)
    force_offline: bool = False
    visitor_percent: int = 100  # of the daily limit
    upstream: str = "https://api.anthropic.com"
    max_body: int = 65_536
    max_output_tokens: int = 2_048
    timeout_s: float = 55.0  # the application gives up after 60
    ledger: str = "dynamodb"
    table: str = "cloud-deploy-kit-ledger"
    ledger_endpoint: str | None = None
    region: str = ""

    def __post_init__(self) -> None:
        unknown = self.models - PRICES.keys()
        if unknown or not self.models:
            raise ValueError(f"GATE_MODELS must name models with a known price; unknown: {sorted(unknown)}")
        if not 1 <= self.max_body <= MAX_BODY_CEILING:
            raise ValueError(f"GATE_MAX_BODY_BYTES must be between 1 and {MAX_BODY_CEILING}")
        if not 1 <= self.visitor_percent <= 100:
            raise ValueError("GATE_VISITOR_PERCENT must be between 1 and 100")
        if self.max_output_tokens < 1:
            raise ValueError("GATE_MAX_OUTPUT_TOKENS must be at least 1")
        if self.ledger not in ("dynamodb", "memory"):
            raise ValueError("GATE_LEDGER must be dynamodb or memory")
        if self.ledger == "dynamodb" and not self.region:
            raise ValueError("AWS_REGION is not set, so the ledger cannot be found")

    @property
    def visitor_limit(self) -> int:
        return self.daily_limit * self.visitor_percent // 100

    @property
    def offline(self) -> bool:
        return self.force_offline or not self.api_key


def from_env(env: Mapping[str, str] | None = None) -> Config:
    env = os.environ if env is None else env
    missing = [name for name in ("GATE_DAILY_LIMIT_USD", "GATE_MONTHLY_LIMIT_USD") if not env.get(name, "").strip()]
    if missing:
        raise ValueError(f"set {' and '.join(missing)}: the gate does not start without limits")
    mode = env.get("GATE_MODE", "auto").strip().lower()
    if mode not in ("auto", "offline"):
        raise ValueError("GATE_MODE must be auto or offline")
    return Config(
        daily_limit=nano(env["GATE_DAILY_LIMIT_USD"]),
        monthly_limit=nano(env["GATE_MONTHLY_LIMIT_USD"]),
        models=frozenset(m.strip() for m in env.get("GATE_MODELS", "claude-sonnet-5-6").split(",") if m.strip()),
        api_key=env.get("ANTHROPIC_API_KEY", "").strip(),
        force_offline=mode == "offline",
        visitor_percent=int(env.get("GATE_VISITOR_PERCENT", "20")),
        upstream=env.get("GATE_UPSTREAM_URL", "https://api.anthropic.com").rstrip("/"),
        max_body=int(env.get("GATE_MAX_BODY_BYTES", "65536")),
        max_output_tokens=int(env.get("GATE_MAX_OUTPUT_TOKENS", "2048")),
        ledger=env.get("GATE_LEDGER", "dynamodb"),
        table=env.get("GATE_LEDGER_TABLE", "cloud-deploy-kit-ledger"),
        ledger_endpoint=env.get("GATE_LEDGER_ENDPOINT") or None,
        region=env.get("AWS_REGION", "").strip(),
    )
