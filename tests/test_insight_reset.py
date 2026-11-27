"""M40-R5: bioradar.research.reset - --dry-run counts and deletes nothing, no flag is refused,
--confirm empties the five tables and sets every cursor to 0 while users and the other tables stay.

Runs on the throw-away SQLite file conftest.py points BIORADAR_DATABASE_URL at; the first fixture
fails the test (it does not skip) when the connection is anything else, before a row is touched."""

import json
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import func, select

from bioradar import db
from bioradar.config import settings
from bioradar.research import reset

TABLES = ("insight_signals", "insight_cards", "insight_signal_history", "card_marks", "insight_runs")
SEEDED = {"insight_signals": 2, "insight_cards": 3, "insight_signal_history": 3, "card_marks": 2,
          "insight_runs": 1}
WEEK = date(2026, 11, 23)


@pytest.fixture(autouse=True)
def test_database_only():
    url = settings().database_url
    if not url.startswith("sqlite:///") or "bioradar-tests-" not in url:
        pytest.fail("this test only runs on the throw-away SQLite file of the test session", pytrace=False)


def signal(i):
    return db.InsightSignal(
        signal_type="S1", object_key=f"NCT{i}", version_id=f"v{i}", rules_version="s1.t", payload={}, tags=[],
        order_key=[1], card_state="done", event_class="deviation", disposition="card", gate={},
        event_date=date(2026, 11, 24), week=WEEK,
    )


def card(signal_id):
    return db.InsightCard(
        signal_id=signal_id, signal_type="S1", day="2026-11-25", week=WEEK, status="ready", body={}, check={},
        materials=[], tags=[], order_key=[1], rules_version="s1.t", model="m",
    )


def seed():
    """Two signals; three cards, three history rows, two marks, one run; two cursor families; one user."""
    with db.session() as s:
        signals = [signal(1), signal(2)]
        s.add_all(signals)
        s.flush()
        cards = [card(signals[i % 2].id) for i in range(3)]
        s.add_all(cards)
        s.flush()
        for i in range(3):
            s.add(db.InsightSignalHistory(signal_id=signals[i % 2].id, rules_version="s1.t", events=[]))
        for c in cards[:2]:
            s.add(db.CardMark(card_id=c.id, signal_id=c.signal_id, user_id="u", user_name="u", mark="worth"))
        s.add(db.InsightRun(kind="daily", started_at=datetime(2026, 11, 25, tzinfo=UTC), ok=True, counts={}))
        s.add(db.InsightCursor(name="s1", value=10001448))
        s.add_all([db.Cursor(source=f"src{i}", is_demo=False, after_seq=100 + i) for i in range(4)])
        s.add(db.User(name="analyst", role="analyst", credential_hash="x"))


def table_counts():
    with db.session() as s:
        tables = db.Base.metadata.tables
        return {t: s.execute(select(func.count()).select_from(tables[t])).scalar_one() for t in TABLES}


def cursors():
    with db.session() as s:
        insight = [r.value for r in s.scalars(select(db.InsightCursor))]
        return insight, sorted(r.after_seq for r in s.scalars(select(db.Cursor)))


def last_line(capsys):
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_dry_run_counts_and_deletes_nothing(capsys):
    seed()
    before = (table_counts(), cursors())
    assert reset.main(["--dry-run"]) == 0
    assert last_line(capsys) == {"dry_run": True, "deleted": SEEDED, "cursors_reset": 5}
    assert (table_counts(), cursors()) == before


def test_no_flag_is_refused_and_nothing_is_touched(capsys):
    seed()
    before = (table_counts(), cursors())
    assert reset.main([]) == 2
    assert "error" in last_line(capsys)
    assert (table_counts(), cursors()) == before


def test_confirm_empties_the_five_tables_and_zeroes_the_cursors(capsys):
    seed()
    assert reset.main(["--confirm"]) == 0
    assert last_line(capsys) == {"dry_run": False, "deleted": SEEDED, "cursors_reset": 5}
    assert set(table_counts().values()) == {0}
    assert cursors() == ([0], [0, 0, 0, 0])  # the rows stay, their values are 0
    with db.session() as s:
        assert s.scalar(select(func.count()).select_from(db.User)) == 1  # users stay
    assert reset.main(["--confirm"]) == 0  # empty: runs again
    assert last_line(capsys)["deleted"] == dict.fromkeys(TABLES, 0)


def test_dry_run_wins_over_confirm(capsys):
    seed()
    before = (table_counts(), cursors())
    assert reset.main(["--confirm", "--dry-run"]) == 0
    assert last_line(capsys)["dry_run"] is True
    assert (table_counts(), cursors()) == before
