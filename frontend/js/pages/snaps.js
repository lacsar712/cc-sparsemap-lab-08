(function () {
  const api = "/api/snaps";
  const title = "快照钉";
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
    renderSnapTable(document.getElementById("data-table"), rows.items || []);
    const sum = await SM.get(api + "/summary");
    const bundle = await SM.get(api + "/bundle");
    const page = await SM.get(api + "/page");
    document.getElementById("summary-box").textContent = JSON.stringify({
      summary: sum,
      page: page,
      bundle_head: (bundle.lines || []).slice(0, 2)
    }, null, 2);
  }

  function renderSnapTable(el, rows) {
    if (!el) return;
    if (!rows || !rows.length) { el.innerHTML = "<p class='muted'>暂无数据</p>"; return; }
    el.innerHTML = "<table><thead><tr>"
      + "<th>id</th><th>状态</th><th>快照编号</th><th>卷册编号</th><th>钉住LBA</th><th>区段条数</th><th>操作</th>"
      + "</tr></thead><tbody>" + rows.map((r) => {
        // 挂在草稿卷上的已钉快照就是草稿影子签：行内直接挂草稿禁入灯，不画验签勾。
        const shadow = String(r.status || "") === "已钉住";
        return "<tr data-snap='" + SM.escapeHtml(r.snap_code || "") + "' data-vol='" + SM.escapeHtml(r.vol_code || "") + "'>"
          + "<td>" + r.id + "</td><td>" + SM.cell("status", r.status) + "</td>"
          + "<td><strong>" + SM.escapeHtml(r.snap_code || "") + "</strong></td>"
          + "<td>" + SM.escapeHtml(r.vol_code || "") + (shadow ? " <span class='chip chip-draft'>影子签?</span>" : "") + "</td>"
          + "<td>" + SM.cell("pin_lba", r.pin_lba) + "</td>"
          + "<td>" + SM.cell("extent_count", r.extent_count) + "</td>"
          + "<td><button type='button' class='row-detail-btn' data-policy-ref='" + SM.escapeHtml(r.vol_code || r.snap_code || "")
          + "'>策略对账</button></td>"
          + "</tr>";
      }).join("") + "</tbody></table>";

    el.querySelectorAll("[data-policy-ref]").forEach((btn) => {
      btn.onclick = () => {
        const ref = btn.getAttribute("data-policy-ref");
        const input = document.getElementById("policy-ref");
        input.value = ref;
        if (guardCtrl) guardCtrl.refresh().catch((e) => SM.flash(e, true));
        document.getElementById("policy-card-wrap").scrollIntoView({ behavior: "smooth", block: "start" });
      };
    });
  }

  function bindPolicyCard() {
    const refInput = document.getElementById("policy-ref");
    const cardEl = document.getElementById("policy-card");
    guardCtrl = SM.DraftGuard.watch({
      ref: () => (refInput.value || "VOL-DRAFT").trim(),
      every: 4000,
      render: (g) => SM.DraftGuard.renderPolicyCard(cardEl, g)
    });
    guardCtrl.start();
    document.getElementById("btn-policy").onclick = () => guardCtrl.refresh().catch((e) => SM.flash(e, true));
    refInput.addEventListener("change", () => guardCtrl.refresh());
    SM.Reconcile.start(document.getElementById("reconcile-box"));
  }

  // 写入表单：为草稿卷登记「已钉住」快照等于制造草稿影子签，提交口在草稿未清时灰死；
  // 草稿态快照登记仍允许（留痕），后端升正写口才是硬闸。
  function bindFormGuard() {
    const form = document.getElementById("action-form");
    const volInput = form.querySelector("[name=vol_code]");
    const statusSel = form.querySelector("[name=status]");
    let token = 0;
    const sync = debounce(async () => {
      if (role !== "mapper") { SM.DraftGuard.lockFormSubmit(form, true, "只读账号无写入权限"); return; }
      if (statusSel.value !== "已钉住") { SM.DraftGuard.lockFormSubmit(form, false); return; }
      const vol = (volInput.value || "").trim();
      if (!vol) { SM.DraftGuard.lockFormSubmit(form, false); return; }
      const my = ++token;
      try {
        const g = await SM.get("/api/gate/draft-guard?ref=" + encodeURIComponent(vol));
        if (my !== token) return;
        const locked = !!g.draft;
        SM.DraftGuard.lockFormSubmit(form, locked, g.reason);
      } catch (e) { /* 网络抖动不改变当前锁态 */ }
    }, 250);
    volInput.addEventListener("input", sync);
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
        if (String(body.status || "") === "已钉住") {
          const g = await SM.get("/api/gate/draft-guard?ref=" + encodeURIComponent(String(body.vol_code || "")));
          if (g.draft) { SM.flash(g.reason || "草稿禁入：草稿卷的已钉快照只是草稿影子签，策略卡不得画验签勾", true); return; }
        }
        await SM.post(api, body);
        SM.flash(title + "已写入", false);
        e.target.reset();
        await refresh();
        if (guardCtrl) await guardCtrl.refresh();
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
    bindPolicyCard();
    bindFormGuard();
  }

  function start() {
    bind();
    setTimeout(async () => {
      try {
        await SM.boot(title);
        try { const me = await SM.get("/api/me"); role = (me.user && me.user.role) || "mapper"; } catch (e) {}
        await refresh();
      } catch (e) { SM.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
