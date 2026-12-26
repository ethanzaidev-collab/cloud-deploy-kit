"""Answers without a model, in the shape of the model provider's reply.

The answers come from the application's own offline stand-in (askdb/llm.py at the pinned commit),
so the sample questions on its start page keep working when no money may be spent. The application
does not know the difference and needs no change.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from askdb.llm import OfflineDemoLLM

SAMPLES_WORK = "The sample questions on the start page still work."
REASONS = {
    "paused": "This demo is switched off at the moment. Please come back later.",
    "no_key": f"This demo is running without a language model, so it cannot answer free questions. {SAMPLES_WORK}",
    "daily_budget": f"Today's model budget for this demo is used up. It resets at 00:00 UTC. {SAMPLES_WORK}",
    "monthly_budget": f"This month's model budget for this demo is used up. {SAMPLES_WORK}",
    "visitor_budget": f"You have used your share of today's model budget for this demo. It resets at 00:00 UTC. {SAMPLES_WORK}",
    "ledger_unavailable": f"This demo cannot check its model budget right now, so it is not calling the model. {SAMPLES_WORK}",
}


def offline_text(system: str, user: str, reason: str) -> str:
    text = OfflineDemoLLM().complete(system, user)
    try:
        plan = json.loads(text)
    except ValueError:
        return text  # a summary, not a plan
    if isinstance(plan, dict) and "sql" in plan and plan["sql"] is None:
        # The stand-in tells its reader to set an API key, which means nothing to a visitor.
        return json.dumps({"sql": None, "reason": REASONS[reason]})
    return text


def as_message(text: str, model: str) -> dict[str, Any]:
    return {
        "id": f"msg_offline_{uuid.uuid4().hex}",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 0, "output_tokens": 0},
    }
