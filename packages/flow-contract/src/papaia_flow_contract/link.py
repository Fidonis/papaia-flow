"""The ``flow:`` section of an add-on manifest (ADR 0115); the module lives
in :mod:`papaia_flow_contract_core.link` (ADR 0102) and is the same object
under this name."""

from __future__ import annotations

import sys

from papaia_flow_contract_core import link as _module
from papaia_flow_contract_core.link import *  # noqa: F403

sys.modules[__name__] = _module
