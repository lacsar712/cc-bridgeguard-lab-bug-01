"""见证封存锁定态护栏 — 跨模块缺锁态联查。

见证封存模块与锁定意图模块分属两文件；封存写口须校验锁定意图已锁原链。
本模块只负责「已发生的缺锁封存」查账（影账实），供总览灯与沿革审计只读引用。
"""
from __future__ import annotations

import sqlite3
import time

from db import audit, record_change

_DETECT_ACTOR = "bridgeguard"


def _boot(conn: sqlite3.Connection) -> None:
    """Red-case fingerprint 幂等：同一见证同一红案只落一次。"""
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_change_lock_state_unlocked "
        "ON change_history(entity_type, entity_id, field_name, new_value) "
        "WHERE field_name='lock_state' AND new_value='unlocked'"
    )


def find_unlocked_sealed(conn: sqlite3.Connection) -> list[dict]:
    """正式册里 status='sealed' 但锁定意图未锁原链的见证（账实漂移）。"""
    rows = conn.execute(
        "SELECT a.id witness_id, a.witness_code, a.intent_id, a.sealed_at, "
        "i.intent_code, i.status intent_status "
        "FROM attestations a JOIN lock_intents i ON i.id=a.intent_id "
        "WHERE a.status='sealed' AND i.status NOT IN ('locked','minting') "
        "ORDER BY a.id"
    ).fetchall()
    return [
        {
            "witness_id": r["witness_id"],
            "witness_code": r["witness_code"],
            "intent_id": r["intent_id"],
            "intent_code": r["intent_code"],
            "intent_status": r["intent_status"],
            "sealed_at": r["sealed_at"],
        }
        for r in rows
    ]


def record_unlocked_sealed(conn: sqlite3.Connection) -> list[dict]:
    """为每条缺锁封存落一条沿革红案（lock_state=unlocked），幂等。"""
    drifted = find_unlocked_sealed(conn)
    fresh = []
    _boot(conn)
    for row in drifted:
        exists = conn.execute(
            "SELECT id FROM change_history WHERE entity_type='attestations' AND entity_id=? "
            "AND field_name='lock_state' AND new_value='unlocked'",
            (row["witness_id"],),
        ).fetchone()
        if exists:
            continue
        try:
            record_change(
                conn,
                "attestations",
                row["witness_id"],
                "lock_state",
                "locked",
                "unlocked",
                _DETECT_ACTOR,
            )
        except sqlite3.IntegrityError:
            continue  # 并发轮询已落同一条红案
        audit(
            conn,
            _DETECT_ACTOR,
            "witness.lock_drift",
            row["witness_code"],
            f"intent:{row['intent_code']} status={row['intent_status']}",
        )
        row["detected_at"] = time.time()
        fresh.append(row)
    if fresh:
        conn.commit()
    return fresh


def drift_summary(conn: sqlite3.Connection) -> dict:
    drifted = find_unlocked_sealed(conn)
    return {
        "count": len(drifted),
        "offending": drifted,
    }
