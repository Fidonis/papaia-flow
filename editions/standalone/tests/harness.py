"""A copy of the delivery in a temporary directory and a recorded container runtime.

``flowctl`` is a shell program that drives ``docker``. The tests put a
recording program of that name first on ``PATH``: it writes every call to
``calls.log`` and answers from ``scenario.json`` next to itself, so the life
cycle is checked without a container runtime.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import stat
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

EDITION = Path(__file__).resolve().parent.parent
# The copy carries this version whatever version the delivery has: the tests of
# the upgrade go from here to a later release made for the test.
VERSION = "0.1.0"
DELIVERY = (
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

RUNTIME = '''#!{python}
"""Recording stand-in for the container runtime of the tests."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
scenario = json.loads((here / "scenario.json").read_text())
args = sys.argv[1:]
with (here / "calls.log").open("a") as log:
    log.write(json.dumps(args) + "\\n")


def save():
    (here / "scenario.json").write_text(json.dumps(scenario))


def after(flag):
    return args[args.index(flag) + 1] if flag in args else ""


def cut_off(verb):
    """Ends the calling command by a signal at a call the scenario names."""
    plan = scenario["kill"]
    if not plan or plan["verb"] != verb:
        return
    if plan.get("skip", 0):
        plan["skip"] -= 1
        save()
        return
    scenario["kill"] = None
    save()
    if plan.get("parent"):
        # A command without a lock (smoke): the flowctl process above this one.
        pid = os.getppid()
        while pid > 1:
            line = subprocess.run(
                ["ps", "-o", "ppid=,command=", "-p", str(pid)],
                capture_output=True, text=True, check=False,
            ).stdout.strip()
            parent, _, command = line.partition(" ")
            if command.strip().startswith("bash ") and command.rstrip().endswith("flowctl smoke"):
                os.kill(pid, plan["signal"])
                sys.exit(1)
            pid = int(parent or 1)
        sys.exit(1)
    # The command wrote its process id into its lock.
    lock = Path(after("--project-directory")).parent.parent / "logs" / ".lock" / "pid"
    if not lock.is_file():
        lock = Path(after("--project-directory")) / "logs" / ".lock" / "pid"
    os.kill(int(lock.read_text()), plan["signal"])
    sys.exit(1)


def mounts_of(words):
    found = {{}}
    for index, word in enumerate(words[:-1]):
        if word == "-v":
            parts = words[index + 1].split(":")
            found[parts[1]] = parts[0]
    return found


def archive(rest, mounts):
    """The archive program of the delivery, run here with the mounted paths."""
    failing = scenario["archive"].get(rest[0], 0)
    if isinstance(failing, list):
        # One answer per call; 0 and an empty list run the program.
        failing = failing.pop(0) if failing else 0
        save()
    if failing:
        sys.exit(failing)

    def host(word):
        for target in sorted(mounts, key=len, reverse=True):
            if word == target or word.startswith(target + "/"):
                return mounts[target] + word[len(target):]
        return word

    program = [sys.executable, mounts["/opt/flow/archive.py"]]
    sys.exit(subprocess.call(program + [host(word) for word in rest]))


if args[:2] == ["compose", "version"]:
    if not scenario["compose_version"]:
        sys.stderr.write("docker: 'compose' is not a docker command.\\n")
        sys.exit(1)
    print(scenario["compose_version"])
    sys.exit(0)
if args[:1] == ["info"]:
    sys.exit(0 if scenario["daemon"] else 1)
if args[:1] == ["run"]:
    # A single container outside the project: the archive program or the
    # check of the issuer.
    if "/opt/flow/archive.py" in args:
        archive(args[args.index("/opt/flow/archive.py") + 1:], mounts_of(args))
    sys.stdout.write(scenario["issuer_output"])
    sys.exit(scenario["issuer"])
if args[:1] == ["compose"]:
    words = [a for a in args if a in ("up", "run", "down", "ps", "exec", "pull")]
    verb = words[0] if words else ""
    if verb == "ps":
        for service, state in scenario["services"].items():
            print(service + "|" + state[0] + "|" + state[1])
        sys.exit(0)
    if verb == "exec" and "/opt/flow-smoke/sign_in.py" in args:
        # The sign-in helper: user name and password come on stdin only.
        given = sys.stdin.read()
        with (here / "sign-ins.log").open("a") as signed:
            signed.write(json.dumps(given) + "\\n")
        code = scenario["sign_in"]
        if isinstance(code, list):
            code = code.pop(0) if code else 0
            save()
        # An answer may be [code, line]: the line the helper prints.
        code, said = code if isinstance(code, list) else (code, None)
        print(said or {{0: "signed-in", 3: "wrong-password", 4: "more-steps",
                        5: "group-missing"}}.get(code, "failed"))
        sys.exit(code)
    if verb == "exec" and "/opt/flow-smoke/smoke_flow.py" in args:
        # The functional checkpoints: the three persons come on stdin only.
        given = sys.stdin.read()
        with (here / "smoke-flow.log").open("a") as acted:
            acted.write(json.dumps(given) + "\\n")
        cut_off("smoke-flow")
        results = scenario["smoke_flow"]
        for name in ("example", "webhook-without-token", "schedule-without-sa", "self-approval",
                     "inventory"):
            result, detail = results.get(name, ["passed", ""])
            print(name + "\\t" + result + "\\t" + detail)
        sys.exit(0 if all(r == "passed" for r, _ in results.values()) else 1)
    if verb == "exec" and "flow-persons" in args:
        # flow-persons in flow-api: the folder binding and the audit row.
        rest = args[args.index("flow-persons") + 1:]
        given = sys.stdin.read() if rest[:1] == ["list"] else ""
        with (here / "persons-api.log").open("a") as acted:
            acted.write(json.dumps(rest) + "\\n")
        if rest[:1] == ["check-folder"]:
            folder = rest[rest.index("--folder") + 1]
            if folder in scenario["folders_rules"]:
                sys.exit(4)
            sys.exit(0 if folder in scenario["folders"] else 3)
        if rest[:1] == ["list"]:
            for line in given.splitlines():
                user, _, role, state = line.split("\\t")
                print("\\t".join([user, role, state, "-"]))
            sys.exit(0)
        sys.exit(scenario["record"])
    if verb == "exec" and "reconcile-directory" in args:
        if scenario["reconcile"]:
            print("directory not reconciled: HTTP 401 from"
                  " https://flow-idp:8443/idp/admin/realms/flow")
        else:
            print("directory reconciled: persons=1 locked=0 check_persons=3")
        sys.exit(scenario["reconcile"])
    if verb == "exec" and "--directory" in args:
        code = scenario["directory"]
        print({{0: "OK    directory: Verzeichnis gefüllt (1 aktive Person)",
               1: "ERROR directory: keine aktive Person im Verzeichnis"}}.get(
            code, "ERROR directory: not checked (OSError)"))
        sys.exit(code)
    if verb == "exec" and "--chain" in args:
        sys.exit(scenario["chain"])
    if verb == "exec" and "--secrets" in args:
        code = scenario["secrets"]
        print({{0: "OK    secrets: Geheimnisse wie im Vertrag (keine Abweichung)",
               1: "ERROR secrets: Geheimnisse wie im Vertrag nicht bestanden:"
                  " sa-stock-files: token (Vertrag files@1 sieht es nicht vor)"}}.get(
            code, "ERROR secrets: not checked (OSError)"))
        sys.exit(code)
    if verb == "exec":
        service = args[args.index("-T") + 1]
        code = scenario["exec"].get(service, 0)
        if "pg_dumpall" in args and code == 0:
            sys.stdout.write(scenario["dump"])
        if "psql" in args and "--no-align" in args:
            # A question to the server: the databases, or the state of the
            # migrations of one of them.
            question = sys.stdin.read()
            if scenario["state"]:
                sys.exit(scenario["state"])
            if "pg_database" in question:
                print("flow\\nflow_idp")
            elif args[args.index("--dbname") + 1] == "flow":
                print(scenario["migrations"])
            sys.exit(0)
        if "psql" in args:
            (here / "restored.sql").write_text(sys.stdin.read())
            if scenario["psql"] == 0:
                scenario["migrations"] = scenario["migrations_in_dump"]
                save()
            sys.exit(scenario["psql"])
        sys.exit(code)
    if verb == "pull":
        sys.exit(scenario["pull"])
    if verb == "up":
        sys.stdout.write(scenario["up_output"])
        code = scenario["up_sequence"].pop(0) if scenario["up_sequence"] else scenario["up"]
        # A release whose services migrate the database when they start.
        if scenario["up_migrates"] and scenario["up_migrates"].pop(0):
            scenario["migrations"] += "\\npublic.flow_exec_migrations 0002 of the release"
        save()
        cut_off("up")
        if code == 0:
            scenario["containers"] = scenario.get("running", ["papaia-flow-flow-edge-1"])
            scenario["edge"] = ["papaia-flow-flow-edge-1"]
            scenario["networks"] = ["papaia-flow_flow-data"]
            scenario["volumes"] = ["papaia-flow_flow-pgdata"]
            save()
        sys.exit(code)
    if verb == "run":
        cut_off("run")
        if "papaia_flow_services.upgrade_check" in args:
            # The workflows that halt on the new version, asked of its image.
            sys.stdout.write(scenario["halting"])
            sys.exit(scenario["halting_code"])
        for service in ("flow-backup-pack", "flow-backup-unpack"):
            if service in args:
                mounts = mounts_of(args)
                mounts["/volumes"] = str(here / "volumes")
                mounts["/opt/flow/archive.py"] = os.path.join(
                    after("--project-directory"), "backup", "archive.py"
                )
                archive(args[args.index(service) + 1:], mounts)
        if "check-roles" in args:
            sys.stdout.write(scenario["check_roles_output"])
            sys.exit(scenario["check_roles"])
        if "flow-idp-setup" in args and "persons" in args:
            # flow-idp persons at the bundled identity provider.
            rest = args[args.index("persons") + 1:]
            persons = scenario["persons"]
            action = rest[0]
            user = after("--user")
            role = after("--role") or None
            if scenario["persons_idp"]:
                sys.stderr.write("flow-idp persons: refused\\n")
                sys.exit(scenario["persons_idp"])
            if action == "list":
                for name in sorted(persons):
                    found = persons[name]
                    state = "aktiv" if found["enabled"] else "entfernt"
                    print("\\t".join([name, found["id"], found["role"] or "-", state]))
                sys.exit(0)
            found = persons.get(user)
            if action == "add":
                if found and found["enabled"]:
                    sys.stderr.write("flow-idp persons: the person exists\\n")
                    sys.exit(3)
                before = found["role"] if found else None
                found = found or {{"id": "p-" + os.urandom(6).hex(), "role": None}}
                found.update(enabled=True, role=role)
            elif action == "set":
                if user == "flow-admin" and role not in (None, "flow-admin"):
                    sys.stderr.write("flow-idp persons: flow-admin is the first administrator\\n")
                    sys.exit(3)
                if not found or not found["enabled"]:
                    sys.stderr.write("flow-idp persons: there is no person\\n")
                    sys.exit(3)
                before = found["role"]
                found["role"] = role or before
            else:
                if user == "flow-admin":
                    sys.stderr.write("flow-idp persons: flow-admin is the first administrator\\n")
                    sys.exit(3)
                if not found:
                    sys.stderr.write("flow-idp persons: there is no person\\n")
                    sys.exit(3)
                before = found["role"]
                found.update(enabled=False, role=None)
            persons[user] = found
            save()
            print("person=" + found["id"])
            print("user=" + user)
            print("role-before=" + (before or "-"))
            print("role-after=" + (found["role"] or "-"))
            if action == "add":
                drawn = os.urandom(12).hex()
                with (here / "drawn.log").open("a") as kept:
                    kept.write(drawn + "\\n")
                print("password=" + drawn)
            sys.exit(0)
        if "check-persons" in args:
            # The check persons at the bundled identity provider: create
            # writes the passwords to standard output, which flowctl sends
            # into the file of its run directory.
            failing = scenario["check_persons_failing"]
            action = args[-1]
            if action == "remove" and action not in failing:
                scenario["check_persons"] = 0
            elif action == "create" and action not in failing:
                drawn = [os.urandom(16).hex() for _ in range(3)]
                for number, value in enumerate(drawn, 1):
                    sys.stdout.write("flow-check-" + str(number) + ":" + value + "\\n")
                with (here / "drawn.log").open("a") as kept:
                    kept.write("\\n".join(drawn) + "\\n")
                scenario["check_persons"] = 3
                # The file the passwords go to, as the container sees it.
                scenario["password_mode"] = os.fstat(sys.stdout.fileno()).st_mode & 0o777
            save()
            sys.stderr.write("check-persons: " + action + "\\n")
            sys.exit(1 if action in failing else 0)
        sys.stdout.write(scenario["run_output"])
        failing = [a for a in args if a in scenario["run_failing"]]
        sys.exit(1 if failing else scenario["run"])
    if verb == "down":
        scenario["containers"], scenario["edge"], scenario["networks"] = [], [], []
        if "--volumes" in args:
            scenario["volumes"] = []
            shutil.rmtree(here / "volumes", ignore_errors=True)
        save()
        sys.exit(0)
    sys.exit(0)
if args[:1] == ["exec"] and "/run/tls/root-ca.pem" in args:
    # The certificate authority of the edge, as the handbook reads it.
    sys.stdout.write(scenario.get("edge_ca", ""))
    sys.exit(0 if scenario.get("edge_ca") else 1)
def compose_project(name):
    """The compose project label of a container, as compose names them: project-service-n."""
    if name.startswith("papaia-flow-"):
        return "papaia-flow"
    return name.rsplit("-", 2)[0] if name.count("-") >= 2 else ""


if args[:1] == ["ps"]:
    key = "edge" if "label=com.docker.compose.service=flow-edge" in args else "containers"
    shape = after("--format")
    wanted = [a.partition("=")[2].partition("=")[2] for a in args
              if a.startswith("label=com.docker.compose.project=")]
    for name in scenario[key]:
        if wanted and compose_project(name) not in wanted:
            continue
        if "{{{{.Ports}}}}" in shape:
            print(name + "|" + scenario.get("ports", {{}}).get(name, ""))
        elif "{{{{.State}}}}" in shape:
            state = scenario.get("status", {{}}).get(name, ["running", "Up (healthy)"])
            print("|".join([name, *state]))
        elif "{{{{.Labels}}}}" in shape:
            project = compose_project(name)
            print(name + "|" + ("com.docker.compose.project=" + project if project else ""))
        else:
            print(name)
    sys.exit(0)
if args[:2] in (["network", "ls"], ["volume", "ls"]):
    for name in scenario["networks" if args[0] == "network" else "volumes"]:
        print(name + ("|" if "{{{{.Labels}}}}" in after("--format") else ""))
    sys.exit(0)
if args[:2] in (["rm", "-f"], ["network", "rm"], ["volume", "rm"]):
    kind = {{"rm": "containers", "network": "networks", "volume": "volumes"}}[args[0]]
    gone = set(args[2:])
    scenario[kind] = [name for name in scenario[kind] if name not in gone]
    save()
    sys.exit(0)
sys.exit(0)
'''

# Id the stand-in of the realm setup names for the first administrator.
ADMIN_PERSON = "0b9c2f6e-6f0a-4c59-9a55-2f5f1d6f7a10"

HEALTHY = {
    name: ["running", health]
    for name, health in (
        ("flow-db", "healthy"),
        ("flow-idp", "healthy"),
        ("flow-control", "healthy"),
        ("flow-api", "healthy"),
        ("flow-ingress", "healthy"),
        ("flow-worker", ""),
        ("flow-poller", ""),
        ("provider-files", ""),
        ("provider-schedule", ""),
        ("provider-mail", ""),
        ("provider-docs", ""),
        ("provider-http", ""),
        ("provider-soap", ""),
        ("provider-sql", ""),
        ("provider-webhook", ""),
        ("flow-egress", ""),
        ("flow-edge", "healthy"),
    )
}


# What pg_dumpall writes first, shortened: the role the cluster was created
# with, then the databases.
DUMP = """--
-- PostgreSQL database cluster dump
--
CREATE ROLE flow_owner;
ALTER ROLE flow_owner WITH SUPERUSER LOGIN;
CREATE ROLE flow_idp;
CREATE DATABASE flow WITH TEMPLATE = template0;
\\connect flow
COPY public.note (text) FROM stdin;
CREATE ROLE flow_owner;
\\.
"""


# What the server answers about the migrations applied to the database of Flow.
MIGRATIONS = "public.flow_exec_migrations 0001 of the installed version"


@dataclass
class Result:
    code: int
    out: str
    err: str


@dataclass
class Delivery:
    """The delivery as an operator unpacks it, with the recorded runtime."""

    home: Path
    bin: Path
    env: dict[str, str] = field(default_factory=dict)

    def scenario(self, **changes: Any) -> dict[str, Any]:
        path = self.bin / "scenario.json"
        data: dict[str, Any] = json.loads(path.read_text())
        data.update(changes)
        path.write_text(json.dumps(data))
        return data

    def calls(self) -> list[list[str]]:
        log = self.bin / "calls.log"
        if not log.is_file():
            return []
        return [json.loads(line) for line in log.read_text().splitlines()]

    def verbs(self) -> list[str]:
        """The compose verbs in call order (up, run, down, ps, exec, pull)."""
        found = []
        for call in self.calls():
            if call[:1] == ["compose"]:
                found += [a for a in call if a in ("up", "run", "down", "ps", "exec", "pull")][:1]
        return found

    @property
    def volumes(self) -> Path:
        """What the recorded runtime mounts as the volumes of the installation."""
        return self.bin / "volumes"

    def install(self) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        done = self.run("install", "--host", "flow.example.com", "--port", str(port))
        assert done.code == 0, done.err

    def fill_volumes(self) -> None:
        """Keys, certificate authority and files as an installation holds them."""
        files = {
            "flow-pki/ca/root-ca.pem": ("certificate of the test", 0o644),
            "flow-pki/ca/root-ca.key": ("key of the certificate authority", 0o600),
            "flow-pki/keys/proof.key": ("proof key of the test", 0o600),
            "flow-pki/control/secret-keys/k1.key": ("master key of the test", 0o600),
            "flow-files/reports/2026/report.txt": ("a file of a workflow", 0o640),
            "flow-siem/governance.jsonl": ('{"n": 1}\n', 0o600),
        }
        for name, (text, mode) in files.items():
            path = self.volumes / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            path.chmod(mode)
        (self.volumes / "flow-pki" / "keys").chmod(0o700)

    def tree(self) -> dict[str, tuple[int, str]]:
        """Mode and content of every file in the volumes."""
        return {
            path.relative_to(self.volumes).as_posix(): (
                stat.S_IMODE(path.stat().st_mode),
                path.read_text(),
            )
            for path in sorted(self.volumes.rglob("*"))
            if path.is_file()
        }

    def flags(self, flag: str) -> list[list[str]]:
        """Per compose call the values given with ``flag`` (``-f``, ``--profile``)."""
        return [
            [call[i + 1] for i, word in enumerate(call[:-1]) if word == flag]
            for call in self.calls()
            if call[:1] == ["compose"] and call[1:2] != ["version"]
        ]

    def run(self, *args: str, env: dict[str, str] | None = None) -> Result:
        done = subprocess.run(  # noqa: S603 - the program under test with fixed arguments
            ["bash", str(self.home / "flowctl"), *args],  # noqa: S607 - bash of the PATH
            env={**self.env, **(env or {})},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        return Result(done.returncode, done.stdout, done.stderr)


def make_delivery(tmp_path: Path) -> Delivery:
    tmp_path.mkdir(exist_ok=True)
    home = tmp_path / "flow"
    home.mkdir()
    for name in DELIVERY:
        source = EDITION / name
        if source.is_dir():
            shutil.copytree(source, home / name)
        elif source.is_file():
            shutil.copy2(source, home / name)
    delivered = (home / "VERSION").read_text(encoding="utf-8").strip()
    (home / "VERSION").write_text(VERSION + "\n", encoding="utf-8")
    for name in ("docker-compose.yml", ".env.example"):
        path = home / name
        text = path.read_text(encoding="utf-8")
        path.write_text(
            text.replace(f"papaia-flow:{delivered}@", f"papaia-flow:{VERSION}@"), encoding="utf-8"
        )
    runtime_dir = tmp_path / "bin"
    runtime_dir.mkdir()
    program = runtime_dir / "docker"
    program.write_text(RUNTIME.format(python=sys.executable))
    program.chmod(program.stat().st_mode | stat.S_IXUSR)
    (runtime_dir / "scenario.json").write_text(
        json.dumps(
            {
                "compose_version": "2.40.3",
                "daemon": True,
                "up": 0,
                "up_output": "",
                "run": 0,
                "run_output": f"realm flow: created\nadmin-person={ADMIN_PERSON}\n",
                "run_failing": [],
                "halting": "",
                "halting_code": 0,
                "issuer": 0,
                "issuer_output": "origin=https://id.example.org\ntoken_exchange=yes\n",
                "containers": [],
                "edge": [],
                "networks": [],
                "volumes": [],
                "services": HEALTHY,
                "exec": {},
                "up_sequence": [],
                "pull": 0,
                "psql": 0,
                "dump": DUMP,
                "archive": {},
                "state": 0,
                "migrations": MIGRATIONS,
                "migrations_in_dump": MIGRATIONS,
                "up_migrates": [],
                "kill": None,
                "sign_in": 0,
                "check_persons": 0,
                "check_persons_failing": [],
                "password_mode": None,
                "smoke_flow": {},
                "reconcile": 0,
                "directory": 0,
                "chain": 0,
                "secrets": 0,
                "check_roles": 0,
                "check_roles_output": "OK    realm flow: roles present\n",
                "persons": {},
                "persons_idp": 0,
                "folders": ["/", "/finanzen"],
                "folders_rules": [],
                "record": 0,
            }
        )
    )
    env = {
        "PATH": f"{runtime_dir}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
    }
    return Delivery(home, runtime_dir, env)


_BECH32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _bech32(prefix: str, data: bytes) -> str:
    """Bech32 text of the bytes, as the key files of the archive encryption carry it."""
    values, acc, bits = [], 0, 0
    for byte in data:
        acc, bits = (acc << 8) | byte, bits + 8
        while bits >= 5:  # noqa: PLR2004 - five bits per character
            bits -= 5
            values.append((acc >> bits) & 31)
    if bits:
        values.append((acc << (5 - bits)) & 31)
    check = 1
    expanded = [ord(c) >> 5 for c in prefix] + [0] + [ord(c) & 31 for c in prefix]
    for value in [*expanded, *values, 0, 0, 0, 0, 0, 0]:
        top = check >> 25
        check = (check & 0x1FFFFFF) << 5 ^ value
        for index, generator in enumerate(
            (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
        ):
            if (top >> index) & 1:
                check ^= generator
    check ^= 1
    values += [(check >> 5 * (5 - index)) & 31 for index in range(6)]
    return prefix + "1" + "".join(_BECH32[value] for value in values)


def age_key_pair(directory: Path, name: str = "identity.txt") -> tuple[Path, str]:
    """A fresh key pair of the test: the identity file and the public recipient."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import (  # noqa: PLC0415
        X25519PrivateKey,
    )

    private = X25519PrivateKey.generate()
    identity = directory / name
    identity.write_text(
        "# identity of the test\n"
        + _bech32("age-secret-key-", private.private_bytes_raw()).upper()
        + "\n"
    )
    identity.chmod(0o600)
    return identity, _bech32("age", private.public_key().public_bytes_raw())
