# papaia-flow-interpreter

Runs `flow.papaia/v1beta1` definitions on the execution layer
(`papaia-flow-engine`). The interpreter is the planner of a run: it replays the
definition over the recorded steps and returns the next step or the end of the
run (ADR 0029, ADR 0030). Expressions are evaluated in a separate helper
process with a hard time limit (AR-07, P-42).
