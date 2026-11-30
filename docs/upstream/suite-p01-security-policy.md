# SUITE-P01: One security policy and one reporting path for the suite

| | |
|---|---|
| Target | `papaia` @ `717dc5b`, `papaia-studio` @ `6156ed9`, `papaia-manager` @ `8853567`, `papaia-assist` @ `33f2cd7`, `papaia-knowledge-map` @ `f62ec8c` |
| Status | draft, not filed |
| IDs | Review panel roadmap item 5; OS-61, OS-62, OS-67, OS-69; P-36 to P-39 |
| Dependencies | Management names the reporting roles (`docs/operations/cra-reporting.md`) |
| Patch | follows when management has chosen the deadlines |

## Problem

Every repository has its own `SECURITY.md`. All of them use the private
advisories of the repository, and most also name `security@fidonis.de`. The
promised deadlines differ:

| Repository | Acknowledgement | First assessment | Fix critical | Exploited |
|---|---|---|---|---|
| papaia | 3 working days | 10 working days | not stated | not stated |
| papaia-manager | 3 working days | 10 working days | not stated | not stated |
| papaia-studio | 3 working days | 10 working days | 30 days (critical/high) | earlier, not quantified |
| papaia-assist | 3 working days | 7 days | 7 days | mitigation 72 h, fix 7 days |
| papaia-knowledge-map | 7 days | 14 days after acknowledgement | not stated | not stated |
| papaia-flow | 3 working days | 7 days | 7 days | mitigation 72 h, fix 7 days |

A customer runs the suite as one product. A reporter does not know which
repository a finding belongs to. Since 2026-09-11, Art. 14 of the Cyber
Resilience Act requires the manufacturer to report actively exploited
vulnerabilities within 24 hours. That needs one intake and one clock, not
six. No repository serves `security.txt` (RFC 9116), except papaia Flow
since 2026-11-18.

## Proposal

1. **One policy text.** It lives in `papaia` (core). Every other repository
   keeps a short `SECURITY.md` that links to it and adds only its own scope
   and out-of-scope list.
2. **One intake.** Reports go to `security@fidonis.de` or to the private
   advisories of any repository. The security lead moves an advisory to the
   repository it belongs to. Reports are never discussed in public issues.
3. **One set of deadlines.** Recommended: the stricter set that Flow and
   Assist already promise (P-36 to P-39):
   - acknowledgement within 3 working days;
   - first assessment within 7 days;
   - fix for critical within 7 days, high within 30 days, medium within
     90 days, low in the next release;
   - an exploited issue gets a mitigation within 72 h and a fix within
     7 days.

   Management decides the set; Studio and the map would tighten theirs.
4. **One reporting procedure** under Art. 14 CRA for all modules. The Flow
   runbook `docs/operations/cra-reporting.md` is the draft.
5. **`security.txt`** on every web-facing module (Manager, Studio, LibreChat
   front door through nginx, Flow). It names the policy and both contacts,
   and gets an `Expires` date less than a year ahead and a test that fails
   before it lapses.
6. **Safe harbour** as in papaia-studio, for all modules.

## Acceptance criteria

- Every repository's `SECURITY.md` links to the one policy and states no
  deadline of its own.
- `curl https://<host>/.well-known/security.txt` answers on every web-facing
  module of a fresh installation.
- The yearly exercise of the reporting runbook covers one finding in a
  module other than Flow.

## Security impact

One intake and one clock make the 24-hour deadline of Art. 14 reachable.
Different promises per module would make the weakest one the effective
promise of the suite.
