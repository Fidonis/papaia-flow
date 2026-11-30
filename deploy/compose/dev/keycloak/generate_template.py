"""Generate flow-dev-realm.template.json (kept as code so the realm stays reviewable).

Run: uv run python deploy/compose/dev/keycloak/generate_template.py
The template contains ${PLACEHOLDER} tokens that render_realm.py fills from .env.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent

ROLES = {
    "flow-user": "Start released workflows, own runs and tasks",
    "flow-author": "Drafts, test runs, request approval",
    "flow-reviewer": "Approve releases of other authors and provider registrations",
    "flow-operator": "Triggers, cancel, retry, metadata, kill switch; no payload",
    "flow-auditor": "Audit, simulation, reports, approval records",
    "flow-admin": "Folders, bindings, connections, service identities, providers, policies",
    "flow-breakglass": "Emergency rights per SE-27; named persons only",
    "flow-deployer": "Submit drafts and approval proposals; CI service accounts only",
    "flow-service-identity": "Marker role of workflow service identities",
}

# Synthetic people. person_id is the Keycloak user id (ADR 0069), used for
# separation of duties (SE-12 b). The dev realm fixes the ids so that the
# compose file and the demos can name persons.
USERS = [
    ("ulla.user", "Ulla", "User", ["flow-user"], ["/flow/finance"]),
    ("anna.author", "Anna", "Author", ["flow-user", "flow-author"], ["/flow/finance"]),
    ("arne.author", "Arne", "Author", ["flow-user", "flow-author"], ["/flow/finance"]),
    ("rita.reviewer", "Rita", "Reviewer", ["flow-user", "flow-reviewer"], ["/flow/finance"]),
    ("otto.operator", "Otto", "Operator", ["flow-operator"], ["/flow/operations"]),
    ("aude.auditor", "Aude", "Auditor", ["flow-auditor"], []),
    ("adam.admin", "Adam", "Admin", ["flow-user", "flow-admin"], ["/flow/operations"]),
    ("bert.breakglass", "Bert", "Breakglass", ["flow-breakglass"], []),
    # Second reviewer, designated as data owner in the demos (SE-13 level H).
    ("dora.dataowner", "Dora", "Dataowner", ["flow-user", "flow-reviewer"], ["/flow/finance"]),
]


def person_id(username: str) -> str:
    """Fixed Keycloak user id of a dev person."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"urn:flow-dev:user:{username}"))


def mapper(name: str, mapper_type: str, config: dict[str, str]) -> dict[str, object]:
    return {
        "name": name,
        "protocol": "openid-connect",
        "protocolMapper": mapper_type,
        "consentRequired": False,
        "config": config,
    }


COMMON_MAPPERS = [
    mapper(
        "person_id",
        "oidc-usermodel-property-mapper",
        {
            "user.attribute": "id",
            "claim.name": "person_id",
            "jsonType.label": "String",
            "id.token.claim": "true",
            "access.token.claim": "true",
            "userinfo.token.claim": "true",
        },
    ),
    # Groups get their own claim because `groups` carries realm roles at the
    # papaia oauth2-proxy client (part 3.3).
    mapper(
        "kc_groups",
        "oidc-group-membership-mapper",
        {
            "claim.name": "kc_groups",
            "full.path": "true",
            "id.token.claim": "true",
            "access.token.claim": "true",
            "userinfo.token.claim": "true",
        },
    ),
    mapper(
        "audience flow",
        "oidc-audience-mapper",
        {
            "included.client.audience": "flow",
            "access.token.claim": "true",
            "id.token.claim": "false",
        },
    ),
]

EDITABLE = {"view": ["admin", "user"], "edit": ["admin", "user"]}

USER_PROFILE = {
    "attributes": [
        {
            "name": "username",
            "displayName": "${username}",
            "validations": {"length": {"min": 3, "max": 255}, "username-prohibited-characters": {}},
            "permissions": {"view": ["admin", "user"], "edit": ["admin", "user"]},
            "multivalued": False,
        },
        {
            "name": "email",
            "displayName": "${email}",
            "validations": {"email": {}, "length": {"max": 255}},
            "permissions": {"view": ["admin", "user"], "edit": ["admin", "user"]},
            "multivalued": False,
        },
        {
            "name": "firstName",
            "displayName": "${firstName}",
            "validations": {"length": {"max": 255}},
            "permissions": {"view": ["admin", "user"], "edit": ["admin", "user"]},
            "multivalued": False,
        },
        {
            "name": "lastName",
            "displayName": "${lastName}",
            "validations": {"length": {"max": 255}},
            "permissions": {"view": ["admin", "user"], "edit": ["admin", "user"]},
            "multivalued": False,
        },
    ],
    "groups": [],
}


def build() -> dict[str, object]:
    users = []
    for username, first, last, roles, groups in USERS:
        users.append(
            {
                "username": username,
                "enabled": True,
                "emailVerified": True,
                "email": f"{username}@example.org",
                "firstName": first,
                "lastName": last,
                "id": person_id(username),
                "credentials": [
                    {"type": "password", "value": "${FLOW_DEV_USER_PASSWORD}", "temporary": False}
                ],
                "realmRoles": ["default-roles-flow-dev", *roles],
                "groups": groups,
            }
        )
    users.append(
        {
            "username": "service-account-flow-deployer-ci",
            "enabled": True,
            "serviceAccountClientId": "flow-deployer-ci",
            "realmRoles": ["default-roles-flow-dev", "flow-deployer"],
        }
    )
    clients = [
        {
            "clientId": "flow",
            "name": "papaia Flow",
            "enabled": True,
            "publicClient": False,
            "clientAuthenticatorType": "client-secret",
            "secret": "${FLOW_DEV_CLIENT_SECRET}",
            "standardFlowEnabled": True,
            "directAccessGrantsEnabled": False,
            "serviceAccountsEnabled": False,
            "fullScopeAllowed": False,
            "redirectUris": ["http://localhost:*"],
            "webOrigins": ["+"],
            "attributes": {
                "standard.token.exchange.enabled": "true",
                "pkce.code.challenge.method": "S256",
            },
            "protocolMappers": COMMON_MAPPERS,
        },
        {
            # Development only: password grant for scripted smoke tests with
            # synthetic users. Never present in a production realm.
            "clientId": "flow-dev-cli",
            "name": "papaia Flow dev CLI (synthetic users only)",
            "enabled": True,
            "publicClient": True,
            "standardFlowEnabled": False,
            "directAccessGrantsEnabled": True,
            "fullScopeAllowed": True,
            "protocolMappers": COMMON_MAPPERS,
        },
        {
            "clientId": "mcp-flow",
            "name": "papaia Flow MCP surface",
            "enabled": True,
            "publicClient": False,
            "clientAuthenticatorType": "client-secret",
            "secret": "${FLOW_DEV_CLIENT_SECRET}",
            "standardFlowEnabled": False,
            "directAccessGrantsEnabled": False,
            "serviceAccountsEnabled": False,
            "bearerOnly": False,
            "fullScopeAllowed": False,
        },
        {
            "clientId": "flow-deployer-ci",
            "name": "CI deployer (synthetic)",
            "enabled": True,
            "publicClient": False,
            "clientAuthenticatorType": "client-secret",
            "secret": "${FLOW_DEV_CLIENT_SECRET}",
            "standardFlowEnabled": False,
            "directAccessGrantsEnabled": False,
            "serviceAccountsEnabled": True,
            "fullScopeAllowed": True,
            # client_id marks the token as a service identity for Flow (no
            # person_id); the session note is set by the client credentials grant.
            "protocolMappers": [
                *COMMON_MAPPERS[2:],
                mapper(
                    "client_id",
                    "oidc-usersessionmodel-note-mapper",
                    {
                        "user.session.note": "client_id",
                        "claim.name": "client_id",
                        "jsonType.label": "String",
                        "id.token.claim": "false",
                        "access.token.claim": "true",
                    },
                ),
            ],
        },
    ]
    return {
        "realm": "flow-dev",
        "displayName": "papaia Flow (development)",
        "enabled": True,
        "sslRequired": "external",
        "registrationAllowed": False,
        "bruteForceProtected": True,
        "accessTokenLifespan": 300,
        "roles": {
            "realm": [{"name": n, "description": d} for n, d in ROLES.items()]
            + [
                {"name": "offline_access", "description": "Offline sessions"},
                {"name": "uma_authorization", "description": "UMA"},
                {
                    "name": "default-roles-flow-dev",
                    "composite": True,
                    "composites": {"realm": ["offline_access", "uma_authorization"]},
                },
            ],
        },
        "defaultRole": {"name": "default-roles-flow-dev"},
        "groups": [{"name": "flow", "subGroups": [{"name": "finance"}, {"name": "operations"}]}],
        "users": users,
        "clients": clients,
        "components": {
            "org.keycloak.userprofile.UserProfileProvider": [
                {
                    "providerId": "declarative-user-profile",
                    "subComponents": {},
                    "config": {"kc.user.profile.config": [json.dumps(USER_PROFILE)]},
                }
            ],
        },
    }


if __name__ == "__main__":
    out = HERE / "flow-dev-realm.template.json"
    out.write_text(json.dumps(build(), indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out}")
