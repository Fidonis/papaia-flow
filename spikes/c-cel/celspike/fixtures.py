"""Default activation shared by the test set and the timing runs (synthetic data)."""

from __future__ import annotations

import datetime as dt
from typing import Any

NOW = dt.datetime(2026, 11, 15, 12, 0, tzinfo=dt.UTC)


def default_activation() -> dict[str, Any]:
    return {
        "now": NOW,
        "env": {"default_model": "chat-default"},
        "input": {"raised_at": "2026-11-15T11:30:00Z"},
        "trigger": {
            "id": "evt-0001",
            "subject": "ns=2;s=Press4.Alarm",
            "time": "2026-11-15T11:30:00Z",
            "data": {
                "subject": "Quote request",
                "text": "Please send a quote.",
                "from": "buyer@example.org",
                "thread_id": "t-1",
                "message_id": "<m-1@example.org>",
                "ref": "msg-1",
                "auto_submitted": False,
                "value": True,
                "status": "Good",
            },
        },
        "steps": {
            "classify": {"output": {"intent": "offer", "need": "price list"}},
            "locate": {
                "output": {
                    "sources": [
                        {
                            "id": "src-1",
                            "access": [{"target": "Wiki", "key_tools": ["search_pages"]}],
                        }
                    ]
                }
            },
            "lookup": {"output": {"hits": 2}},
            "draft": {"output": {"text": "Dear buyer"}},
            "release": {"output": {"decision": "approved", "form": {"draft": "Dear buyer"}}},
            "machine": {"output": {"rows": [{"id": 17}]}},
            "gate": {
                "output": {"machine_id": 17, "raised_at": "2026-11-15T11:30:00Z", "key": "evt-0001"}
            },
            "ticket": {"output": {"rowcount": 1}},
        },
    }


def merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = value
    return out
