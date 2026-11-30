"""Shared cases for the definition tests (importable module, not a conftest)."""

from __future__ import annotations

from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
VALID = sorted((FIXTURES / "valid").glob("*.yaml"))

MINIMAL = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: minimal, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - {id: hello, type: set@1, values: {greeting: "hello"}}
"""


def read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def with_steps(
    steps_yaml: str,
    *,
    run_as: str = "{mode: service, identity: svc-flow-demo}",
    triggers: str = "    - {id: start, type: manual@1}\n",
) -> str:
    """A minimal definition with the given block of step lines (indented by four)."""
    return (
        "apiVersion: flow.papaia/v1beta1\n"
        "kind: Workflow\n"
        "metadata: {name: case, folder: demo}\n"
        "spec:\n"
        "  data_class: internal\n"
        f"  run_as: {run_as}\n"
        "  triggers:\n"
        f"{triggers}"
        "  steps:\n"
        f"{steps_yaml}"
    )
