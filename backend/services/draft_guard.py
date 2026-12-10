# -*- coding: utf-8 -*-
"""稀疏映射台 · 草稿禁入总闸与三面账实对账。

本模块是 ``VOL-DRAFT`` 类场景的唯一裁决口：

* 卷册主档（``volume_book``）状态为「草稿」时，该键就是 **草稿禁入** 态；
  即使下游区段 / 日志 / 扫描 / 快照（草稿影子签）看起来全齐，也不得当作
  已映射去触碰升正写口。
* 卷册主档转为正式状态（已登记 / 已升正）且映射门六项全过，才翻成
  **可推进绿灯**；同一键任一时刻只亮一套灯。
* ``reconcile()`` 把卷册主档边、快照策略边、升正边放在一起对账，
  任何「升正主行已增而卷册仍草稿」或「同快照双落」都记为账实不符。

写口串行化用进程内按键锁 + SQLite ``BEGIN IMMEDIATE`` + 部分唯一索引
（见 ``db.SCHEMA`` 的 ``ux_promote_one_active``）三层保证。
"""
from __future__ import annotations

import threading
from typing import Any

from db import connect, now_iso

# --- 稳定文案（后端写口报错、三面 UI、隐藏验收都依赖这些词） -----------------
DRAFT_STATUS = "草稿"
FORMAL_VOLUME_STATUSES = ("已登记", "已升正")
BLOCKED_VOLUME_STATUSES = ("阻断",)

LAMP_DRAFT = "draft_forbidden"      # 草稿禁入灯（红）
LAMP_GO = "mapped_green"            # 可推进绿灯
LAMP_CHAIN = "chain_blocked"        # 主档正式但链路未齐（红/黄）
LAMP_BLOCKED = "volume_blocked"     # 卷册阻断（红）
LAMP_MISSING = "missing"            # 键不存在（灰）

LAMP_TEXT = {
    LAMP_DRAFT: "草稿禁入",
    LAMP_GO: "可推进绿灯",
    LAMP_CHAIN: "链路未齐",
    LAMP_BLOCKED: "卷册阻断",
    LAMP_MISSING: "未找到卷册",
}

REJECT_CODE_DRAFT = "DRAFT_VOLUME_FORBIDDEN"
REJECT_CODE_CHAIN = "CHAIN_NOT_READY"
REJECT_CODE_BLOCKED = "VOLUME_BLOCKED"
REJECT_CODE_MISSING = "VOLUME_NOT_FOUND"

DRAFT_REASON = (
    "升正被挡住：草稿禁入，卷册主档仍是草稿，草稿影子签不得当作已映射；"
    "请先在卷册登记完成草稿升映射（状态转为已登记），再走升正放行。"
)
FAKE_PROMOTE_REASON = (
    "冒升拒因：草稿卷签禁止当作已映射触碰升正写口，"
    "同键抢升已串行化，升正主行不得双落。"
)

# --- 按键串行锁（同一进程内双席抢升的第一道闸） -----------------------------
_KEY_LOCKS: dict[str, threading.RLock] = {}
_KEY_LOCKS_GUARD = threading.Lock()


def key_lock(key: str) -> threading.RLock:
    """返回某个业务键（如 ``promote:snap:SNP-DRAFT``）的可重入锁。"""
    name = str(key or "")
    with _KEY_LOCKS_GUARD:
        lock = _KEY_LOCKS.get(name)
        if lock is None:
            lock = threading.RLock()
            _KEY_LOCKS[name] = lock
        return lock


def _rows(table: str) -> list[dict[str, Any]]:
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM " + table).fetchall()]


def get_volume(vol_code: str) -> dict[str, Any] | None:
    code = str(vol_code or "")
    with connect() as conn:
        row = conn.execute("SELECT * FROM volume_book WHERE vol_code=?", (code,)).fetchone()
    return dict(row) if row else None


def get_snap(snap_code: str) -> dict[str, Any] | None:
    code = str(snap_code or "")
    with connect() as conn:
        row = conn.execute("SELECT * FROM snap_pin WHERE snap_code=?", (code,)).fetchone()
    return dict(row) if row else None


def _related_edges(vol_code: str) -> dict[str, Any]:
    """收集某卷键上的策略边（快照）与升正边（放行签）。"""
    snaps = [s for s in _rows("snap_pin") if str(s.get("vol_code") or "") == str(vol_code or "")]
    snap_codes = {str(s.get("snap_code") or "") for s in snaps}
    promos = [p for p in _rows("promote_sign") if str(p.get("snap_code") or "") in snap_codes]
    return {"snaps": snaps, "promos": promos, "snap_codes": snap_codes}


def guard_for_volume(vol_code: str, *, snap_code: str = "") -> dict[str, Any]:
    """计算一个卷册键的现行灯态与共读拒因。

    返回字典同时被 API（``/api/gate/draft-guard``）、三个前端卡片和
    升正写口共用，保证三面读的是同一份裁决。
    """
    code = str(vol_code or "")
    vol = get_volume(code)
    base: dict[str, Any] = {
        "ok": True,
        "ref": code,
        "kind": "volume",
        "key": code,
        "vol_code": code,
        "snap_code": str(snap_code or ""),
        "server_time": now_iso(),
    }
    if vol is None:
        base.update({
            "state": "missing", "lamp": LAMP_MISSING, "lamp_text": LAMP_TEXT[LAMP_MISSING],
            "draft": False, "ready": False, "write_allowed": False,
            "reject_code": REJECT_CODE_MISSING,
            "reason": "卷册不存在：" + code,
            "reject_reasons": ["卷册不存在：" + code],
            "checks": [], "flags": {"found": False},
            "draft_shadow_snaps": [], "promote_intents": [],
            "intent_active": False, "intent_extinguished": True,
            "aligned": True,
        })
        return base

    status = str(vol.get("status") or "")
    edges = _related_edges(code)
    shadow_snaps = [
        str(s.get("snap_code") or "")
        for s in edges["snaps"]
        if status == DRAFT_STATUS and str(s.get("status") or "") == "已钉住"
    ]
    intents = [
        {
            "promo_code": str(p.get("promo_code") or ""),
            "snap_code": str(p.get("snap_code") or ""),
            "status": str(p.get("status") or ""),
            "signer": str(p.get("signer") or ""),
        }
        for p in edges["promos"]
        if str(p.get("status") or "") in ("草稿", "待放行")
    ]
    active_promos = [
        str(p.get("promo_code") or "")
        for p in edges["promos"]
        if str(p.get("status") or "") == "已升正"
    ]

    # 复用映射门六项裁决，保证与升正写口、跨页联读完全同源。
    from services.map_core import promote_gate
    from services.map_gate import flags_for_volume

    flags = flags_for_volume(code)
    gate = promote_gate(flags)
    checks = gate.get("checks") or []
    failing = [c for c in checks if not c.get("ok")]
    reasons = [str(c.get("detail") or c.get("title") or "") for c in failing if c.get("detail")]

    chosen_snap = str(snap_code or "")
    if not chosen_snap:
        pinned = next((s for s in edges["snaps"] if str(s.get("status") or "") == "已钉住"), None)
        chosen_snap = str((pinned or (edges["snaps"][0] if edges["snaps"] else {}) or {}).get("snap_code") or "")
    chosen_promo = next(
        (p for p in edges["promos"] if str(p.get("snap_code") or "") == chosen_snap),
        None,
    )

    draft = status == DRAFT_STATUS
    if draft:
        state, lamp, code_rej = "draft_blocked", LAMP_DRAFT, REJECT_CODE_DRAFT
        primary = DRAFT_REASON
        reject_reasons = [DRAFT_REASON]
        if shadow_snaps:
            reject_reasons.append(
                "草稿影子签 " + "、".join(shadow_snaps)
                + " 已钉住但卷册主档仍草稿，策略边不得对账为已映射齐套"
            )
        reject_reasons.extend("映射门未过：" + r for r in reasons)
        write_allowed = False
        ready = False
        intent_active = bool(intents) or bool(shadow_snaps)
        intent_extinguished = False
    elif status in BLOCKED_VOLUME_STATUSES:
        state, lamp, code_rej = "volume_blocked", LAMP_BLOCKED, REJECT_CODE_BLOCKED
        primary = "升正被挡住：卷册 " + code + " 当前状态为「" + status + "」，禁止进入升正链。"
        reject_reasons = [primary] + ["映射门未过：" + r for r in reasons]
        write_allowed = False
        ready = bool(gate.get("ready"))
        intent_active = bool(intents)
        intent_extinguished = not intents
    elif gate.get("ready"):
        state, lamp, code_rej = "mapped_ready", LAMP_GO, ""
        primary = "草稿已清且六项齐套：" + code + " 亮可推进绿灯，可以触碰升正写口。"
        reject_reasons = []
        write_allowed = True
        ready = True
        intent_active = False
        # 草稿升映射完成后，旧的冒升意图随之熄灭（灯灭，历史行保留对账）。
        intent_extinguished = True
    else:
        state, lamp, code_rej = "chain_blocked", LAMP_CHAIN, REJECT_CODE_CHAIN
        primary = "升正被挡住：卷册已登记，但映射链尚有未齐项。"
        reject_reasons = [primary] + ["映射门未过：" + r for r in reasons]
        write_allowed = False
        ready = False
        intent_active = bool(intents)
        intent_extinguished = False

    # 账实对齐：本键下若已落「已升正」主行而卷册不是正式态，就是硬不符。
    mismatch = bool(active_promos) and status not in FORMAL_VOLUME_STATUSES
    return {
        **base,
        "snap_code": chosen_snap,
        "promo_code": str((chosen_promo or {}).get("promo_code") or ""),
        "volume_status": status,
        "draft": draft,
        "state": state,
        "lamp": lamp,
        "lamp_text": LAMP_TEXT[lamp],
        "ready": ready,
        "write_allowed": write_allowed,
        "reject_code": code_rej,
        "reason": primary,
        "fake_promote_reason": FAKE_PROMOTE_REASON if draft else "",
        "reject_reasons": reject_reasons,
        "checks": checks,
        "flags": {
            "found": flags.get("found", True),
            "volume_ready": flags.get("volume_ready"),
            "extents_clean": flags.get("extents_clean"),
            "punches_aligned": flags.get("punches_aligned"),
            "journal_committed": flags.get("journal_committed"),
            "scrub_match": flags.get("scrub_match"),
            "snap_pinned": flags.get("snap_pinned"),
            "volume_status": status,
            "draft": draft,
        },
        "draft_shadow_snaps": shadow_snaps,
        "promote_intents": intents,
        "active_promos": active_promos,
        "intent_active": intent_active,
        "intent_extinguished": intent_extinguished,
        "aligned": not mismatch,
        "mismatch": mismatch,
    }


def guard_for_snap(snap_code: str) -> dict[str, Any]:
    """从快照键反查卷册键的灯态。"""
    snap = get_snap(snap_code)
    if snap is None:
        from services.map_core import promote_gate, flags_from_rows

        flags = flags_from_rows(None, [], [], [], [], [])
        flags["found"] = False
        gate = promote_gate(flags)
        return {
            "ok": True, "ref": str(snap_code or ""), "kind": "snap",
            "key": str(snap_code or ""), "snap_code": str(snap_code or ""),
            "vol_code": "", "volume_status": "", "draft": False,
            "state": "missing", "lamp": LAMP_MISSING, "lamp_text": LAMP_TEXT[LAMP_MISSING],
            "ready": False, "write_allowed": False,
            "reject_code": REJECT_CODE_MISSING, "reason": "快照不存在：" + str(snap_code or ""),
            "reject_reasons": ["快照不存在：" + str(snap_code or "")],
            "checks": gate.get("checks") or [], "flags": {"found": False},
            "draft_shadow_snaps": [], "promote_intents": [],
            "intent_active": False, "intent_extinguished": True,
            "aligned": True, "mismatch": False, "server_time": now_iso(),
        }
    guard = guard_for_volume(str(snap.get("vol_code") or ""), snap_code=str(snap_code or ""))
    guard["kind"] = "snap"
    guard["ref"] = str(snap_code or "")
    return guard


def guard_for_ref(ref: str) -> dict[str, Any]:
    """联读入口：ref 可以是卷册号、快照号或放行编号。"""
    text = str(ref or "").strip()
    if not text:
        text = "VOL-DRAFT"
    if get_volume(text) is not None:
        return guard_for_volume(text)
    if get_snap(text) is not None:
        return guard_for_snap(text)
    with connect() as conn:
        promo = conn.execute(
            "SELECT snap_code FROM promote_sign WHERE promo_code=?", (text,)
        ).fetchone()
    if promo is not None:
        return guard_for_snap(str(promo["snap_code"]))
    # 兜底：按卷册键处理（返回 missing 裁决）
    return guard_for_volume(text)


def reconcile() -> dict[str, Any]:
    """三面对账：卷册主档边 × 快照策略边 × 升正边。

    返回 ``aligned`` 表示账实相符——所有已落库的升正主行都挂在正式卷上，
    且同一快照没有双落；草稿影子签被显式标记为拦截风险而不是正式齐套。
    """
    vols = _rows("volume_book")
    snaps = _rows("snap_pin")
    promos = _rows("promote_sign")

    snap_by_code = {str(s.get("snap_code") or ""): s for s in snaps}
    keys: list[dict[str, Any]] = []
    mismatches: list[dict[str, Any]] = []
    draft_keys: list[str] = []
    shadow_total = 0
    active_total = 0

    for vol in vols:
        code = str(vol.get("vol_code") or "")
        guard = guard_for_volume(code)
        keys.append({
            "vol_code": code,
            "volume_status": str(vol.get("status") or ""),
            "lamp": guard["lamp"],
            "lamp_text": guard["lamp_text"],
            "state": guard["state"],
            "ready": guard["ready"],
            "write_allowed": guard["write_allowed"],
            "draft_shadow_snaps": guard["draft_shadow_snaps"],
            "active_promos": guard["active_promos"],
            "aligned": guard["aligned"],
        })
        if guard["draft"]:
            draft_keys.append(code)
        shadow_total += len(guard["draft_shadow_snaps"])
        active_total += len(guard["active_promos"])
        if guard.get("mismatch"):
            mismatches.append({
                "kind": "promote_main_while_draft",
                "vol_code": code,
                "promo_codes": guard["active_promos"],
                "detail": "升正主行已增而卷册仍草稿，册边与升正边账实对不齐",
            })

    # 同一快照的已升正主行双落检查（部分唯一索引的应用层镜像）。
    active_by_snap: dict[str, list[str]] = {}
    for p in promos:
        if str(p.get("status") or "") == "已升正":
            sc = str(p.get("snap_code") or "")
            active_by_snap.setdefault(sc, []).append(str(p.get("promo_code") or ""))
            snap = snap_by_code.get(sc)
            if snap is None:
                mismatches.append({
                    "kind": "promote_without_snap",
                    "promo_code": str(p.get("promo_code") or ""),
                    "snap_code": sc,
                    "detail": "升正边挂不到策略边快照",
                })
            else:
                vol = next((v for v in vols if str(v.get("vol_code") or "") == str(snap.get("vol_code") or "")), None)
                if vol is not None and str(vol.get("status") or "") == DRAFT_STATUS:
                    mismatches.append({
                        "kind": "promote_main_while_draft",
                        "vol_code": str(snap.get("vol_code") or ""),
                        "snap_code": sc,
                        "promo_code": str(p.get("promo_code") or ""),
                        "detail": "升正主行已增而卷册仍草稿",
                    })
    for sc, codes in active_by_snap.items():
        if len(codes) > 1:
            mismatches.append({
                "kind": "promote_double_landing",
                "snap_code": sc,
                "promo_codes": codes,
                "detail": "同一快照抢升双落，升正主行不唯一",
            })

    aligned = not mismatches
    if aligned and draft_keys:
        summary = "三页对账齐：" + str(len(draft_keys)) + " 个草稿键（" + "、".join(draft_keys) \
            + "）挂草稿禁入，草稿影子签 " + str(shadow_total) + " 条未计正式映射；升正主行 " \
            + str(active_total) + " 条均挂正式卷。"
    elif aligned:
        summary = "三页对账齐：卷册主档、快照策略边、升正边账实一致。"
    else:
        summary = "对账不齐：发现 " + str(len(mismatches)) + " 处账实不符，禁止收工。"

    return {
        "ok": aligned,
        "aligned": aligned,
        "summary_zh": summary,
        "server_time": now_iso(),
        "counts": {
            "volumes": len(vols),
            "draft_volumes": len(draft_keys),
            "snaps": len(snaps),
            "draft_shadow_snaps": shadow_total,
            "promotes": len(promos),
            "active_promotes": active_total,
            "mismatches": len(mismatches),
            "draft_keys": draft_keys,
        },
        "draft_keys": draft_keys,
        "keys": keys,
        "mismatches": mismatches,
    }


def health() -> dict[str, Any]:
    """切流健康条与在线压测共用的健康探针；DB 不通时返回 unhealthy。"""
    db_ok = False
    try:
        with connect() as conn:
            conn.execute("SELECT 1").fetchone()
        db_ok = True
    except Exception:
        db_ok = False
    return {
        "ok": db_ok,
        "status": "ok" if db_ok else "degraded",
        "service": "cc-sparsemap-lab",
        "scenario": "sparsemap-08",
        "traffic": "green" if db_ok else "red",
        "health_text": "切流健康：正常" if db_ok else "切流健康：数据库异常",
        "server_time": now_iso(),
    }
