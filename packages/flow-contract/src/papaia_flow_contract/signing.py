"""Alias of :mod:`papaia_flow_contract_core.signing` (B-02, ADR 0102).

The module lives in the lean package ``papaia-flow-contract-core``, which a
provider installs without the Flow side. This name stays for the Flow side:
it is the same module object, so state and patches are shared.
"""

import sys

from papaia_flow_contract_core import signing as _module
from papaia_flow_contract_core.signing import *  # noqa: F403

sys.modules[__name__] = _module
