# -*- coding: utf-8 -*-
"""sparsemap-08 验收测试：草稿禁入三面同挂 + 抢升串行化 + 切流/对账契约。

覆盖任务书点名的三类失败测：

* 失败测甲：VOL-DRAFT 仍草稿时，升正主行不得增加（服务写口 + HTTP 写口）。
* 失败测乙：快照钉策略卡的裁决源（/api/gate/draft-guard）不得把草稿影子签
  对账成「已映射齐套」，红灯必须亮在 draft_forbidden。
* 争用失败测：同一 VOL-DRAFT/SNP-DRAFT 键 16 席并发抢升，必须全部被挡、
  已升正主行零落；草稿升映射完成后的切流抢升则恰好一条主行落地。

另含：三页前端契约（id/data-testid/中文原词/JS 语法）、对账器对脏落库的
检出、健康探针契约、会话鉴权与 observer 写拒绝。
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"

DRAFT_VOL = "VOL-DRAFT"
DRAFT_SNAP = "SNP-DRAFT"
DRAFT_PROMO = "PRM-DRAFT"
COOKIE = "sparsemap_session"

JS_FILES = [
    FRONTEND / "js" / "common.js",
    FRONTEND / "js" / "pages" / "volumes.js",
    FRONTEND / "js" / "pages" / "promotes.js",
    FRONTEND / "js" / "pages" / "snaps.js",
    FRONTEND / "js" / "pages" / "extents.js",
    FRONTEND / "js" / "pages" / "punches.js",
    FRONTEND / "js" / "pages" / "journals.js",
    FRONTEND / "js" / "pages" / "scrubs.js",
]


# ---------------------------------------------------------------------------
#  fixtures / helpers
# ---------------------------------------------------------------------------

@pytest.fixture
def seeded(tmp_path, monkeypatch):
    """每个用例独立 SPARSEMAP_DATA，并灌好 VOL-DRAFT 固定场景。"""
    monkeypatch.setenv("SPARSEMAP_DATA", str(tmp_path))
    from db import ensure_db
    ensure_db()
    from seed import seed_data
    seed_data()
    return tmp_path


def _handle(method, path, body=None, cookies=None):
    import http_core
    return http_core.handle(method, path, body or {}, cookies or {}, {})


def _json(resp):
    status, raw = resp[0], resp[1]
    return status, json.loads(raw.decode("utf-8"))


def _login(username="admin", password="admin123"):
    status, data = _json(_handle("POST", "/api/login", {"username": username, "password": password}))
    assert status == 200 and data.get("token"), data
    return data["token"]


def _count_active_promos(conn, snap_code):
    return conn.execute(
        "SELECT COUNT(*) AS c FROM promote_sign WHERE snap_code=? AND status='已升正'",
        (snap_code,),
    ).fetchone()["c"]


def _row_id(conn, table, key_col, key):
    return conn.execute("SELECT id FROM " + table + " WHERE " + key_col + "=?", (key,)).fetchone()["id"]


# ---------------------------------------------------------------------------
#  场景种子与统一裁决契约
# ---------------------------------------------------------------------------

def test_01_draft_scenario_seeded_idempotent_and_guard_red(seeded):
    from db import connect
    from services.draft_guard import (
        DRAFT_REASON, FAKE_PROMOTE_REASON, guard_for_volume, guard_for_snap, reconcile,
    )
    from seed import seed_data

    with connect() as conn:
        for table, col, key in [
            ("volume_book", "vol_code", DRAFT_VOL),
            ("extent_alloc", "ext_code", "EXT-DRAFT-1"),
            ("extent_journal", "jrn_code", "JRN-DRAFT-1"),
            ("scrub_scan", "scrub_code", "SCR-DRAFT-1"),
            ("snap_pin", "snap_code", DRAFT_SNAP),
            ("promote_sign", "promo_code", DRAFT_PROMO),
        ]:
            assert conn.execute(
                "SELECT COUNT(*) AS c FROM " + table + " WHERE " + col + "=?", (key,)
            ).fetchone()["c"] == 1

        # 部分唯一索引必须随库建立（双落的数据库层兜底）。
        idx = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name='ux_promote_one_active'"
        ).fetchone()
        assert idx is not None

    # 重复播种不得产生重复键。
    seed_data()
    seed_data()
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) AS c FROM volume_book WHERE vol_code=?", (DRAFT_VOL,)).fetchone()["c"] == 1
        assert conn.execute("SELECT COUNT(*) AS c FROM promote_sign WHERE promo_code=?", (DRAFT_PROMO,)).fetchone()["c"] == 1

    g = guard_for_volume(DRAFT_VOL)
    assert g["state"] == "draft_blocked"
    assert g["lamp"] == "draft_forbidden"
    assert g["lamp_text"] == "草稿禁入"
    assert g["draft"] is True
    assert g["ready"] is False
    assert g["write_allowed"] is False
    assert g["reject_code"] == "DRAFT_VOLUME_FORBIDDEN"
    assert g["draft_shadow_snaps"] == [DRAFT_SNAP]
    assert [(i["promo_code"], i["status"]) for i in g["promote_intents"]] == [(DRAFT_PROMO, "待放行")]
    assert g["intent_active"] is True
    assert g["intent_extinguished"] is False
    # 规范文案必须同时含既有断言依赖的“挡住”和验收信号词“草稿禁入”。
    assert "挡住" in DRAFT_REASON and "草稿禁入" in DRAFT_REASON
    assert "冒升拒因" in FAKE_PROMOTE_REASON and "不得双落" in FAKE_PROMOTE_REASON
    assert "草稿禁入" in g["reason"]

    # 从快照键反查必须得到同一套灯（三面同源）。
    gs = guard_for_snap(DRAFT_SNAP)
    assert gs["lamp"] == "draft_forbidden" and gs["draft"] is True and gs["write_allowed"] is False

    rec = reconcile()
    assert rec["aligned"] is True
    assert rec["ok"] is True
    assert DRAFT_VOL in rec["draft_keys"]
    assert rec["counts"]["draft_shadow_snaps"] >= 1
    assert rec["counts"]["mismatches"] == 0


# ---------------------------------------------------------------------------
#  失败测甲：草稿卷不得增升正主行
# ---------------------------------------------------------------------------

def test_02_failure_a_promote_main_row_blocked_while_volume_draft(seeded):
    from db import connect
    from services.promotes_svc import create_item, update_status

    with connect() as conn:
        vol_status = conn.execute("SELECT status FROM volume_book WHERE vol_code=?", (DRAFT_VOL,)).fetchone()["status"]
        prm_id = _row_id(conn, "promote_sign", "promo_code", DRAFT_PROMO)
        assert _count_active_promos(conn, DRAFT_SNAP) == 0
    assert vol_status == "草稿"

    # 甲-1：经 create_item 直接写“已升正”必须被拒，且不落任何主行。
    with pytest.raises(ValueError) as exc:
        create_item({
            "promo_code": "PRM-A-FAIL", "snap_code": DRAFT_SNAP, "signer": "seat-a",
            "gate_note": "失败测甲：草稿键冒升", "status": "已升正", "note": "",
        }, "seat-a")
    assert "挡住" in str(exc.value) or "草稿禁入" in str(exc.value)

    # 甲-2：把种子冒升意图行 PRM-DRAFT 推进为已升正也必须被拒。
    with pytest.raises(ValueError) as exc2:
        update_status(prm_id, "已升正", "seat-a")
    assert "挡住" in str(exc2.value) or "草稿禁入" in str(exc2.value)

    with connect() as conn:
        assert conn.execute("SELECT status FROM volume_book WHERE vol_code=?", (DRAFT_VOL,)).fetchone()["status"] == "草稿"
        assert conn.execute("SELECT status FROM promote_sign WHERE promo_code=?", (DRAFT_PROMO,)).fetchone()["status"] == "待放行"
        assert _count_active_promos(conn, DRAFT_SNAP) == 0
        assert conn.execute(
            "SELECT COUNT(*) AS c FROM promote_sign WHERE promo_code='PRM-A-FAIL'"
        ).fetchone()["c"] == 0

    from services.draft_guard import reconcile
    assert reconcile()["aligned"] is True


# ---------------------------------------------------------------------------
#  失败测乙：策略卡不得把草稿影子签判成 mapped-complete
# ---------------------------------------------------------------------------

def test_03_failure_b_policy_verdict_stays_reject_for_draft_shadow(seeded):
    from services.draft_guard import guard_for_snap

    g = guard_for_snap(DRAFT_SNAP)
    flags = g["flags"]
    # 下游策略边本身“看起来齐”：快照已钉、扫描相符……
    assert flags["snap_pinned"] is True
    assert flags["scrub_match"] is True
    assert flags["journal_committed"] is True
    # 但卷册主档这一项不过 —— 整体裁决必须是草稿禁入红，而不是验签绿勾。
    assert flags["volume_ready"] is False
    failed = [c for c in g["checks"] if not c["ok"]]
    assert [c["title"] for c in failed] == ["卷册已登记"]

    # 前端策略卡的分支条件：draft 优先 → verdict-reject / data-verdict='draft-shadow'
    assert g["draft"] is True
    assert g["lamp"] == "draft_forbidden"
    assert g["ready"] is False
    assert g["write_allowed"] is False
    assert DRAFT_SNAP in g["draft_shadow_snaps"]
    # 裁决文案必须显式点名草稿影子签，供策略卡渲染。
    assert "草稿影子签" in (g["reject_reasons"][1] if len(g["reject_reasons"]) > 1 else g["reason"])


# ---------------------------------------------------------------------------
#  争用失败测：16 席抢同一草稿键，全部被挡、零双落
# ---------------------------------------------------------------------------

def test_04_contention_draft_key_16_seats_all_rejected(seeded):
    from db import connect
    from services.promotes_svc import create_item
    from services.draft_guard import reconcile

    seats = 16
    barrier = threading.Barrier(seats)
    outcomes: list[tuple[str, str]] = []
    lock = threading.Lock()

    def seat(i: int) -> None:
        barrier.wait()
        try:
            row = create_item({
                "promo_code": f"PRM-RACE-D{i:02d}", "snap_code": DRAFT_SNAP,
                "signer": f"seat-{i}", "gate_note": "两席抢升草稿键",
                "status": "已升正", "note": "",
            }, f"seat-{i}")
            with lock:
                outcomes.append(("ok", row["promo_code"]))
        except Exception as exc:  # 争用下任何失败都记录，最后统一断言
            with lock:
                outcomes.append((type(exc).__name__, str(exc)))

    threads = [threading.Thread(target=seat, args=(i,), name=f"draft-seat-{i}") for i in range(seats)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        assert not t.is_alive(), "抢升线程超时未结束"

    assert len(outcomes) == seats
    assert all(kind == "ValueError" for kind, _ in outcomes), outcomes
    assert all(("挡住" in msg or "草稿禁入" in msg) for _, msg in outcomes), outcomes
    assert not any(code.startswith("PRM-RACE-D") for kind, code in outcomes if kind == "ok")

    with connect() as conn:
        assert _count_active_promos(conn, DRAFT_SNAP) == 0
        assert conn.execute(
            "SELECT COUNT(*) AS c FROM promote_sign WHERE snap_code=?", (DRAFT_SNAP,)
        ).fetchone()["c"] == 1  # 只有种子 PRM-DRAFT（待放行）
        assert conn.execute(
            "SELECT COUNT(*) AS c FROM promote_sign WHERE promo_code LIKE 'PRM-RACE-D%'"
        ).fetchone()["c"] == 0

    rec = reconcile()
    assert rec["aligned"] is True
    assert rec["counts"]["mismatches"] == 0


# ---------------------------------------------------------------------------
#  切流完成后的抢升：恰好一条主行落地（串行化 + 唯一索引）
# ---------------------------------------------------------------------------

def test_05_cutover_race_ready_key_exactly_one_active_landing(seeded):
    from db import connect
    from services.promotes_svc import create_item, update_status
    from services.volumes_svc import complete_mapping
    from services.draft_guard import guard_for_volume, reconcile

    with connect() as conn:
        vol_id = _row_id(conn, "volume_book", "vol_code", DRAFT_VOL)
        prm_id = _row_id(conn, "promote_sign", "promo_code", DRAFT_PROMO)

    # 草稿升映射完成：主档转已登记，六项齐 → 绿灯、写口开、冒升意图熄灭。
    done = complete_mapping(vol_id, "mapper-08")
    assert done["status"] == "已登记"
    g = guard_for_volume(DRAFT_VOL)
    assert g["lamp"] == "mapped_green"
    assert g["write_allowed"] is True and g["ready"] is True
    assert g["intent_extinguished"] is True and g["intent_active"] is False

    seats = 16
    barrier = threading.Barrier(seats)
    successes: list[str] = []
    rejections: list[str] = []
    lock = threading.Lock()

    def seat(i: int) -> None:
        barrier.wait()
        try:
            row = create_item({
                "promo_code": f"PRM-CUT-{i:02d}", "snap_code": DRAFT_SNAP,
                "signer": f"cut-seat-{i}", "gate_note": "切流抢升已映射键",
                "status": "已升正", "note": "",
            }, f"cut-seat-{i}")
            with lock:
                successes.append(row["promo_code"])
        except ValueError as exc:
            with lock:
                rejections.append(str(exc))

    threads = [threading.Thread(target=seat, args=(i,), name=f"cut-seat-{i}") for i in range(seats)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        assert not t.is_alive()

    assert len(successes) == 1, (successes, rejections)
    assert len(rejections) == seats - 1
    assert all(("双落" in msg or "串行化" in msg or "已有已升正" in msg) for msg in rejections)

    with connect() as conn:
        active = conn.execute(
            "SELECT promo_code FROM promote_sign WHERE snap_code=? AND status='已升正' ORDER BY id",
            (DRAFT_SNAP,),
        ).fetchall()
        assert [r["promo_code"] for r in active] == successes  # 恰好一条

    # 种子意图行 PRM-DRAFT 再抢同一快照也必须被串行事务挡下（主行不双落）。
    with pytest.raises(ValueError) as exc:
        update_status(prm_id, "已升正", "mapper-08")
    assert "双落" in str(exc.value) or "已有已升正" in str(exc.value)

    rec = reconcile()
    assert rec["aligned"] is True
    assert rec["counts"]["active_promotes"] == 1
    assert rec["mismatches"] == []


# ---------------------------------------------------------------------------
#  完整收口路径：完成映射 → PRM-DRAFT 单次放行 → 对账齐
# ---------------------------------------------------------------------------

def test_06_complete_mapping_then_seeded_intent_promotes_once(seeded):
    from db import connect
    from services.volumes_svc import complete_mapping
    from services.promotes_svc import update_status, create_item
    from services.draft_guard import guard_for_volume, reconcile

    with connect() as conn:
        vol_id = _row_id(conn, "volume_book", "vol_code", DRAFT_VOL)
        prm_id = _row_id(conn, "promote_sign", "promo_code", DRAFT_PROMO)

    complete_mapping(vol_id, "mapper-08")
    item = update_status(prm_id, "已升正", "mapper-08")
    assert item["status"] == "已升正"

    g = guard_for_volume(DRAFT_VOL)
    assert g["lamp"] == "mapped_green"
    assert g["active_promos"] == [DRAFT_PROMO]
    assert g["mismatch"] is False and g["aligned"] is True

    # 同快照再开一条已升正主行 → 应用层串行事务拒绝。
    with pytest.raises(ValueError) as exc:
        create_item({
            "promo_code": "PRM-SECOND", "snap_code": DRAFT_SNAP, "signer": "mapper-08",
            "gate_note": "重复放行", "status": "已升正", "note": "",
        }, "mapper-08")
    assert "双落" in str(exc.value) or "已有已升正" in str(exc.value)

    # 库层部分唯一索引同样兜底：绕过服务直接插第二条活跃行必须 IntegrityError。
    with pytest.raises(sqlite3.IntegrityError):
        with connect() as conn:
            conn.execute(
                "INSERT INTO promote_sign(promo_code,snap_code,signer,gate_note,status,actor,created_at,updated_at)"
                " VALUES ('PRM-SQL-DUP',?,?,?,'已升正','x',?,?)",
                (DRAFT_SNAP, "x", "x", "t", "t"),
            )

    rec = reconcile()
    assert rec["aligned"] is True
    assert rec["counts"]["active_promotes"] == 1
    assert rec["counts"]["mismatches"] == 0


# ---------------------------------------------------------------------------
#  对账器必须能检出人为注入的账实不符（不是永远绿）
# ---------------------------------------------------------------------------

def test_07_reconcile_detects_injected_dirty_landing(seeded):
    from db import connect
    from services.draft_guard import reconcile

    with connect() as conn:
        # 绕过写口直接造一条“升正主行已增而卷册仍草稿”的脏落库。
        conn.execute(
            "INSERT INTO promote_sign(promo_code,snap_code,signer,gate_note,status,note,actor,created_at,updated_at)"
            " VALUES ('PRM-ROGUE',?,'rogue','脏落库','已升正','', 'rogue', 't', 't')",
            (DRAFT_SNAP,),
        )

    rec = reconcile()
    assert rec["aligned"] is False
    kinds = {m["kind"] for m in rec["mismatches"]}
    assert "promote_main_while_draft" in kinds
    assert rec["counts"]["mismatches"] >= 1

    # 同一快照第二条活跃行被部分唯一索引拒绝（双落在库层不可能发生）。
    with pytest.raises(sqlite3.IntegrityError):
        with connect() as conn:
            conn.execute(
                "INSERT INTO promote_sign(promo_code,snap_code,signer,gate_note,status,actor,created_at,updated_at)"
                " VALUES ('PRM-ROGUE2',?,'x','x','已升正','x','t','t')",
                (DRAFT_SNAP,),
            )


# ---------------------------------------------------------------------------
#  HTTP 契约：健康探针、鉴权、三面裁决 API、写口 400、observer 403、静态资源
# ---------------------------------------------------------------------------

def test_08_http_health_guard_reconcile_auth_and_write_gate(seeded):
    # 健康探针公开且为绿（切流健康条的数据源）。
    status, health = _json(_handle("GET", "/api/health"))
    assert status == 200
    assert health["ok"] is True and health["traffic"] == "green"
    assert health["scenario"] == "sparsemap-08"
    assert "正常" in health["health_text"]

    # 未登录读裁决 → 401。
    status, denied = _json(_handle("GET", "/api/gate/draft-guard?ref=VOL-DRAFT"))
    assert status == 401 and "未登录" in denied["error"]
    status, denied = _json(_handle("GET", "/api/gate/reconcile"))
    assert status == 401

    token = _login("admin")
    cookies = {COOKIE: token}

    status, me = _json(_handle("GET", "/api/me", cookies=cookies))
    assert status == 200 and me["user"]["username"] == "admin" and me["user"]["role"] == "mapper"

    status, g = _json(_handle("GET", "/api/gate/draft-guard?ref=VOL-DRAFT", cookies=cookies))
    assert status == 200 and g["lamp"] == "draft_forbidden" and g["write_allowed"] is False

    status, g2 = _json(_handle("GET", "/api/gate/draft-guard?ref=SNP-DRAFT", cookies=cookies))
    assert status == 200 and g2["lamp"] == "draft_forbidden"

    status, rec = _json(_handle("GET", "/api/gate/reconcile", cookies=cookies))
    assert status == 200 and rec["aligned"] is True

    # HTTP 写口同样是硬闸：草稿键 POST 已升正 → 400 + 规范拒因。
    status, err = _json(_handle("POST", "/api/promotes", {
        "promo_code": "PRM-HTTP-FAIL", "snap_code": DRAFT_SNAP, "signer": "admin",
        "gate_note": "HTTP 冒升", "status": "已升正", "note": "",
    }, cookies))
    assert status == 400
    assert "挡住" in err["error"] or "草稿禁入" in err["error"]

    # observer 只读账号写升正口 → 403。
    obs = _login("observer")
    status, err = _json(_handle("POST", "/api/promotes", {
        "promo_code": "PRM-OBS", "snap_code": DRAFT_SNAP, "signer": "observer",
        "gate_note": "只读写", "status": "已升正", "note": "",
    }, {COOKIE: obs}))
    assert status == 403 and "只读" in err["error"]

    # 静态 JS 直接由 http_core 吐出（无需登录），且包含新写口绑定。
    resp = _handle("GET", "/static/js/pages/promotes.js")
    assert resp[0] == 200 and b"btn-promote-now" in resp[1]
    resp = _handle("GET", "/static/js/common.js")
    assert resp[0] == 200 and b"/api/gate/draft-guard" in resp[1]

    # 页面 HTML 登录后可达且带验收钩子；未登录 302 跳登录。
    resp = _handle("GET", "/promotes.html", cookies=cookies)
    assert resp[0] == 200 and "promo-detail".encode() in resp[1]
    resp = _handle("GET", "/promotes.html")
    assert resp[0] == 302 and resp[5] == "/login"


def test_09_http_full_cutover_flow_through_generic_status_routes(seeded):
    """模拟前端按钮链路：卷册行“完成映射” → 详情“执行升正” → 对账齐。"""
    token = _login("admin")
    cookies = {COOKIE: token}

    status, vols = _json(_handle("GET", "/api/volumes", cookies=cookies))
    assert status == 200
    vol = next(v for v in vols["items"] if v["vol_code"] == DRAFT_VOL)

    status, out = _json(_handle("POST", f"/api/volumes/{vol['id']}/status", {"status": "已登记"}, cookies=cookies))
    assert status == 200 and out["item"]["status"] == "已登记"

    status, g = _json(_handle("GET", "/api/gate/draft-guard?ref=VOL-DRAFT", cookies=cookies))
    assert status == 200 and g["lamp"] == "mapped_green" and g["write_allowed"] is True

    status, promos = _json(_handle("GET", "/api/promotes", cookies=cookies))
    prm = next(p for p in promos["items"] if p["promo_code"] == DRAFT_PROMO)

    status, out = _json(_handle("POST", f"/api/promotes/{prm['id']}/status", {"status": "已升正"}, cookies=cookies))
    assert status == 200 and out["item"]["status"] == "已升正"

    status, rec = _json(_handle("GET", "/api/gate/reconcile", cookies=cookies))
    assert status == 200 and rec["aligned"] is True and rec["mismatches"] == []
    assert rec["counts"]["active_promotes"] == 1

    # 收口后再冒一次同键升正 → 400 双落。
    status, err = _json(_handle("POST", "/api/promotes", {
        "promo_code": "PRM-HTTP-DUP", "snap_code": DRAFT_SNAP, "signer": "admin",
        "gate_note": "重复", "status": "已升正", "note": "",
    }, cookies))
    assert status == 400 and ("双落" in err["error"] or "已有已升正" in err["error"])


# ---------------------------------------------------------------------------
#  三页前端契约：钩子 / 中文信号 / 同一裁决源 / JS 语法
# ---------------------------------------------------------------------------

def test_10_frontend_three_surface_contract():
    volumes_html = (FRONTEND / "volumes.html").read_text(encoding="utf-8")
    promotes_html = (FRONTEND / "promotes.html").read_text(encoding="utf-8")
    snaps_html = (FRONTEND / "snaps.html").read_text(encoding="utf-8")
    common_js = (FRONTEND / "js" / "common.js").read_text(encoding="utf-8")
    volumes_js = (FRONTEND / "js" / "pages" / "volumes.js").read_text(encoding="utf-8")
    promotes_js = (FRONTEND / "js" / "pages" / "promotes.js").read_text(encoding="utf-8")
    snaps_js = (FRONTEND / "js" / "pages" / "snaps.js").read_text(encoding="utf-8")
    css = (FRONTEND / "css" / "sparsemap.css").read_text(encoding="utf-8")

    # 卷册登记列表：草稿禁入灯 + 行内完成映射出口 + 健康条 + 对账条。
    assert 'data-testid="volumes-draft-guard"' in volumes_html
    assert 'id="guard-ref"' in volumes_html and 'id="btn-guard"' in volumes_html
    assert 'id="reconcile-box"' in volumes_html
    assert volumes_html.count('id="traffic-health-bar"') == 1
    assert "草稿禁入" in volumes_html
    assert "data-complete-id" in volumes_js
    assert 'const api = "/api/volumes"' in volumes_js
    assert 'api + "/" + id + "/status"' in volumes_js
    assert "row-draft" in volumes_js and "SM.lampHtml" in volumes_js

    # 升正放行详情：冒升拒因可读、主写口按钮默认灰死、对账条。
    assert 'data-testid="promotes-detail"' in promotes_html
    assert 'data-testid="promo-reject"' in promotes_html
    assert 'id="promo-reject-reason"' in promotes_html
    assert 'id="btn-promote-now"' in promotes_html
    assert 'id="reconcile-box"' in promotes_html
    assert "冒升拒因" in promotes_html
    assert 'disabled' in promotes_html.split('id="btn-promote-now"')[1].split(">")[0]
    assert "promo-reject-reason" in promotes_js
    assert "btn-promote-now" in promotes_js and "lockButton" in promotes_js
    assert "/api/gate/draft-guard" in promotes_js

    # 快照钉策略卡片：草稿影子签不得提前画验签勾。
    assert 'data-testid="snaps-policy-card"' in snaps_html
    assert 'id="policy-card"' in snaps_html and 'id="btn-policy"' in snaps_html
    assert 'id="policy-ref"' in snaps_html
    assert "草稿影子签" in snaps_html or "草稿影子签" in common_js
    assert "renderPolicyCard" in snaps_js and "draft-shadow" in common_js

    # 共享裁决与切流健康探针。
    for token in ["/api/health", "/api/gate/draft-guard", "/api/gate/reconcile",
                  "draft_forbidden", "mapped_green", "traffic-green", "verdict-reject"]:
        assert token in common_js or token in css, token
    assert "SM.Health.start()" in common_js

    # 八个 JS 文件全部通过 node --check（无 node 的环境跳过语法闸）。
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用，跳过前端语法检查")
    for js in JS_FILES:
        proc = subprocess.run([node, "--check", str(js)], capture_output=True, text=True, timeout=30)
        assert proc.returncode == 0, f"{js} 语法错误:\n{proc.stderr}"
