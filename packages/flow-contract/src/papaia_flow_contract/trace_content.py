"""Alias of :mod:`papaia_flow_contract_core.trace_content` (B-02, ADR 0102)."""

import sys

from papaia_flow_contract_core import trace_content as _module
from papaia_flow_contract_core.trace_content import *  # noqa: F403

sys.modules[__name__] = _module
