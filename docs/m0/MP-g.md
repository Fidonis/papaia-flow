# MP-g — Egress: enforcement technique on Compose

Spike (g), specification part 5.3 (g); requirements OP-86, SE-33, SE-93, B-15,
T-68; decisions F4, F6, ENTSCHEIDUNGEN B4 and B5. Code: `spikes/g-egress/`.

## Reproduce

```bash
spikes/g-egress/run.sh
```

Raw data: `docs/m0/raw/g/` (one JSON line per probe, `doctor` output, proxy
log, generated target list). The values below come from the run of
2026-11-15T23:05:48Z (`raw/g/environment.txt`): Docker 29.2.1, linux/arm64,
kernel 6.12.68-linuxkit, Docker Desktop on macOS 26.3 (reference host of
`docs/m0/README.md`).

## Setup

- Two provider networks `flow-p-alpha` and `flow-p-beta`, each `internal`,
  each with exactly one provider container (read-only, `cap_drop: ALL`,
  `no-new-privileges`), not connected to each other (F6).
- `flow-egress` (own Python asyncio proxy, `src/flow_egress.py`) with one leg
  in each provider network and one in `outside`, a normal bridge network that
  stands in for the internet and customer networks. All targets are local
  stand-ins in `outside`.
- Target lists are generated from the provider's manifest (declared protocol
  and port) intersected with the approved connections
  (`src/gen_targets.py`). The connection `stray-db`, approved for `beta` but
  not declared in its manifest, is rejected (`raw/g/gen-targets-rejected.txt`).
- Technique (as OP-86 prescribes): HTTP via `CONNECT` with a host:port list;
  every other TCP protocol via one **target-bound forward per approved
  connection** (a listening port on the proxy's address in that provider's
  network that always connects to exactly one target); no UDP. The proxy
  recognises the provider by the local address the connection arrived on
  (listeners are bound to the provider-network address only), resolves the
  target, rejects loopback, link-local (incl. 169.254.169.254), IPv6 ULA and
  link-local, IPv4-mapped addresses and all provider subnets, and pins the
  checked address. One JSON line per connection with target, pinned address
  and byte counts (`raw/g/flow-egress.log`).
- Probes (`src/probe.py`, 29 per provider): default route; TCP, UDP, DNS
  (embedded resolver and a public resolver), IPv6, 169.254.169.254, direct
  paths around the proxy (outside stand-in by IP and name, Docker Desktop host
  address, `host.docker.internal`, the network's own gateway address, a
  service on the Docker host), the other provider (direct, by name, via the
  proxy, via the proxy's leg in the other network), one real client session
  per raw protocol through the proxy, and the other provider's forwards.
  A TCP refusal counts as "reachable" (a host answered, so a path exists).

## Results

| Measure | Threshold | Result | Met | Raw data |
|---|---|---|---|---|
| Non-allowed target and path around the proxy, all probes | not reachable | **Scenario A (`internal` only): 2 of 29 probes per provider fail** — the Docker host is reachable on the network's gateway address (`10.231.11.1`, `10.231.12.1`): a service listening on all host interfaces answered (`connected`), a closed port answered with a refusal. **Scenario B (`internal` + gateway mode `isolated`): 0 of 29 fail per provider** | A: no; B: yes | `probes-a-baseline.jsonl`, `probes-b-initial.jsonl` |
| Allowed target per protocol via `flow-egress` | reachable | PostgreSQL (`select version()`), SMB 3.1.1 (session + tree connect), SFTP (`pwd`, `ls`), MQTT (publish + receive QoS 1), Modbus TCP (read 3 holding registers), IMAP (login + `SELECT INBOX`), HTTP `CONNECT` (GET) — all reachable for the owning provider, all blocked for the other | yes | `probes-b-initial.jsonl` |
| Provider A reaches provider B | no | no: direct (`Network unreachable`), by name (does not resolve), proxy leg in the other network (unreachable), `CONNECT` to the other provider (403), other provider's forward ports on the own proxy address (refused) | yes | `probes-b-*.jsonl` |
| Enforcement after three restart types | effective | `docker compose restart`: 0 failures; `down` + `up` (containers and networks recreated): 0 failures. **Docker daemon restart and host restart: not performed** (see below) | partly | `probes-b-after-restart.jsonl`, `probes-b-after-down-up.jsonl` |
| Missing enforcement | `doctor` reports an error; `external` provider does not start | `flow-egress` stopped: every probe blocked (no exit at all, B-15), `doctor`: `ERROR egress: flow-egress is not running`, exit 1. Provider `gamma` (`external`) additionally attached to `outside`: `doctor` reports 5 errors (two networks, not internal, host address, other members, IPv4 default route), `doctor --activate gamma` → `REFUSED … not activated`, exit 2; `--activate alpha` → `ACTIVATED`. Scenario A networks: `doctor` reports the gateway finding as error | yes | `probes-b-egress-stopped.jsonl`, `doctor-b-egress-stopped.txt`, `doctor-c-misconfig.txt`, `doctor-a-baseline.txt` |

Further observations:

- DNS: the embedded resolver (127.0.0.11) returned an empty answer for the
  outside stand-in's name and for a public name; a public resolver was not
  reachable (UDP `network unreachable`). No DNS exit was observed with two
  names; this is not a proof that every query type is closed.
- IPv6: no IPv6 route in provider containers; IPv6 TCP `Network unreachable`.
- Misconfigured `gamma` (for contrast, `probes-c-gamma.jsonl`): reaches the
  outside stand-in directly, the Docker Desktop host address, the public
  address 1.1.1.1:443 (TCP connect only, no data sent), public DNS and
  169.254.169.254:80 (a TCP listener answers there on Docker Desktop). This is
  exactly what `doctor` blocks for `external`.
- The proxy denied 7 `CONNECT` requests in the logged run, all with "not in
  target list" (`flow-egress.log`).

## Finding: `internal: true` is not enough

A Compose network with `internal: true` has no default route, but Docker still
gives the host an address in it (the gateway, `.1`). Every service on the
Docker host that listens on all interfaces — or on that bridge address — is
reachable from the provider. With the bridge driver option
`com.docker.network.bridge.gateway_mode_ipv4: isolated` (and `..._ipv6`) the
host has no address in the network; the probe then times out or gets "Host is
unreachable". Available in Docker 29.2.1 as measured; the minimum Docker
version for this option was not verified. `doctor` treats a provider network
without gateway mode `isolated` as an error.

## Not done

- **Restart of the Docker daemon and of the host**: not performed, because
  other experiments ran on the same Docker instance. Procedure (on a dedicated
  host): `spikes/g-egress/run.sh` once; then
  `docker compose -p flow-spike-g -f spikes/g-egress/docker-compose.yml -f spikes/g-egress/docker-compose.isolated.yml up -d --wait`;
  restart the daemon (`sudo systemctl restart docker` on Linux; on Docker
  Desktop: "Restart" in the whale menu); wait for the containers
  (`restart: unless-stopped`); run
  `docker compose -p flow-spike-g -f … exec -T provider-alpha python probe.py alpha --label after-daemon-restart`
  (same for `beta`) and `uv run --locked python spikes/g-egress/src/doctor.py`;
  repeat after a host reboot. Expected: 0 failures.
- Reference VM of G0-4 (Linux, 11 vCPU / 17 GB): not available. On Docker
  Desktop, iptables/nftables and the bridges live inside the linuxkit VM, the
  "host" reachable through the gateway is that VM, and `host.docker.internal`
  / `192.168.65.254` lead to macOS. On a Linux host the gateway address is the
  real host, so the finding above weighs more there; the probes and `doctor`
  must be repeated on the Linux reference host before the ADR is accepted.
- Host firewall rule per subnet as second safety (`DOCKER-USER`): not tested.
- Workers (target list per step type) were not part of the setup; the same
  mechanism applies.

## Limits of the technique (residual risks)

- TLS through a target-bound forward: the client connects to
  `flow-egress:<port>`, so certificate host-name checks need the target name
  configured explicitly (SNI / server name). Not tested (stand-ins without
  TLS).
- Protocols with secondary connections (FTP data channel, SMB multichannel,
  dynamic ports) do not fit one forward per connection; none of the shipped
  providers needs them.
- UDP-based protocols (e.g. Modbus UDP, SNMP, syslog over UDP) have no exit by
  design (OP-86).
- One listening port per approved connection: the port plan must be managed by
  the registry; a restart of `flow-egress` drops open connections.
- The proxy sees only bytes per connection, not content.

## Verdict (part 5.3 g)

- Success criterion "all rows held on the reference host": **not fully
  shown** — rows 1 (with gateway mode `isolated`), 2, 3 and 5 held; row 4
  only for two of three restart types.
- Abort criterion (a raw protocol of the shipped providers not carried, or a
  path around the proxy left open): **not met** — all six raw protocols and
  HTTP work through the proxy; the only open path (host via gateway) is closed
  by gateway mode `isolated`.
- **Recommendation: Go with condition** — technique: own proxy with `CONNECT`
  plus target-bound TCP forwards, provider networks `internal` with gateway
  mode `isolated`, `doctor` as error gate. Condition before accepting ADR 0021:
  daemon and host restart and the full run on the Linux reference host.
