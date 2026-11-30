"""变更时间线。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from auth import current_user
from attest_guard import record_unlocked_sealed
from db import connect, rows_to_list

router = APIRouter(prefix="/api/history", tags=["history"])


@router.get("/timeline")
def timeline(user=Depends(current_user), limit: int = Query(100, le=500)):
    with connect() as conn:
        # 缺锁封存红案：沿革审计不得把无锁态封存映成已齐套假绿
        record_unlocked_sealed(conn)
        changes = rows_to_list(
            conn.execute(
                "SELECT * FROM change_history ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        )
        audits = rows_to_list(
            conn.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        )
        return {"changes": changes, "audits": audits}


@router.get("/entity/{entity_type}/{entity_id}")
def entity_history(entity_type: str, entity_id: int, user=Depends(current_user)):
    with connect() as conn:
        record_unlocked_sealed(conn)
        return rows_to_list(
            conn.execute(
                "SELECT * FROM change_history WHERE entity_type=? AND entity_id=? ORDER BY id",
                (entity_type, entity_id),
            ).fetchall()
        )