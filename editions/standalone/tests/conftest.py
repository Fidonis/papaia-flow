"""Fixtures of the edition tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from harness import Delivery, make_delivery


@pytest.fixture
def delivery(tmp_path: Path) -> Delivery:
    return make_delivery(tmp_path)
