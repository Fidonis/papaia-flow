# papaia Flow provider contract (core)

The part of the provider contract `v1alpha` that a provider needs, as its own
package (B-02, ADR 0102): the contract documents and their validators
(`spec`), the limits (`limits`), request signing (`signing`), sealed secrets
(`sealing`), the context assertion (`context`), mTLS (`tls`, `pki`), metrics
and traces (`metrics`, `tracing`).

It depends on no database driver and on no other Flow package.
`papaia-flow-sdk` builds on it, so a provider image installs the SDK, this
package and their third-party libraries only. The Flow side
(`papaia-flow-contract`) imports the same modules under their old names.

MIT, like the rest of the repository (decision A1).
