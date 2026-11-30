# Answers of the model gateway

Answers of the platform's model gateway with its class guard, in the form
the guard of `Fidonis/papaia` gives them behind the pinned gateway image
(commit `550e789` "feat(model-gateway): refuse a request whose data class is
above the class of its route", section "Refusal above the route class" of
its `docs/model-gateway.md`):

| File | Status | `x-papaia-error-code` |
|---|---|---|
| `class_exceeded.json` | 403 | `class_exceeded` |
| `invalid_data_class.json` | 400 | `invalid_data_class` |
| `route_class_unknown.json` | 503 | `route_class_unknown` |
| `answered.json` | 200 | none (an answer at or below the route class) |

Each refusal carries the code twice: in the header `x-papaia-error-code`
and in `error.provider_specific_fields.error.code` of the body. The gateway
sets `error.code` itself to the HTTP status, so that field names no code.
The message is the guard's German and English text; Flow never reads it.
The correlation id is a fixed example value.

`../../test_model_gateway_class_header.py` replays these answers. Replace
them when the core changes the answer of its class guard, and note the new
commit here.
