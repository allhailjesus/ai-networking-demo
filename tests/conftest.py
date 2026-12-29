import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ["NETWORK_EAGER_APP"] = "0"
os.environ["NETWORK_DISABLE_SCHEDULER"] = "1"
os.environ["NETWORK_API_TOKEN"] = "test-api-token"
for _key in ("OPENAI_API_KEY", "CODEX_ACCESS_TOKEN", "CODEX_API_KEY", "INSTAGRAM_ACCESS_TOKEN",
             "INSTAGRAM_BUSINESS_ACCOUNT_ID", "TIKTOK_BUSINESS_ACCESS_TOKEN", "TIKTOK_BUSINESS_ACCOUNT_ID"):
    os.environ.pop(_key, None)

import pytest  # noqa: E402

from app.codex.tools import CodexTools  # noqa: E402
from app.db import Database  # noqa: E402
from app.services import engine  # noqa: E402
from app.store import create_admin, get_message, list_messages, pending_approvals, set_setting  # noqa: E402


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "test.db")
    set_setting(database, "codex_provider", "mock")
    yield database
    database.close()


@pytest.fixture
def tools(db):
    return CodexTools(db)


def run_pipeline(db, tools, limit=80):
    return engine.run_due_tasks(db, tools, limit=limit, ignore_operating_hours=True)


def discover_and_process(db, tools, platform="instagram", query="high ticket closer", limit=5):
    res = tools.search_creators(platform, query, limit=limit)
    run_pipeline(db, tools)
    return res


def pending_for(db, contact_id):
    return [m for m in pending_approvals(db) if m["contact_id"] == contact_id]


def approve_and_send(db, tools, message_id):
    from app.store import set_message_status

    set_message_status(db, message_id, approval_status="approved", status="queued")
    return tools.send_authorized_reply(message_id)


@pytest.fixture
def admin(db):
    create_admin(db, "owner", "correct-horse-battery")
    return {"username": "owner", "password": "correct-horse-battery"}


@pytest.fixture
def client(db, admin):
    from fastapi.testclient import TestClient

    from app.web.main import create_app

    app = create_app(db, start_scheduler_on_boot=False)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def logged_in(client, admin):
    resp = client.post("/login", data=admin, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"
    return client
