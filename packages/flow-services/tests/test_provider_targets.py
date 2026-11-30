"""The target inputs the validator knows match the shipped providers (PLT-60, ADR 0159).

The validator refuses a model answer in an input of a shipped provider that
names a recipient, an address or an operation. The list lives in
flow-definition, the manifests in flow-providers; this test keeps them
together, so a renamed input cannot silently drop out of the check.
"""

from __future__ import annotations

from typing import Any

from papaia_flow_definition.validator import PROVIDER_TARGETS
from papaia_flow_providers import files, http_provider, mail, modbus, mqtt, soap

MANIFESTS = (mail, files, http_provider, soap, mqtt, modbus)


def _actions() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for module in MANIFESTS:
        manifest = module.MANIFEST
        for action in manifest["spec"]["actions"]:
            out[f"{manifest['metadata']['name']}/{action['name']}"] = action
    return out


def test_every_target_input_is_an_input_of_the_shipped_action() -> None:
    actions = _actions()
    for kind, names in PROVIDER_TARGETS.items():
        assert kind in actions, kind
        inputs = set(actions[kind]["input_schema"]["properties"])
        assert set(names) <= inputs, (kind, sorted(set(names) - inputs))


def test_the_recipients_of_a_mail_are_targets() -> None:
    assert {"to", "cc", "bcc", "reply_to"} <= set(PROVIDER_TARGETS["mail/send"])


# The connection fixes the share of ``files`` and the provider confines
# every path to it: a file name is a value there (ADR 0159).
CONFINED = frozenset({"files/write_file", "files/move_file"})


def test_every_shipped_write_or_send_with_an_address_input_is_covered() -> None:
    addressing = {"to", "cc", "bcc", "reply_to", "path", "topic", "address", "operation"}
    for kind, action in _actions().items():
        if action["effect"] == "read" or kind in CONFINED:
            continue
        named = addressing & set(action["input_schema"]["properties"])
        assert named <= set(PROVIDER_TARGETS.get(kind, ())), (kind, sorted(named))
