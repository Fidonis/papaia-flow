"""Scripted acceptance of the standalone delivery, SA-01 to SA-13 (FLO-17 to FLO-22, FLO-24).

Runs on a clean machine next to the unpacked delivery, as the operator who
installs it, and needs Python 3 (standard library) and the container
runtime of the delivery. One call per machine of the procedure:

``first``     SA-01 to SA-10 and SA-13 on the first machine;
``restore``   SA-01, SA-11 and SA-13 on a second clean machine;
``external``  SA-01, SA-12 and SA-13 on a third clean machine;
``merge``     joins the protocols of the three machines into one.

Each call writes a protocol (JSON) with the commit, the version, the image
digests and per step the result, start, duration and checks. A step that
needs a step which did not pass is "nicht geprüft". The run passes only
when every step passes; exit 0 then, 1 otherwise, 2 for a wrong call.

What the delivery cannot do on its own (the browser automaton of SA-06,
reading "Angebundene Dienste" in SA-08, the stock of SA-09 to SA-11, the
group change at the foreign provider in SA-12) comes from the test harness
as ``--actor PROGRAM``: it is called as ``PROGRAM ACTION`` with the address
in ``FLOW_SA_URL`` and the certificate authority of the edge in
``FLOW_SA_CA``; exit 0 means the action passed. Without an actor these
parts do not pass.

Never prints or records a secret: the protocol holds fixed texts, names,
numbers and digests; a line of the actor is recorded only when it carries
none of the values in ``secrets/``.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import http.client
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.parse
import warnings
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PASSED, FAILED, NOT_CHECKED = "bestanden", "nicht bestanden", "nicht geprüft"
EX_USAGE = 2
STEPS = {
    "SA-01": "Vorprüfung der Umgebung",
    "SA-02": "Installation, Weg a",
    "SA-03": "Veröffentlichte Ports, Port-Scan und TLS-Rand",
    "SA-04": "Installation erneut",
    "SA-05": "Rauchtest",
    "SA-06": "Oberflächentest RA1",
    "SA-07": "Negativproben",
    "SA-08": "Angebundene Dienste und Katalog",
    "SA-09": "Sicherung mit angehaltenem Lauf und Zeitplan",
    "SA-10": "Upgrade von der Ausgangsversion",
    "SA-11": "Wiederherstellung auf zweiter Maschine",
    "SA-12": "Weg b gegen fremden Anbieter",
    "SA-13": "Deinstallation mit Datenlöschung",
}
# Checkpoints of the smoke test that FLO-20-A1 names (flowctl smoke).
SMOKE_REQUIRED = (
    "services",
    "readiness",
    "code-sign-in",
    "example",
    "webhook-without-token",
    "schedule-without-sa",
    "self-approval",
    "chain",
    "inventory",
)
# SA-07: the negative probes of the smoke test.
NEGATIVE = ("schedule-without-sa", "self-approval", "webhook-without-token", "api-without-token")
# What `docker cp`-like unpacking of a later delivery over an installation copies.
DELIVERY_FILES = (
    "flowctl",
    "VERSION",
    "docker-compose.yml",
    ".env.example",
    "upgrade-notes.txt",
    "backup",
    "db",
    "edge",
    "idp",
    "pki",
    "flow",
    "acceptance",
)
# Containers of the platform that must not run next to the delivery (SA-03).
FOREIGN = re.compile(r"(core|manager|studio|assist|librechat|knowledge|(^|[-_])me([-_]|$))")
FOREIGN_MOUNTS = {"virtiofs", "9p", "fuse.sshfs", "nfs", "nfs4", "cifs", "smb3"}
# The three clean machines of the acceptance and the steps each of them runs.
MACHINES = ("first", "restore", "external")
EVERYWHERE = ("SA-01", "SA-13")
_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_HOST = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")
_ACTION_LINE = re.compile(r"^[\w .,:;()/+=\-äöüÄÖÜß„“]{1,200}$")
_MIN_SECRET = 8
LONG = 3600


class UsageError(Exception):
    """A wrong call; the message names the argument only."""


@dataclass
class Step:
    step: str
    result: str = NOT_CHECKED
    detail: str = ""
    started: str = ""
    seconds: float = 0.0
    checks: list[dict[str, str]] = field(default_factory=list)

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.checks.append({"check": name, "result": PASSED if ok else FAILED, "detail": detail})
        return ok

    def record(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "title": STEPS[self.step],
            "result": self.result,
            "started": self.started,
            "seconds": round(self.seconds, 1),
            "detail": self.detail,
            "checks": self.checks,
        }


@dataclass
class Done:
    code: int
    out: str


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def call(argv: Sequence[str], timeout: int = 120, cwd: Path | None = None) -> Done:
    """A program with fixed arguments; output and error together, never a shell."""
    try:
        done = subprocess.run(  # noqa: S603 - fixed argument lists of this file
            list(argv), cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return Done(127, type(error).__name__)
    return Done(done.returncode, done.stdout + done.stderr)


def docker(*args: str) -> Done:
    return call(["docker", *args])


def setting(path: Path, name: str) -> str:
    """The value of the last line NAME=value of a settings file, empty when absent."""
    value = ""
    if path.is_file():
        for line in path.read_text().splitlines():
            if line.startswith(name + "="):
                value = line[len(name) + 1 :]
    return value


def secret_values(home: Path) -> list[str]:
    """Every value in secrets/ long enough to be a secret (the files are the operator's)."""
    found: list[str] = []
    for path in sorted((home / "secrets").rglob("*")) if (home / "secrets").is_dir() else []:
        if not path.is_file():
            continue
        for line in path.read_text(errors="replace").splitlines():
            if line.lstrip().startswith("#"):
                continue
            value = line.split("=", 1)[1] if "=" in line else line
            if len(value.strip()) >= _MIN_SECRET:
                found.append(value.strip())
    return found


def leaked(text: str, values: Iterable[str]) -> bool:
    return any(value in text for value in values)


def secret_files_private(home: Path) -> list[str]:
    """Files under secrets/ that someone other than the owner can read (FLO-17-A4)."""
    secrets = home / "secrets"
    return [
        path.relative_to(home).as_posix()
        for path in sorted(secrets.rglob("*"))
        if secrets.is_dir()
        if path.is_file() and path.stat().st_mode & 0o077
    ]


def checksums(home: Path) -> dict[str, str]:
    secrets = home / "secrets"
    return {
        path.relative_to(home).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(secrets.rglob("*"))
        if secrets.is_dir() and path.is_file()
    }


def lines(done: Done) -> list[str]:
    return [line for line in done.out.splitlines() if line.strip()] if done.code == 0 else []


def foreign_resources(environment: dict[str, str], mounts: Path) -> list[str]:
    """SA-01: what makes the machine not clean, by name only."""
    found: list[str] = []
    for kind, argv in (
        ("container", ["ps", "-a", "--format", "{{.Names}}|{{.Labels}}"]),
        ("network", ["network", "ls", "--format", "{{.Name}}|{{.Labels}}"]),
        ("volume", ["volume", "ls", "--format", "{{.Name}}|{{.Labels}}"]),
    ):
        answer = docker(*argv)
        if answer.code != 0:
            found.append(f"{kind}: docker antwortet nicht")
            continue
        found += [f"{kind} {line.split('|')[0]}" for line in lines(answer) if "papaia" in line]
    found += [f"variable {name}" for name in sorted(environment) if name.startswith("PAPAIA_")]
    if mounts.is_file():
        for line in mounts.read_text().splitlines():
            words = line.split()
            if len(words) > 2 and words[2] in FOREIGN_MOUNTS:  # noqa: PLR2004 - fstab fields
                found.append(f"mount {words[1]} ({words[2]})")
    return found


def published(project: str) -> dict[str, list[int]]:
    """Per container of the project the host ports it publishes."""
    answer = docker(
        "ps",
        "--filter",
        f"label=com.docker.compose.project={project}",
        "--format",
        "{{.Names}}|{{.Ports}}",
    )
    ports: dict[str, list[int]] = {}
    for line in lines(answer):
        name, _, text = line.partition("|")
        ports[name] = sorted({int(p) for p in re.findall(r":(\d+)->", text)})
    return ports


def platform_containers(project: str) -> list[str] | None:
    """Running containers of the platform, in any compose project; None when docker fails."""
    answer = docker("ps", "--format", "{{.Names}}|{{.Labels}}")
    if answer.code != 0:
        return None
    found = []
    for line in lines(answer):
        name, _, labels = line.partition("|")
        own = f"com.docker.compose.project={project}" in labels.split(",")
        rest = name.removeprefix(project) if own else name
        if FOREIGN.search(rest) or (not own and "papaia" in line):
            found.append(name)
    return sorted(found)


def edge_port(inside: int) -> int:
    """The host port flow-edge publishes for its port ``inside`` (8443 https, 8080 http), or 0."""
    answer = docker(
        "ps", "--filter", "label=com.docker.compose.service=flow-edge", "--format", "{{.Ports}}"
    )
    found = re.findall(rf":(\d+)->{inside}/tcp", answer.out) if answer.code == 0 else []
    return int(found[0]) if found else 0


def open_ports(address: str, ports: Iterable[int], timeout: float = 0.5) -> list[int]:
    """TCP connect scan of the machine (FLO-19-A1)."""

    def is_open(port: int) -> int | None:
        try:
            with socket.create_connection((address, port), timeout=timeout):
                return port
        except OSError:
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=128) as pool:
        return sorted(p for p in pool.map(is_open, ports) if p is not None)


# Alerts and closes by which a peer refuses a handshake; anything else is a local error.
_PEER_REFUSED = re.compile(r"ALERT|UNEXPECTED_EOF|EOF occurred")


def _old_tls_probe() -> ssl.SSLContext:
    """A client that offers only TLS 1.0 and 1.1, with every cipher at security level 0.

    Above level 0 OpenSSL 3 has no cipher for these versions and stops before it asks.
    """
    probe = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    probe.check_hostname, probe.verify_mode = False, ssl.CERT_NONE
    probe.set_ciphers("ALL:@SECLEVEL=0")
    with warnings.catch_warnings():
        # The old versions are asked for on purpose: the edge has to refuse them.
        warnings.simplefilter("ignore", DeprecationWarning)
        probe.minimum_version = ssl.TLSVersion.TLSv1
        probe.maximum_version = ssl.TLSVersion.TLSv1_1
    return probe


def old_tls_refused(address: str, port: int, host: str) -> tuple[bool, str]:
    """FLO-19-A2: does the edge refuse TLS 1.0 and 1.1? Only a refusal by the edge counts.

    A local error is no refusal: it is named and the check fails.
    """
    try:
        probe = _old_tls_probe()
        raw = socket.create_connection((address, port), timeout=10)
    except (ssl.SSLError, ValueError) as error:
        return False, f"Prüfung lokal nicht möglich: {error}"[:300]
    except OSError as error:
        return False, f"Rand nicht erreichbar: {type(error).__name__}"
    refused, detail = False, ""
    with raw:
        try:
            with probe.wrap_socket(raw, server_hostname=host) as tls:
                detail = tls.version() or "verbunden"
        except (ssl.SSLEOFError, ssl.SSLZeroReturnError, ConnectionResetError, BrokenPipeError):
            refused, detail = True, "Verbindung vom Rand geschlossen"
        except ssl.SSLError as error:
            refused = bool(_PEER_REFUSED.search(f"{error.reason or ''} {error}"))
            detail = (error.reason or type(error).__name__) if refused else (
                f"Prüfung lokal nicht möglich: {error}"[:300])  # fmt: skip
        except OSError as error:
            detail = f"Handshake abgebrochen: {type(error).__name__}"
    return refused, detail


def port_list(text: str) -> list[int]:
    ports: set[int] = set()
    for part in text.split(","):
        low, _, high = part.partition("-")
        if not low.isdigit() or (high and not high.isdigit()):
            raise UsageError("--scan-ports")
        first, last = int(low), int(high or low)
        if not 1 <= first <= last <= 65535:  # noqa: PLR2004 - TCP ports
            raise UsageError("--scan-ports")
        ports.update(range(first, last + 1))
    return sorted(ports)


@dataclass
class Machine:
    """One machine of the procedure and the arguments of its call."""

    args: argparse.Namespace
    home: Path
    protocol: list[Step] = field(default_factory=list)
    ca_file: Path | None = None
    smoke: dict[str, str] = field(default_factory=dict)
    # Image references with digest of every installation the run tested.
    seen: set[str] = field(default_factory=set)

    # --- helpers -------------------------------------------------------------
    def flowctl(self, *args: str, home: Path | None = None) -> Done:
        return call([str((home or self.home) / "flowctl"), *args], timeout=LONG)

    @property
    def project(self) -> str:
        return setting(self.home / "config" / "install.env", "FLOW_PROJECT") or "papaia-flow"

    @property
    def url(self) -> str:
        return setting(self.home / "config" / "install.env", "FLOW_PUBLIC_URL")

    def passed(self, step: str) -> bool:
        return any(s.step == step and s.result == PASSED for s in self.protocol)

    def run(self, step: str, body: Callable[[Step], bool], needs: Sequence[str] = ()) -> None:
        current = Step(step, started=now())
        self.protocol.append(current)
        missing = [need for need in needs if not self.passed(need)]
        if missing:
            current.detail = "braucht " + ", ".join(missing)
            return
        began = time.monotonic()
        try:
            ok = body(current) and all(c["result"] == PASSED for c in current.checks)
        except (OSError, ValueError, KeyError) as error:
            ok = current.check("ablauf", False, type(error).__name__)
        current.seconds = time.monotonic() - began
        current.result = PASSED if ok else FAILED
        print(f"{step} {STEPS[step]}: {current.result}", flush=True)

    def actor(self, step: Step, action: str) -> bool:
        program = self.args.actor
        if not program:
            return step.check(f"actor {action}", False, "Prüfgeschirr fehlt (--actor)")
        environment = {
            **os.environ,
            "FLOW_SA_URL": self.url,
            "FLOW_SA_DELIVERY": str(self.home),
            "FLOW_SA_CA": str(self.ca_file or ""),
            "FLOW_SA_MACHINE": self.args.machine,
        }
        try:
            done = subprocess.run(  # noqa: S603 - the program of the harness, one fixed word
                [program, action],
                env=environment,
                capture_output=True,
                text=True,
                timeout=LONG,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            return step.check(f"actor {action}", False, type(error).__name__)
        last = (done.stdout.strip().splitlines() or [""])[-1]
        shown = last if _ACTION_LINE.match(last) and not leaked(last, self.values()) else ""
        return step.check(f"actor {action}", done.returncode == 0, shown)

    def values(self) -> list[str]:
        return secret_values(self.home)

    def read_smoke(self, step: Step, home: Path | None = None) -> bool:
        files = sorted(((home or self.home) / "logs").glob("smoke-*.jsonl"))
        if not files:
            return step.check("protokoll", False, "kein Protokoll des Rauchtests")
        entries = [json.loads(line) for line in files[-1].read_text().splitlines()[1:]]
        self.smoke = {e["checkpoint"]: e["result"] for e in entries}
        missing = [c for c in SMOKE_REQUIRED if self.smoke.get(c) != PASSED]
        return step.check("FLO-20-A1", not missing, " ".join(missing))

    def smoke_test(self, step: Step, home: Path | None = None) -> bool:
        self.seen.update(images(home or self.home))
        done = self.flowctl("smoke", home=home)
        step.check("Rückgabewert", done.code == 0, str(done.code))
        return self.read_smoke(step, home)

    def export_ca(self) -> None:
        """The certificate authority of the edge, for the TLS checks and the actor."""
        edge = lines(
            docker(
                "ps",
                "--filter",
                "label=com.docker.compose.service=flow-edge",
                "--format",
                "{{.Names}}",
            )
        )
        if not edge:
            return
        pem = docker("exec", edge[0], "cat", "/run/tls/root-ca.pem")
        if pem.code == 0 and "BEGIN CERTIFICATE" in pem.out:
            target = Path(self.args.work) / "flow-ca.pem"
            target.write_text(pem.out)
            self.ca_file = target

    # --- steps ---------------------------------------------------------------
    def sa01(self, step: Step) -> bool:
        found = foreign_resources(dict(os.environ), Path(self.args.mounts))
        if (self.home / "config" / "installed").exists():
            found.append("installation in " + self.home.name)
        return step.check("saubere Maschine", not found, "; ".join(found)[:500])

    def install_bundled(self, step: Step, home: Path, first: bool = True) -> Done:
        """The installation command, way a; a repeated one takes no administrator (SA-04)."""
        argv = ["install", "--host", self.args.host, "--port", str(self.args.port)]
        if first:
            argv += ["--admin", self.args.admin]
        if self.args.http_port:
            argv += ["--http-port", str(self.args.http_port)]
        done = self.flowctl(*argv, home=home)
        step.check("Rückgabewert", done.code == 0, str(done.code))
        return done

    def https_status(self, path: str) -> int:
        """Status of a call through the edge without a token, as the outside sees it; 0 on error."""
        if self.ca_file is None:
            return 0
        context = ssl.create_default_context(cafile=str(self.ca_file))
        host = urllib.parse.urlsplit(self.url).netloc
        request = f"GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n"
        try:
            with (
                socket.create_connection((self.args.address, edge_port(8443)), timeout=10) as raw,
                context.wrap_socket(raw, server_hostname=self.args.host) as tls,
            ):
                tls.sendall(request.encode())
                head = tls.recv(64).decode("latin-1")
        except (OSError, ssl.SSLError):
            return 0
        found = re.match(r"HTTP/1\.[01] (\d{3})", head)
        return int(found[1]) if found else 0

    def services_healthy(self, step: Step) -> bool:
        answer = docker(
            "ps",
            "-a",
            "--filter",
            f"label=com.docker.compose.project={self.project}",
            "--format",
            "{{.Names}}|{{.State}}|{{.Status}}",
        )
        bad = []
        for line in lines(answer):
            name, state, status = (line.split("|") + ["", ""])[:3]
            waiting = "unhealthy" in status or "starting" in status
            if (state == "running" and waiting) or (
                state != "running" and not status.startswith("Exited (0)")
            ):
                bad.append(name)
        return step.check("Dienste healthy", answer.code == 0 and not bad, " ".join(bad))

    def sa02(self, step: Step) -> bool:
        done = self.install_bundled(step, self.home)
        logs = "".join(p.read_text(errors="replace") for p in (self.home / "logs").glob("*.log"))
        step.check("Adresse ausgegeben", f"{self.url}/" in done.out and bool(self.url))
        step.check(
            "FLO-17-A4 kein Geheimnis in Ausgabe und Protokoll",
            not leaked(done.out + logs, self.values()),
        )
        loose = secret_files_private(self.home)
        step.check("FLO-17-A4 Geheimnisdateien 0600", not loose, " ".join(loose))
        self.services_healthy(step)
        self.export_ca()
        return True

    def sa03(self, step: Step) -> bool:
        ports = published(self.project)
        with_ports = sorted(name for name, found in ports.items() if found)
        edge = [name for name in with_ports if "flow-edge" in name]
        step.check(
            "genau ein Dienst mit Port (TLS-Rand)",
            len(with_ports) == 1 and edge == with_ports,
            " ".join(with_ports),
        )
        foreign = platform_containers(self.project)
        step.check("kein Container der Plattform", foreign is not None and not foreign,
                   "docker antwortet nicht" if foreign is None else " ".join(foreign))  # fmt: skip
        allowed = {p for found in ports.values() for p in found} | set(self.args.allow_port)
        found = open_ports(self.args.address, port_list(self.args.scan_ports))
        extra = [p for p in found if p not in allowed]
        step.check("FLO-19-A1 Port-Scan", not extra, " ".join(map(str, extra)))
        self.tls_edge(step)
        return True

    def tls_edge(self, step: Step) -> None:
        """FLO-19-A2: http goes to https, TLS 1.2 at least, certificate of the Flow CA."""
        https, plain = edge_port(8443), edge_port(8080)
        if self.args.http_port:
            try:
                connection = http.client.HTTPConnection(self.args.address, plain, timeout=10)
                connection.request("GET", "/api/v1/workflows", headers={"Host": self.args.host})
                answer = connection.getresponse()
                location = answer.getheader("Location", "")
                connection.close()
                step.check(
                    "FLO-19-A2 http → https",
                    answer.status in (301, 308) and location.startswith(self.url + "/"),
                    str(answer.status),
                )
            except OSError as error:
                step.check("FLO-19-A2 http → https", False, type(error).__name__)
        if self.ca_file is None:
            step.check("FLO-19-A2 Zertifikat", False, "CA des Rands nicht lesbar")
            return
        context = ssl.create_default_context(cafile=str(self.ca_file))
        try:
            with (
                socket.create_connection((self.args.address, https), timeout=10) as raw,
                context.wrap_socket(raw, server_hostname=self.args.host) as tls,
            ):
                version = tls.version() or ""
            step.check("FLO-19-A2 Zertifikat der Flow-CA", True, version)
            step.check("FLO-19-A2 TLS ≥ 1.2", version in ("TLSv1.2", "TLSv1.3"), version)
        except (OSError, ssl.SSLError) as error:
            step.check("FLO-19-A2 Zertifikat der Flow-CA", False, type(error).__name__)
        refused, detail = old_tls_refused(self.args.address, https, self.args.host)
        step.check("FLO-19-A2 TLS 1.1 abgelehnt", refused, detail)

    def sa04(self, step: Step) -> bool:
        before = checksums(self.home)
        self.install_bundled(step, self.home, first=False)
        step.check(
            "Prüfsummen der Geheimnisdateien unverändert",
            bool(before) and checksums(self.home) == before,
        )
        return True

    def sa07(self, step: Step) -> bool:
        for name in NEGATIVE:
            step.check(name, self.smoke.get(name) == PASSED)
        step.check("FLO-18-A1 Standardkennwörter", self.smoke.get("default-passwords") == PASSED)
        status = self.https_status("/api/v1/workflows")
        step.check("API ohne Token über den Rand", status == 401, str(status))  # noqa: PLR2004
        return True

    def backup(self, step: Step, handoff: Path | None) -> Path | None:
        argv = ["backup"] + [w for r in self.args.recipient for w in ("--recipient", r)]
        done = self.flowctl(*(argv if self.args.recipient else ["backup", "--unencrypted"]))
        step.check("Rückgabewert", done.code == 0, str(done.code))
        archives = sorted(
            p
            for p in (self.home / "backups").glob("flow-backup-*")
            if not p.name.endswith(".sha256")
        )
        if not archives:
            step.check("Archiv", False, "kein Archiv")
            return None
        archive = archives[-1]
        sums = archive.with_name(archive.name + ".sha256")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        ok = sums.is_file() and sums.read_text().split()[:1] == [digest]
        step.check("Prüfsumme", ok, archive.name)
        if handoff is not None and ok:
            handoff.mkdir(parents=True, exist_ok=True)
            shutil.copy2(archive, handoff / archive.name)
            shutil.copy2(sums, handoff / sums.name)
        return archive

    def sa09(self, step: Step) -> bool:
        self.actor(step, "stock-create")
        handoff = Path(self.args.handoff) if self.args.handoff else None
        self.backup(step, handoff)
        return True

    def sa10(self, step: Step) -> bool:
        base = Path(self.args.base) if self.args.base else None
        if base is None or not (base / "flowctl").is_file():
            return step.check("Ausgangsversion", False, "Ausgangsversion fehlt (Vorbedingung W-14)")
        target = (self.home / "VERSION").read_text().strip()
        start = (base / "VERSION").read_text().strip()
        if not (_VERSION.match(target) and _VERSION.match(start)) or start == target:
            return step.check("Ausgangsversion", False, f"{start} → {target}")
        # The installation of SA-02 makes room; the base version is installed with the stock.
        step.check("Abnahmestand entfernt", self.flowctl("uninstall", "--purge").code == 0)
        self.install_bundled(step, base)
        self.home = base
        self.export_ca()
        self.actor(step, "stock-create")
        # The delivery of the acceptance state, unpacked over the installation.
        for name in DELIVERY_FILES:
            source = Path(self.args.delivery) / name
            if source.is_dir():
                shutil.copytree(source, base / name, dirs_exist_ok=True)
            elif source.is_file():
                shutil.copy2(source, base / name)
        done = self.flowctl("upgrade", f"--version={target}", "--yes")
        step.check("FLO-21-A1 Rückgabewert", done.code == 0, f"{start} → {target}")
        step.check("FLO-21-A3 Hinweise vor dem Start", notes_first(done.out, base, start, target))
        self.actor(step, "stock-check")
        self.smoke_test(step)
        return True

    def sa13(self, step: Step, homes: Sequence[Path]) -> bool:
        for home in dict.fromkeys(homes):
            if (home / "config" / "install.env").is_file() or (home / "secrets").exists():
                done = self.flowctl("uninstall", "--purge", home=home)
                step.check("Rückgabewert " + home.name, done.code == 0, str(done.code))
        left = []
        for argv in (
            ["ps", "-a", "--format", "{{.Names}}"],
            ["network", "ls", "--format", "{{.Name}}"],
            ["volume", "ls", "--format", "{{.Name}}"],
        ):
            left += [n for n in lines(docker(*argv)) if "papaia" in n or n.startswith(self.project)]
        step.check("keine Container, Netze, Volumes", not left, " ".join(left))
        kept = [h.name for h in homes if (h / "secrets").exists()]
        step.check("keine Geheimnisse", not kept, " ".join(kept))
        return True

    # --- machines ------------------------------------------------------------
    def first(self) -> None:
        rc = self.home
        self.run("SA-01", self.sa01)
        self.run("SA-02", self.sa02, ["SA-01"])
        self.run("SA-03", self.sa03, ["SA-02"])
        self.run("SA-04", self.sa04, ["SA-02"])
        self.run("SA-05", self.smoke_test, ["SA-02"])
        self.run("SA-06", lambda s: self.actor(s, "ui"), ["SA-05"])
        self.run("SA-07", self.sa07, ["SA-05"])
        self.run("SA-08", lambda s: self.actor(s, "services"), ["SA-02"])
        self.run("SA-09", self.sa09, ["SA-05"])
        self.run("SA-10", self.sa10, ["SA-09"])
        self.run("SA-13", lambda s: self.sa13(s, [rc, self.home]))

    def restore(self) -> None:
        self.run("SA-01", self.sa01)
        self.run("SA-11", self.sa11, ["SA-01"])
        self.run("SA-13", lambda s: self.sa13(s, [self.home]))

    def sa11(self, step: Step) -> bool:
        archive = Path(self.args.archive)
        argv = ["restore", str(archive)]
        if self.args.identity:
            argv.append(f"--identity={self.args.identity}")
        done = self.flowctl(*argv)
        step.check("Rückgabewert", done.code == 0, str(done.code))
        self.services_healthy(step)
        self.export_ca()
        self.smoke_test(step)
        step.check("Prüfkette verifiziert", self.smoke.get("chain") == PASSED)
        self.actor(step, "stock-finish")
        return True

    def external(self) -> None:
        self.run("SA-01", self.sa01)
        self.run("SA-12", self.sa12, ["SA-01"])
        self.run("SA-13", lambda s: self.sa13(s, [self.home]))

    def sa12(self, step: Step) -> bool:
        argv = [
            "install",
            "--host",
            self.args.host,
            "--port",
            str(self.args.port),
            "--idp=external",
            "--issuer",
            self.args.issuer,
            "--admin",
            self.args.admin,
        ]
        if self.args.issuer_ca:
            argv += ["--issuer-ca", self.args.issuer_ca]
        done = self.flowctl(*argv)
        step.check("Rückgabewert", done.code == 0, str(done.code))
        accounts = self.flowctl("check-accounts", "--file", self.args.check_accounts)
        step.check("Prüfkonten", accounts.code == 0, str(accounts.code))
        self.services_healthy(step)
        self.export_ca()
        self.smoke_test(step)
        self.actor(step, "role-follows")
        return True


def notes_first(output: str, home: Path, start: str, target: str) -> bool:
    """FLO-21-A3: every incompatible change between the versions is named before step 1/4."""

    def key(version: str) -> tuple[int, ...]:
        return tuple(int(part) for part in version.split("."))

    head = output.split("1/4", 1)[0]
    for line in (home / "upgrade-notes.txt").read_text().splitlines():
        version, _, rest = line.partition("|")
        if line.startswith("#") or not _VERSION.match(version):
            continue
        german = rest.split("|", 1)[0]
        if key(start) < key(version) <= key(target) and german not in head:
            return False
    return True


def images(home: Path) -> list[str]:
    env = home / "config" / "install.env"
    text = env.read_text() if env.is_file() else ""
    return re.findall(r"^PAPAIA_FLOW_[A-Z_]*IMAGE=(\S+)$", text, flags=re.M)


def write_protocol(path: Path, head: dict[str, Any], steps: Sequence[dict[str, Any]]) -> bool:
    passed = bool(steps) and all(s["result"] == PASSED for s in steps)
    record = {**head, "ended": now(), "steps": list(steps), "result": PASSED if passed else FAILED}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".new")
    temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(path)
    return passed


def merge(paths: Sequence[Path], out: Path) -> bool:
    """One protocol of the three machines: every step SA-01 to SA-13, each passed everywhere."""
    records = [json.loads(path.read_text()) for path in paths]
    machines = sorted(str(r["machine"]) for r in records)
    if machines != sorted(MACHINES):
        raise UsageError("je ein Protokoll von " + ", ".join(MACHINES))
    by_step: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        for entry in record["steps"]:
            by_step.setdefault(entry["step"], []).append({**entry, "machine": record["machine"]})
    steps = []
    for name, title in STEPS.items():
        found = by_step.get(name, [])
        # The clean machine and the purge are steps of every machine.
        missing = [
            m for m in MACHINES if name in EVERYWHERE and m not in {e["machine"] for e in found}
        ]
        passed = found and not missing and all(e["result"] == PASSED for e in found)
        detail = "nicht gelaufen" + (" auf " + ", ".join(missing) if found else "")
        steps.append(
            {
                "step": name,
                "title": title,
                "result": PASSED if passed else FAILED,
                "detail": detail if missing or not found else "",
                "runs": found,
            }
        )
    commits = sorted({r.get("commit", "") for r in records})
    head = {
        "acceptance": "papaia-flow-standalone",
        "machine": "all",
        "commit": commits[0] if len(commits) == 1 else "uneinheitlich: " + " ".join(commits),
        "versions": sorted({r.get("version", "") for r in records}),
        "images": sorted({i for r in records for i in r.get("images", [])}),
        "machines": list(MACHINES),
        "started": min(r["started"] for r in records),
    }
    return write_protocol(out, head, steps) and len(commits) == 1


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="sa_run.py", description=__doc__.splitlines()[0])
    sub = top.add_subparsers(dest="machine", required=True)
    for name in ("first", "restore", "external"):
        one = sub.add_parser(name)
        one.add_argument("--delivery", default=str(Path(__file__).resolve().parent.parent))
        one.add_argument("--out", required=True)
        one.add_argument("--commit", required=True)
        one.add_argument("--actor", default="")
        one.add_argument("--mounts", default="/proc/self/mounts")
        one.add_argument("--host", default="flow.example.com")
        one.add_argument("--address", default="127.0.0.1")
        one.add_argument("--port", type=int, default=443)
        one.add_argument("--http-port", type=int, default=80)
        one.add_argument("--admin", default="flow-admin")
        one.add_argument("--scan-ports", default="1-65535")
        one.add_argument("--allow-port", type=int, action="append", default=[])
    first = sub.choices["first"]
    first.add_argument("--base", default="")
    first.add_argument("--recipient", action="append", default=[])
    first.add_argument("--handoff", default="")
    restore = sub.choices["restore"]
    restore.add_argument("--archive", required=True)
    restore.add_argument("--identity", default="")
    external = sub.choices["external"]
    external.add_argument("--issuer", required=True)
    external.add_argument("--issuer-ca", default="")
    external.add_argument("--check-accounts", required=True)
    joined = sub.add_parser("merge")
    joined.add_argument("protocols", nargs="+")
    joined.add_argument("--out", required=True)
    return top


def validate(args: argparse.Namespace) -> None:
    """Every value is checked here, before anything runs."""
    if not re.fullmatch(r"[0-9a-f]{7,64}", args.commit):
        raise UsageError("--commit")
    if not _HOST.match(args.host):
        raise UsageError("--host")
    for name in ("port", "http_port"):
        if not 0 <= getattr(args, name) <= 65535:  # noqa: PLR2004 - TCP ports
            raise UsageError("--" + name.replace("_", "-"))
    try:
        socket.inet_pton(socket.AF_INET6 if ":" in args.address else socket.AF_INET, args.address)
    except OSError:
        raise UsageError("--address") from None
    port_list(args.scan_ports)
    if not (Path(args.delivery) / "flowctl").is_file():
        raise UsageError("--delivery")
    if args.actor and not os.access(args.actor, os.X_OK):
        raise UsageError("--actor")
    for name in ("archive", "identity", "check_accounts", "issuer_ca", "base"):
        value = getattr(args, name, "")
        if value and not Path(value).exists():
            raise UsageError("--" + name.replace("_", "-"))
    if getattr(args, "issuer", "") and not re.fullmatch(r"https://[\w.:/-]{1,250}", args.issuer):
        raise UsageError("--issuer")


def main(argv: Sequence[str]) -> int:
    try:
        args = parser().parse_args(argv)
    except SystemExit:
        return EX_USAGE
    if args.machine == "merge":
        try:
            return 0 if merge([Path(p) for p in args.protocols], Path(args.out)) else 1
        except UsageError as error:
            print(f"Protokolle: {error}.", file=sys.stderr)
            return EX_USAGE
        except (OSError, ValueError, KeyError):
            print("Protokolle nicht lesbar.", file=sys.stderr)
            return EX_USAGE
    try:
        validate(args)
    except UsageError as error:
        print(f"Ungültiger Wert für {error}.", file=sys.stderr)
        return EX_USAGE
    home = Path(args.delivery).resolve()
    with tempfile.TemporaryDirectory(prefix="flow-sa-") as work:
        args.work = work
        machine = Machine(args, home)
        head = {
            "acceptance": "papaia-flow-standalone",
            "machine": args.machine,
            "commit": args.commit,
            "version": (home / "VERSION").read_text().strip(),
            "started": now(),
        }
        getattr(machine, args.machine)()
        head["images"] = sorted(machine.seen)
        passed = write_protocol(Path(args.out), head, [s.record() for s in machine.protocol])
    print(f"Abnahme {args.machine}: {PASSED if passed else FAILED} ({args.out})")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
