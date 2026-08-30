"""
Verifies Settings.DATABASE_URL_LIBPQ correctly strips SQLAlchemy's
"dialect+driver://" suffix to the plain libpq format psycopg/PostgresSaver
require — the actual bug: psycopg.connect() rejects "postgresql+psycopg://"
with a connection-string parse error, confirmed directly against a real
psycopg.connect() call in this environment (not just asserted).
"""
import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost/x")
os.environ.setdefault("HF_TOKEN", "test-dummy-token")

import psycopg  # noqa: E402
from devsquad.config import settings  # noqa: E402


def test_strips_psycopg_driver_suffix():
    with patch.object(settings, "DATABASE_URL", "postgresql+psycopg://user:pass@host:5432/db"):
        assert settings.DATABASE_URL_LIBPQ == "postgresql://user:pass@host:5432/db"


def test_strips_psycopg2_driver_suffix():
    with patch.object(settings, "DATABASE_URL", "postgresql+psycopg2://user:pass@host/db"):
        assert settings.DATABASE_URL_LIBPQ == "postgresql://user:pass@host/db"


def test_leaves_plain_url_unchanged():
    with patch.object(settings, "DATABASE_URL", "postgresql://user:pass@host/db"):
        assert settings.DATABASE_URL_LIBPQ == "postgresql://user:pass@host/db"


def test_libpq_form_is_actually_accepted_by_psycopg_connect():
    """The real regression test: psycopg.connect() must get past connection-string
    PARSING (an OperationalError reaching an actual network attempt is fine and
    expected here since no Postgres is running — a ProgrammingError about the
    connection string itself is the bug this is guarding against)."""
    with patch.object(settings, "DATABASE_URL", "postgresql+psycopg://x:x@localhost:5432/x"):
        try:
            psycopg.connect(settings.DATABASE_URL_LIBPQ, connect_timeout=1)
        except psycopg.OperationalError:
            pass  # expected: no Postgres running here, but the string parsed fine
        except psycopg.ProgrammingError as e:
            raise AssertionError(f"connection string was not accepted by psycopg: {e}")


def test_original_bug_reproduces_on_unconverted_url():
    """Confirms the bug actually existed: passing DATABASE_URL directly (unconverted) fails."""
    try:
        psycopg.connect("postgresql+psycopg://x:x@localhost:5432/x", connect_timeout=1)
        raise AssertionError("expected a ProgrammingError on the unconverted +psycopg URL")
    except psycopg.ProgrammingError:
        pass  # confirms this is the actual bug being fixed


if __name__ == "__main__":
    test_strips_psycopg_driver_suffix()
    print("PASS: strips_psycopg_driver_suffix")
    test_strips_psycopg2_driver_suffix()
    print("PASS: strips_psycopg2_driver_suffix")
    test_leaves_plain_url_unchanged()
    print("PASS: leaves_plain_url_unchanged")
    test_libpq_form_is_actually_accepted_by_psycopg_connect()
    print("PASS: libpq_form_is_actually_accepted_by_psycopg_connect")
    test_original_bug_reproduces_on_unconverted_url()
    print("PASS: original_bug_reproduces_on_unconverted_url")
