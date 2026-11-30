# MP-b: Token custody and Keycloak Standard Token Exchange V2 (spike b)

Status: measured 2026-11-16. Code: [`spikes/b-token/`](../../spikes/b-token/README.md).
Raw data: [`raw/b/`](raw/b/). Realm export without secrets:
[`spikes/b-token/realm-export.json`](../../spikes/b-token/realm-export.json).

## Hypothesis and question (part 5.3 b, frozen)

A `caller` section (R5, three steps, worker switch) ends with Keycloak
default lifetimes within the remaining lifetime of the handed-over person
token if the subject token stays in `flow-control` (SE-39, AR-43). Questions:
does pure downscoping work (SE-52)? Does V2 accept an access token from an
offline session as subject token (RR2)?

## Limits of this measurement (read first)

- **No LibreChat in this environment.** The token path R5 (LibreChat → MCP
  surface → `flow-api` → `flow-control`) was not recorded. A stand-in signs
  synthetic persons in at a public client `librechat` (password grant) whose
  default scope puts `flow` into `aud`; whether real LibreChat tokens carry
  `flow` in `aud` is **not answered** here.
- **Synthetic remaining-lifetime distribution.** Remaining lifetime of the
  person token at hand-over R ~ Uniform[0, 300) s (Keycloak default access
  token lifespan 300 s), i.e. hand-over at a random point of the token's life,
  as for a client that renews only on expiry. The harness obtains a real token
  and waits until R is left, so Keycloak and the targets see real expiry.
  Step durations Uniform[5, 60] s, seed 20261115.
- This is exactly the risk "measurement on test values instead of real ones"
  of part 5.6 (false Go or false Stop for (b)). The `needs_reauth` shares below
  depend on the R distribution; the per-R tables allow re-weighting with a
  recorded LibreChat distribution later.
- mTLS between services is not part of the spike; a per-pool bearer secret
  stands in for the pool identity. Workers and control run on the host, not in
  containers.

## Setup

| Item | Value |
|---|---|
| Host | reference host (see [README](README.md)) |
| IdP | Keycloak 26.7.0 (`start-dev`, PostgreSQL 18.3 store), realm defaults: access token 300 s, SSO idle 1800 s, SSO max 36 000 s, offline idle 30 d; legacy `token-exchange` preview feature off |
| Realm | client `flow`: confidential, `private_key_jwt` (RS256, JWKS in client), `fullScopeAllowed=false`, `standard.token.exchange.enabled=true`, optional scopes `target-a`, `target-b`, `target-c` (audience mappers); client `flow-svc-r5` (service account, `service` steps); client `other-pool` (foreign client for T-29); bearer-only `target-a/b/c` (V2 needs the audience to be a realm client) |
| Downscoping | client profile with executor `downscope-assertion-grant-enforcer`, client policy with condition `grant-type` = token exchange (realm-wide) |
| Custody (`spike_b.control`) | subject token AES-256-GCM, key per run via HKDF from an in-memory master key, AAD = run id, `UNLOGGED` table `section_tokens`; role `flow_api` has no right on it; per step exchange `audience` = `scope` = target; worker gets only the exchanged token with the lease; subject deleted when the caller section ends |
| Section rule | `strict` (P-05): a caller step starts only if `now + step limit + 5 s margin` ≤ section deadline = min(subject `exp`, hand-over + 600 s); otherwise the run ends in `needs_reauth` and every open step (also `service`) is cancelled |
| Workers | w1, w2 in pool `exec`; consecutive steps of a run are leased to different workers (forced worker switch) |
| Targets | `target-a`, `target-b`: verify signature, issuer, expiry and `aud` = own name |
| Runs | 500 per cut, all started concurrently: `caller3` = caller, caller, caller; `caller1_service2` = caller, service, service; audiences a, b, a |

## Reproduce

```bash
cd spikes/b-token
uv sync --locked
./run.sh up
SPIKE_B_SECTION_RULE=strict SPIKE_B_SECTION_MARGIN=5 SPIKE_B_OUT=out/strict ./run.sh procs
SPIKE_B_OUT=out/strict ./run.sh harness --runs 500 --seed 20261115 --dest ../../docs/m0/raw/b/strict
SPIKE_B_OUT=out/strict ./run.sh negative          # never while a harness runs (RR2 logs a person out)
SPIKE_B_OUT=out/strict ./run.sh negative rr2      # RR2 alone
SPIKE_B_SECTION_RULE=lenient SPIKE_B_OUT=out/lenient ./run.sh procs
SPIKE_B_OUT=out/lenient ./run.sh harness --runs 500 --seed 20261115 --dest ../../docs/m0/raw/b/lenient
PYTHONPATH=. uv run --locked python -m spike_b.analyze ../../docs/m0/raw/b/strict
PYTHONPATH=. uv run --locked pytest tests
./run.sh down
```

## Results against the thresholds

| Measure | Threshold | Measured | Met | Raw data |
|---|---|---|---|---|
| `needs_reauth` share, cut "short caller, then service" | ≤ 2 % (P-32) | 74/500 = 14.8 % (synthetic R); 0/395 for R ≥ 60 s, 74/105 for R < 60 s | no (under synthetic R); real R not measured | `strict/analysis.json`, `strict/runs.csv` |
| `needs_reauth` share, cut "three caller steps" | ≤ 2 % (P-32) | 179/500 = 35.8 %; 0/197 for R ≥ 180 s | no (expected limit after F7) | `strict/analysis.json` |
| Lifetime of exchanged token | ≤ 300 s, exactly one audience (P-01, SE-02) | 2429/2429 tokens 300 s, 2429/2429 exactly one `aud` | yes | `strict/steps.csv` (`token_lifetime`, `token_aud`) |
| Exchange beyond subject token | rejected (T-27) | scope or audience `target-c` not in subject: 400 `invalid_scope`; same request with policy off: 200 with `aud` = `target-c` | yes | `negative.json` → `T-27` |
| Wrong target | 401 (T-04) | token for `target-a` at `target-b`: 401 `wrong_audience` | yes | `negative.json` → `T-04` |
| Foreign pool | rejected (T-29) | pool `fetch` asking for `exec` steps, for a given run, completing a foreign lease: 403 ×3, 3 security events; client `other-pool` exchanging: 403 `access_denied`; role `flow_api` reading `section_tokens`: permission denied | yes | `negative.json` → `T-29` |
| Subject token outside `flow-control` | 0 findings (AR-43) | 1000 subject tokens searched (signature part) in 5 logs and a full `pg_dump` incl. `section_tokens`: 0; any JWT pattern: 0; SHA-256 of 2429 tokens received by workers vs. subject tokens: 0 | yes | `strict/canary.json` |
| Section duration | ≤ remaining lifetime, max 10 min, then `needs_reauth`, never a silent switch (P-05, T-24, T-74) | strict rule: 0 of 1000 runs with a caller step ending after subject `exp`; 0 silent switches to `service`; 0 caller tokens issued after subject `exp`. T-74 scenario (R = 120 s, 3 × 60 s caller + service): `needs_reauth` after 62 s, steps 2–4 cancelled, service never started | yes | `strict/analysis.json`, `negative.json` → `T-24/T-74` |
| Validator | hint for caller section beyond usual remaining lifetime (T-74) | `spike_b/validator.py`: hint > 300 s, error > 600 s or waiting caller step; 5 tests pass | yes | `pytest-validator.txt` |
| Offline session as subject (RR2) | answered | **yes**: after logout of all online sessions (0 left, offline session kept) the access token from an offline refresh was exchanged: 200, `aud` = `target-a`, 300 s | answered | `rr2.json` |

### Remaining-lifetime sensitivity (strict rule, from `strict/analysis.json`)

| R at hand-over | caller1_service2 `needs_reauth` | caller3 `needs_reauth` |
|---|---|---|
| 0–60 s | 74/105 | 98/99 |
| 60–120 s | 0/99 | 70/102 |
| 120–180 s | 0/107 | 11/102 |
| 180–240 s | 0/99 | 0/97 |
| 240–300 s | 0/90 | 0/100 |

Under the strict rule a run ends in `needs_reauth` exactly when the caller
section (step limits + margin) does not fit into R. The share therefore
equals the probability mass of R below the section length; it is a property
of the R distribution, not of Keycloak or the custody.

### Further observations

- **Exchanged tokens are not bounded by the subject token.** Every exchanged
  token lives 300 s from its own issue, independent of the subject `exp`
  (1575 of 1577 caller tokens end later; up to 280.9 s, median 145 s after the
  subject). Keycloak does not shorten them. P-05 is therefore enforced only by
  `flow-control` (section rule), not by the IdP.
- The subject token itself carries every target audience the person's client
  requested (`flow`, `target-a`, `target-b`, `account`) and was accepted by
  `target-a` (200). Downscoping protects only the exchanged tokens; the
  subject token is a broad bearer token, which makes AR-43 critical.
- An expired subject token is rejected by the exchange (400 `Invalid token`).
- Logout of a person ends exchange immediately: during an unplanned overlap
  (RR2 logout while the first lenient run was going) 98 runs of that
  person ended in `needs_reauth` (`exchange_400_invalid_request`), none
  switched silently. Data kept in `raw/b/lenient-disturbed-by-logout/` and
  not used for any threshold.
- Without the 5 s margin (`raw/b/strict-margin0/`, first run) one caller step
  ended 6.5 ms after subject `exp` (protocol overhead around the declared step
  limit); shares 13.6 % / 32.4 %. The margin is part of the rule.
- Without the policy, audience escalation to `target-c` succeeds; with it, the
  executor rejects scopes not in the subject token, and V2 rejects an audience
  without a matching scope ("Requested audience not available").
- The `grant-type` condition applies the policy to every client that exchanges
  in the realm, a superset of "only `flow`".
- Worker switch: 0 consecutive steps on the same worker; gap between steps
  p95 0.25 s.

### Comparison: lenient rule (not P-05 compliant)

`SPIKE_B_SECTION_RULE=lenient`: a caller step starts while the subject token
is still valid, regardless of its own length. Same seed, `raw/b/lenient/`.

| Cut | `needs_reauth` | Runs whose caller section ended after subject `exp` |
|---|---|---|
| caller1_service2 | 0/500 | 69 |
| caller3 | 111/500 (22.2 %) | 162 |

All step calls at the targets succeeded (no 401), because the exchanged
token lives its own 300 s. This shows what Keycloak alone permits: the short
cut reaches 0 % only by letting caller steps run up to one step length past
the person's token, which P-05 forbids. It is not a candidate for the
decision; it quantifies the cost of P-05 (14.8 % vs. 0 % under the synthetic
distribution). Canary: 0 findings, 0 of 2842 worker tokens were subject tokens.

## Verdict (recommendation)

**Stop criterion formally reached under the synthetic distribution**: in the
cut "short caller, then service" 14.8 % `needs_reauth` > 2 %. Everything else
holds: downscoping is configurable and effective, the subject token never left
`flow-control`, all negative cases are rejected, RR2 is answered (yes).

The share is fully determined by the remaining lifetime at hand-over, which
was synthetic (risk of part 5.6). With R ≥ 60 s at hand-over the short cut had
0/395. Recommendation: **no Go on P-32 yet; Go with fallback** only if both
hold: (1) the R distribution is recorded from a real LibreChat installation,
and (2) the design rule "hand-over only with R ≥ caller section + margin,
otherwise fresh person token first, else `needs_reauth` at submission" is
accepted. If real R shows the same mass below 60 s, the fallback of SE-39 d
applies (`caller` only for synchronous single sections). RR2 gives no reason
to drop `owner`.

Design rule for templates (F7): three caller steps of 5–60 s exceed 2 % for
any R below about 180 s; long caller sections are flagged by the validator.

## Open items

- Record R and `aud` on the real R5 path with LibreChat (step 2 of the setup).
- Exchanged token lifetime: whether a shorter per-client lifespan of the
  target clients (or V2 behaviour) can tie it to the subject `exp`.
- mTLS pool identity, `flow-control` restart with live subject tokens (key in
  memory: lost by design → `needs_reauth`), measurement on the Linux
  reference VM.
