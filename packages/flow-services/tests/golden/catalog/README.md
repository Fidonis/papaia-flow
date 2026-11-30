# Platform catalog with model routes

`core-gateway.services.json` is an unchanged copy of
`tools/tests/golden/catalog/core-gateway.services.json` of `Fidonis/papaia`
at commit `0964ed50be82a88ed65604cb0c38d56f4a76cf86`
("feat(model-gateway): give every model route a data class and publish it
in the catalog"). It is the catalog the core renders for its model gateway:
every alias carries the highest data class it may receive (`max_class`).

`../../test_model_catalog_reread.py` copies it into a temporary directory
and changes it between two checks, as the core does when the operator
changes the class of a route. Replace the copy when the core changes the
golden file, and note the new commit here.
