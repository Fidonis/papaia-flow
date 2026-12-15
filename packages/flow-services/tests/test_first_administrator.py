"""``FLOW_BOOTSTRAP_ADMIN`` names a person or stops the start (#20, ADR 0069)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from papaia_flow_services.api_service import WiringError, first_administrator

ROOT = Path(__file__).resolve().parents[3]
NAME = "FLOW_BOOTSTRAP_ADMIN"
USER_ID = "b30c1c4e-6af9-5c2f-87af-7672ef1f47b9"


@pytest.mark.parametrize("env", [{}, {NAME: ""}, {NAME: "", "FLOW_OIDC_PERSON_CLAIM": "sub"}])
def test_an_empty_setting_skips_the_bootstrap(env: dict[str, str]) -> None:
    assert first_administrator(env) == ""


def test_a_keycloak_user_id_is_accepted() -> None:
    assert first_administrator({NAME: USER_ID}) == USER_ID
    # An empty claim setting is the claim of the suite.
    assert first_administrator({NAME: USER_ID, "FLOW_OIDC_PERSON_CLAIM": ""}) == USER_ID


@pytest.mark.parametrize(
    "value",
    ["CHANGE_ME", "adam.admin", USER_ID.upper(), USER_ID + "\n", " " + USER_ID, USER_ID[:-1], " "],
)
def test_another_value_stops_the_start_and_names_the_setting(value: str) -> None:
    with pytest.raises(WiringError, match=f"^{NAME} is not the Keycloak user id"):
        first_administrator({NAME: value})


def test_an_issuer_of_its_own_sets_the_form_of_its_ids() -> None:
    claim = {"FLOW_OIDC_PERSON_CLAIM": "sub"}
    for value in (USER_ID, "00u1a2B3c4D5e6F7g8h9", "erika@example.com"):
        assert first_administrator({NAME: value, **claim}) == value
    for value in ("CHANGE_ME", "erika muster", "x" * 256):
        with pytest.raises(WiringError, match="FLOW_OIDC_PERSON_CLAIM"):
            first_administrator({NAME: value, **claim})


def test_the_install_prompt_asks_for_the_same_form() -> None:
    manifest = yaml.safe_load((ROOT / "deploy/papaia-addon/papaia-app.yaml").read_text("utf-8"))
    pattern = manifest["env_prompts"]["PAPAIA_FLOW_BOOTSTRAP_ADMIN"]["pattern"]
    assert pattern == "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
