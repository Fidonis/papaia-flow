# Recorded pages of the bundled identity provider

Login pages of `quay.io/keycloak/keycloak:26.8.2`, recorded from a throw-away
realm `flow` with the public client `flow-console` (code flow, PKCE `S256`) and one person `flow-check-1`,
path `/idp`:

| File | Request |
|---|---|
| `login.html` | first sign-in, no session at the issuer |
| `login-wrong-password.html` | answer to a wrong password on `login.html` |
| `reauthentication.html` | `prompt=login&max_age=300` with a session of the person (the delegation) |
| `reauthentication-wrong-password.html` | answer to a wrong password on `reauthentication.html` |
| `verify-profile.html` | the required action `VERIFY_PROFILE`: the page the issuer sends a person without email, first and last name to after the password (302 to `login-actions/required-action?execution=VERIFY_PROFILE`), recorded with the realm's default user profile |

They hold for 26.8.3 as well, the release the standalone edition bundles
(digest pinned in its `docker-compose.yml`): recorded again on 2026-12-16 with
`sha256:d4b6ba7b...c222`, every page is the same line by line, apart from the
one-time values and the version part of the `/resources/` paths. The sign-in,
the re-authentication and the profile step ended with a token each.

Changed after recording, nothing else: the form actions are relative to the
issuer's origin, and the one-time values (`session_code`, `execution`,
`tab_id`, the auth session hash) are fixed placeholders. The pages hold no
password, token or cookie.

`verify-profile.html` was recorded the same way (realm `flow`, client
`flow-console`, a person `flow-check-1` without profile), with the same
changes: relative form action, `session_code` and `tab_id` as placeholders;
`execution=VERIFY_PROFILE` is the name of the action, not a one-time value.

`test_sign_in_reauthentication.py` serves the login pages to the sign-in
helper, `test_sign_in.py` the page of the required action.
