import hashlib
import importlib.util
import os

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient

from app.api import create_app
from app.models import User
from app.services import users as users_svc

HERE = os.path.dirname(os.path.abspath(__file__))


def test_only_the_hash_is_stored(session):
    u = users_svc.create_user(session, 1, "Asha")
    session.commit()
    plain = u.token
    assert plain and len(plain) >= 30
    assert u.token_hash == hashlib.sha256(plain.encode()).hexdigest() != plain
    assert "token" not in User.__table__.columns.keys()
    dumped = session.execute(sa.text("select * from users")).fetchall()
    assert plain not in str(dumped)


def test_lookup_by_token(session):
    u = users_svc.create_user(session, 1, "Asha")
    session.commit()
    assert users_svc.get_by_token(session, u.token).id == u.id
    assert users_svc.get_by_token(session, u.token + "x") is None
    assert users_svc.get_by_token(session, "") is None
    assert users_svc.get_by_token(session, u.token_hash) is None  # the stored hash is not itself a credential


def test_rotation_invalidates_the_old_token(session):
    u = users_svc.create_user(session, 1, "Asha")
    session.commit()
    old = u.token
    new = users_svc.rotate_token(session, u)
    session.commit()
    assert new != old and users_svc.get_by_token(session, old) is None and users_svc.get_by_token(session, new).id == u.id


def test_api_accepts_header_not_query(session, user):
    client = TestClient(create_app())
    assert client.get("/api/me", headers={"X-Rilla-Token": user.token}).status_code == 200
    assert client.get("/api/me", params={"t": user.token}).status_code == 401


def test_signup_returns_a_working_token_once(session, monkeypatch):
    monkeypatch.setenv("OPEN_SIGNUP", "1")
    client = TestClient(create_app())
    token = client.post("/api/signup", json={"name": "Ravi", "code": ""}).json()["token"]
    assert client.get("/api/me", headers={"X-Rilla-Token": token}).status_code == 200


def _migration():
    spec = importlib.util.spec_from_file_location("m0005", os.path.join(HERE, "..", "migrations", "versions", "0005_token_hash.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run(engine, mod):
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            mod.upgrade()


def test_migration_keeps_existing_sign_in_links_working():
    engine = sa.create_engine("sqlite://")
    md = sa.MetaData()
    sa.Table("users", md, sa.Column("id", sa.Integer, primary_key=True), sa.Column("name", sa.String),
             sa.Column("token", sa.String(64), unique=True, index=True))
    md.create_all(engine)
    with engine.begin() as c:
        c.execute(sa.text("insert into users (id, name, token) values (1, 'Asha', 'old-plain-token')"))
    _run(engine, _migration())
    cols = {c["name"] for c in sa.inspect(engine).get_columns("users")}
    assert "token" not in cols and "token_hash" in cols
    with engine.connect() as c:
        assert c.execute(sa.text("select token_hash from users where id = 1")).scalar() == hashlib.sha256(b"old-plain-token").hexdigest()
    assert any(i["unique"] and i["column_names"] == ["token_hash"] for i in sa.inspect(engine).get_indexes("users"))


def test_migration_is_a_no_op_on_a_fresh_database():
    from app import db as dbmod

    dbmod.init_db("sqlite://")
    _run(dbmod._engine, _migration())
    _run(dbmod._engine, _migration())
    assert "token" not in {c["name"] for c in sa.inspect(dbmod._engine).get_columns("users")}
    dbmod.Base.metadata.drop_all(dbmod._engine)
