import base64
import json
import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
AUTH = {"Authorization": "Basic " + base64.b64encode(b"me:pw").decode()}
POST = {**AUTH, "X-OpsAgent": "1"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    shutil.copy(ROOT / "examples/demo_issues.json", tmp_path / "issues.json")
    monkeypatch.setenv("OPSAGENT_GITHUB_FIXTURE", str(tmp_path / "issues.json"))
    monkeypatch.setenv("OPSAGENT_WEB_PASSWORD", "pw")
    monkeypatch.setenv("OPSAGENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPSAGENT_MOCK_SCRIPT", str(ROOT / "examples/triage_demo.script.json"))
    from opsagent.web import create_app
    with TestClient(create_app()) as c:
        yield c


def _wait(client, run_id, cond, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        r = client.get(f"/api/runs/{run_id}", headers=AUTH).json()
        if cond(r):
            return r
        time.sleep(0.05)
    raise AssertionError(f"timed out; last state {r['status']}")


def test_login_page_and_cookie(client):
    r = client.get("/runs/x", headers={"Accept": "text/html"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/runs/x"
    assert client.get("/login").status_code == 200
    assert client.post("/api/login", json={"password": "nope"}, headers={"X-OpsAgent": "1"}).status_code == 401
    assert client.post("/api/login", json={"password": "pw"}).status_code == 403  # header required
    r = client.post("/api/login", json={"password": "pw"}, headers={"X-OpsAgent": "1"})
    assert r.status_code == 200 and "opsagent_session" in r.cookies
    assert client.get("/", headers={"Accept": "text/html"}).status_code == 200  # cookie now set
    client.cookies.clear()  # replace, not add next to, the real session cookie
    client.cookies.set("opsagent_session", "9999999999.forged")
    assert client.get("/api/runs/x").status_code == 401


def test_auth_and_csrf(client):
    assert client.get("/healthz").status_code == 200
    assert client.get("/").status_code == 401
    assert client.get("/", headers={"Authorization": "Basic " + base64.b64encode(b"me:nope").decode()}).status_code == 401
    assert client.get("/", headers=AUTH).status_code == 200
    assert client.post("/api/runs", headers=AUTH, json={"goal": "x"}).status_code == 403  # no custom header
    assert client.post("/api/runs", headers={**POST, "Origin": "https://evil.example"}, json={"goal": "x"}).status_code == 403


def test_full_run_with_browser_approvals(client):
    run_id = client.post("/api/runs", headers=POST, json={"goal": "Triage acme/widgets", "effort": "high", "web": False}).json()["id"]
    assert client.get(f"/runs/{run_id}", headers=AUTH).status_code == 200
    answered = 0
    while True:
        r = _wait(client, run_id, lambda r: r["pending"] or r["status"] in ("done", "error"))
        if r["status"] in ("done", "error"):
            break
        for p in r["pending"]:
            ok = not (p["tool"] == "github_comment" and p["args"]["number"] == 105)
            res = client.post(f"/api/runs/{run_id}/approvals/{p['id']}", headers=POST,
                              json={"approved": ok, "reason": "" if ok else "keep security details private"})
            assert res.status_code == 200
            answered += 1
    assert r["status"] == "done", r["error"]
    assert answered == 18
    assert "Triage done" in r["final_text"]
    assert sum(1 for d in r["decisions"] if not d["approved"]) == 1
    assert any(s["status"] == "declined" for s in r["steps"])
    assert client.get(f"/traces/{run_id}", headers=AUTH).text.startswith("<!DOCTYPE html>")
    assert "Triage" in client.get("/files/triage-acme-widgets.md", headers=AUTH).text
    assert client.get("/files/../notebook.db", headers=AUTH).status_code == 404
    listed = client.get("/api/runs", headers=AUTH).json()
    assert listed[0]["id"] == run_id and listed[0]["live"] and listed[0]["status"] == "done"
    assert "triage-acme-widgets.md" in client.get("/api/files", headers=AUTH).json()
    steps = r["steps"]
    assert any(s["kind"] == "model_call" and s.get("summary") for s in steps)
    assert any(s.get("writes") and s.get("approved") for s in steps)
    assert all("output" in s for s in steps if s["kind"] == "tool_call")


def test_refuses_to_start_without_password(monkeypatch):
    monkeypatch.delenv("OPSAGENT_WEB_PASSWORD", raising=False)
    monkeypatch.delenv("OPSAGENT_WEB_INSECURE", raising=False)
    from opsagent.web import create_app
    with pytest.raises(RuntimeError):
        create_app()


def test_approve_all_for_one_tool(client):
    run_id = client.post("/api/runs", headers=POST, json={"goal": "Triage acme/widgets", "web": False}).json()["id"]
    asked = []
    while True:
        r = _wait(client, run_id, lambda r: r["pending"] or r["status"] in ("done", "error"))
        if r["status"] in ("done", "error"):
            break
        for p in r["pending"]:
            asked.append(p["tool"])
            res = client.post(f"/api/runs/{run_id}/approvals/{p['id']}", headers=POST,
                              json={"approved": True, "always": p["tool"] == "notebook__add_finding"})
            assert res.status_code == 200
    assert r["status"] == "done", r["error"]
    assert asked.count("notebook__add_finding") == 1  # asked once, then approved for the rest of the run
    assert r["always"] == ["notebook__add_finding"]
    assert sum(1 for d in r["decisions"] if d["by"] == "web user (standing)") >= 9
