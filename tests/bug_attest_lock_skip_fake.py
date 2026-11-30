"""旁路红：沿革把无锁态封存映成已齐套假绿。

本测盯「总览假灯 / 沿革假绿」：
- dashboard 的 paint 灯不得在缺锁封存存在时仍报「口径已齐」；
- 沿革审计不得把缺锁封存写成已齐套（假绿）。
修复前打红，修复后转绿。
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

DB = ROOT / "data" / "bug_attest_lock_skip_fake.db"
GREEN = "口径已齐"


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


def _unlocked_sealed_witness(client, h) -> dict:
    """造一条「缺锁态却 sealed」的埋雷见证（直接落库，模拟历史漂移账）。"""
    r = client.post(
        "/api/xchain/lock-intents",
        headers=h,
        json={
            "intent_code": f"INT-FAKE-{uuid.uuid4().hex[:8]}",
            "bridge_id": 1,
            "src_chain_id": 1,
            "asset_symbol": "WETH",
            "amount_wei": "1000",
            "depositor": "0xfake",
        },
    )
    assert r.status_code == 200, r.text
    intent = r.json()
    import time as _t

    with dbmod.connect() as conn:
        cur = conn.execute(
            "INSERT INTO attestations(witness_code,intent_id,relayer_id,status,proof_digest,"
            "sealed_at,sealed_by,challenge_anchor,note) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                f"WIT-FAKE-{uuid.uuid4().hex[:8]}",
                intent["id"],
                1,
                "sealed",
                "0xfake",
                _t.time(),
                "operator",
                "CH-FAKE",
                "缺锁态埋雷",
            ),
        )
        conn.commit()
        return {"id": cur.lastrowid, "intent_id": intent["id"]}


def test_dashboard_lamp_red_on_unlocked_sealed(client):
    h = login(client, "admin", "bridge123")
    wit = _unlocked_sealed_witness(client, h)

    d = client.get("/api/dashboard", headers=h).json()
    chip = d["paint_chip"]
    assert not (chip["chip"] == GREEN and chip["aligned"] is True), (
        f"缺锁封存存在仍报假绿：{chip}"
    )
    # 灯须指认出缺锁封存的见证号
    offenders = chip.get("offending") or []
    assert any(o.get("witness_id") == wit["id"] for o in offenders), chip


def test_history_flags_unlocked_sealed_not_green(client):
    h = login(client, "admin", "bridge123")
    wit = _unlocked_sealed_witness(client, h)

    fresh = client.get("/api/history/timeline", headers=h).json()
    # 恢复锁定态校验后，缺锁封存应留一条可指认的沿革审计（红案）
    diffs = [
        c
        for c in fresh["changes"]
        if c["entity_type"] == "attestations" and c["entity_id"] == wit["id"]
        and c["field_name"] == "lock_state"
    ]
    assert diffs, "沿革须留缺锁封存红案指纹（lock_state）"
    assert diffs[0]["new_value"] == "unlocked", diffs[0]


def test_repair_clears_lamp_and_audit(client):
    """缺锁封存被修复（封存须锁态）后，新造的正常封存不应再触发红案。"""
    h = login(client)
    r = client.post(
        "/api/xchain/lock-intents",
        headers=h,
        json={
            "intent_code": f"INT-OK-{uuid.uuid4().hex[:8]}",
            "bridge_id": 1,
            "src_chain_id": 1,
            "asset_symbol": "WETH",
            "amount_wei": "1000",
            "depositor": "0xok",
        },
    )
    intent = r.json()
    assert client.post(f"/api/xchain/lock-intents/{intent['id']}/lock", headers=h).status_code == 200
    w = client.post(
        "/api/xchain/witnesses",
        headers=h,
        json={"witness_code": f"WIT-OK-{uuid.uuid4().hex[:8]}", "intent_id": intent["id"], "relayer_id": 1},
    ).json()
    sr = client.post(f"/api/xchain/witnesses/{w['id']}/seal", headers=h)
    assert sr.status_code == 200, sr.text
    d = client.get("/api/dashboard", headers=h).json()
    assert all(o.get("witness_id") != w["id"] for o in (d["paint_chip"].get("offending") or []))
