import pytest

from bench.data import generate
from bench.server import PASSWORD, USERNAME, PortalServer
from portal_rpa.records import load_records
from portal_rpa.runner import Settings


@pytest.fixture(scope="session")
def portal():
    with PortalServer() as server:
        yield server


@pytest.fixture
def fresh(portal):
    """Clean portal, no faults (tests pass faults to portal.reset themselves)."""
    portal.reset()
    return portal


@pytest.fixture
def settings(portal, tmp_path):
    return Settings(
        base_url=portal.url,
        username=USERNAME,
        password=PASSWORD,
        out_dir=tmp_path / "run",
        backoff_s=0.01,
        timeout_ms=10_000,
    )


@pytest.fixture
def batch(tmp_path):
    """3 valid records."""
    path = generate(tmp_path / "data", valid=3, bad_total=0, unknown_po=0)
    return path, load_records(path)
