(function () {
  const api = "/api/promotes";
  const title = "升正放行";
  let rowsCache = [];
  let guardCtrl = null;
  let role = "mapper";

  function debounce(fn, ms) {
    let t = null;
    return function () {
      const args = arguments;
      clearTimeout(t);
      t = setTimeout(() => fn.apply(null, args), ms);
    };
  }

  async function refresh() {
    const rows = await SM.get(api);
    rowsCache = rows.items || [];
    renderPromoteTable(document.getElementById("data-table"), rowsCache);
    const sum = await SM.get(api + "/summary");
    const bundle = await SM.get(api + "/bundle");
    const page = await SM.get(api + "/page");
    document.getElementById("summary-box").textContent = JSON.stringify({
      summary: sum,
      page: page,
      bundle_head: (bundle.lines || []).slice(0, 2)
    }, null, 2);
  }

  function renderPromoteTable(el, rows) {
    if (!el) return;
    if (!rows || !rows.length) { el.innerHTML = "<p class='muted'>暂无数据</p>"; return; }
    el.innerHTML = "<table><thead><tr>"
      + "<th>id</th><th>状态</th><th>放行编号</th><th>快照边</th><th>放行人</th><th>放行说明</th><th>操作</th>"
      + "</tr></thead><tbody>" + rows.map((r) => {
        const intent = String(r.status || "") === "待放行";
        return "<tr class='" + (intent ? "row-intent" : "") + "' data-promo='" + SM.escapeHtml(r.promo_code || "") + "'>"
          + "<td>" + r.id + "</td><td>" + SM.cell("status", r.status) + "</td>"
          + "<td><strong>" + SM.escapeHtml(r.promo_code || "") + "</strong></td>"
          + "<td><code>" + SM.escapeHtml(r.snap_code || "") + "</code></td>"
          + "<td>" + SM.escapeHtml(r.signer || "") + "</td>"
          + "<td>" + SM.escapeHtml(r.gate_note || r.note || "") + "</td>"
          + "<td><button type='button' class='row-detail-btn' data-detail-snap='" + SM.escapeHtml(r.snap_code || "")
          + "' data-detail-ref='" + SM.escapeHtml(r.snap_code || "") + "'>查看详情</button></td>"
          + "</tr>";
      }).join("") + "</tbody></table>";

    el.querySelectorAll("[data-detail-snap]").forEach((btn) => {
      btn.onclick = () => {
        const ref = btn.getAttribute("data-detail-ref") || btn.getAttribute("data-detail-snap");
        const input = document.getElementById("detail-ref");
        input.value = ref;
        if (guardCtrl) guardCtrl.refresh().catch((e) => SM.flash(e, true));
        document.getElementById("promo-detail-card").scrollIntoView({ behavior: "smooth", block: "start" });
      };
    });
  }

  function renderDetail(g) {
    const lampEl = document.getElementById("detail-lamp");
    const rejectBox = document.getElementById("detail-reject");
    const reasonEl = document.getElementById("promo-reject-reason");
    const bannerEl = document.getElementById("detail-banner");
    const checksEl = document.getElementById("detail-checks");
    const goBtn = document.getElementById("btn-promote-now");
    const stateEl = document.getElementById("detail-write-state");
    if (!g) return;

    lampEl.innerHTML = SM.lampHtml(g);
    SM.DraftGuard.renderBanner(bannerEl, g);
    SM.DraftGuard.renderChecks(checksEl, g);

    // 冒升拒因：优先展示后端裁决的规范拒因（含“冒升拒因”与“草稿禁入”原词）。
    if (g.draft) {
      const fake = String(g.fake_promote_reason || "").replace(/^冒升拒因：/, "");
      reasonEl.textContent = fake + " " + (g.reason || "");
      rejectBox.classList.remove("is-clear");
      rejectBox.dataset.verdict = "draft-reject";
    } else if (g.write_allowed) {
      reasonEl.textContent = "草稿禁入已解除且六项闸门齐套，冒升意图熄灭；升正写口可用，同键抢升仍由键锁 + 立即事务 + 唯一索引串行化。";
      rejectBox.classList.add("is-clear");
      rejectBox.dataset.verdict = "clear-go";
    } else {
      reasonEl.textContent = g.reason || "链路未齐，升正写口保持灰死。";
      rejectBox.classList.remove("is-clear");
      rejectBox.dataset.verdict = "chain-blocked";
    }

    const active = g.active_promos || [];
    const alreadyLanded = active.length > 0;
    const canWrite = !!g.write_allowed && role === "mapper" && !alreadyLanded;
    if (alreadyLanded) {
      goBtn.textContent = "升正主行已落：" + active.map((a) => a.promo_code || a.snap_code).join("、");
      SM.DraftGuard.lockButton(goBtn, true, "同快照已有已升正主行（唯一索引保证不双落）：" + goBtn.textContent);
      stateEl.textContent = "升正边已有在放主行，账实已对齐；重复放行被后端串行事务拒绝。";
      stateEl.className = "muted";
    } else if (role !== "mapper") {
      goBtn.textContent = "执行升正放行（已升正）";
      SM.DraftGuard.lockButton(goBtn, true, "只读账号（observer）无升正写权限");
      stateEl.textContent = "当前为只读账号，升正写口禁用。";
      stateEl.className = "muted";
    } else if (!g.write_allowed) {
      goBtn.textContent = "执行升正放行（已升正）";
      SM.DraftGuard.lockButton(goBtn, true, g.reason || "草稿禁入：写口已灰死");
      stateEl.textContent = "写口灰死：" + (g.reject_code || g.lamp || "NOT_READY") + " —— " + (g.reason || "");
      stateEl.className = "muted write-dead-text";
    } else {
      goBtn.textContent = "执行升正放行（已升正）";
      SM.DraftGuard.lockButton(goBtn, false);
      stateEl.textContent = "写口可用：点击后以后端串行事务落升正主行（同键只落一条已升正）。";
      stateEl.className = "muted write-go-text";
    }
  }

  async function promoteNow() {
    const g = guardCtrl ? guardCtrl.g : null;
    const goBtn = document.getElementById("btn-promote-now");
    if (!g || !g.write_allowed) {
      SM.flash((g && g.reason) || "草稿禁入：升正写口灰死，禁止触碰", true);
      return;
    }
    if (role !== "mapper") { SM.flash("只读账号无升正写权限", true); return; }
    if ((g.active_promos || []).length) { SM.flash("同快照已有已升正主行，不得双落", true); return; }

    const snap = g.snap_code || "";
    const target = rowsCache.find((r) => r.snap_code === snap && String(r.status) !== "已升正")
      || rowsCache.find((r) => r.snap_code === snap) || null;
    goBtn.disabled = true;
    try {
      if (target) {
        await SM.post(api + "/" + target.id + "/status", { status: "已升正" });
        SM.flash("升正主行已落：" + (target.promo_code || target.id) + " → 已升正（串行事务，无双落）", false);
      } else {
        const code = "PRM-GO-" + Date.now();
        await SM.post(api, {
          promo_code: code, snap_code: snap, signer: (window.__smUser && window.__smUser.username) || "值班员",
          gate_note: "三面绿灯后由升正详情页放行", status: "已升正", note: "promotes.js 详情页执行"
        });
        SM.flash("升正主行已落：" + code + " → 已升正", false);
      }
      await refresh();
      await guardCtrl.refresh();
      SM.Reconcile && SM.Reconcile.render(document.getElementById("reconcile-box"));
    } catch (ex) {
      // 后端裁决拒因（草稿冒升 / 抢升双落）原样亮给映射员。
      SM.flash(ex, true);
      if (guardCtrl) await guardCtrl.refresh();
    } finally {
      const cur = guardCtrl ? guardCtrl.g : null;
      renderDetail(cur);
    }
  }

  // 写入表单：只有选择「已升正」且快照键未过闸时才灰死提交；草稿/待放行意图行仍可登记留痕。
  function bindFormGuard() {
    const form = document.getElementById("action-form");
    const snapInput = form.querySelector("[name=snap_code]");
    const statusSel = form.querySelector("[name=status]");
    let token = 0;
    const sync = debounce(async () => {
      if (role !== "mapper") { SM.DraftGuard.lockFormSubmit(form, true, "只读账号无写入权限"); return; }
      if (statusSel.value !== "已升正") { SM.DraftGuard.lockFormSubmit(form, false); return; }
      const snap = (snapInput.value || "").trim();
      if (!snap) { SM.DraftGuard.lockFormSubmit(form, false); return; }
      const my = ++token;
      try {
        const g = await SM.get("/api/gate/draft-guard?ref=" + encodeURIComponent(snap));
        if (my !== token) return;
        SM.DraftGuard.lockFormSubmit(form, !g.write_allowed, g.reason);
      } catch (e) { /* 轮询/网络失败时不擅自解锁 */ }
    }, 250);
    snapInput.addEventListener("input", sync);
    statusSel.addEventListener("change", sync);
  }

  function bind() {
    SM.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((e) => SM.flash(e, true));
    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        if (String(body.status || "") === "已升正") {
          const g = await SM.get("/api/gate/draft-guard?ref=" + encodeURIComponent(String(body.snap_code || "")));
          if (!g.write_allowed) { SM.flash(g.reason || "草稿禁入：已升正写口被挡住", true); return; }
        }
        await SM.post(api, body);
        SM.flash(title + "已写入", false);
        e.target.reset();
        await refresh();
      } catch (ex) { SM.flash(ex, true); }
    };
    document.getElementById("btn-cross").onclick = async () => {
      try {
        const ref = document.getElementById("cross-ref").value.trim();
        const out = await SM.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
        document.getElementById("cross-out").textContent = JSON.stringify(out, null, 2);
        SM.renderReadiness(document.getElementById("readiness-box"), out.readiness);
      } catch (ex) { SM.flash(ex, true); }
    };

    const refInput = document.getElementById("detail-ref");
    guardCtrl = SM.DraftGuard.watch({
      ref: () => (refInput.value || "VOL-DRAFT").trim(),
      every: 4000,
      render: renderDetail
    });
    guardCtrl.start();
    document.getElementById("btn-detail").onclick = () => guardCtrl.refresh().catch((e) => SM.flash(e, true));
    refInput.addEventListener("change", () => guardCtrl.refresh());
    document.getElementById("btn-promote-now").onclick = () => promoteNow();
    SM.Reconcile.start(document.getElementById("reconcile-box"));
    bindFormGuard();
  }

  function start() {
    bind();
    setTimeout(async () => {
      try {
        await SM.boot(title);
        try { const me = await SM.get("/api/me"); role = (me.user && me.user.role) || "mapper"; window.__smUser = me.user || null; } catch (e) {}
        await refresh();
        if (guardCtrl) await guardCtrl.refresh();
      } catch (e) { SM.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
