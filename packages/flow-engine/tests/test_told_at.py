"""Whether the people behind a run had been told of debug (TEL-16; ADR 0246)."""

from __future__ import annotations

import dataclasses
import datetime as dt

import asyncpg
import pytest
from engine_support import dsn, engine, run, start  # noqa: F401 - fixture

from papaia_flow_engine.interface import NOBODY_ENTERED, RunStart
from papaia_flow_engine.run_lines import lines

NOON = dt.datetime(2027, 1, 1, 12, tzinfo=dt.UTC)
LATER = NOON + dt.timedelta(hours=1)
