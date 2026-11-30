"""Validate both OpenAPI documents (step 1 of spike f)."""

from pathlib import Path

import yaml
from openapi_spec_validator import validate
from openapi_spec_validator.readers import read_from_filename

HERE = Path(__file__).resolve().parent / "openapi"
for name in ("flow-side.v1alpha.yaml", "provider-side.v1alpha.yaml"):
    spec, base_uri = read_from_filename(str(HERE / name))
    validate(spec, base_uri=base_uri)
    yaml.safe_load((HERE / name).read_text())
    print(f"valid: {name}")
