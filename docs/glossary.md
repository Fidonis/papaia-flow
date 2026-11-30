# Glossary

Own terminology of papaia Flow (OS-13). Generic terms are workflow, flow,
trigger, webhook, schedule, step, action, run, connection and node as a graph
term. Product terms:

| UI (German) | Identifier | Meaning |
|---|---|---|
| Ablauf | `flow` | A versioned workflow definition |
| Schritt | `step` | One unit of work inside a flow |
| Baustein | `block` | Editor only: an entry in the step catalogue |
| Auslöser | `trigger` | What starts a run |
| Verbindung | `connection` | Approved configuration to reach a target system |
| Lauf | `run` | One execution of a released flow |
| Freigabe | `approval` | A decision by an authenticated person |
| Pfad | `edge` | A derived connection between steps in the editor |
| Anbieter | `provider` | Trigger or action implementation outside the Flow process (provider contract) |
| Positionsmarke | `position` | Resume marker of a trigger subscription |
| Lauf-Identität | `caller`, `approver`, `service`, `owner` | Identity mode of a run section |
| Prüfung | `review` | Review of a version before it may run; kept apart from „Freigabe“ inside a run |
| Einreichen | `submit` | Handing a draft over for review (`POST /releases`) |
| Risikostufe | `risk level` | G, T, H or K; sets the approval slots of a version |
| Prüfstelle | `approval slot` | One role that decides on a version (reviewer, data owner, DPO, works council, service account) |

Deliberately not used: "node" as a product term, identifiers of other workflow
tools, "execution" for a run.
