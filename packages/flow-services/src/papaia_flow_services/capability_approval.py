"""Approval of the capability a step calls (SE-11, SE-96 b, T-40; ADR 0066).

A step of a provider capability runs only while the capability has the hash
its release pinned in the lock file and that hash is approved:

* the approved registration of the provider carries the capability with the
  pinned hash (a release planned against another hash is drift, AR-45);
* a pending registration does not change the capability (a changed schema,
  description, effect class, repeatability or egress target halts the step
  until a second person decides);
* a pending registration does not change the trust level of the provider.

A maintenance change (new image or version, same capability hashes, same
trust level) halts nothing (F6 a). Otherwise the run pauses before the step
with cause ``unapproved``; unchanged capabilities of the same provider go on.
"""

from __future__ import annotations

from typing import Any

from papaia_flow_contract.registry import Target
from papaia_flow_release.registry import capability_hash, descriptors_from_manifest


def hashes(manifest: dict[str, Any] | None) -> dict[str, str]:
    """Capability hash per ``provider/name@major`` of a manifest."""
    if manifest is None:
        return {}
    return {d.type_name: capability_hash(d) for d in descriptors_from_manifest(manifest)}


def unapproved(target: Target, step_type: str, pinned: str | None) -> bool:
    """True when the step of ``step_type`` must not run (see module text).
    ``pinned`` is the hash of the release's lock file; None for a deployment
    without a lock file, which is checked against the registrations only."""
    if "/" not in step_type:
        return False
    if target.trust_pending:
        return True
    approved = hashes(target.approved_manifest).get(step_type)
    if approved is None:
        return True
    if pinned is not None and pinned != approved:
        return True
    return target.manifest is not None and hashes(target.manifest).get(step_type) != approved
