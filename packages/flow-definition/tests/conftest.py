from __future__ import annotations

import pytest

from definition_cases import MINIMAL


@pytest.fixture
def minimal() -> str:
    return MINIMAL
