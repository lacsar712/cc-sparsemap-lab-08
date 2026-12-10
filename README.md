# cc-sparsemap-lab

稀疏映射台（系统与存储 · 稀疏区段与 LBA 映射）。

- 栈：FastAPI + Uvicorn，多页 HTML，左侧钢青导航轨，SQLite
- 登录：用户名 admin，密码 admin123
- 端口：15100
- 主链：卷册登记 → 区段分配 → 打洞回收 → 区段日志提交 → 校验扫描 → 快照钉 → 升正放行
- 扇区 512 字节，区段和打洞粒度都是 8 扇区

```powershell
cd claude-workspace/cc-sparsemap-lab
docker compose up -d --build
```

打开 http://127.0.0.1:15100/login

自检：

```powershell
python ../scripts/_baseline_thickness.py cc-sparsemap-lab
python ../scripts/_smoke_lab_access.py --dir .
```

---

## sparsemap-08 · 草稿禁入总闸与切流/热修双闸

场景固定键：`VOL-DRAFT`（卷册主档仍为「草稿」）挂着全齐的下游影子链
`EXT-DRAFT-1 / JRN-DRAFT-1 / SCR-DRAFT-1 / SNP-DRAFT`（草稿影子签，已钉住）
和冒升意图行 `PRM-DRAFT`（待放行）。该键在任何时候都不得被当作已映射触碰升正写口。

### 三面同挂、灯态互斥（同一键只亮一套灯）

- **卷册登记** `/volumes.html`：草稿行亮红色「草稿禁入」灯并带行内「完成映射」出口
  （`POST /api/volumes/{id}/status {"status":"已登记"}`）；卡片读 `/api/gate/draft-guard`。
- **升正放行** `/promotes.html`：详情卡共读同一裁决，展示「冒升拒因」，
  主写口按钮 `#btn-promote-now` 在 `write_allowed=false` 时灰死；收口后经
  `POST /api/promotes/{id}/status {"status":"已升正"}` 落唯一主行。
- **快照钉** `/snaps.html`：策略卡片对草稿影子签渲染 `data-verdict="draft-shadow"`
  红判，验签勾不点亮；映射完成且六项齐后才翻 `mapped-complete` 绿判。
- 七个页面顶部均有 `#traffic-health-bar`，由 `common.js` 每 5s 轮询 `/api/health`，
  正常显绿、异常显红。三张守卫卡内还有 `/api/gate/reconcile` 账实对账条。

唯一裁决口是 `backend/services/draft_guard.py`（`guard_for_volume / guard_for_snap /
guard_for_ref / reconcile / health`），升正写口、HTTP API、三个前端共用同一份结果。

### 抢升串行化（三层）

1. 进程内 `draft_guard.key_lock("promote:snap:<snap_code>")` 按键 `RLock`；
2. 锁内 `BEGIN IMMEDIATE` 查 `promote_sign` 是否已有 `status='已升正'` 主行再插入/更新；
3. SQLite 部分唯一索引 `ux_promote_one_active ON promote_sign(snap_code) WHERE status='已升正'`
   库层兜底（`db.ensure_db()` 建索引；历史脏库建索引失败不阻启动，由 reconcile 报不符）。

会话改为 DB 持久化（`app_session`，12h），热修/重启后旧 cookie 仍有效，登录态不丢。

### 新增 HTTP 契约（均返回 JSON）

- `GET /api/health`（公开）：`{ok, traffic:"green|red", scenario:"sparsemap-08", health_text}`，不健康 503。
- `GET /api/gate/draft-guard?ref=<卷册/快照/放行编号>`（登录）：灯态、拒因、六项 flags、
  草稿影子签、冒升意图、`write_allowed`、`intent_extinguished`。
- `GET /api/gate/reconcile`（登录）：卷册主档 × 策略边 × 升正边对账，
  `aligned/counts/mismatches/draft_keys`；检出 `promote_main_while_draft`、
  `promote_double_landing`、`promote_without_snap`。

### 验收与切流压测

```bash
# 功能 + 失败测甲/乙 + 16 席争用 + 切流抢升 + HTTP 契约 + 前端契约（15 项）
/tmp/smvenv/bin/python -m pytest tests/ -q          # 或任意装有 pytest 的 Python 3.11+

# 在线切流压测（纯标准库）：混合读零失败 + 周期并发草稿抢升（预期 400 拒回）+ 收尾对账
python scripts/traffic_cut_check.py --base http://127.0.0.1:15107 --duration 60 \
  --workers 8 --burst-concurrency 12
# 草稿升映射收口后的绿灯相位：
python scripts/traffic_cut_check.py --base http://127.0.0.1:15107 --duration 20 \
  --expected-lamp mapped_green
```

已执行的双闸证据（本机以 `/tmp/smvenv` uvicorn + 临时 `SPARSEMAP_DATA` 验证）：

- `pytest tests/ -q` → **15 passed**（含 `tests/test_draft_guard_08.py` 10 项）。
- 草稿相位 60s 切流：7708 次混合读全部 200；12 轮 × 12 席 = 144 次同键抢升全部
  以 400 草稿禁入/串行拒因挡回，零异常；`reconcile.aligned=true`、mismatches=0。
- 热修演练：SIGTERM 停服后用同一数据目录重启，重启前登录 cookie 调 `/api/me` 仍认证通过，
  VOL-DRAFT 场景与对账计数原样保留；重启后 15s 压测 1575 读全 200、40 次抢升全拒。
- 独立实例真实 HTTP 走通「完成映射 → 灯翻绿、冒升意图熄灭 → PRM-DRAFT 单次升正 →
  对账 active_promotes=1 → 重复升正 400 双落 → observer 403」全链路。

Docker 部署不变：`docker compose up -d --build` 后宿主端口 **15107** → 容器 15100，
数据在命名卷 `sparsemap_sqlite:/data`；前端目录只读挂载，改动即时生效，后端改动随镜像重建。
