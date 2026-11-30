# Spike (g): egress enforcement on Compose

Throw-away experiment (see `spikes/README.md`). Result: [`docs/m0/MP-g.md`](../../docs/m0/MP-g.md).

## Reproduce

```bash
spikes/g-egress/run.sh        # about 6 minutes; writes docs/m0/raw/g/*
```

`run.sh` builds one image (`image/Dockerfile`), then runs three scenarios with
the Compose project `flow-spike-g` and removes everything with `down -v` at the
end:

| Scenario | Files | What |
|---|---|---|
| A | `docker-compose.yml` | provider networks `internal: true` only |
| B | `+ docker-compose.isolated.yml` | `internal: true` plus bridge gateway mode `isolated`; probes initially, after `compose restart`, after `down`/`up`, and with `flow-egress` stopped |
| C | `--profile misconfig` | provider `gamma` (trust `external`) also attached to `outside`; `doctor` and the activation gate |

## Pieces

| File | Role |
|---|---|
| `manifests/<provider>.yaml` | egress part of each provider's capability declaration |
| `manifests/connections.yaml` | approved connections (stand-in for the registry) and network plan |
| `src/gen_targets.py` | target list = approved connection ∩ declaration in the manifest |
| `src/flow_egress.py` | the proxy: HTTP `CONNECT` on 3128 and target-bound TCP forwards per connection, bound to the provider's network address; resolve, check, pin; JSON log line per connection |
| `src/probe.py` | 29 probes run inside a provider container |
| `src/doctor.py` | host-side check and activation gate for `external` providers |
| `src/*_standin.py`, `src/host_service.py`, `conf/` | local stand-ins for targets; a service on the Docker host |

Not done here (must not disturb other work on the reference host):
restart of the Docker daemon and of the host. Procedure in MP-g.

## Licenses

Python (checked by `make check-licenses`): asyncpg (Apache-2.0), smbprotocol
(MIT), pyspnego (MIT), cryptography (Apache-2.0 OR BSD-3-Clause), cffi
(MIT-0), pycparser (BSD-3-Clause), paho-mqtt (EPL-2.0 OR BSD-3-Clause, BSD
chosen), pymodbus (BSD-3-Clause), PyYAML (MIT).

Images (checked inside the image: `apk info -a`, Python `LICENSE.txt`,
package metadata):

| Image / package | License | Role |
|---|---|---|
| `python:3.12-alpine` (Alpine 3.24.3) | PSF-2.0; musl MIT; busybox GPL-2.0-only | base of the spike image |
| openssh-server / -client | SSH-OpenSSH (BSD-style) | SFTP stand-in and client |
| mosquitto | EPL-1.0 OR EPL-2.0 | MQTT stand-in |
| samba-server | GPL-3.0-or-later AND LGPL-3.0-or-later | SMB stand-in, separate test-only network service |
| iproute2 | GPL-2.0-or-later | probe tool |
| bind-tools | MPL-2.0 | probe tool (`dig`) |
| `postgres:18.3` | PostgreSQL | SQL stand-in (same image as the dev environment) |

None of these is shipped; the GPL programs run only as standalone test tools
or test services.
