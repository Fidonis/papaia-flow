# STUDIO-P03: `find_apps` names the shared find contract

| | |
|---|---|
| Target | `papaia-studio` @ `6156ed9` |
| Status | draft, not filed |
| IDs | Review panel roadmap item 13; Flow ADR 0091; Studio ADR 0044 |
| Dependencies | none |
| Patch | one line in `BuilderService.find_apps`, below |

## Problem

The knowledge map delegates "does this exist already" to two tools:
Studio's `find_apps` and Flow's `find_workflows`. Flow v2 answers in
Studio's shape, with the same bounds (purpose 3 to 500 characters, limit 1
to 25) and the same item core (`name`, `purpose`, `team`, `link`, `score`).
Nothing in the answer says so, however, so a client cannot tell which shape
it reads.

## Proposal

1. `find_apps` adds `"format": "papaia.find/1"` at the top level of its
   answer. Everything else stays as it is: `legacy_tools` and `tier` are
   Studio's own fields next to the core.
2. Changes to the core (bounds, fields, score range) are agreed between the
   modules and raise the format version.

```diff
-        return {"items": items[:limit], "legacy_tools": legacy, "note": _FIND_APPS_NOTE}
+        return {
+            "format": "papaia.find/1",
+            "items": items[:limit],
+            "legacy_tools": legacy,
+            "note": _FIND_APPS_NOTE,
+        }
```

`test_find_apps_shape_and_no_internal_fields` keeps passing: it checks the
item fields, not the top level.

## Why a proposal and not an issue

Studio may want to version its own tool differently, for example in the
tool annotations. The fit of the line is certain; the choice is Studio's.
