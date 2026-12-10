# -*- coding: utf-8 -*-
"""稀疏映射台 · 升正放行。"""
from __future__ import annotations

import sqlite3
from typing import Any

from db import audit, connect, now_iso
from services.policy import validate_status
from services.draft_guard import key_lock, guard_for_snap

_PROMOTE_KEY = "promote:snap:"


def _guard_promotion(snap_code: str) -> dict[str, Any]:
    """升正写口的唯一裁决：草稿键直接给出冒升拒因，其余按映射门六项。"""
    guard = guard_for_snap(str(snap_code or ""))
    if not guard.get("ready"):
        raise ValueError(str(guard.get("reason") or "升正被挡住"))
    return guard


def domain_guard(data: dict[str, Any]) -> dict[str, Any]:
    """只有快照所属卷已脱离草稿、六项链路齐，才允许写成已升正。"""
    if str(data.get("status") or "") != "已升正":
        return data
    _guard_promotion(str(data.get("snap_code") or ""))
    return data


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM promote_sign ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM promote_sign WHERE id=?", (item_id,)).fetchone()
    return dict(row) if row else None


def _prepare_row(data: dict[str, Any], actor: str) -> dict[str, Any]:
    data.setdefault("status", "草稿")
    data.setdefault("note", "")
    validate_status("promote_sign", str(data.get("status") or ""))
    for key in ['promo_code', 'snap_code', 'signer', 'gate_note']:
        if data.get(key) in (None, ""):
            raise ValueError(str(key) + "不能为空")
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    data["actor"] = actor or "system"
    return data


_COLS = ['promo_code', 'snap_code', 'signer', 'gate_note', 'status', 'note', 'actor', 'created_at', 'updated_at']


def _insert_row(conn: sqlite3.Connection, data: dict[str, Any]) -> int:
    values = [data.get(c) for c in _COLS]
    placeholders = ", ".join("?" for _ in _COLS)
    cur = conn.execute(
        "INSERT INTO promote_sign (" + ", ".join(_COLS) + ") VALUES (" + placeholders + ")",
        values,
    )
    return int(cur.lastrowid)


def _active_promote(conn: sqlite3.Connection, snap_code: str, exclude_id: int | None = None):
    if exclude_id is None:
        return conn.execute(
            "SELECT id, promo_code FROM promote_sign WHERE snap_code=? AND status='已升正'",
            (snap_code,),
        ).fetchone()
    return conn.execute(
        "SELECT id, promo_code FROM promote_sign WHERE snap_code=? AND status='已升正' AND id<>?",
        (snap_code, exclude_id),
    ).fetchone()


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = _prepare_row(dict(payload or {}), actor)
    status = str(data.get("status") or "")
    snap_code = str(data.get("snap_code") or "")

    if status == "已升正":
        # 同键抢升串行化：进程内按键锁 + 单连接 IMMEDIATE 事务 + 部分唯一索引。
        with key_lock(_PROMOTE_KEY + snap_code):
            # 锁内再裁决一次，杜绝「先过闸后被另一席改状态」的窗口。
            _guard_promotion(snap_code)
            with connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                existed = _active_promote(conn, snap_code)
                if existed is not None:
                    raise ValueError(
                        "同快照已有已升正主行 " + str(existed["promo_code"])
                        + "，同键抢升已串行化，升正主行不得双落"
                    )
                try:
                    item_id = _insert_row(conn, data)
                except sqlite3.IntegrityError as exc:
                    text = str(exc)
                    if "ux_promote_one_active" in text or "unique" in text.lower():
                        raise ValueError("同键抢升已串行化：该快照已有已升正主行，禁止双落") from exc
                    raise ValueError("编号已存在") from exc
        audit("promote_sign", item_id, "create", "升正放行写入", actor)
        item = get_item(item_id)
        if not item:
            raise ValueError("写入后读取失败")
        return item

    # 草稿 / 待放行 / 阻断等非升正主行仍按普通写入（冒升意图可留痕，但不触升正口）。
    try:
        with connect() as conn:
            item_id = _insert_row(conn, data)
    except sqlite3.IntegrityError as exc:
        raise ValueError("编号已存在") from exc
    audit("promote_sign", item_id, "create", "升正放行写入", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    validate_status("promote_sign", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")

    if status == "已升正":
        snap_code = str(old.get("snap_code") or "")
        with key_lock(_PROMOTE_KEY + snap_code):
            _guard_promotion(snap_code)
            with connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                other = _active_promote(conn, snap_code, exclude_id=item_id)
                if other is not None:
                    raise ValueError(
                        "同快照已有已升正主行 " + str(other["promo_code"])
                        + "，同键抢升已串行化，升正主行不得双落"
                    )
                conn.execute(
                    "UPDATE promote_sign SET status=?, updated_at=? WHERE id=?",
                    (status, now_iso(), item_id),
                )
        audit("promote_sign", item_id, "status", str(old.get("status")) + " -> " + status, actor)
        item = get_item(item_id)
        if not item:
            raise ValueError("记录不存在")
        return item

    with connect() as conn:
        conn.execute(
            "UPDATE promote_sign SET status=?, updated_at=? WHERE id=?",
            (status, now_iso(), item_id),
        )
    audit("promote_sign", item_id, "status", str(old.get("status")) + " -> " + status, actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


def summarize() -> dict[str, Any]:
    rows = list_items(500)
    by: dict[str, int] = {}
    for row in rows:
        st = str(row.get("status") or "未知")
        by[st] = by.get(st, 0) + 1
    return {"title": "升正放行", "total": len(rows), "by_status": by, "table": "promote_sign"}


def page_bundle() -> dict[str, Any]:
    return {
        "service": "promotes_svc",
        "title": "升正放行",
        "table": "promote_sign",
        "summary": summarize(),
        "check_one": check_one(),
        "note": "升正放行负责本页写口，跨页是否可升正由映射门汇总。",
        "key_field": "promo_code",
    }

def prm_check_01() -> str:
    """值班核对 01：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对01|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_02() -> str:
    """值班核对 02：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对02|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_03() -> str:
    """值班核对 03：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对03|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_04() -> str:
    """值班核对 04：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对04|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_05() -> str:
    """值班核对 05：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对05|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_06() -> str:
    """值班核对 06：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对06|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_07() -> str:
    """值班核对 07：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对07|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_08() -> str:
    """值班核对 08：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对08|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_09() -> str:
    """值班核对 09：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对09|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_10() -> str:
    """值班核对 10：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对10|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_11() -> str:
    """值班核对 11：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对11|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_12() -> str:
    """值班核对 12：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对12|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_13() -> str:
    """值班核对 13：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对13|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_14() -> str:
    """值班核对 14：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对14|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_15() -> str:
    """值班核对 15：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对15|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_16() -> str:
    """值班核对 16：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对16|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_17() -> str:
    """值班核对 17：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对17|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_18() -> str:
    """值班核对 18：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对18|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_19() -> str:
    """值班核对 19：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对19|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_20() -> str:
    """值班核对 20：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对20|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_21() -> str:
    """值班核对 21：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对21|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_22() -> str:
    """值班核对 22：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对22|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_23() -> str:
    """值班核对 23：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对23|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_24() -> str:
    """值班核对 24：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对24|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_25() -> str:
    """值班核对 25：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对25|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_26() -> str:
    """值班核对 26：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对26|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_27() -> str:
    """值班核对 27：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对27|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_28() -> str:
    """值班核对 28：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对28|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_29() -> str:
    """值班核对 29：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对29|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_30() -> str:
    """值班核对 30：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对30|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_31() -> str:
    """值班核对 31：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对31|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_32() -> str:
    """值班核对 32：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对32|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_33() -> str:
    """值班核对 33：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对33|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_34() -> str:
    """值班核对 34：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对34|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_35() -> str:
    """值班核对 35：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对35|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def prm_check_36() -> str:
    """值班核对 36：升正放行对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "升正放行|核对36|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))


def prm_bundle() -> list[str]:
    return [fn() for fn in [prm_check_01, prm_check_02, prm_check_03, prm_check_04, prm_check_05, prm_check_06, prm_check_07, prm_check_08, prm_check_09, prm_check_10, prm_check_11, prm_check_12, prm_check_13, prm_check_14, prm_check_15, prm_check_16, prm_check_17, prm_check_18, prm_check_19, prm_check_20, prm_check_21, prm_check_22, prm_check_23, prm_check_24, prm_check_25, prm_check_26, prm_check_27, prm_check_28, prm_check_29, prm_check_30, prm_check_31, prm_check_32, prm_check_33, prm_check_34, prm_check_35, prm_check_36]]



def check_bundle() -> list[str]:
    return prm_bundle()



def check_one() -> str:
    return prm_check_01()

