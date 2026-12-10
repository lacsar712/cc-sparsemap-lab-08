(function () {
  const api = "/api/volumes";
  const title = "卷册登记";
  let guardCtrl = null;

  async function refresh() {
    const rows = await SM.get(api);
    renderVolumeTable(document.getElementById("data-table"), rows.items || []);
    const sum = await SM.get(api + "/summary");
    const bundle = await SM.get(api + "/bundle");
    const page = await SM.get(api + "/page");
    document.getElementById("summary-box").textContent = JSON.stringify({
      summary: sum,
      page: page,
      bundle_head: (bundle.lines || []).slice(0, 2)
    }, null, 2);
  }

  function renderVolumeTable(el, rows) {
    if (!el) return;
    if (!rows || !rows.length) { el.innerHTML = "<p class='muted'>暂无数据</p>"; return; }
    el.innerHTML = "<table><thead><tr>"
      + "<th>id</th><th>状态灯</th><th>卷册编号</th><th>卷册名称</th><th>容量</th><th>备注</th><th>操作</th>"
      + "</tr></thead><tbody>" + rows.map((r) => {
        const draft = String(r.status || "") === "草稿";
        const lampCell = draft
          ? "<span class='lamp lamp-draft' data-lamp='draft_forbidden'><span class='lamp-dot'></span>草稿禁入</span>"
          : SM.cell("status", r.status);
        const action = draft
          ? "<button type='button' class='row-action-btn' data-complete-id='" + r.id
            + "' data-complete-code='" + SM.escapeHtml(r.vol_code || "") + "'>完成映射</button>"
          : "<span class='muted'>已收口</span>";
        return "<tr class='" + (draft ? "row-draft" : "") + "' data-vol='" + SM.escapeHtml(r.vol_code || "") + "'>"
          + "<td>" + r.id + "</td><td>" + lampCell + "</td>"
          + "<td><strong>" + SM.escapeHtml(r.vol_code || "") + "</strong></td>"
          + "<td>" + SM.escapeHtml(r.label || "") + "</td>"
          + "<td>" + SM.cell("capacity_lba", r.capacity_lba) + "</td>"
          + "<td>" + SM.escapeHtml(r.note || "") + "</td><td>" + action + "</td></tr>";
      }).join("") + "</tbody></table>";

    el.querySelectorAll("[data-complete-id]").forEach((btn) => {
      btn.onclick = async () => {
        const id = btn.getAttribute("data-complete-id");
        const code = btn.getAttribute("data-complete-code");
        btn.disabled = true;
        try {
          await SM.post(api + "/" + id + "/status", { status: "已登记" });
          SM.flash(code + " 草稿升映射完成：卷册主档转已登记，三面灯收口为可推进绿灯", false);
          await refresh();
          if (guardCtrl) await guardCtrl.refresh();
        } catch (ex) {
          SM.flash(ex, true);
          btn.disabled = false;
        }
      };
    });
  }

  function bindGuardCard() {
    const refInput = document.getElementById("guard-ref");
    const lampEl = document.getElementById("guard-lamp");
    const bannerEl = document.getElementById("guard-banner");
    const checksEl = document.getElementById("guard-checks");
    const render = (g) => {
      lampEl.innerHTML = SM.lampHtml(g);
      SM.DraftGuard.renderBanner(bannerEl, g);
      SM.DraftGuard.renderChecks(checksEl, g);
      // 列表里对应行的灯随轮询结果同步（完成映射后 4 秒内翻绿）。
      const row = document.querySelector("tr[data-vol='" + CSS.escape(g.vol_code || g.key || "") + "']");
      if (row) {
        const cell = row.querySelector("td:nth-child(2)");
        if (cell) cell.innerHTML = SM.lampHtml(g);
        row.classList.toggle("row-draft", !!g.draft);
      }
    };
    guardCtrl = SM.DraftGuard.watch({
      ref: () => (refInput.value || "VOL-DRAFT").trim(),
      every: 4000,
      render: render
    });
    guardCtrl.start();
    SM.Reconcile.start(document.getElementById("reconcile-box"));
    document.getElementById("btn-guard").onclick = () => guardCtrl.refresh().catch((e) => SM.flash(e, true));
    refInput.addEventListener("change", () => guardCtrl.refresh());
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

    const bp = document.getElementById("btn-probe");
    if (bp) bp.onclick = async () => {
      try {
        const out = await SM.post("/api/map/volume", { sector: 512, capacity: document.getElementById("cap-try").value });
        document.getElementById("probe-out").textContent = JSON.stringify(out, null, 2);
      } catch (ex) { SM.flash(ex, true); }
    };
    bindGuardCard();
  }
  function start() {
    bind();
    setTimeout(async () => {
      try { await SM.boot(title); await refresh(); }
      catch (e) { SM.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
