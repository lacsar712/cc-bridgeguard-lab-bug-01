"""失败测甲：缺锁态仍写正式 sealed 封存（见证封存漏锁态埋雷）。

本测盯「未锁定意图的见证仍可 sealed 写正式册」：
修复前打红（seal 返回 200 且正式见证增笔），修复后转绿（整笔拒写并同事务回滚，正式册零增）。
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

DB = ROOT / "data" / "bug_attest_lock_skip_red.db"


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


def make_intent(client, h, *, lock: bool) -> dict:
    code = f"INT-RED-{uuid.uuid4().hex[:10]}"
    r = client.post(
        "/api/xchain/lock-intents",
        headers=h,
        json={
            "intent_code": code,
            "bridge_id": 1,
            "src_chain_id": 1,
            "asset_symbol": "WETH",
            "amount_wei": "1000000000000000000",
            "depositor": "0xred",
        },
    )
    assert r.status_code == 200, r.text
    intent = r.json()
    if lock:
        lr = client.post(f"/api/xchain/lock-intents/{intent['id']}/lock", headers=h)
        assert lr.status_code == 200, lr.text
        intent = lr.json()
    return intent


def make_witness(client, h, intent_id: int) -> dict:
    r = client.post(
        "/api/xchain/witnesses",
        headers=h,
        json={
            "witness_code": f"WIT-RED-{uuid.uuid4().hex[:10]}",
            "intent_id": intent_id,
            "relayer_id": 1,
            "proof_digest": "0xreddead",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


def sealed_count(client, h) -> int:
    rows = client.get("/api/xchain/witnesses", headers=h).json()
    return sum(1 for r in rows if r["status"] == "sealed")


def test_unlocked_intent_witness_must_not_seal(client):
    h = login(client)
    intent = make_intent(client, h, lock=False)
    assert intent["status"] == "draft"
    wit = make_witness(client, h, intent["id"])

    before = sealed_count(client, h)
    r = client.post(f"/api/xchain/witnesses/{wit['id']}/seal", headers=h)

    # 缺锁定态：整笔拒写（甲路径），正式见证册零增
    assert r.status_code == 409, f"缺锁态仍可 sealed：{r.status_code} {r.text}"
    after = client.get(f"/api/xchain/witnesses/{wit['id']}", headers=h).json()
    assert after["status"] == "draft", after
    assert sealed_count(client, h) == before
    assert after["sealed_at"] is None

    with dbmod.connect() as conn:
        changes = conn.execute(
            "SELECT COUNT(*) c FROM change_history WHERE entity_type='attestations' AND entity_id=?",
            (wit["id"],),
        ).fetchone()["c"]
        audits = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE action='witness.seal' AND target=?",
            (wit["witness_code"],),
        ).fetchone()["c"]
    assert changes == 0, "回滚后不得留沿革"
    assert audits == 0, "回滚后不得留封存审计"


def test_locked_intent_witness_still_seals(client):
    h = login(client)
    intent = make_intent(client, h, lock=True)
    assert intent["status"] == "locked"
    wit = make_witness(client, h, intent["id"])

    r = client.post(f"/api/xchain/witnesses/{wit['id']}/seal", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "sealed"
