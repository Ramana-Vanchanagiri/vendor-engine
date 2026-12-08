from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

from vendor_engine.settings import settings
from vendor_engine.storage.models import Base

FIXTURES = Path(__file__).parent / "fixtures" / "synthetic_html"
TEST_DB_URL = settings.database_url.rsplit("/", 1)[0] + "/vendor_engine_test"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text()


@pytest.fixture(scope="session")
def test_engine():
    admin = sa.create_engine(settings.database_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as c:
            if not c.scalar(sa.text("select 1 from pg_database where datname='vendor_engine_test'")):
                c.execute(sa.text("create database vendor_engine_test"))
    except sa.exc.OperationalError:
        pytest.skip("Postgres not available")
    eng = sa.create_engine(TEST_DB_URL)
    with eng.begin() as c:
        c.execute(sa.text("create extension if not exists pg_trgm"))
    Base.metadata.drop_all(eng)
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def session(test_engine):
    s = sessionmaker(test_engine, expire_on_commit=False)()
    yield s
    s.rollback()
    s.close()
    with test_engine.begin() as c:
        c.execute(sa.text("TRUNCATE " + ",".join(t.name for t in Base.metadata.sorted_tables)
                          + " RESTART IDENTITY CASCADE"))
