# Rights matrix over API and CLI (SE-10)

Written by `make test-matrix` (`packages/flow-services/tests/test_matrix_report.py`).
One line per cell of part 3.3 and path; `allowed`/`refused` with the HTTP status.
Rule: reach and folder role of the cell; `-` is no right.

| Action | Role | Rule | Path | Positive | Negative | Result |
|---|---|---|---|---|---|---|
| view_workflow | flow-user | folder viewer | api | allowed (200) | refused (404) | pass |
| view_workflow | flow-user | folder viewer | cli | allowed (200) | refused (404) | pass |
| view_workflow | flow-author | folder viewer | api | allowed (200) | refused (404) | pass |
| view_workflow | flow-author | folder viewer | cli | allowed (200) | refused (404) | pass |
| view_workflow | flow-reviewer | folder viewer | api | allowed (200) | refused (404) | pass |
| view_workflow | flow-reviewer | folder viewer | cli | allowed (200) | refused (404) | pass |
| view_workflow | flow-operator | folder viewer | api | allowed (200) | refused (404) | pass |
| view_workflow | flow-operator | folder viewer | cli | allowed (200) | refused (404) | pass |
| view_workflow | flow-auditor | installation | api | allowed (200) | refused (404) | pass |
| view_workflow | flow-auditor | installation | cli | allowed (200) | refused (404) | pass |
| view_workflow | flow-admin | folder owner | api | allowed (200) | refused (404) | pass |
| view_workflow | flow-admin | folder owner | cli | allowed (200) | refused (404) | pass |
| view_workflow | flow-deployer | - | api | - | refused (403) | pass |
| view_workflow | flow-deployer | - | cli | - | refused (403) | pass |
| view_workflow | flow-breakglass | - | api | - | refused (403) | pass |
| view_workflow | flow-breakglass | - | cli | - | refused (403) | pass |
| start_workflow | flow-user | folder runner | api | allowed (201) | refused (404) | pass |
| start_workflow | flow-user | folder runner | cli | allowed (200) | refused (404) | pass |
| start_workflow | flow-author | folder runner | api | allowed (201) | refused (404) | pass |
| start_workflow | flow-author | folder runner | cli | allowed (200) | refused (404) | pass |
| start_workflow | flow-reviewer | folder runner | api | allowed (201) | refused (404) | pass |
| start_workflow | flow-reviewer | folder runner | cli | allowed (200) | refused (404) | pass |
| start_workflow | flow-operator | folder runner | api | allowed (201) | refused (404) | pass |
| start_workflow | flow-operator | folder runner | cli | allowed (200) | refused (404) | pass |
| start_workflow | flow-auditor | - | api | - | refused (403) | pass |
| start_workflow | flow-auditor | - | cli | - | refused (403) | pass |
| start_workflow | flow-admin | folder owner | api | allowed (201) | refused (404) | pass |
| start_workflow | flow-admin | folder owner | cli | allowed (200) | refused (404) | pass |
| start_workflow | flow-deployer | - | api | - | refused (403) | pass |
| start_workflow | flow-deployer | - | cli | - | refused (403) | pass |
| start_workflow | flow-breakglass | - | api | - | refused (403) | pass |
| start_workflow | flow-breakglass | - | cli | - | refused (403) | pass |
| edit_draft | flow-user | - | api | - | refused (403) | pass |
| edit_draft | flow-user | - | cli | - | refused (403) | pass |
| edit_draft | flow-author | folder editor | api | allowed (201) | refused (403) | pass |
| edit_draft | flow-author | folder editor | cli | allowed (200) | refused (403) | pass |
| edit_draft | flow-reviewer | - | api | - | refused (403) | pass |
| edit_draft | flow-reviewer | - | cli | - | refused (403) | pass |
| edit_draft | flow-operator | - | api | - | refused (403) | pass |
| edit_draft | flow-operator | - | cli | - | refused (403) | pass |
| edit_draft | flow-auditor | - | api | - | refused (403) | pass |
| edit_draft | flow-auditor | - | cli | - | refused (403) | pass |
| edit_draft | flow-admin | folder owner | api | allowed (201) | refused (403) | pass |
| edit_draft | flow-admin | folder owner | cli | allowed (200) | refused (403) | pass |
| edit_draft | flow-deployer | folder editor | api | allowed (201) | refused (403) | pass |
| edit_draft | flow-deployer | folder editor | cli | allowed (200) | refused (403) | pass |
| edit_draft | flow-breakglass | - | api | - | refused (403) | pass |
| edit_draft | flow-breakglass | - | cli | - | refused (403) | pass |
| approve_release | flow-user | - | api | - | refused (403) | pass |
| approve_release | flow-user | - | cli | - | refused (403) | pass |
| approve_release | flow-author | - | api | - | refused (403) | pass |
| approve_release | flow-author | - | cli | - | refused (403) | pass |
| approve_release | flow-reviewer | folder reviewer | api | allowed (200) | refused (404) | pass |
| approve_release | flow-reviewer | folder reviewer | cli | allowed (200) | refused (404) | pass |
| approve_release | flow-operator | - | api | - | refused (403) | pass |
| approve_release | flow-operator | - | cli | - | refused (403) | pass |
| approve_release | flow-auditor | - | api | - | refused (403) | pass |
| approve_release | flow-auditor | - | cli | - | refused (403) | pass |
| approve_release | flow-admin | - | api | - | refused (403) | pass |
| approve_release | flow-admin | - | cli | - | refused (403) | pass |
| approve_release | flow-deployer | - | api | - | refused (403) | pass |
| approve_release | flow-deployer | - | cli | - | refused (403) | pass |
| approve_release | flow-breakglass | - | api | - | refused (403) | pass |
| approve_release | flow-breakglass | - | cli | - | refused (403) | pass |
| confirm_promotion | flow-user | - | api | - | refused (403) | pass |
| confirm_promotion | flow-user | - | cli | - | refused (403) | pass |
| confirm_promotion | flow-author | - | api | - | refused (403) | pass |
| confirm_promotion | flow-author | - | cli | - | refused (403) | pass |
| confirm_promotion | flow-reviewer | folder reviewer | api | allowed (200) | refused (404) | pass |
| confirm_promotion | flow-reviewer | folder reviewer | cli | allowed (200) | refused (404) | pass |
| confirm_promotion | flow-operator | - | api | - | refused (403) | pass |
| confirm_promotion | flow-operator | - | cli | - | refused (403) | pass |
| confirm_promotion | flow-auditor | - | api | - | refused (403) | pass |
| confirm_promotion | flow-auditor | - | cli | - | refused (403) | pass |
| confirm_promotion | flow-admin | folder owner | api | allowed (200) | refused (404) | pass |
| confirm_promotion | flow-admin | folder owner | cli | allowed (200) | refused (404) | pass |
| confirm_promotion | flow-deployer | - | api | - | refused (403) | pass |
| confirm_promotion | flow-deployer | - | cli | - | refused (403) | pass |
| confirm_promotion | flow-breakglass | - | api | - | refused (403) | pass |
| confirm_promotion | flow-breakglass | - | cli | - | refused (403) | pass |
| execute_promotion | flow-user | - | api | - | refused (403) | pass |
| execute_promotion | flow-user | - | cli | - | refused (403) | pass |
| execute_promotion | flow-author | - | api | - | refused (403) | pass |
| execute_promotion | flow-author | - | cli | - | refused (403) | pass |
| execute_promotion | flow-reviewer | - | api | - | refused (403) | pass |
| execute_promotion | flow-reviewer | - | cli | - | refused (403) | pass |
| execute_promotion | flow-operator | folder runner | api | allowed (201) | refused (403) | pass |
| execute_promotion | flow-operator | folder runner | cli | allowed (200) | refused (403) | pass |
| execute_promotion | flow-auditor | - | api | - | refused (403) | pass |
| execute_promotion | flow-auditor | - | cli | - | refused (403) | pass |
| execute_promotion | flow-admin | folder owner | api | allowed (201) | refused (403) | pass |
| execute_promotion | flow-admin | folder owner | cli | allowed (200) | refused (403) | pass |
| execute_promotion | flow-deployer | - | api | - | refused (403) | pass |
| execute_promotion | flow-deployer | - | cli | - | refused (403) | pass |
| execute_promotion | flow-breakglass | - | api | - | refused (403) | pass |
| execute_promotion | flow-breakglass | - | cli | - | refused (403) | pass |
| set_trigger | flow-user | - | api | - | refused (403) | pass |
| set_trigger | flow-user | - | cli | - | refused (403) | pass |
| set_trigger | flow-author | stage_g editor | api | allowed (201) | refused (403) | pass |
| set_trigger | flow-author | stage_g editor | cli | allowed (200) | refused (403) | pass |
| set_trigger | flow-reviewer | - | api | - | refused (403) | pass |
| set_trigger | flow-reviewer | - | cli | - | refused (403) | pass |
| set_trigger | flow-operator | folder runner | api | allowed (201) | refused (404) | pass |
| set_trigger | flow-operator | folder runner | cli | allowed (200) | refused (404) | pass |
| set_trigger | flow-auditor | - | api | - | refused (403) | pass |
| set_trigger | flow-auditor | - | cli | - | refused (403) | pass |
| set_trigger | flow-admin | folder owner | api | allowed (201) | refused (404) | pass |
| set_trigger | flow-admin | folder owner | cli | allowed (200) | refused (404) | pass |
| set_trigger | flow-deployer | - | api | - | refused (403) | pass |
| set_trigger | flow-deployer | - | cli | - | refused (403) | pass |
| set_trigger | flow-breakglass | installation | api | allowed (201) | refused (403) | pass |
| set_trigger | flow-breakglass | installation | cli | allowed (200) | refused (403) | pass |
| cancel_run | flow-user | own_run viewer | api | allowed (200) | refused (404) | pass |
| cancel_run | flow-user | own_run viewer | cli | allowed (200) | refused (404) | pass |
| cancel_run | flow-author | own_run viewer | api | allowed (200) | refused (403) | pass |
| cancel_run | flow-author | own_run viewer | cli | allowed (200) | refused (403) | pass |
| cancel_run | flow-reviewer | - | api | - | refused (403) | pass |
| cancel_run | flow-reviewer | - | cli | - | refused (403) | pass |
| cancel_run | flow-operator | folder runner | api | allowed (200) | refused (404) | pass |
| cancel_run | flow-operator | folder runner | cli | allowed (200) | refused (404) | pass |
| cancel_run | flow-auditor | - | api | - | refused (403) | pass |
| cancel_run | flow-auditor | - | cli | - | refused (403) | pass |
| cancel_run | flow-admin | folder owner | api | allowed (200) | refused (403) | pass |
| cancel_run | flow-admin | folder owner | cli | allowed (200) | refused (403) | pass |
| cancel_run | flow-deployer | - | api | - | refused (403) | pass |
| cancel_run | flow-deployer | - | cli | - | refused (403) | pass |
| cancel_run | flow-breakglass | installation | api | allowed (200) | refused (403) | pass |
| cancel_run | flow-breakglass | installation | cli | allowed (200) | refused (403) | pass |
| retry_run | flow-user | own_run runner | api | allowed (201) | refused (404) | pass |
| retry_run | flow-user | own_run runner | cli | allowed (200) | refused (404) | pass |
| retry_run | flow-author | own_run runner | api | allowed (201) | refused (403) | pass |
| retry_run | flow-author | own_run runner | cli | allowed (200) | refused (403) | pass |
| retry_run | flow-reviewer | - | api | - | refused (403) | pass |
| retry_run | flow-reviewer | - | cli | - | refused (403) | pass |
| retry_run | flow-operator | service_run runner | api | allowed (201) | refused (403) | pass |
| retry_run | flow-operator | service_run runner | cli | allowed (200) | refused (403) | pass |
| retry_run | flow-auditor | - | api | - | refused (403) | pass |
| retry_run | flow-auditor | - | cli | - | refused (403) | pass |
| retry_run | flow-admin | - | api | - | refused (403) | pass |
| retry_run | flow-admin | - | cli | - | refused (403) | pass |
| retry_run | flow-deployer | - | api | - | refused (403) | pass |
| retry_run | flow-deployer | - | cli | - | refused (403) | pass |
| retry_run | flow-breakglass | - | api | - | refused (403) | pass |
| retry_run | flow-breakglass | - | cli | - | refused (403) | pass |
| view_run_metadata | flow-user | own_run viewer | api | allowed (200, payload full) | refused (404) | pass |
| view_run_metadata | flow-user | own_run viewer | cli | allowed (200, payload full) | refused (404) | pass |
| view_run_metadata | flow-author | folder viewer | api | allowed (200, payload redacted) | refused (404) | pass |
| view_run_metadata | flow-author | folder viewer | cli | allowed (200, payload redacted) | refused (404) | pass |
| view_run_metadata | flow-reviewer | folder viewer | api | allowed (200, payload redacted) | refused (404) | pass |
| view_run_metadata | flow-reviewer | folder viewer | cli | allowed (200, payload redacted) | refused (404) | pass |
| view_run_metadata | flow-operator | folder viewer | api | allowed (200, payload withheld) | refused (404) | pass |
| view_run_metadata | flow-operator | folder viewer | cli | allowed (200, payload withheld) | refused (404) | pass |
| view_run_metadata | flow-auditor | installation | api | allowed (200, payload withheld) | refused (404) | pass |
| view_run_metadata | flow-auditor | installation | cli | allowed (200, payload withheld) | refused (404) | pass |
| view_run_metadata | flow-admin | installation | api | allowed (200, payload withheld) | refused (404) | pass |
| view_run_metadata | flow-admin | installation | cli | allowed (200, payload withheld) | refused (404) | pass |
| view_run_metadata | flow-deployer | - | api | - | refused (403) | pass |
| view_run_metadata | flow-deployer | - | cli | - | refused (403) | pass |
| view_run_metadata | flow-breakglass | installation | api | allowed (200, payload full) | refused (403) | pass |
| view_run_metadata | flow-breakglass | installation | cli | allowed (200, payload full) | refused (403) | pass |
| view_run_payload | flow-user | own_run viewer | api | allowed (200, payload full) | refused (404) | pass |
| view_run_payload | flow-user | own_run viewer | cli | allowed (200, payload full) | refused (404) | pass |
| view_run_payload | flow-author | folder viewer redacted | api | allowed (200, payload redacted) | refused (404) | pass |
| view_run_payload | flow-author | folder viewer redacted | cli | allowed (200, payload redacted) | refused (404) | pass |
| view_run_payload | flow-reviewer | folder viewer redacted | api | allowed (200, payload redacted) | refused (404) | pass |
| view_run_payload | flow-reviewer | folder viewer redacted | cli | allowed (200, payload redacted) | refused (404) | pass |
| view_run_payload | flow-operator | - | api | - | refused (403, payload withheld) | pass |
| view_run_payload | flow-operator | - | cli | - | refused (403, payload withheld) | pass |
| view_run_payload | flow-auditor | - | api | - | refused (403, payload withheld) | pass |
| view_run_payload | flow-auditor | - | cli | - | refused (403, payload withheld) | pass |
| view_run_payload | flow-admin | - | api | - | refused (403, payload withheld) | pass |
| view_run_payload | flow-admin | - | cli | - | refused (403, payload withheld) | pass |
| view_run_payload | flow-deployer | - | api | - | refused (403) | pass |
| view_run_payload | flow-deployer | - | cli | - | refused (403) | pass |
| view_run_payload | flow-breakglass | installation | api | allowed (200, payload full) | refused (403) | pass |
| view_run_payload | flow-breakglass | installation | cli | allowed (200, payload full) | refused (403) | pass |
| view_service_payload | flow-user | service_run support | api | allowed (200, payload full) | refused (404) | pass |
| view_service_payload | flow-user | service_run support | cli | allowed (200, payload full) | refused (404) | pass |
| view_service_payload | flow-author | service_run support | api | allowed (200, payload full) | refused (403, payload redacted) | pass |
| view_service_payload | flow-author | service_run support | cli | allowed (200, payload full) | refused (403, payload redacted) | pass |
| view_service_payload | flow-reviewer | service_run support | api | allowed (200, payload full) | refused (403, payload redacted) | pass |
| view_service_payload | flow-reviewer | service_run support | cli | allowed (200, payload full) | refused (403, payload redacted) | pass |
| view_service_payload | flow-operator | - | api | - | refused (403, payload withheld) | pass |
| view_service_payload | flow-operator | - | cli | - | refused (403, payload withheld) | pass |
| view_service_payload | flow-auditor | - | api | - | refused (403, payload withheld) | pass |
| view_service_payload | flow-auditor | - | cli | - | refused (403, payload withheld) | pass |
| view_service_payload | flow-admin | - | api | - | refused (403, payload withheld) | pass |
| view_service_payload | flow-admin | - | cli | - | refused (403, payload withheld) | pass |
| view_service_payload | flow-deployer | - | api | - | refused (403) | pass |
| view_service_payload | flow-deployer | - | cli | - | refused (403) | pass |
| view_service_payload | flow-breakglass | installation | api | allowed (200, payload full) | refused (403) | pass |
| view_service_payload | flow-breakglass | installation | cli | allowed (200, payload full) | refused (403) | pass |
| create_connection | flow-user | - | api | - | refused (403) | pass |
| create_connection | flow-user | - | cli | - | refused (403) | pass |
| create_connection | flow-author | - | api | - | refused (403) | pass |
| create_connection | flow-author | - | cli | - | refused (403) | pass |
| create_connection | flow-reviewer | - | api | - | refused (403) | pass |
| create_connection | flow-reviewer | - | cli | - | refused (403) | pass |
| create_connection | flow-operator | - | api | - | refused (403) | pass |
| create_connection | flow-operator | - | cli | - | refused (403) | pass |
| create_connection | flow-auditor | - | api | - | refused (403) | pass |
| create_connection | flow-auditor | - | cli | - | refused (403) | pass |
| create_connection | flow-admin | installation | api | allowed (201) | refused (403) | pass |
| create_connection | flow-admin | installation | cli | allowed (200) | refused (403) | pass |
| create_connection | flow-deployer | - | api | - | refused (403) | pass |
| create_connection | flow-deployer | - | cli | - | refused (403) | pass |
| create_connection | flow-breakglass | - | api | - | refused (403) | pass |
| create_connection | flow-breakglass | - | cli | - | refused (403) | pass |
| register_provider | flow-user | - | api | - | refused (403) | pass |
| register_provider | flow-user | - | cli | - | refused (403) | pass |
| register_provider | flow-author | - | api | - | refused (403) | pass |
| register_provider | flow-author | - | cli | - | refused (403) | pass |
| register_provider | flow-reviewer | - | api | - | refused (403) | pass |
| register_provider | flow-reviewer | - | cli | - | refused (403) | pass |
| register_provider | flow-operator | - | api | - | refused (403) | pass |
| register_provider | flow-operator | - | cli | - | refused (403) | pass |
| register_provider | flow-auditor | - | api | - | refused (403) | pass |
| register_provider | flow-auditor | - | cli | - | refused (403) | pass |
| register_provider | flow-admin | installation | api | allowed (201) | refused (403) | pass |
| register_provider | flow-admin | installation | cli | allowed (200) | refused (403) | pass |
| register_provider | flow-deployer | - | api | - | refused (403) | pass |
| register_provider | flow-deployer | - | cli | - | refused (403) | pass |
| register_provider | flow-breakglass | - | api | - | refused (403) | pass |
| register_provider | flow-breakglass | - | cli | - | refused (403) | pass |
| approve_provider | flow-user | - | api | - | refused (403) | pass |
| approve_provider | flow-user | - | cli | - | refused (403) | pass |
| approve_provider | flow-author | - | api | - | refused (403) | pass |
| approve_provider | flow-author | - | cli | - | refused (403) | pass |
| approve_provider | flow-reviewer | installation | api | allowed (200) | refused (403) | pass |
| approve_provider | flow-reviewer | installation | cli | allowed (200) | refused (403) | pass |
| approve_provider | flow-operator | - | api | - | refused (403) | pass |
| approve_provider | flow-operator | - | cli | - | refused (403) | pass |
| approve_provider | flow-auditor | - | api | - | refused (403) | pass |
| approve_provider | flow-auditor | - | cli | - | refused (403) | pass |
| approve_provider | flow-admin | - | api | - | refused (403) | pass |
| approve_provider | flow-admin | - | cli | - | refused (403) | pass |
| approve_provider | flow-deployer | - | api | - | refused (403) | pass |
| approve_provider | flow-deployer | - | cli | - | refused (403) | pass |
| approve_provider | flow-breakglass | - | api | - | refused (403) | pass |
| approve_provider | flow-breakglass | - | cli | - | refused (403) | pass |
| use_connection | flow-user | - | api | - | refused (403) | pass |
| use_connection | flow-user | - | cli | - | refused (403) | pass |
| use_connection | flow-author | use_right editor | api | allowed (200) | refused (403) | pass |
| use_connection | flow-author | use_right editor | cli | allowed (200) | refused (403) | pass |
| use_connection | flow-reviewer | - | api | - | refused (403) | pass |
| use_connection | flow-reviewer | - | cli | - | refused (403) | pass |
| use_connection | flow-operator | - | api | - | refused (403) | pass |
| use_connection | flow-operator | - | cli | - | refused (403) | pass |
| use_connection | flow-auditor | - | api | - | refused (403) | pass |
| use_connection | flow-auditor | - | cli | - | refused (403) | pass |
| use_connection | flow-admin | installation | api | allowed (200) | refused (403) | pass |
| use_connection | flow-admin | installation | cli | allowed (200) | refused (403) | pass |
| use_connection | flow-deployer | - | api | - | refused (403) | pass |
| use_connection | flow-deployer | - | cli | - | refused (403) | pass |
| use_connection | flow-breakglass | - | api | - | refused (403) | pass |
| use_connection | flow-breakglass | - | cli | - | refused (403) | pass |
| confirm_connection_use | flow-user | - | api | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | pass |
| confirm_connection_use | flow-user | - | cli | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | pass |
| confirm_connection_use | flow-author | - | api | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | pass |
| confirm_connection_use | flow-author | - | cli | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | pass |
| confirm_connection_use | flow-reviewer | folder reviewer | api | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | pass |
| confirm_connection_use | flow-reviewer | folder reviewer | cli | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | pass |
| confirm_connection_use | flow-operator | - | api | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | pass |
| confirm_connection_use | flow-operator | - | cli | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | pass |
| confirm_connection_use | flow-auditor | - | api | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | pass |
| confirm_connection_use | flow-auditor | - | cli | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | pass |
| confirm_connection_use | flow-admin | - | api | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | pass |
| confirm_connection_use | flow-admin | - | cli | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | pass |
| confirm_connection_use | flow-deployer | - | api | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | pass |
| confirm_connection_use | flow-deployer | - | cli | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | pass |
| confirm_connection_use | flow-breakglass | - | api | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | pass |
| confirm_connection_use | flow-breakglass | - | cli | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | open: approval of a release beyond the author ceiling (reviewer slot, ADR 0048, ADR 0052) | pass |
| kill_switch | flow-user | - | api | - | refused (403) | pass |
| kill_switch | flow-user | - | cli | - | refused (403) | pass |
| kill_switch | flow-author | own_workflow editor | api | allowed (200) | refused (403) | pass |
| kill_switch | flow-author | own_workflow editor | cli | allowed (200) | refused (403) | pass |
| kill_switch | flow-reviewer | - | api | - | refused (403) | pass |
| kill_switch | flow-reviewer | - | cli | - | refused (403) | pass |
| kill_switch | flow-operator | folder runner | api | allowed (200) | refused (404) | pass |
| kill_switch | flow-operator | folder runner | cli | allowed (200) | refused (404) | pass |
| kill_switch | flow-auditor | - | api | - | refused (403) | pass |
| kill_switch | flow-auditor | - | cli | - | refused (403) | pass |
| kill_switch | flow-admin | folder owner | api | allowed (200) | refused (404) | pass |
| kill_switch | flow-admin | folder owner | cli | allowed (200) | refused (404) | pass |
| kill_switch | flow-deployer | - | api | - | refused (403) | pass |
| kill_switch | flow-deployer | - | cli | - | refused (403) | pass |
| kill_switch | flow-breakglass | installation | api | allowed (200) | refused (403) | pass |
| kill_switch | flow-breakglass | installation | cli | allowed (200) | refused (403) | pass |
| audit | flow-user | - | api | - | refused (403) | pass |
| audit | flow-user | - | cli | - | refused (403) | pass |
| audit | flow-author | - | api | - | refused (403) | pass |
| audit | flow-author | - | cli | - | refused (403) | pass |
| audit | flow-reviewer | - | api | - | refused (403) | pass |
| audit | flow-reviewer | - | cli | - | refused (403) | pass |
| audit | flow-operator | - | api | - | refused (403) | pass |
| audit | flow-operator | - | cli | - | refused (403) | pass |
| audit | flow-auditor | installation | api | allowed (200) | refused (403) | pass |
| audit | flow-auditor | installation | cli | allowed (200) | refused (403) | pass |
| audit | flow-admin | installation | api | allowed (200) | refused (403) | pass |
| audit | flow-admin | installation | cli | allowed (200) | refused (403) | pass |
| audit | flow-deployer | - | api | - | refused (403) | pass |
| audit | flow-deployer | - | cli | - | refused (403) | pass |
| audit | flow-breakglass | - | api | - | refused (403) | pass |
| audit | flow-breakglass | - | cli | - | refused (403) | pass |
| manage_bindings | flow-user | - | api | - | refused (403) | pass |
| manage_bindings | flow-user | - | cli | - | refused (403) | pass |
| manage_bindings | flow-author | - | api | - | refused (403) | pass |
| manage_bindings | flow-author | - | cli | - | refused (403) | pass |
| manage_bindings | flow-reviewer | - | api | - | refused (403) | pass |
| manage_bindings | flow-reviewer | - | cli | - | refused (403) | pass |
| manage_bindings | flow-operator | - | api | - | refused (403) | pass |
| manage_bindings | flow-operator | - | cli | - | refused (403) | pass |
| manage_bindings | flow-auditor | - | api | - | refused (403) | pass |
| manage_bindings | flow-auditor | - | cli | - | refused (403) | pass |
| manage_bindings | flow-admin | folder owner | api | allowed (200) | refused (403) | pass |
| manage_bindings | flow-admin | folder owner | cli | allowed (200) | refused (403) | pass |
| manage_bindings | flow-deployer | - | api | - | refused (403) | pass |
| manage_bindings | flow-deployer | - | cli | - | refused (403) | pass |
| manage_bindings | flow-breakglass | - | api | - | refused (403) | pass |
| manage_bindings | flow-breakglass | - | cli | - | refused (403) | pass |
| resolve_review | flow-user | - | api | - | refused (403) | pass |
| resolve_review | flow-user | - | cli | - | refused (403) | pass |
| resolve_review | flow-author | - | api | - | refused (403) | pass |
| resolve_review | flow-author | - | cli | - | refused (403) | pass |
| resolve_review | flow-reviewer | - | api | - | refused (403) | pass |
| resolve_review | flow-reviewer | - | cli | - | refused (403) | pass |
| resolve_review | flow-operator | folder runner | api | allowed (409) | refused (404) | pass |
| resolve_review | flow-operator | folder runner | cli | allowed (409) | refused (404) | pass |
| resolve_review | flow-auditor | - | api | - | refused (403) | pass |
| resolve_review | flow-auditor | - | cli | - | refused (403) | pass |
| resolve_review | flow-admin | folder owner | api | allowed (409) | refused (403) | pass |
| resolve_review | flow-admin | folder owner | cli | allowed (409) | refused (403) | pass |
| resolve_review | flow-deployer | - | api | - | refused (403) | pass |
| resolve_review | flow-deployer | - | cli | - | refused (403) | pass |
| resolve_review | flow-breakglass | - | api | - | refused (403) | pass |
| resolve_review | flow-breakglass | - | cli | - | refused (403) | pass |
| view_approval_evidence | flow-user | - | api | - | refused (403) | pass |
| view_approval_evidence | flow-user | - | cli | - | refused (403) | pass |
| view_approval_evidence | flow-author | - | api | - | refused (403) | pass |
| view_approval_evidence | flow-author | - | cli | - | refused (403) | pass |
| view_approval_evidence | flow-reviewer | - | api | - | refused (403) | pass |
| view_approval_evidence | flow-reviewer | - | cli | - | refused (403) | pass |
| view_approval_evidence | flow-operator | - | api | - | refused (403) | pass |
| view_approval_evidence | flow-operator | - | cli | - | refused (403) | pass |
| view_approval_evidence | flow-auditor | installation | api | allowed (200) | refused (403) | pass |
| view_approval_evidence | flow-auditor | installation | cli | allowed (200) | refused (403) | pass |
| view_approval_evidence | flow-admin | - | api | - | refused (403) | pass |
| view_approval_evidence | flow-admin | - | cli | - | refused (403) | pass |
| view_approval_evidence | flow-deployer | - | api | - | refused (403) | pass |
| view_approval_evidence | flow-deployer | - | cli | - | refused (403) | pass |
| view_approval_evidence | flow-breakglass | - | api | - | refused (403) | pass |
| view_approval_evidence | flow-breakglass | - | cli | - | refused (403) | pass |

Lines: 352; pass: 352; with an open part: 16.
