# CEL subset for Flow expressions (draft from spike M0 (c))

Derived from every expression in the example flows R1 and X1 and the
interpolation rule AR-46. Everything not listed is outside the subset and is
rejected by the validator from M1 on (to be enforced by a syntax-tree check;
the spike does not enforce it yet).

## Roots (declared variables)

| Name | Type | Content |
|---|---|---|
| `trigger` | dyn (map) | the event: `id`, `subject`, `time`, `data.*` |
| `steps` | dyn (map) | `steps.<id>.output.*` of completed steps |
| `env` | dyn (map) | environment variables of the flow (no secrets, AR-12) |
| `input` | dyn (map) | input of a `validate@1` step (rules) |
| `now` | timestamp | evaluation time, fixed per evaluation |

Any other root is a compile error (`FLOW-EXPR-UNDECLARED`).

## Language elements

| Element | Examples (from R1/X1) |
|---|---|
| Literals: int, double, string (`'…'`, `"…"`, escapes), bool, null, list, map | `'spam'`, `0`, `true` |
| Field selection and constant index | `steps.locate.output.sources[0].access[0].target`, `trigger.data['subject']` |
| `has(x.f)` presence test | `has(steps.lookup.output)` |
| `size(x)` and `x.size()` for list, map, string (code points) | `size(steps.locate.output.sources) > 0` |
| Comparison `== != < <= > >=` | `steps.release.output.decision == 'approved'` |
| Logic `! && \|\|` with CEL error absorption | `!trigger.data.auto_submitted` |
| Conditional `c ? a : b` | `… ? 'answered' : 'partial'` |
| Arithmetic `+ - * / %` on int and double (no mixing), `+` on string and list | `'Re: ' + x` |
| Membership `in` (list, map keys) | `'spam' in […]` |
| String functions `startsWith`, `endsWith`, `contains`, `matches` (RE2 syntax, linear time) | `trigger.subject.matches('^ns=2;s=Press[0-9]{1,2}\\.Alarm$')` |
| Conversions `string()`, `int()`, `double()` | `string(12)` |
| `timestamp(string)`, `duration(string)`, timestamp − duration, comparison | `timestamp(input.raised_at) > now - duration('1h')` |

Not in the subset (until a use case needs it): macros `all`, `exists`,
`exists_one`, `map`, `filter` (allowed by the libraries, bounded by the time
limit and — in cel-expr-python — by a fixed iteration budget of 10 000),
`uint`, `bytes`, protobuf messages, extension libraries.

## Interpolation (AR-46)

See `celspike/interp.py`: `$${` escapes, a field that is exactly one
`${expr}` keeps its type, otherwise text by fixed rules (string as is, int
decimal, double shortest round-trip form, bool `true`/`false`, null empty,
list/map canonical JSON, bytes rejected). `${ … }` ends at the first `}`
outside string literals and nested braces.

## Known deviations of the candidates on this subset

See `docs/m0/MP-c.md` (measured with `cases/subset.yaml`).
