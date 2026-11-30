# papaia-flow-definition

The workflow definition format `flow.papaia/v1beta1` of papaia Flow:

- strict YAML loader (no anchors, aliases, duplicate keys, tags or merge keys;
  YAML 1.2 core scalars without timestamps),
- JSON Schema of the format (`schema/workflow-v1beta1.json`),
- semantic checks (step references, identity modes, secrets and host names),
- CEL expressions: compilation, subset check and referenced paths from the
  syntax tree,
- interpolation rules,
- definition digest and behaviour digest.

Used by the API, the CLI and the execution layer. Requirements: AR-06, AR-07,
AR-08, AR-10, AR-11, AR-12, AR-27, AR-46, AR-66, FA-04, FA-05, FA-22, FA-32.
