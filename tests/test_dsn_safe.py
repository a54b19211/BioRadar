import pytest

from bioradar.dsn_safe import DatabaseConnectError, redact, safe_create_engine

PW = "S3cretPw!x"


def test_redact_hides_password():
    for url in (f"postgresql://u:{PW}@h:5432/d", f"postgresql+psycopg://u:{PW}@h/d?sslmode=x", f"host=h user=u password={PW} dbname=d"):
        out = redact(url)
        assert PW not in out and "***" in out
    assert redact("postgresql://u@h/d") == "postgresql://u@h/d"


def test_bad_url_error_has_no_password():
    with pytest.raises(DatabaseConnectError) as info:
        safe_create_engine(f"postgresql://u:{PW}@h:notaport/d")
    assert PW not in str(info.value) and PW not in repr(info.value)
    assert info.value.__cause__ is None and info.value.__suppress_context__


def test_connect_failure_error_has_no_password():
    engine = safe_create_engine(f"postgresql+psycopg://u:{PW}@127.0.0.1:1/d", connect_args={"connect_timeout": 2})
    with pytest.raises(DatabaseConnectError) as info:
        engine.connect()
    assert PW not in str(info.value) and PW not in repr(info.value)
