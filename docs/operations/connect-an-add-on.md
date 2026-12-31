# Connect an add-on to papaia Flow

For administrators. Deutsch: [add-on-anbinden.md](add-on-anbinden.md).

An add-on can bring papaia Flow two things:

| What | For what | Where you see it |
| --- | --- | --- |
| **Provider** | steps that workflows use, for example "Read a meter" | `flow provider list` |
| **Link** | events that start workflows, and actions from the catalog of the platform | `flow link list` |

Neither works before you approve it. With the four-eyes rule on, this takes two persons. The console
has no page for it yet; you need the command `flow`.

## What you need

- Access to the server papaia runs on, with the right to use `docker`. Every person has an account of
  their own there. Under a shared account, also `root`, you share one sign-in to Flow.
- The core from 1.16.2 on. Earlier versions do not allow the sign-in.
- Accounts with the right roles. One person may have both:

  | Task | Role |
  | --- | --- |
  | enter a provider, suspend a link | `flow-admin` |
  | approve or refuse a provider or a link | `flow-reviewer` |

- A browser. It may run on another device than the server.

## 1. Prepare the command

The command is already in the container `flow-api`; you install nothing. Enter these lines on the
server. They hold until you close the window:

```sh
flow() { docker exec -i $(test -t 0 && echo -t) -e LANG=en \
  -e "FLOW_CONFIG_DIR=/tmp/flow-cli/$(id -un)" \
  papaia-flow-flow-api-1 flow --output text "$@"; }
```

`papaia-flow-flow-api-1` is the usual name. If your project has another one, `docker ps` shows it: the
name ends in `flow-api-1`.

## 2. Sign in

```sh
flow login
```

1. The command shows an address and a code.
2. Open the address in a browser, enter the code and sign in with **your** account. When the page
   asks whether `flow-cli` may have access, confirm it.
3. After a few seconds the command says "Signed in as …". If somebody else was still signed in under your
   account on the server, it says so and replaces their sign-in.

Before it enters, approves, refuses or suspends anything, the command says "Signed in as …" again. If that
is not your name, the command has acted in the name of that person: sign out, sign in yourself and tell them.

Never confirm a code somebody sent you: whoever asked for it then acts on your behalf.

## 3. Enter a provider

The action `enrol-provider` has to run first
([README of the add-on](../../deploy/papaia-addon/README.md)). It prints the address and the signing key.
The description of the provider is a file in the package of the add-on; its handbook says where.

```sh
flow provider register - \
  --endpoint https://provider-meter:8443 \
  --signing-key "<signing key>" < /path/to/description.json
```

The dash after `register` means: the file comes from the server through `<`. The command then shows what
workflows can do with the provider, and the state "waits for approval".

## 4. Approve a provider

First show what you approve:

```sh
flow provider show meter
flow provider approve meter --reason "checked"
```

**Read and approve directly one after the other; nobody may enter it again in between.** The approval counts
for the entry that is there at that moment.

Each step says "reads only", "changes data" or "sends something out". "effect unknown" means: ask who made the
add-on before you approve. `flow provider reject` refuses it.

## 5. Approve a link

You do not enter a link; Flow finds it by itself after the add-on was installed.

```sh
flow link list
flow link show meter-readings
```

`show` names what the link offers and the complete command to approve it, with a long number after
`--digest`. The number stands for exactly what you have read. Copy the command.

One person alone can suspend a link, at once:

```sh
flow link suspend meter-readings --reason "why"
```

## The second person

With the four-eyes rule on:

- **Provider:** whoever entered it may not approve it.
- **Link:** two persons approve with the same command. After the first one the state is "one person approved, a
  second one is missing".

To change the person:

1. The first person signs out: `flow logout`.
2. **The second person signs in to the server with their own account there and enters all commands
   themselves**, also those of sections 1 and 2.
3. They read with `show` and approve. Then `flow logout`.

If the second person has no access to the server, they can confirm `flow login` in the window of the first
person over a shared screen. Then it is technically the window of the first person that acts. That protects from
mistakes, not from intent. Stay until `flow logout` has run.

Flow records for every approval who gave it, when and with which reason.

## Sign out

```sh
flow logout
```

`flow logout` makes the sign-in useless at the identity provider and deletes it here. If the identity provider
does not answer, it is deleted here all the same, and the command says that it ends there only with its session.
Your other sign-ins to papaia in the same browser stay.

The sign-in lies only in the memory of the container, under `/tmp/flow-cli`. It also goes with every restart of
the container. **While you are signed in, everybody who may use `docker` on the server can act on your behalf.**
So always sign out.

## When something does not work

| Message | What to do |
| --- | --- |
| "the client flow-cli lacks the scope aud-flow" or `invalid_scope` | update the core to 1.16.2 or later and start it |
| "The code has expired" | run `flow login` again |
| `not signed in` | run `flow login` first |
| `FLOW-ACCESS-NO-ROLE` | your account lacks the role, see "What you need"; sign in again after it was given |
| `FLOW-PROVIDER-SAME-PERSON` | another person has to approve |
| `FLOW-LINK-DECLARATION-CHANGED` | the add-on has changed; read `flow link show` again and approve with the new number |
| `No such container` | look the name up with `docker ps`, see step 1 |
