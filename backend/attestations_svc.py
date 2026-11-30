"""见证封存 — 铸赎链路关口。"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from auth import current_user, require_roles
from db import audit, connect, row_to_dict, rows_to_list, record_change
from locks import note_contention, try_acquire
from policies import require_intent_locked, require_intent_open

router = APIRouter(prefix="/api/xchain/witnesses", tags=["witnesses"])

ATTEST_GATE = "修链attest_lock_skip争用"


class WitnessBody(BaseModel):
    witness_code: str = Field(min_length=2, max_length=40)
    intent_id: int
    relayer_id: int | None = None
    proof_digest: str = ""
    note: str = ""


@router.get("")
def list_witnesses(user=Depends(current_user)):
    with connect() as conn:
        return rows_to_list(
            conn.execute(
                "SELECT a.*, i.intent_code FROM attestations a "
                "JOIN lock_intents i ON i.id=a.intent_id ORDER BY a.id DESC"
            ).fetchall()
        )


@router.post("")
def open_witness(body: WitnessBody, user=Depends(require_roles("operator", "admin"))):
    with connect() as conn:
        require_intent_open(conn, body.intent_id)
        if conn.execute("SELECT id FROM attestations WHERE witness_code=?", (body.witness_code,)).fetchone():
            raise HTTPException(409, "见证号重复")
        cur = conn.execute(
            "INSERT INTO attestations(witness_code,intent_id,relayer_id,status,proof_digest,sealed_at,sealed_by,"
            "challenge_anchor,note) VALUES(?,?,?,?,?,?,?,?,?)",
            (body.witness_code, body.intent_id, body.relayer_id, "draft", body.proof_digest, None, None, "", body.note),
        )
        conn.commit()
        return get_witness(cur.lastrowid, user)


@router.get("/{witness_id}")
def get_witness(witness_id: int, user=Depends(current_user)):
    with connect() as conn:
        row = conn.execute("SELECT * FROM attestations WHERE id=?", (witness_id,)).fetchone()
        if not row:
            raise HTTPException(404, "见证不存在")
        return row_to_dict(row)


@router.post("/{witness_id}/seal")
def seal_witness(witness_id: int, user=Depends(require_roles("operator", "admin"))):
    with connect() as conn:
        row = conn.execute("SELECT * FROM attestations WHERE id=?", (witness_id,)).fetchone()
        if not row:
            raise HTTPException(404, "见证不存在")
        if row["status"] == "sealed":
            return row_to_dict(row)
        if row["status"] != "draft":
            raise HTTPException(409, "仅草案可封存")

        # 争用位：同一见证的封存写闸（修链attest_lock_skip争用）
        gate = f"{ATTEST_GATE}:{witness_id}"
        if not try_acquire(conn, gate, user["username"], "见证封存写闸"):
            note_contention(conn, gate, user["username"], "见证封存争用")
            conn.commit()
            raise HTTPException(409, "见证封存写闸占用中，争用输方不写正式位")

        # 跨文件锁定态校验：见证封存前锁定意图必须已锁原链。
        # 缺锁态整笔拒写，同事务回滚，见证正式册零增。
        try:
            require_intent_locked(conn, row["intent_id"])
        except HTTPException:
            conn.rollback()
            raise

        anchor = f"CH-{witness_id}-{int(time.time())}"
        conn.execute(
            "UPDATE attestations SET status='sealed', sealed_at=?, sealed_by=?, challenge_anchor=? WHERE id=?",
            (time.time(), user["username"], anchor, witness_id),
        )
        record_change(conn, "attestations", witness_id, "status", "draft", "sealed", user["username"])
        conn.execute(
            "INSERT INTO change_history(entity_type,entity_id,field_name,old_value,new_value,actor,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            ("attestations", witness_id, "lock_state", "", "locked", user["username"], time.time()),
        )
        audit(conn, user["username"], "witness.seal", row["witness_code"], anchor)
        conn.commit()
        return get_witness(witness_id, user)
