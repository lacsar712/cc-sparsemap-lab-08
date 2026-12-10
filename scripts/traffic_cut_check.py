#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sparsemap-08 在线切流压测 / 热修窗口探针（仅用标准库）。

双闸之一「切流闸」的执行器：

1. 持续混合读流量：/api/health、三面裁决 /api/gate/draft-guard、
   /api/gate/reconcile 以及各工序列表，逐请求统计状态码与延迟。
2. 周期性对同一草稿键（默认 SNP-DRAFT / VOL-DRAFT）发起并发抢升 burst：
   草稿未清前所有「已升正」写必须被后端以 400 + 草稿禁入拒因挡回 ——
   这些拒绝是**预期结果**，不计失败；任何 2xx/5xx/网络错误/非拒因 400
   都计为「切流失败」。
3. 收尾对账：/api/gate/reconcile 必须 aligned=true、mismatches=0，
   且压测编号的冒升行一条都不得落库。

退出码：0 = 切流零失败且对账齐；1 = 切流红或对账不齐。

用法：
  python3 scripts/traffic_cut_check.py --base http://127.0.0.1:15107 \
      --duration 60 --workers 8 --burst-concurrency 12
  python3 scripts/traffic_cut_check.py --duration 0   # 单轮冒烟
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

DEFAULT_BASE = "http://127.0.0.1:15107"
DRAFT_SNAP = "SNP-DRAFT"
DRAFT_VOL = "VOL-DRAFT"

READ_PATHS = [
    "/api/health",
    "/api/me",
    "/api/gate/draft-guard?ref=" + DRAFT_VOL,
    "/api/gate/draft-guard?ref=" + DRAFT_SNAP,
    "/api/gate/reconcile",
    "/api/volumes",
    "/api/volumes/summary",
    "/api/snaps",
    "/api/promotes",
    "/api/extents",
    "/api/punches",
    "/api/journals",
    "/api/scrubs",
]


class Report:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.read_ok = 0
        self.read_total = 0
        self.read_status = {}
        self.latencies_ms: list[float] = []
        self.bursts = 0
        self.draft_rejected = 0
        self.draft_accepted = 0
        self.failures: list[str] = []
        self.stress_codes: set[str] = set()
        self.started = time.time()

    def add_read(self, status: int, ms: float) -> None:
        with self.lock:
            self.read_total += 1
            self.read_status[str(status)] = self.read_status.get(str(status), 0) + 1
            if 200 <= status < 300:
                self.read_ok += 1
                self.latencies_ms.append(ms)

    def add_failure(self, msg: str) -> None:
        with self.lock:
            if len(self.failures) < 50:
                self.failures.append(msg)

    def add_burst_result(self, rejected: int, accepted: int, codes: set[str]) -> None:
        with self.lock:
            self.bursts += 1
            self.draft_rejected += rejected
            self.draft_accepted += accepted
            self.stress_codes |= codes


def now_ts() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%H:%M:%S")


def http_request(base: str, method: str, path: str, token: str = "", body: dict | None = None, timeout: float = 10.0):
    """返回 (status, json_or_none, raw_text, elapsed_ms, error)。"""
    url = base.rstrip("/") + path
    data = None
    headers = {"Accept": "application/json"}
    if token:
        headers["X-Sparsemap-Token"] = token
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            status = resp.status
        err = None
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace") if hasattr(exc, "read") else ""
        status = exc.code
        err = None  # HTTP 错误状态是正常返回，由调用方按状态码裁决
    except Exception as exc:  # 连接拒绝 / 超时 / DNS 等
        return 0, None, "", (time.perf_counter() - t0) * 1000.0, f"{type(exc).__name__}: {exc}"
    ms = (time.perf_counter() - t0) * 1000.0
    try:
        parsed = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        parsed = None
    return status, parsed, raw, ms, err


def login(base: str, user: str, password: str) -> str:
    status, data, raw, _, err = http_request(base, "POST", "/api/login", body={"username": user, "password": password})
    if err or status != 200 or not data or not data.get("token"):
        raise SystemExit(f"[{now_ts()}] 登录失败 status={status} err={err} raw={raw[:200]}")
    print(f"[{now_ts()}] 登录成功：{user}（token {data['token'][:8]}…）")
    return data["token"]


def read_worker(base: str, token: str, deadline: float, rep: Report, stop: threading.Event, wid: int,
                expected_lamp: str = "draft_forbidden") -> None:
    i = 0
    while time.time() < deadline and not stop.is_set():
        path = READ_PATHS[(wid + i) % len(READ_PATHS)]
        i += 1
        status, data, raw, ms, err = http_request(base, "GET", path, token=token)
        if err:
            rep.add_failure(f"READ {path} 网络错误：{err}")
        elif status == 401:
            rep.add_failure(f"READ {path} 401 会话失效（热修后会话应 DB 持久化）")
        elif status >= 500:
            rep.add_failure(f"READ {path} 服务端 {status}：{raw[:160]}")
        elif not (200 <= status < 300):
            rep.add_failure(f"READ {path} 意外状态 {status}：{raw[:160]}")
        elif "draft-guard?" in path:
            if not data or data.get("lamp") != expected_lamp:
                rep.add_failure(f"READ {path} 灯态漂移：期望 {expected_lamp}，实际 {str(data and data.get('lamp'))[:80]}")
        elif path == "/api/health":
            if not data or not data.get("ok") or data.get("traffic") != "green":
                rep.add_failure(f"READ /api/health 非绿：{str(data)[:160]}")
        elif path == "/api/gate/reconcile":
            if not data or not data.get("aligned"):
                rep.add_failure(f"READ /api/gate/reconcile 不对齐：{str(data)[:160]}")
        rep.add_read(status, ms)
        # 轻微节拍，避免无意义打满；压测强度由 workers 决定。
        time.sleep(0.05)


def draft_burst(base: str, token: str, seq: int, concurrency: int, rep: Report) -> None:
    """同一草稿键并发抢升：预期全部 400 且拒因含草稿禁入/挡住。"""
    codes = [f"PRM-STRESS-{int(time.time())%100000}-{seq}-{i:02d}" for i in range(concurrency)]
    results: list[tuple[int, str, str]] = []

    def one(code: str):
        body = {
            "promo_code": code, "snap_code": DRAFT_SNAP, "signer": "stress-seat",
            "gate_note": "切流压测草稿键抢升", "status": "已升正", "note": "traffic_cut_check",
        }
        status, _data, raw, _ms, err = http_request(base, "POST", "/api/promotes", token=token, body=body)
        return code, status, raw, err

    results = []
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(pool.map(one, codes))

    rejected = accepted = 0
    for code, status, raw, err in results:
        if err:
            accepted += 1
            rep.add_failure(f"BURST {code} 请求异常：{err}")
        elif status == 400 and ("草稿禁入" in raw or "挡住" in raw or "双落" in raw):
            rejected += 1
        else:
            accepted += 1
            rep.add_failure(
                f"BURST {code} 草稿抢升未被预期拒绝：status={status} raw={raw[:200]}"
            )
    rep.add_burst_result(rejected, accepted, set(codes))
    print(f"[{now_ts()}] burst#{seq:03d} 并发={concurrency} 预期拒回={rejected} 异常放行={accepted}")


def burst_driver(base: str, token: str, deadline: float, rep: Report, stop: threading.Event,
                 interval: float, concurrency: int) -> None:
    seq = 0
    while time.time() < deadline and not stop.is_set():
        seq += 1
        try:
            draft_burst(base, token, seq, concurrency, rep)
        except Exception as exc:  # burst 自身异常不能静默
            rep.add_failure(f"BURST driver 异常：{type(exc).__name__}: {exc}")
        # 等到下一个周期或截止。
        wake = time.time() + interval
        while time.time() < wake and time.time() < deadline and not stop.is_set():
            time.sleep(0.2)


def final_reconcile(base: str, token: str) -> tuple[bool, str]:
    status, data, raw, _, err = http_request(base, "GET", "/api/gate/reconcile", token=token)
    if err or status != 200 or not data:
        return False, f"对账接口不可用 status={status} err={err} raw={raw[:200]}"
    if not data.get("aligned") or data.get("mismatches"):
        return False, "对账不齐：" + json.dumps(data.get("mismatches"), ensure_ascii=False)[:400]
    counts = data.get("counts") or {}
    # 压测编号行不得落为已升正（草稿键写口硬闸）。
    status, promos, raw, _, err = http_request(base, "GET", "/api/promotes", token=token)
    if status != 200 or not isinstance(promos, dict):
        return False, f"升正列表不可用 status={status} raw={raw[:200]}"
    leaked = [p.get("promo_code") for p in promos.get("items", [])
              if str(p.get("promo_code") or "").startswith("PRM-STRESS-")
              and str(p.get("status") or "") == "已升正"]
    if leaked:
        return False, f"压测冒升行泄漏为已升正：{leaked[:5]}"
    return True, (f"aligned=True counts={json.dumps(counts, ensure_ascii=False)} "
                  f"summary={data.get('summary_zh','')}")


def main() -> int:
    ap = argparse.ArgumentParser(description="sparsemap-08 在线切流压测（零失败闸）")
    ap.add_argument("--base", default=os_environ_base())
    ap.add_argument("--duration", type=float, default=60.0, help="持续秒数；0 = 单轮冒烟")
    ap.add_argument("--workers", type=int, default=8, help="混合读并发线程数")
    ap.add_argument("--burst-concurrency", type=int, default=12, help="每轮草稿抢升并发席数")
    ap.add_argument("--burst-interval", type=float, default=5.0, help="burst 周期间隔秒")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="admin123")
    ap.add_argument("--expected-lamp", default="draft_forbidden",
                    help="混合读中 draft-guard 必须保持的灯态（草稿期 draft_forbidden；收口后 mapped_green）")
    return _run(ap.parse_args())


def os_environ_base() -> str:
    import os
    return os.environ.get("SM_BASE", DEFAULT_BASE)


def _run(args: argparse.Namespace) -> int:
    print("=" * 72)
    print(f"sparsemap-08 切流压测  base={args.base} duration={args.duration}s "
          f"readers={args.workers} burst={args.burst_concurrency}")
    print("=" * 72)
    token = login(args.base, args.user, args.password)
    rep = Report()

    if args.duration <= 0:
        deadline = time.time() + 1
        stop = threading.Event()
        readers = [threading.Thread(target=read_worker,
                                    args=(args.base, token, deadline, rep, stop, i, args.expected_lamp), daemon=True)
                   for i in range(max(1, args.workers))]
        for t in readers:
            t.start()
        time.sleep(1.0)
        stop.set()
        for t in readers:
            t.join(timeout=5)
        draft_burst(args.base, token, 1, args.burst_concurrency, rep)
    else:
        deadline = time.time() + args.duration
        stop = threading.Event()
        readers = [threading.Thread(target=read_worker,
                                    args=(args.base, token, deadline, rep, stop, i, args.expected_lamp), daemon=True)
                   for i in range(args.workers)]
        for t in readers:
            t.start()
        burst_t = threading.Thread(
            target=burst_driver,
            args=(args.base, token, deadline, rep, stop, args.burst_interval, args.burst_concurrency),
            daemon=True,
        )
        burst_t.start()
        for t in readers:
            t.join()
        stop.set()
        burst_t.join(timeout=args.burst_interval + 10)

    ok_recon, recon_msg = final_reconcile(args.base, token)
    elapsed = time.time() - rep.started
    lat = sorted(rep.latencies_ms)
    p95 = lat[int(len(lat) * 0.95) - 1] if lat else 0.0
    avg = statistics.mean(lat) if lat else 0.0

    print("-" * 72)
    print(f"[{now_ts()}] 耗时 {elapsed:.1f}s")
    print(f"读请求：total={rep.read_total} ok={rep.read_ok} status={rep.read_status} "
          f"avg={avg:.1f}ms p95={p95:.1f}ms")
    print(f"抢升 burst：轮次={rep.bursts} 预期拒回={rep.draft_rejected} 异常放行={rep.draft_accepted}")
    print(f"对账收尾：{'PASS' if ok_recon else 'FAIL'} —— {recon_msg}")
    if rep.failures:
        print(f"切流失败明细（最多展示 20 条，共记录 {len(rep.failures)} 条上限）：")
        for msg in rep.failures[:20]:
            print("  ✗ " + msg)

    traffic_red = bool(rep.failures) or rep.draft_accepted > 0 or not ok_recon
    print("-" * 72)
    if traffic_red:
        print("切流闸：RED（未过：存在零失败要求之外的异常）")
        return 1
    print("切流闸：GREEN —— 连续混合流量零失败，草稿抢升全部串行拒回，三页对账齐。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
