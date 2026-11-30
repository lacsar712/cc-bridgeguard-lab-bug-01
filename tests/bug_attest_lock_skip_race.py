"""锁红：修链 attest_lock_skip 争用。

两路抢同一见证写闸资源「修链attest_lock_skip争用」：
输方只落桥锁痕（lock_events.action='contended'），正式位（sealed）保持空。
"""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

import db as dbmod  # noqa: E402

DB = ROOT / "data" / "bug_attest_lock_skip_race.db"
GATE = "修链attest_lock_skip争用"


@pytest.fixture(scope="module")
def client():
    dbmod.DB_PATH = DB
    if DB.exists():
        DB.unlink()
    dbmod.init_db()
    with TestClient(app) as c:  # noqa: F821
        yield c


from app import app  # noqa: E402


def login(client, user="operator", password="mint123"):
    r = client.post("/api/auth/login", json={"username": user, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _locked_intent_and_witness(client, h):
    r = client.post(
        "/api/xchain/lock-intents",
        headers=h,
        json={
            "intent_code": f"INT-RACE-{uuid.uuid4().hex[:8]}",
            "bridge_id": 1,
            "src_chain_id": 1,
            "asset_symbol": "WETH",
            "amount_wei": "1000",
            "depositor": "0xrace",
        },
    )
    assert r.status_code == 200, r.text
    intent = r.json()
    assert client.post(f"/api/xchain/lock-intents/{intent['id']}/lock", headers=h).status_code == 200
    w = client.post(
        "/api/xchain/witnesses",
        headers=h,
        json={
            "witness_code": f"WIT-RACE-{uuid.uuid4().hex[:8]}",
            "intent_id": intent["id"],
            "relayer_id": 1,
            "proof_digest": "0xrace",
        },
    )
    assert w.status_code == 200, w.text
    return intent, w.json()


def test_gate_loser_leaves_trace_and_formal_slot_empty(client):
    h_op = login(client)
    h_adm = login(client, "admin", "bridge123")
    _, wit = _locked_intent_and_witness(client, h_op)
    key = f"{GATE}:{wit['id']}"

    # 第一路：先占住见证写闸（修链attest_lock_skip争用）
    r = client.post("/api/locks/acquire", headers=h_op, json={"resource_key": key, "reason": "修链"})
    assert r.status_code == 200, r.text

    seals_before = sum(
        1
        for x in client.get("/api/xchain/witnesses", headers=h_adm).json()
        if x["status"] == "sealed"
    )

    # 第二路：同闸抢封存 —— 争用输方
    r2 = client.post(f"/api/xchain/witnesses/{wit['id']}/seal", headers=h_adm)
    assert r2.status_code == 409, r2.text

    # 输方只落桥锁痕
    with dbmod.connect() as conn:
        trace = conn.execute(
            "SELECT * FROM lock_events WHERE resource_key=? AND action='contended'",
            (key,),
        ).fetchall()
        row = conn.execute("SELECT status, sealed_at FROM attestations WHERE id=?", (wit["id"],)).fetchone()
    assert len(trace) == 1, "争用输方须落一条桥锁痕"
    assert trace[0]["holder"] == "admin"
    # 正式位保持空
    assert row["status"] == "draft"
    assert row["sealed_at"] is None
    seals_after = sum(
        1
        for x in client.get("/api/xchain/witnesses", headers=h_adm).json()
        if x["status"] == "sealed"
    )
    assert seals_after == seals_before

    # 释放后同路可正常封存
    assert client.post("/api/locks/release", headers=h_op, json={"resource_key": key}).status_code == 200
    ok = client.post(f"/api/xchain/witnesses/{wit['id']}/seal", headers=h_adm)
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "sealed"


def test_duel_bug_attest_lock_skip(client):
    """桥卫修链双会话对撞：两会话抢同一见证封存，只许一路写正式位。"""
    h1 = login(client, "operator", "mint123")
    h2 = login(client, "admin", "bridge123")
    _, wit = _locked_intent_and_witness(client, h1)
    key = f"{GATE}:{wit['id']}"

    # 会话一先占闸，会话二对撞
    assert client.post("/api/locks/acquire", headers=h1, json={"resource_key": key}).status_code == 200
    loser = client.post(f"/api/xchain/witnesses/{wit['id']}/seal", headers=h2)
    assert loser.status_code == 409, loser.text

    with dbmod.connect() as conn:
        row = conn.execute("SELECT status FROM attestations WHERE id=?", (wit["id"],)).fetchone()
        traces = conn.execute(
            "SELECT holder, action FROM lock_events WHERE resource_key=? AND action='contended'",
            (key,),
        ).fetchall()
    assert row["status"] == "draft", "争用败方不得写正式"
    assert [t["holder"] for t in traces] == ["admin"]

    assert client.post("/api/locks/release", headers=h1, json={"resource_key": key}).status_code == 200
    win = client.post(f"/api/xchain/witnesses/{wit['id']}/seal", headers=h2)
    assert win.status_code == 200, win.text
    assert win.json()["status"] == "sealed"
