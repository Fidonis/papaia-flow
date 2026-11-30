# Runbook: reporting under Art. 14 of the Cyber Resilience Act

Status: draft, 2026-11-18. It covers review panel item 5 and OS-61, OS-69 and SE-65.
The reporting duties of Art. 14 of Regulation (EU) 2024/2847 have applied
since 2026-09-11. Every item marked **[legal]** needs confirmation by counsel
before it is relied on. The open items at the end must be closed before the
first pilot.

## Scope

The runbook covers papaia Flow and the parts Fidonis GmbH ships with it: the
shipped providers, the SDK and the conformance suite. That Fidonis GmbH is the
manufacturer is a working assumption (`docs/cra/README.md`) **[legal]**.

Two events trigger it:

1. **An actively exploited vulnerability** in a product version that has been
   made available, whoever found it: a report under `SECURITY.md`, a customer,
   an upstream advisory, or our own monitoring.
2. **A severe incident** that has an impact on the security of the product,
   for example a compromised build or signing key or a manipulated release
   artefact.

A vulnerability that is not exploited does not trigger this runbook. It
follows `SECURITY.md` and the deadlines P-36 and P-37.

## Roles

| Role | Task | Named by |
|---|---|---|
| Reporting officer | Decides whether to report, submits all notifications | Management (open) |
| Deputy | Same powers when the officer cannot be reached within 4 hours | Management (open) |
| Security lead | Assessment, fix or mitigation, technical content of the reports | Management (open) |
| Operations | Informs operators through the contact register (OS-69) | Management (open) |

The 24-hour clock does not stop at weekends. The officer and the deputy must
therefore be reachable by phone outside the service hours.

## Deadlines

The clock starts when Fidonis becomes aware of the exploitation or of the
incident, not when the analysis is complete.

| Notification | Exploited vulnerability | Severe incident |
|---|---|---|
| Early warning | within 24 h | within 24 h |
| Notification with first assessment | within 72 h | within 72 h |
| Final report | at the latest 14 days after a fix or mitigation is available | within one month after the notification |

All notifications go through the single reporting platform to the CSIRT
designated as coordinator, and through it to ENISA (Art. 14 (1), (7); Art. 16).
The coordinating CSIRT is the one of the Member State of the manufacturer's
main establishment (Art. 14 (7)). For Fidonis, established in Germany, that
is the BSI. Notifications go through the single reporting platform; no
separate agreement is needed (OS-61).

## Procedure

1. **Record (minute 0).** Open a private security advisory in the repository.
   Write down the time of awareness, the source, the affected versions and who
   is informed. The advisory is the single record from now on.
2. **Classify (within 4 h).** The security lead and the reporting officer
   decide on three questions. Is the vulnerability actively exploited, or is
   the incident severe? Which versions are affected? Are installations without
   internet access affected? Write the decision with its reasons into the
   advisory. In case of doubt, report.
3. **Early warning (within 24 h).** Say whether malicious use is suspected and
   in which member states the product is made available, as far as known.
4. **Protect users.** Do this in parallel to the notifications:
   - publish a mitigation as soon as there is one, for example a setting, a
     kill switch, or `flow emergency` for affected workflows;
   - inform the operators through the contact register, including those with
     installations without internet access (OS-69);
   - publish the information in machine-readable form as a security advisory;
   - give the fix deadline of P-38: mitigation within 72 h and fix within
     7 days.
5. **Notification (within 72 h).** Give the general nature of the exploit or
   incident, the measures taken and those users can take, and how sensitive
   the information is.
6. **Fix and release.** Ship the fix on every maintained line (OP-96). If the
   cause lies in a third-party component, report it upstream (OS-62).
7. **Final report.** Describe the vulnerability or incident with its severity
   and impact. Name the actor, if known. Give the fix or the measures taken.
8. **Close.** Publish the advisory. Note in it the lessons learned and the
   changes to tests or threat model. Keep the record with the CRA technical
   file (`docs/cra/`).

## Exercise

Run the procedure once a year with a test vulnerability, and before the first
release (OS-61, OP-96). The exercise counts only if:

- the early warning is ready within 24 h;
- the notification is ready within 72 h;
- the test message reaches every operator in the contact register.

Keep the exercise log under `docs/cra/`.

## Open before the first pilot

- Name the reporting officer, the deputy and the security lead (management).
- Register the reporting officer on the single reporting platform once ENISA
  opens it (OS-61).
- Set up the contact register of operators and run a test alert (OS-69).
- Have counsel confirm the manufacturer role, the classification and this
  runbook. **[legal]**
- Agree on one `SECURITY.md` and one reporting address for the suite
  (proposal in `docs/upstream/`).
