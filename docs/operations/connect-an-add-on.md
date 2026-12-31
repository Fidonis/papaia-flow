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

- Access to the server papaia runs on, with the right to use `docker`.
- The core from 1.16.2 on. Earlier versions do not allow the sign-in.
- Accounts with the right roles. One person may have both:

  | Task | Role |
  | --- | --- |
  | enter a provider, suspend a link | `flow-admin` |
  | approve or refuse a provider or a link | `flow-reviewer` |

- A browser. It may run on another device than the server.

## 1. Prepare the command

The command is already in the container `flow-api`; you install nothing. Enter these two lines on the
server. They hold until you close the window:

```sh
flow() { docker exec -i $(test -t 0 && echo -t) -e LANG=en \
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
3. After a few seconds the command says "Signed in as …".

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

Each step says "reads only", "changes data" or "sends something out". `flow provider reject` refuses it.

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
2. The second person runs `flow login` and confirms the code in **their** browser with **their** account. They
   need not sit at the server but should see where the code comes from, for example on a shared screen.
3. They read with `show` and approve. Then `flow logout`.

Flow records for every approval who gave it, when and with which reason.

## Sign out

```sh
flow logout
```

The sign-in lies only in the memory of the container, in `/tmp/flow-cli`. It goes with `flow logout`, with
every restart of the container and at the latest when the session at the identity provider ends. **Until then
everybody who may use `docker` on the server can act on your behalf.** So always sign out.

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
