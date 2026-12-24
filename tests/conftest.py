import sys

import pytest

import support

sys.path.insert(0, str(support.REPO_ROOT / "lib"))


@pytest.fixture
def mark():
    """A unique marker; every child a test spawns carries it so orphans are countable."""
    value = support.new_mark()
    before = support.marked_pids(value)
    assert before == [], f"orphans before test: {before}"
    yield value
    after = support.wait_for_census(value)
    assert after == [], f"orphan processes after test: {after}"
