# Bundles between installations

A bundle carries one workflow with everything it calls, signed by the
installation that exported it (ADR 0114). The receiving installation checks
the signature against the publishers approved there (by a second person
while four eyes are on, ADR 0205).

## Keys

flow-control signs with the key in `FLOW_EXPORT_KEY`. flow-pki-init writes
`export.pem` for it, apart from the anchor key of the governance chain; the
security profile `kritis` refuses a start of flow-control without a key of
its own. `flow publisher key` (`GET /export-key`) prints the public part.

At the receiver:

```sh
flow publisher propose --name "plant north" --public-key <base64>
flow publisher approve <key id> --reason "key compared by phone"
```

## Export and import

```sh
flow workflow bundle invoice-check > invoice-check.bundle.json
flow workflow import invoice-check.bundle.json
```

The import report names what the receiving installation lacks before
anything is stored:

| Member | Meaning |
|---|---|
| `missing_actions`, `missing_triggers` | provider types that are not registered and approved here |
| `missing_links` | add-ons whose link is absent, proposed, suspended or retired here (docs/operations/links.md) |
| `missing_connections` | names of connections the workflow uses |
| `missing_workflows` | workflows named by `on_failure` that are not active here and do not travel in the bundle; the import is not held back by them |
| `missing_channels` | notification channels the definitions name that are not on here; a message then stays on the task list |
| `unknown_persons` | places where a definition states a person this directory does not know, with a count, never who |
| `settings` | declared settings with name and type; their values are set per installation. A default of type `person` is not repeated |

A definition that states persons itself (recipients, assignees, a default
of type `person`) is exported only with `flow workflow bundle <name>
--include-persons`; the bundle names the places and the governance chain
records the export.

A bundle never carries values of settings, secrets or connections. The
defaults of the declaration travel in the signed definition. After the
import, set the values of this installation:

```sh
flow setting get invoice-check
flow setting set invoice-check clerk_role=team-invoices
flow setting approve invoice-check 1 --reason "role exists here"
```

The imported workflow is a draft; it runs after the usual release.
