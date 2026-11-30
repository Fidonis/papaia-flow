# Security policy

## Supported versions

papaia Flow has not been released. No version is supported yet; the support
period for 1.0 and later is published in `SUPPORT.md` with the first release.

## Reporting a vulnerability

**Do not open a public issue for security problems.**

Report vulnerabilities through GitHub's
[Private Vulnerability Reporting](https://github.com/Fidonis/papaia-flow/security/advisories/new).
If you cannot use it, write to `security@fidonis.de`.

Please include a description and the impact, steps to reproduce, the affected
commit and, if you have one, a suggested fix.

## What to expect

| Step | Target |
|---|---|
| Acknowledgement | ≤ 3 working days (P-39) |
| Initial assessment | ≤ 7 days (P-39) |
| Fix for a critical issue (CVSS ≥ 9.0) | ≤ 7 days on all maintained lines (P-36) |
| Fix for high / medium / low | ≤ 30 days / ≤ 90 days / next regular release (P-37) |
| Actively exploited issue | mitigation ≤ 72 h, fix ≤ 7 days (P-38) |

Disclosure is coordinated with the reporter; with your permission you are
credited in the advisory.

## Exploited vulnerabilities and incidents

An actively exploited vulnerability or a severe incident is reported to the
authorities under Art. 14 of the Cyber Resilience Act and affected operators
are informed. The procedure and its deadlines are in
[`docs/operations/cra-reporting.md`](docs/operations/cra-reporting.md).

## Third-party components

A vulnerability we find in a third-party component is reported to its
maintainers; a fix we write is offered upstream where its contribution rules
allow it (OS-62).

## Machine-readable contact

Every Flow installation serves `/.well-known/security.txt` (RFC 9116) on the
API port. It names this policy and the contacts above. Operators can replace
it with their own file (`FLOW_SECURITY_TXT`), for example to add the contact
of their own security team.

## Out of scope

- Vulnerabilities in third-party software listed in
  [`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md); please report them
  upstream.
- Code under `spikes/`: it is throw-away experiment code that is never shipped.
- The development environment in `deploy/compose/dev/`: it uses synthetic users
  and well-known placeholder passwords on purpose and must never be exposed.
