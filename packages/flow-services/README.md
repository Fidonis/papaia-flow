# papaia-flow-services

The processes of papaia Flow (part 2.3, ADR 0021, ADR 0033 to ADR 0036):

| Command | Service | Database | Listens |
|---|---|---|---|
| `flow-control` | leader loops and the worker protocol (mTLS, worker certificates only) | yes | worker network |
| `flow-ingress` | Flow side of the provider contract (mTLS, provider certificates only, signed delivery) | yes, ingress role | provider network |
| `flow-worker` | executes steps; no database connection (B-04) | no | — |
| `flow-egress` | the only exit to the outside (ADR 0021) | no | egress networks |
| `flow-doctor` | checks the network plan, including the isolated gateway mode | no | — |
| `flow-pki` | creates the Flow CA and issues certificates (P-35) | no | — |
| `flow-provider-enrol` | issues and renews the certificate of an add-on's provider (ADR 0231) | no | — |
