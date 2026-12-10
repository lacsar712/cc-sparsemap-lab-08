# -*- coding: utf-8 -*-
from __future__ import annotations

from pathlib import Path

from auth import ensure_users
from db import connect, ensure_db, now_iso

FIXTURES = Path(__file__).resolve().parent / "fixtures"
LAYOUT_OK = """# 稀疏区段清单
VOL VOL-FIX 65536
EXT 0 4096
EXT 8192 1024
PUNCH 2048 512
"""
PUNCH_BAD = """# 打洞起点没有落在 8 扇区粒度上
VOL VOL-FIX 65536
EXT 0 4096
PUNCH 100 8
"""
OVERLAP_MAP = """# 第二条区段压进了第一条
VOL VOL-FIX 65536
EXT 0 4096
EXT 2048 2048
"""
OVERSIZE_MAP = """# 区段尾超出卷容量
VOL VOL-FIX 4096
EXT 0 8192
"""


def ensure_fixtures() -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    texts = {
        "layout_ok.map": LAYOUT_OK,
        "punch_misalign.map": PUNCH_BAD,
        "overlap.map": OVERLAP_MAP,
        "oversize.map": OVERSIZE_MAP,
    }
    for name, body in texts.items():
        path = FIXTURES / name
        if not path.is_file():
            path.write_text(body, encoding="utf-8")
    short = FIXTURES / "short_header.bin"
    if not short.is_file():
        short.write_bytes(b"SMAP\x00\x01")
    bad = FIXTURES / "bad_stamp.bin"
    if not bad.is_file():
        bad.write_bytes(b"XXXX" + b"\x00" * 24)
    good = FIXTURES / "good_smap.bin"
    if not good.is_file():
        from services.map_core import pack_bin_map
        packed = pack_bin_map(65536, [(1, 0, 4096), (1, 8192, 1024), (2, 2048, 512)])
        good.write_bytes(bytes.fromhex(packed["hex"]))


# --- sparsemap-08：VOL-DRAFT 草稿影子签场景 -----------------------------------
# 卷册主档仍是「草稿」，但下游区段 / 日志 / 扫描 / 快照钉 / 冒升放行签全部
# 看起来齐套。这正是三面假绿与双席抢升争用的固定键。
DRAFT_VOL = "VOL-DRAFT"
DRAFT_EXT = "EXT-DRAFT-1"
DRAFT_JRN = "JRN-DRAFT-1"
DRAFT_SCR = "SCR-DRAFT-1"
DRAFT_SNAP = "SNP-DRAFT"
DRAFT_PROMO = "PRM-DRAFT"


def _exists(conn, table: str, key_col: str, key: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM " + table + " WHERE " + key_col + "=?", (key,)
    ).fetchone() is not None


def ensure_draft_scenario(ts: str | None = None) -> None:
    """幂等补齐 VOL-DRAFT 草稿禁入场景。

    每次启动都跑：老版本种子库（没有 VOL-DRAFT）热修重启后也能看到该键；
    若验收脚本已自行写入同编号行，则逐键跳过，不与外部 setup 顶撞。
    """
    from services.map_core import pin_digest, scrub_checksum

    ts = ts or now_iso()
    crc_draft = scrub_checksum(0, 4096)
    digest_draft = pin_digest([{"start": 0, "length": 4096}])
    with connect() as conn:
        if not _exists(conn, "volume_book", "vol_code", DRAFT_VOL):
            conn.execute(
                "INSERT INTO volume_book(vol_code, label, sector_bytes, capacity_lba, status, note, actor, created_at, updated_at)"
                " VALUES (?,?,512,65536,'草稿','VOL-DRAFT 草稿禁入样例：下游影子签全齐，卷册主档仍草稿','seeder-08',?,?)",
                (DRAFT_VOL, "草稿映射卷", ts, ts),
            )
        if not _exists(conn, "extent_alloc", "ext_code", DRAFT_EXT):
            conn.execute(
                "INSERT INTO extent_alloc(ext_code, vol_code, start_lba, length_sec, status, note, actor, created_at, updated_at)"
                " VALUES (?,?,0,4096,'已分配','草稿卷挂靠边已占','seeder-08',?,?)",
                (DRAFT_EXT, DRAFT_VOL, ts, ts),
            )
        if not _exists(conn, "extent_journal", "jrn_code", DRAFT_JRN):
            conn.execute(
                "INSERT INTO extent_journal(jrn_code, vol_code, op_kind, payload_line, status, note, actor, created_at, updated_at)"
                " VALUES (?,?, 'alloc','alloc 0 4096','已提交','草稿卷日志影子签','seeder-08',?,?)",
                (DRAFT_JRN, DRAFT_VOL, ts, ts),
            )
        if not _exists(conn, "scrub_scan", "scrub_code", DRAFT_SCR):
            conn.execute(
                "INSERT INTO scrub_scan(scrub_code, ext_code, expect_crc, got_crc, status, note, actor, created_at, updated_at)"
                " VALUES (?,?,?,?, '校验通过','草稿卷扫描影子签','seeder-08',?,?)",
                (DRAFT_SCR, DRAFT_EXT, crc_draft, crc_draft, ts, ts),
            )
        if not _exists(conn, "snap_pin", "snap_code", DRAFT_SNAP):
            conn.execute(
                "INSERT INTO snap_pin(snap_code, vol_code, pin_lba, extent_count, status, note, actor, created_at, updated_at)"
                " VALUES (?,?,0,1,'已钉住','草稿影子签 钉印" + digest_draft + "','seeder-08',?,?)",
                (DRAFT_SNAP, DRAFT_VOL, ts, ts),
            )
        if not _exists(conn, "promote_sign", "promo_code", DRAFT_PROMO):
            conn.execute(
                "INSERT INTO promote_sign(promo_code, snap_code, signer, gate_note, status, note, actor, created_at, updated_at)"
                " VALUES (?,?,?,?,'待放行','VOL-DRAFT 双席抢升争用键；草稿未清前禁止升正','seeder-08',?,?)",
                (DRAFT_PROMO, DRAFT_SNAP, "值班员", "草稿键冒升，禁止放行", ts, ts),
            )


def seed_data() -> None:
    ensure_users()
    ensure_db()
    ensure_fixtures()
    from services.map_core import pin_digest, scrub_checksum

    with connect() as conn:
        n = conn.execute("SELECT COUNT(*) AS c FROM volume_book").fetchone()["c"]
        if n:
            # 老库：只做幂等场景补齐，不重复灌主链。
            pass
        else:
            ts = now_iso()
            crc_a1 = scrub_checksum(0, 4096)
            crc_a2 = scrub_checksum(8192, 2048)
            crc_c = scrub_checksum(100, 16)
            digest = pin_digest([{"start": 0, "length": 4096}, {"start": 8192, "length": 2048}])
            rows = [
                ("INSERT INTO volume_book(vol_code, label, sector_bytes, capacity_lba, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("VOL-A", "主数据卷", 512, 65536, "已登记", "主链样例", "seeder", ts, ts)),
                ("INSERT INTO volume_book(vol_code, label, sector_bytes, capacity_lba, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("VOL-B", "草稿卷", 512, 8192, "草稿", "尚未登记", "seeder", ts, ts)),
                ("INSERT INTO volume_book(vol_code, label, sector_bytes, capacity_lba, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("VOL-C", "异常卷", 512, 32768, "已登记", "含未对齐区段", "seeder", ts, ts)),
                ("INSERT INTO volume_book(vol_code, label, sector_bytes, capacity_lba, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("VOL-D", "阻断卷", 512, 16384, "阻断", "停在登记", "seeder", ts, ts)),
                ("INSERT INTO volume_book(vol_code, label, sector_bytes, capacity_lba, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("VOL-E", "大容量卷", 512, 131072, "已登记", "只有一段分配", "seeder", ts, ts)),
                ("INSERT INTO extent_alloc(ext_code, vol_code, start_lba, length_sec, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("EXT-A1", "VOL-A", 0, 4096, "已分配", "主卷前段", "seeder", ts, ts)),
                ("INSERT INTO extent_alloc(ext_code, vol_code, start_lba, length_sec, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("EXT-A2", "VOL-A", 8192, 2048, "已分配", "主卷后段", "seeder", ts, ts)),
                ("INSERT INTO extent_alloc(ext_code, vol_code, start_lba, length_sec, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("EXT-B1", "VOL-B", 0, 1024, "草稿", "草稿卷区段", "seeder", ts, ts)),
                ("INSERT INTO extent_alloc(ext_code, vol_code, start_lba, length_sec, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("EXT-C1", "VOL-C", 100, 16, "未对齐", "起点未按 8 扇区对齐", "seeder", ts, ts)),
                ("INSERT INTO extent_alloc(ext_code, vol_code, start_lba, length_sec, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("EXT-E1", "VOL-E", 0, 8192, "已分配", "大卷单段", "seeder", ts, ts)),
                ("INSERT INTO punch_hole(punch_code, ext_code, hole_lba, hole_len, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("PUN-A1", "EXT-A1", 1024, 512, "已打洞", "主卷中间回收", "seeder", ts, ts)),
                ("INSERT INTO punch_hole(punch_code, ext_code, hole_lba, hole_len, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("PUN-C1", "EXT-C1", 1004, 8, "未对齐", "起点未对齐", "seeder", ts, ts)),
                ("INSERT INTO extent_journal(jrn_code, vol_code, op_kind, payload_line, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("JRN-A1", "VOL-A", "alloc", "alloc 0 4096", "已提交", "主卷分配", "seeder", ts, ts)),
                ("INSERT INTO extent_journal(jrn_code, vol_code, op_kind, payload_line, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("JRN-A2", "VOL-A", "punch", "punch 1024 512", "已提交", "主卷打洞", "seeder", ts, ts)),
                ("INSERT INTO extent_journal(jrn_code, vol_code, op_kind, payload_line, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("JRN-B1", "VOL-B", "alloc", "alloc 0 1024", "草稿", "草稿卷未提交", "seeder", ts, ts)),
                ("INSERT INTO scrub_scan(scrub_code, ext_code, expect_crc, got_crc, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("SCR-A1", "EXT-A1", crc_a1, crc_a1, "校验通过", "主卷前段相符", "seeder", ts, ts)),
                ("INSERT INTO scrub_scan(scrub_code, ext_code, expect_crc, got_crc, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("SCR-A2", "EXT-A2", crc_a2, crc_a2, "校验通过", "主卷后段相符", "seeder", ts, ts)),
                ("INSERT INTO scrub_scan(scrub_code, ext_code, expect_crc, got_crc, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("SCR-C1", "EXT-C1", "deadbeef", crc_c, "校验不符", "异常卷期望对不上", "seeder", ts, ts)),
                ("INSERT INTO snap_pin(snap_code, vol_code, pin_lba, extent_count, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("SNP-A", "VOL-A", 0, 2, "已钉住", "钉印" + digest, "seeder", ts, ts)),
                ("INSERT INTO snap_pin(snap_code, vol_code, pin_lba, extent_count, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("SNP-C", "VOL-C", 100, 1, "草稿", "异常卷未钉住", "seeder", ts, ts)),
                ("INSERT INTO promote_sign(promo_code, snap_code, signer, gate_note, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("PRM-A", "SNP-A", "值班员", "主卷待放行", "待放行", "六项齐后可升正", "seeder", ts, ts)),
                ("INSERT INTO promote_sign(promo_code, snap_code, signer, gate_note, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("PRM-C", "SNP-C", "值班员", "异常卷阻断", "阻断", "区段未对齐", "seeder", ts, ts)),
            ]
            for sql, row in rows:
                conn.execute(sql, row)

    # 无论新库老库，VOL-DRAFT 草稿禁入场景必须在场且幂等。
    ensure_draft_scenario()
