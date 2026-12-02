import json
import logging

from fastapi.testclient import TestClient

from app import logging_setup
from app.api import create_app


def _record(msg, **extra):
    r = logging.LogRecord("rila.test", logging.INFO, __file__, 1, msg, None, None)
    r.__dict__.update(extra)
    return r


def test_json_line_has_fields_and_extras():
    line = logging_setup.JsonFormatter().format(_record("hello %s" % "world", job_id=7, ms=12.5))
    out = json.loads(line)
    assert out["msg"] == "hello world" and out["level"] == "INFO" and out["logger"] == "rila.test"
    assert out["job_id"] == 7 and out["ms"] == 12.5 and out["ts"].endswith("+00:00")


def test_exceptions_are_included():
    try:
        raise ValueError("boom")
    except ValueError:
        import sys

        r = logging.LogRecord("x", logging.ERROR, __file__, 1, "failed", None, sys.exc_info())
    assert "ValueError: boom" in json.loads(logging_setup.JsonFormatter().format(r))["exc"]


def test_secrets_are_redacted():
    bot = "bot123456789:" + "A" * 35
    key = "gsk_" + "b" * 30
    out = json.loads(logging_setup.JsonFormatter().format(_record(f"GET https://api.telegram.org/{bot}/getMe with {key}")))
    assert bot not in out["msg"] and key not in out["msg"] and "<redacted>" in out["msg"]


def test_configure_switches_format(capsys):
    logging_setup.configure("json", "INFO")
    logging.getLogger("rila.test").info("started", extra={"role": "api"})
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["role"] == "api"
    logging_setup.configure("text", "INFO")
    logging.getLogger("rila.test").info("plain")
    assert "plain" in capsys.readouterr().out.strip().splitlines()[-1] and not capsys.readouterr().out.startswith("{")


def test_request_log_has_path_status_ms_but_never_the_query(session, user, caplog):
    client = TestClient(create_app())
    with caplog.at_level(logging.INFO, logger="rila.access"):
        client.get("/api/me?t=supersecret", headers={"X-Rilla-Token": user.token})
    rec = [r for r in caplog.records if r.name == "rila.access"][-1]
    assert rec.path == "/api/me" and rec.status == 200 and rec.ms >= 0
    assert "supersecret" not in rec.getMessage() and "supersecret" not in str(rec.__dict__)
