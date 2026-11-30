"""Start the nightly workflow on every milestone branch (FLO-48-A2).

A schedule starts a workflow on the default branch only, so the checks of a
milestone branch (development stack, bundle smoke, image scan) never ran at
night. The scheduled run calls this script: it lists the branches of the
repository, picks every ``releases/x.y.z`` and starts the given workflow on
each through the API of the forge (``workflow_dispatch``). The token comes
from the environment (``GITHUB_TOKEN``) and is only sent as a header, never
printed.

Usage: uv run python scripts/dispatch_nightly.py --workflow nightly.yml
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from typing import Any

MILESTONE = re.compile(r"^releases/[0-9]+\.[0-9]+\.[0-9]+$")
_REPO = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}$")
_WORKFLOW = re.compile(r"^[a-z0-9_-]{1,64}\.ya?ml$")
_API = re.compile(r"^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._/-]*)?$")
MAX_PAGES = 50
HTTP_OK = 200
HTTP_NO_CONTENT = 204

Transport = Callable[[str, str, "dict[str, Any] | None"], "tuple[int, Any]"]


class DispatchError(Exception):
    """A call failed or an input is not acceptable."""


def milestone_branches(names: Iterable[str]) -> list[str]:
    return sorted(name for name in names if MILESTONE.match(name))


def http_transport(token: str) -> Transport:
    def call(method: str, url: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(url, data=data, method=method)  # noqa: S310 - https checked
        request.add_header("Authorization", f"Bearer {token}")
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
                raw = response.read()
                return int(response.status), json.loads(raw) if raw else None
        except urllib.error.HTTPError as error:
            return int(error.code), None

    return call


def run(
    transport: Transport, api: str, repo: str, workflow: str, page_size: int = 100
) -> list[str]:
    """Start ``workflow`` on every milestone branch; the started branches."""
    if not _API.match(api) or ".." in api:
        raise DispatchError("the API address must be https")
    if not _REPO.match(repo) or ".." in repo:
        raise DispatchError("the repository must be owner/name")
    if not _WORKFLOW.match(workflow):
        raise DispatchError("the workflow must be a file name of .github/workflows")
    base = f"{api.rstrip('/')}/repos/{repo}"
    names: list[str] = []
    for page in range(1, MAX_PAGES + 1):
        status, body = transport("GET", f"{base}/branches?per_page={page_size}&page={page}", None)
        if status != HTTP_OK or not isinstance(body, list):
            raise DispatchError(f"listing the branches failed with {status}")
        names += [
            str(item["name"]) for item in body if isinstance(item, Mapping) and "name" in item
        ]
        if len(body) < page_size:
            break
    started: list[str] = []
    for ref in milestone_branches(names):
        status, _ = transport(
            "POST", f"{base}/actions/workflows/{workflow}/dispatches", {"ref": ref}
        )
        if status != HTTP_NO_CONTENT:
            raise DispatchError(f"starting {workflow} on {ref} failed with {status}")
        started.append(ref)
    return started


def main(
    argv: list[str] | None = None,
    env: Mapping[str, str] | None = None,
    transport: Transport | None = None,
) -> int:
    parser = argparse.ArgumentParser(description="Start a workflow on every milestone branch")
    parser.add_argument("--workflow", required=True)
    args = parser.parse_args(argv)
    env = os.environ if env is None else env
    token = env.get("GITHUB_TOKEN", "")
    if not token:
        print("dispatch-nightly: GITHUB_TOKEN is not set", file=sys.stderr)
        return 1
    try:
        started = run(
            transport or http_transport(token),
            env.get("GITHUB_API_URL", "https://api.github.com"),
            env.get("GITHUB_REPOSITORY", ""),
            args.workflow,
        )
    except DispatchError as error:
        print(f"dispatch-nightly: {error}", file=sys.stderr)
        return 1
    for ref in started:
        print(f"started {args.workflow} on {ref}")
    if not started:
        print("no milestone branch")
    return 0


if __name__ == "__main__":
    sys.exit(main())
