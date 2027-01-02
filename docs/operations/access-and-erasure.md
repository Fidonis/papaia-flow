# Access and erasure

For the person who looks after data protection in your company: how to give out or erase what papaia Flow
holds about a person. Deutsch: [Auskunft und Löschung](auskunft-und-loeschung.md).

This page is also what the guide of the papaia platform to `papaia-ctl person export` and `person erase`
means by "the means of the add-on": papaia Flow does not answer these commands itself yet. A request there
ends as `partial` also when you erased everything here.

## What you need

- **You are designated as data protection officer in papaia Flow.** Only this person may use the commands,
  not even an administrator. Somebody with the role owner on the top folder designates you:
  `flow access designate dpo ID /`
- A role of papaia Flow, for example `flow-member`, so that you can sign in.
- **The id of the person** at the identity provider, not the user name. On the platform
  `papaia-ctl person find --name=<user name>` shows it in the column `sub`, also for a deleted account.
- A case reference, for example `DSAR-2027-004`. Do not write a name into it.

Prepare the command `flow` and sign in: [Connect an add-on, sections 1 and 2](connect-an-add-on.md#1-prepare-the-command).

Each command files a request first, so it is on record who looked for whom and when.

## Give access

This command stands for itself, without the prepared `flow`, so that only the data ends in the file:

```sh
(umask 077; docker exec -e LANG=en -e "FLOW_CONFIG_DIR=/tmp/flow-cli/$(id -un)" \
  papaia-flow-flow-api-1 flow person export ID \
  --reference DSAR-2027-004 --out - > access.json)
```

The screen shows what was found. **The file holds every content in clear**, also that of runs. Other people
can be named in it: read it before you give it out, and delete the file afterwards.

**Runs nobody started by hand.** Some workflows run under the account of a person while an event or a schedule
starts them, for example a message to a shared mailbox. What is in them can come from other people. In the file
these runs are on their own, under `event_runs`, and the command names their numbers. Check each one and take out
what is not about the person. Such runs the person repeated count as well, runs of a
failure workflow, and runs of which nobody can tell any more how they began.

If the person repeated a run that somebody else started by hand, it counts as the person's own. Data of others can be
in it too.

If the person also appears without an account, for example as a customer with a mail address, look for it
with `--identifier anna@example.org`. You can name several values. Only the exact value of a whole field is
found, not a name inside a sentence.

## Erase

1. **Lock the account at the identity provider first.** Do not delete it yet if you run `papaia-ctl person erase`
   afterwards. While the account is active, the next reconciliation brings the name back until it is locked.
2. Run:

   ```sh
   flow person erase ID --reference DSAR-2027-004
   ```

3. The command shows the person, what papaia Flow holds, every run and kept value it is going to erase, and which runs
   under their account it leaves. Nothing is erased up to here. If it says "papaia Flow holds nothing under this id", you may have typed the user name instead of
   the id.
4. If it is the right person, type the user name or the id. Anything else stops the command.
5. Read at the end what is left to do and what stays.

| Under "This is left to do" | What you do |
| --- | --- |
| Runs have not ended | Have them cancelled (`flow run cancel NUMBER --reason "erasure"`, by somebody who may) or wait for their end, then run the command again |
| Runs under their account that an event or a schedule started | Look at them and decide: messages and data of other people can be in them. Erase single ones with `--run NUMBER`, all of them with `--event-runs`. If you do nothing, the content goes by itself; the command names the time |
| Runs of others that name the person | Look at them and decide. Erase single ones with `--run NUMBER`. This works only for runs the search found |
| Values workflows keep that name the person | Look at them and decide. Erase single ones with `--state WORKFLOW KEY` |
| The account is still active | Lock it at the identity provider |
| In a folder no other person has the role owner by name | Give somebody the role if nobody looks after it otherwise. The erasure does not wait for it: the right of the person comes first |

You can repeat the command as often as you like. Once nothing is left to do, papaia Flow is done.

## What is erased

- the content of every ended run the person started by hand, with its chunk and subflow runs and files of the runs
- their notifications, settings and mail address
- their unsaved drafts
- their requests for workflows
- their name and their reason at requests for debug of traces
- the traces of these runs at the telemetry add-on. Flow sends the deletion in the background and tries again
  while the add-on is away; *Einstellungen > Telemetrie* says how many are open. It needs the secret
  `PAPAIA_FLOW_DELETIONS_SECRET`
- what workflows keep between runs under their id or a value of `--identifier`
- user name and display name in the directory. The id stays there, so that an old sign-in stays locked. The same
  happens by itself when an account is deleted at the identity provider, with the second reconciliation after that.
  When more accounts vanish at once than are left, papaia Flow keeps their names for seven days and warns in the log:
  perhaps the identity provider did not list everyone
- the id in evidence of approvals: a pseudonym takes its place, unless a retention duty still runs

## What stays

| What | How long |
| --- | --- |
| The id in the audit chain and with what the person built, submitted or approved | without a period, as a record |
| Their rights and deputies with the id | until somebody revokes them, then as a record |
| Rows in the access log, with a pseudonym only | 90 days |
| That there was a run, without content and person | 90 days, unless set otherwise |
| This request with the id and the reference | 3 years |
| Reasons somebody typed when cancelling or approving | with the log. A name in them is not found |

## What the command does not reach

- **Files in connected folders** and data in other systems a workflow sent something to, mails included. Erase there
  yourself.
- **Backups.** What was backed up before the erasure is in them until your retention deletes them. If one is restored on
  the platform, papaia Flow erases the same again. This holds only where the platform keeps an erasure journal (profile
  `lifecycle`). Without it, run the command again after a restore.
- **The text of the workflows.** A name somebody wrote into a workflow stays there.
- **Other parts of the platform**, for example the chat. `papaia-ctl person erase` is for them.

## For scripts

Without a terminal both commands answer in JSON. `person erase` then needs `--confirm ID`.

| Exit | Meaning |
| --- | --- |
| 0 | done. What stays by rule is in the answer all the same |
| 1 | refused, or papaia Flow holds nothing for this id |
| 2 | wrong usage or not confirmed. Nothing was erased |
| 3 | papaia Flow cannot be reached. If it stopped in the middle of an erasure, run it again |
| 4 | done, but something is left to do (`"todo": true` in the answer) |
