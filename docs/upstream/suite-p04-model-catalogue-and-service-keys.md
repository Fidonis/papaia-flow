# SUITE-P04: Model catalogue for modules and a gateway key per module

| | |
|---|---|
| Target | `papaia` @ `717dc5b` (gateway, add-on wiring), `papaia-studio` @ `6156ed9` (catalogue, presets) |
| Status | draft, not filed |
| IDs | Review panel roadmap item 15; FA-06, SE-50, SE-70, DS-06, T-63 |
| Dependencies | none |
| Patch | no |

## Problem

papaia Flow releases language-model steps only on routes the suite allows
(ADR 0083) and calls models only through the platform gateway (ADR 0084).
Two pieces it needs live elsewhere:

1. **The catalogue.** Studio knows each model alias with its location and
   the highest data class it may receive (`LlmModelEntry` in
   `packages/core/src/papaia_studio_core/catalog.py`) and the routing
   presets (`llm_routing`, `presets.py`). No module can read them. Flow's
   operator copies the aliases into Flow's environment file; the copies can
   drift from Studio.
2. **The key.** The platform services reach the gateway with keys from the
   platform's environment. An add-on has no documented way to get a key of
   its own, with its own limits, and to join the gateway's network.

## Proposal

1. **Publish the catalogue.** The platform publishes the model catalogue
   and the chosen preset as one read-only document for modules, for
   example as `model_info` of each alias at the gateway (`location`,
   `max_class`) plus the preset name in the platform configuration. Studio
   stays the place where it is edited. Flow reads it instead of its own
   copy and keeps checking the floors of the presets.
2. **A key per module.** The platform issues each add-on that declares
   language-model use in its manifest a gateway key of its own, as a file
   secret, with the module's limits set at the gateway. The add-on bundle
   joins the module's worker to the gateway network.
3. **One record of relaxations.** A change of preset or catalogue is a
   policy change in the suite (SE-70, T-63). Flow already chains every
   change of its routes; the platform records changes at the source.

## What Flow does until then

- `model_routes` and `llm_budget` in Flow's environment file, checked
  against Studio's floors at load.
- `FLOW_LLM_GATEWAY_URL` and `FLOW_LLM_GATEWAY_KEY_FILE` are set by the
  operator; the add-on bundle does not set them.
