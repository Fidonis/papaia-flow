# CORE-P04: One platform-wide security profile

| | |
|---|---|
| Target | `papaia` (core) at `717dc5b` |
| Status | draft, not filed |
| IDs | Flow ADR 0110 |
| Dependencies | none |
| Patch | no |

## Problem

- Flow knows the security profiles `standard` and `kritis` (Flow ADR 0110).
  Under `kritis` every Flow process refuses to start while a setting weakens
  transport security, verification or isolation.
- The add-on takes the profile from `PAPAIA_SECURITY_PROFILE`
  (`${PAPAIA_SECURITY_PROFILE:-standard}`), so one switch can harden every
  module of an installation. The core neither declares nor passes this
  variable; today an operator has to set it in the add-on's own `.env`.

## Proposal

1. **Variable.** The core declares `PAPAIA_SECURITY_PROFILE` in its
   `.env.example` with the values `standard` (default) and `kritis` and
   refuses any other value in `papaia-ctl`.
2. **Hand-over.** `papaia-ctl addon install` and every later run of an
   add-on pass the core's value into the add-on's environment, so the add-on
   cannot fall back to `standard` while the core runs `kritis`.
3. **Own services.** The core applies the same meaning to its own services
   (for example no plain-HTTP registry, mutual TLS between services); which
   settings that refuses is the core's own decision.
4. **Nothing changes under `standard`.**
