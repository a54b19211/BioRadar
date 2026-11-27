"""M41-R6: bioradar.research.reset --cursors-to-head - the s1 cursor and every real monitor cursor are set
to the end of Fabric's change feed of their source (a source with no versions says 0); nothing else is
touched; a head that cannot be read means no cursor is written; --dry-run prints and writes nothing;
--confirm does not go with it.

Runs on the throw-away SQLite file conftest.py points BIORADAR_DATABASE_URL at, with a fake Fabric that
only has head()."""

import json

import pytest
from sqlalchemy import select
from test_insight_reset import cursors, last_line, seed, table_counts

from bioradar import db
from bioradar.adapters.fabric import FabricError
from bioradar.config import settings
from bioradar.research import reset

HEADS = {"src0": 500, "src1": 0, "src2": 929, "src3": 700, "clinicaltrials": 10229000}


@pytest.fixture(autouse=True)
def test_database_only():
    url = settings().database_url
    if not url.startswith("sqlite:///") or "bioradar-tests-" not in url:
        pytest.fail("this test only runs on the throw-away SQLite file of the test session", pytrace=False)


class FakeFabric:
    def __init__(self, heads=HEADS, broken=None):
        self.heads, self.broken, self.asked = heads, broken, []

    def head(self, source, *, is_demo):
        self.asked.append((source, is_demo))
        if source == self.broken:
            raise FabricError("source_not_readable", "no")
        return self.heads[source]


@pytest.fixture
def fabric(monkeypatch):
    fake = FakeFabric()
    monkeypatch.setattr(reset, "Fabric", lambda s: fake)
    return fake


def demo_row():
    with db.session() as s:
        s.add(db.Cursor(source="demo-feed", is_demo=True, after_seq=7))


def test_every_real_cursor_and_s1_go_to_the_head_of_their_feed_and_nothing_else_changes(capsys, fabric):
    seed()
    demo_row()
    before = table_counts()
    assert reset.main(["--cursors-to-head"]) == 0
    assert last_line(capsys) == {"dry_run": False, "insight_cursors": {"s1": 10229000},
                                 "monitor_cursors": {"src0": 500, "src1": 0, "src2": 929, "src3": 700}}
    # the demo feed (7) is not touched; the others are at their heads
    assert cursors() == ([10229000], [0, 7, 500, 700, 929])
    assert table_counts() == before  # no signal, card or mark is deleted
    # only real feeds are asked, each once
    assert sorted(fabric.asked) == sorted((source, False) for source in HEADS)


def test_dry_run_asks_and_prints_but_writes_nothing(capsys, fabric):
    seed()
    before = cursors()
    assert reset.main(["--cursors-to-head", "--dry-run"]) == 0
    assert last_line(capsys) == {"dry_run": True, "insight_cursors": {"s1": 10229000},
                                 "monitor_cursors": {"src0": 500, "src1": 0, "src2": 929, "src3": 700}}
    assert cursors() == before


def test_a_feed_that_cannot_be_read_writes_no_cursor_at_all(capsys, monkeypatch):
    seed()
    before = cursors()
    monkeypatch.setattr(reset, "Fabric", lambda s: FakeFabric(broken="src2"))
    assert reset.main(["--cursors-to-head"]) == 1
    assert last_line(capsys) == {"error": "fabric_head_unavailable", "kind": "source_not_readable"}
    assert cursors() == before


def test_without_an_s1_row_one_is_made_and_it_goes_with_confirm_is_refused(capsys, fabric):
    with db.session() as s:
        s.add(db.Cursor(source="src0", is_demo=False, after_seq=3))
    assert reset.main(["--cursors-to-head", "--confirm"]) == 2
    assert "error" in last_line(capsys) and cursors() == ([], [3])
    assert reset.main(["--cursors-to-head"]) == 0
    assert cursors() == ([10229000], [500])
    with db.session() as s:
        assert [r.name for r in s.scalars(select(db.InsightCursor))] == ["s1"]


def test_the_old_modes_are_unchanged(capsys, fabric):
    seed()
    assert reset.main(["--dry-run"]) == 0
    last = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert set(last) == {"dry_run", "deleted", "cursors_reset"}
    assert reset.main([]) == 2 and fabric.asked == []  # no flag: refused, Fabric is not asked
