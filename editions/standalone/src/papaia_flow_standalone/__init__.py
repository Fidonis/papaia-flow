"""Standalone edition of papaia Flow (ADR 0109).

Holds only what an installation needs to run without the platform: deploy
artefacts, an installer, backup and high-availability tooling, a bundled IdP
configuration and the operations documentation. Every adapter (OIDC, SCIM,
secret stores, model gateway) stays in the core; the edition selects them by
kind (``FLOW_STEP_TOKENS``, ``FLOW_DIRECTORY_READER``, ``FLOW_SECRET_STORE``)
and may register its own under the entry-point group ``papaia_flow.adapters``.
"""

from __future__ import annotations

EDITION = "standalone"

__all__ = ["EDITION"]
