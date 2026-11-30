"""The scheduled run of the default branch starts the nightly run on every milestone branch.

A schedule starts a workflow on the default branch only; the checks of a
milestone branch (development stack, bundle, images) would never run there at
night. The scheduled run starts the same workflow on each ``releases/x.y.z``
branch through the API of the forge (FLO-48-A2).
"""

from __future__ import annotations

import json
import urllib.request
from typing import Any

import dispatch_nightly
import pytest

REPO = "Fidonis/papaia-flow"


class FakeForge:
    """Answers the two calls of the script; records what was sent."""

    def __init__(self, names: list[str], page_size: int = 100, status: int = 204) -> None:
        self.names = names
        self.page_size = page_size
        self.status = status
        self.calls: list[tuple[str, str, Any]] = []

    def __call__(self, method: str, url: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        self.calls.append((method, url, body))
        if method == "GET":
            page = int(url.rsplit("page=", 1)[1])
            start = (page - 1) * self.page_size
            return 200, [{"name": n} for n in self.names[start : start + self.page_size]]
        return self.status, None


def test_only_milestone_branches_are_picked() -> None:
    names = [
        "main",
        "releases/0.1.0",
        "releases/0.2.0",
        "releases/next",
        "feat/releases/0.1.0",
        "releases/1.0",
    ]
    assert dispatch_nightly.milestone_branches(names) == ["releases/0.1.0", "releases/0.2.0"]


def test_every_milestone_branch_gets_one_nightly_run() -> None:
    forge = FakeForge(["main", "releases/0.1.0", "releases/0.2.0", "ci/x"])
    started = dispatch_nightly.run(forge, "https://api.github.com", REPO, "nightly.yml")
    assert started == ["releases/0.1.0", "releases/0.2.0"]
    posts = [call for call in forge.calls if call[0] == "POST"]
    assert posts == [
        (
            "POST",
            "https://api.github.com/repos/Fidonis/papaia-flow/actions/workflows/nightly.yml/dispatches",
            {"ref": ref},
        )
        for ref in started
    ]


def test_the_branch_list_is_read_page_by_page() -> None:
    names = ["main", *(f"releases/0.{i}.0" for i in range(5))]
    forge = FakeForge(names, page_size=2)
    started = dispatch_nightly.run(
        forge, "https://api.github.com", REPO, "nightly.yml", page_size=2
    )
    assert started == [f"releases/0.{i}.0" for i in range(5)]
    gets = [url for method, url, _ in forge.calls if method == "GET"]
    assert len(gets) == 4  # three full pages, then an empty one ends the list
    assert all("per_page=2" in url for url in gets)


def test_a_refused_start_fails_with_the_branch() -> None:
    forge = FakeForge(["releases/0.1.0"], status=403)
    with pytest.raises(dispatch_nightly.DispatchError, match=r"releases/0\.1\.0.*403"):
        dispatch_nightly.run(forge, "https://api.github.com", REPO, "nightly.yml")


@pytest.mark.parametrize(
    ("api", "repo", "workflow"),
    [
        ("http://api.github.com", REPO, "nightly.yml"),
        ("https://api.github.com", "Fidonis/papaia-flow/../x", "nightly.yml"),
        ("https://api.github.com", REPO, "../ci.yml"),
    ],
)
def test_inputs_are_checked_before_any_call(api: str, repo: str, workflow: str) -> None:
    forge = FakeForge(["releases/0.1.0"])
    with pytest.raises(dispatch_nightly.DispatchError):
        dispatch_nightly.run(forge, api, repo, workflow)
    assert forge.calls == []


def test_main_needs_a_token(capsys: pytest.CaptureFixture[str]) -> None:
    env = {"GITHUB_REPOSITORY": REPO}
    assert (
        dispatch_nightly.main(["--workflow", "nightly.yml"], env=env, transport=FakeForge([])) == 1
    )
    assert "GITHUB_TOKEN" in capsys.readouterr().err


def test_main_names_the_started_branches_and_never_the_token(
    capsys: pytest.CaptureFixture[str],
) -> None:
    token = "t" * 40
    env = {"GITHUB_REPOSITORY": REPO, "GITHUB_TOKEN": token}
    forge = FakeForge(["releases/0.1.0"])
    assert dispatch_nightly.main(["--workflow", "nightly.yml"], env=env, transport=forge) == 0
    out = capsys.readouterr()
    assert "releases/0.1.0" in out.out
    assert token not in out.out + out.err


def test_the_transport_sends_the_token_as_a_header(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class Response:
        status = 200

        def __enter__(self) -> Response:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps([]).encode()

    def urlopen(request: Any, timeout: float) -> Response:
        seen["auth"] = request.get_header("Authorization")
        seen["url"] = request.full_url
        seen["timeout"] = timeout
        return Response()

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    transport = dispatch_nightly.http_transport("secret-value")
    assert transport("GET", "https://api.github.com/x", None) == (200, [])
    assert seen == {"auth": "Bearer secret-value", "url": "https://api.github.com/x", "timeout": 30}
