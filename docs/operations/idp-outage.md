# IdP outage and break-glass

1. **Assess.** Is the IdP down for Flow only, or for everyone? While it is
   down, nobody signs in to Flow and break-glass cannot be activated.
   Running service runs continue; `caller` runs whose token expires go to
   `needs_reauth`. A person who is signed in works on as long as the access
   token is valid. Two times matter:

   | What | How long |
   | --- | --- |
   | Lifetime of access tokens | a setting of the IdP, usually minutes |
   | Signing keys of the IdP in Flow | read again every ten minutes; one hour while the IdP cannot be reached |

   After that hour flow-api answers every request with 503
   (`FLOW-API-KEYS-UNAVAILABLE`), and it takes tokens again a few seconds
   after the IdP is back. Set no lifetime above one hour: such a token would
   be valid longer than Flow can check it in an outage.
2. **Pause, if runs must stop** (for example a suspected compromise):

   ```sh
   docker compose exec flow-control \
     flow-outage --actor "<your name>" --reason "<why>" pause
   ```

   flow-control applies it in its next round; the governance chain shows
   `outage.paused` with the actor `host:<your name>`.
3. **Lock a person, if needed** (for example a lost device):

   ```sh
   docker compose exec flow-control \
     flow-outage --actor "<your name>" --reason "<why>" lock P-1234
   ```

   The person is refused on the next request. The lock effects (tokens,
   delegations, break-glass, tasks) follow in the next round. An installation
   without a person directory uses the same command when a person leaves.
4. **When the IdP is back:**
   * A person with `flow-breakglass` activates break-glass and releases the
     global switch: `flow switch global off --reason ...`.
   * flow-admin checks each host lock and lifts it if it is no longer
     needed: `flow access host-locks`, then
     `flow access lift-lock <id> --reason ...`.
   * flow-admin works through the follow-up tasks: `flow access tasks`.
5. **Report.** ISB, DPO and works council receive the chain entries over the
   SIEM export, as for break-glass (ADR 0060).

`flow-outage` cannot resume, unlock, read or export anything (SE-27).
