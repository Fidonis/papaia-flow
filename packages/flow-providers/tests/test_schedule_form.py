"""FLO-05-A6: "werktags 08:00 Europe/Berlin" from the editor's schedule form
starts runs at 08:00 local time before and after a clock change.

The schedule form of the console writes the trigger's ``cron`` and
``timezone``; ``apps/console/test/fixtures/schedule-weekdays.json`` holds the
answers of the form and the configuration it writes, and the console's test
checks the form against the same file. Here the provider's own plan runs that
configuration under a test clock that walks hour by hour across the end and
the start of summer time in Berlin.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from papaia_flow_providers.schedule import Schedule

FIXTURE = Path(__file__).resolve().parents[3] / "apps/console/test/fixtures/schedule-weekdays.json"
BERLIN = ZoneInfo("Europe/Berlin")


def _config() -> dict[str, str]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert data["form"] == {"repeat": "weekdays", "time": "08:00", "timezone": "Europe/Berlin"}
    return dict(data["config"])


def _runs(start: dt.datetime, days: int) -> list[dt.datetime]:
    """Due times the provider fires while the test clock walks hour by hour."""
    schedule = Schedule.from_config(_config())
    now = start.astimezone(dt.UTC)
    plan = schedule.plan(None, now)
    position = dt.datetime.fromisoformat(plan.position)
    fired: list[dt.datetime] = []
    for _ in range(days * 24):
        now += dt.timedelta(hours=1)
        plan = schedule.plan(position, now)
        fired.extend(plan.fire)
        position = dt.datetime.fromisoformat(plan.position)
    return fired


@pytest.mark.parametrize(
    ("start", "change"),
    [
        # Summer time ends on Sunday, 25 October 2026 (UTC+2 -> UTC+1).
        (dt.datetime(2026, 10, 21, 12, tzinfo=BERLIN), dt.date(2026, 10, 25)),
        # Summer time starts on Sunday, 28 March 2027 (UTC+1 -> UTC+2).
        (dt.datetime(2027, 3, 24, 12, tzinfo=BERLIN), dt.date(2027, 3, 28)),
    ],
)
def test_weekday_runs_start_at_eight_local_time_across_a_clock_change(
    start: dt.datetime, change: dt.date
) -> None:
    fired = _runs(start, days=8)
    local = [t.astimezone(BERLIN) for t in fired]
    assert {(t.hour, t.minute) for t in local} == {(8, 0)}
    days = [t.date() for t in local]
    assert all(d.isoweekday() <= 5 for d in days)
    assert len(days) == len(set(days)) == 6  # Thu, Fri, Mon to Thu
    before = [t for t in fired if t.date() < change]
    after = [t for t in fired if t.date() > change]
    assert before and after
    # The same local hour lies one hour apart in UTC on either side.
    assert {t.utcoffset() for t in (x.astimezone(BERLIN) for x in before)} != {
        t.utcoffset() for t in (x.astimezone(BERLIN) for x in after)
    }
