window.SM = {
  tokenKey: "sparsemap_token",
  sectorKeys: { capacity_lba: 1, start_lba: 1, length_sec: 1, hole_lba: 1, hole_len: 1, pin_lba: 1 },
  getToken() { try { return sessionStorage.getItem(this.tokenKey) || ""; } catch (e) { return ""; } },
  setToken(token) {
    try {
      if (token) sessionStorage.setItem(this.tokenKey, token);
      else sessionStorage.removeItem(this.tokenKey);
    } catch (e) {}
  },
  headers(extra) {
    const h = Object.assign({}, extra || {});
    const token = this.getToken();
    if (token) h["X-Sparsemap-Token"] = token;
    return h;
  },
  wireChrome() {
    const btn = document.getElementById("btn-logout");
    if (btn && !btn.dataset.bound) {
      btn.dataset.bound = "1";
      btn.onclick = async () => {
        try { await this.post("/api/logout", {}); } catch (e) {}
        this.setToken("");
        location.href = "/login";
      };
    }
    document.querySelectorAll("nav.sm-rail a").forEach((a) => {
      const href = a.getAttribute("href") || "";
      if (location.pathname.endsWith(href)) a.classList.add("active");
    });
  },
  chipForStatus(st) {
    const s = String(st || "");
    const bad = ["未对齐", "越界", "重叠", "校验不符", "阻断", "失败"];
    const good = ["已登记", "已分配", "已打洞", "已提交", "校验通过", "已钉住", "已升正"];
    if (bad.some((x) => s.indexOf(x) >= 0)) return "<span class='chip warn'>" + s + "</span>";
    if (good.some((x) => s.indexOf(x) >= 0)) return "<span class='chip ok'>" + s + "</span>";
    if (s === "草稿") return "<span class='chip chip-draft'>草稿</span>";
    return "<span class='chip'>" + s + "</span>";
  },
  // 同一键现行灯只能亮一套：灯态完全由后端 draft_guard 裁决给出。
  lampHtml(g) {
    if (!g) return "<span class='lamp lamp-gray'><span class='lamp-dot'></span>未知</span>";
    const map = {
      draft_forbidden: ["lamp-draft", "草稿禁入"],
      mapped_green: ["lamp-go", "可推进绿灯"],
      chain_blocked: ["lamp-warn", "链路未齐"],
      volume_blocked: ["lamp-block", "卷册阻断"],
      missing: ["lamp-gray", "未找到卷册"]
    };
    const pair = map[g.lamp] || ["lamp-gray", g.lamp_text || "未知"];
    const text = g.lamp_text || pair[1];
    return "<span class='lamp " + pair[0] + "' data-lamp='" + (g.lamp || "") + "' role='status' aria-live='polite'>"
      + "<span class='lamp-dot'></span>" + text + "</span>";
  },
  cell(key, value) {
    if (key === "status") return this.chipForStatus(value);
    if (this.sectorKeys[key] && value !== "" && value !== null && value !== undefined && !isNaN(Number(value))) {
      const n = Number(value);
      return n + " 扇区（" + (n * 512) + " 字节）";
    }
    if (value === null || value === undefined) return "";
    return String(value);
  },
  async boot(title) {
    this.wireChrome();
    let me = null;
    try { me = await this.get("/api/me"); } catch (e) { me = null; }
    if (!me || !me.user) { location.href = "/login"; return; }
    const banner = document.getElementById("session-banner");
    if (banner) banner.textContent = me.user.username + " · " + me.user.role + (title ? " · " + title : "");
    if (me.user.role !== "mapper") {
      document.querySelectorAll("[data-write-only]").forEach((el) => {
        el.style.opacity = "0.55";
        el.querySelectorAll("input,button,select,textarea").forEach((node) => { node.disabled = true; });
      });
    }
    this.renderChainHint();
  },
  renderChainHint() {
    const box = document.getElementById("triage-hint");
    if (!box) return;
    this.get("/api/gate/triage").then((data) => {
      if (!data.items || !data.items.length) {
        box.innerHTML = "<span class='chip ok'>当前没有阻断</span>";
        return;
      }
      box.innerHTML = "<p class='muted'>共 " + data.count + " 条</p><ul>" +
        data.items.slice(0, 12).map((item) => "<li>" + this.chipForStatus(item.kind) + " " + item.ref + " · " + item.text + "</li>").join("") +
        "</ul>";
    }).catch((e) => { box.textContent = e.message || String(e); });
  },
  renderReadiness(el, readiness) {
    if (!el || !readiness) return;
    const checks = readiness.checks || [];
    el.innerHTML = "<p>" + (readiness.summary_zh || "") + "</p>" + checks.map((c) =>
      "<div class='chip " + (c.ok ? "ok" : "warn") + "'>" + c.title + "：" + (c.ok ? "可继续" : "挡住") + "</div> <span class='muted'>" + c.detail + "</span><br/>"
    ).join("");
  },
  async get(url) {
    const r = await fetch(url, { credentials: "same-origin", headers: this.headers() });
    if (r.status === 401) { this.setToken(""); location.href = "/login"; throw new Error("未登录"); }
    return r.json();
  },
  async post(url, body) {
    const r = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: this.headers({ "Content-Type": "application/json" }),
      body: JSON.stringify(body || {})
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || data.reason || ("HTTP " + r.status));
    return data;
  },
  async api(method, url, body) {
    const data = await this.post(url, body);
    if (data.token) this.setToken(data.token);
    return data;
  },
  renderTable(el, rows, prefer) {
    if (!el) return;
    if (!rows || !rows.length) { el.innerHTML = "<p class='muted'>暂无数据</p>"; return; }
    const keys = prefer && prefer.length ? Array.from(new Set(prefer.concat(Object.keys(rows[0])))) : Object.keys(rows[0]);
    el.innerHTML = "<table><thead><tr>" + keys.map((k) => "<th>" + k + "</th>").join("") + "</tr></thead><tbody>" +
      rows.map((row) => "<tr>" + keys.map((k) => "<td>" + SM.cell(k, row[k]) + "</td>").join("") + "</tr>").join("") +
      "</tbody></table>";
  },
  flash(msg, isErr) {
    const bar = document.getElementById("flash-bar");
    const text = String(msg && msg.message ? msg.message : msg);
    if (!bar) { alert(text); return; }
    bar.classList.remove("hidden");
    bar.classList.toggle("err", !!isErr);
    bar.textContent = text;
  },

  // ---- 切流健康条：在线切流压测 / 热修窗口的常驻绿灯探针 --------------------
  Health: {
    fails: 0,
    timer: null,
    async poll() {
      const bar = document.getElementById("traffic-health-bar");
      if (!bar) return;
      try {
        const h = await SM.get("/api/health");
        if (h && h.ok) {
          this.fails = 0;
          bar.className = "traffic-bar traffic-green";
          bar.dataset.state = "green";
          bar.innerHTML = "<span class='traffic-dot'></span>切流健康条 · " + (h.health_text || "正常")
            + " · 连续探测零失败 · " + new Date().toLocaleTimeString();
        } else {
          throw new Error((h && h.health_text) || "健康探针异常");
        }
      } catch (e) {
        this.fails += 1;
        bar.className = "traffic-bar traffic-red";
        bar.dataset.state = "red";
        bar.innerHTML = "<span class='traffic-dot'></span>切流健康条 · 红：" + String(e.message || e)
          + "（连续失败 " + this.fails + "）";
      }
    },
    start() {
      if (this._started) return;
      this._started = true;
      this.poll();
      this.timer = setInterval(() => this.poll(), 5000);
    }
  },

  // ---- 草稿禁入三面同挂：共用 /api/gate/draft-guard 裁决 --------------------
  DraftGuard: {
    reasonsHtml(g) {
      const reasons = g.reject_reasons || (g.reason ? [g.reason] : []);
      if (!reasons.length) return "";
      return "<ul class='guard-reason-list'>" + reasons.map((r) => "<li>" + SM.escapeHtml(r) + "</li>").join("") + "</ul>";
    },
    renderBanner(el, g, opts) {
      if (!el || !g) return;
      opts = opts || {};
      const cls = g.draft ? "guard-banner banner-draft" : (g.write_allowed ? "guard-banner banner-go" : "guard-banner banner-block");
      const title = g.draft ? "草稿禁入：该键禁止当作已映射推进" : (g.write_allowed ? "可推进：三面灯已收口为绿灯" : "当前不可升正");
      let intent = "";
      if (g.intent_active && g.draft) {
        intent = "<p class='guard-intent'>冒升意图未熄：" + SM.escapeHtml(
          (g.promote_intents || []).map((i) => i.promo_code + "(" + i.status + ")").join("、") || "存在草稿影子签"
        ) + "</p>";
      } else if (g.intent_extinguished) {
        intent = "<p class='guard-extinguished'>冒升意图已熄灭：草稿主档已转正式，旧意图仅留痕对账。</p>";
      }
      el.className = cls;
      el.innerHTML =
        "<div class='guard-title'>" + SM.lampHtml(g) + "<strong>" + SM.escapeHtml(title) + "</strong></div>"
        + "<p class='guard-reason-text'>" + SM.escapeHtml(g.reason || "") + "</p>"
        + this.reasonsHtml(g) + intent;
    },
    renderChecks(el, g) {
      if (!el) return;
      const checks = g.checks || [];
      if (!checks.length) { el.innerHTML = ""; return; }
      el.innerHTML = "<ul class='guard-check-list'>" + checks.map((c) =>
        "<li class='guard-check " + (c.ok ? "ok" : "bad") + "'><span class='mark'>" + (c.ok ? "✓" : "✕") + "</span>"
        + "<span class='check-title'>" + SM.escapeHtml(c.title) + "</span>"
        + "<span class='check-detail'>" + SM.escapeHtml(c.detail || "") + "</span></li>"
      ).join("") + "</ul>";
    },
    // 快照钉策略卡片：草稿影子签绝不能提前画验签勾。
    renderPolicyCard(el, g) {
      if (!el || !g) return;
      const checks = g.checks || [];
      const rows = checks.map((c) =>
        "<li class='policy-row " + (c.ok ? "is-ok" : "is-bad") + "' data-check='" + SM.escapeHtml(c.title) + "'>"
        + "<span class='policy-mark'>" + (c.ok ? "✓" : "✕") + "</span>"
        + "<span class='policy-title'>" + SM.escapeHtml(c.title) + "</span>"
        + "<span class='policy-detail'>" + SM.escapeHtml(c.detail || "") + "</span></li>"
      ).join("");
      let verdict;
      if (g.draft) {
        verdict = "<div class='policy-verdict verdict-reject' data-verdict='draft-shadow'>"
          + "⛔ 策略判定：草稿禁入 —— 草稿影子签 " + SM.escapeHtml((g.draft_shadow_snaps || []).join("、") || g.snap_code || "—")
          + " 挂在草稿卷 " + SM.escapeHtml(g.vol_code || g.key || "") + " 上，不得对账为「已映射齐套」，验签勾不点亮。</div>";
      } else if (g.write_allowed) {
        verdict = "<div class='policy-verdict verdict-go' data-verdict='mapped-complete'>"
          + "✓ 策略判定：卷册已映射且六项齐套，验签通过，三面同亮可推进绿灯。</div>";
      } else {
        verdict = "<div class='policy-verdict verdict-warn' data-verdict='chain-incomplete'>"
          + "… 策略判定：主档已脱离草稿但链路未齐，暂不点亮「已映射齐套」验签勾。</div>";
      }
      el.innerHTML =
        "<div class='policy-head'>" + SM.lampHtml(g)
        + "<span class='muted'>键 " + SM.escapeHtml(g.vol_code || g.key || "") + " · 策略边快照 " + SM.escapeHtml(g.snap_code || "—") + "</span></div>"
        + verdict + "<ul class='policy-checks'>" + rows + "</ul>"
        + "<p class='muted policy-source'>对账源：/api/gate/draft-guard 与卷册主档、升正边同源；同一键只亮一套灯。</p>";
    },
    // 把某个写口按钮/表单提交键置灰或恢复。locked=true 时灰死并挂拒因提示。
    lockButton(btn, locked, reason) {
      if (!btn) return;
      btn.disabled = !!locked;
      btn.classList.toggle("write-dead", !!locked);
      if (locked) {
        btn.dataset.lockedReason = reason || "草稿禁入：写口已灰死";
        btn.title = btn.dataset.lockedReason;
      } else {
        delete btn.dataset.lockedReason;
        btn.title = "";
      }
    },
    lockFormSubmit(form, locked, reason) {
      if (!form) return;
      const btn = form.querySelector("button[type=submit]");
      this.lockButton(btn, locked, reason);
      form.classList.toggle("form-write-locked", !!locked);
      let note = form.querySelector("[data-guard-lock-note]");
      if (locked) {
        if (!note) {
          note = document.createElement("p");
          note.className = "guard-lock-note";
          note.setAttribute("data-guard-lock-note", "1");
          form.appendChild(note);
        }
        note.textContent = "写口灰死：" + (reason || "该键处于草稿禁入态，禁止以草稿签触碰升正写口");
      } else if (note) {
        note.remove();
      }
    },
    // 通用轮询绑定。opts: { ref():string, every:ms, render(g), onState(g) }
    watch(opts) {
      const controller = { g: null, timer: null, token: 0 };
      controller.refresh = async () => {
        const ref = (typeof opts.ref === "function" ? opts.ref() : opts.ref) || "VOL-DRAFT";
        const my = ++controller.token;
        try {
          const g = await SM.get("/api/gate/draft-guard?ref=" + encodeURIComponent(ref));
          if (my !== controller.token) return g;
          controller.g = g;
          if (opts.render) opts.render(g);
          if (opts.onState) opts.onState(g);
        } catch (e) {
          if (opts.onError) opts.onError(e);
        }
        return controller.g;
      };
      controller.start = () => {
        controller.refresh();
        controller.timer = setInterval(controller.refresh, opts.every || 4000);
      };
      controller.stop = () => { if (controller.timer) clearInterval(controller.timer); };
      return controller;
    }
  },

  // 卷册主档 / 升正边 / 策略边账实对账条：三页共用 /api/gate/reconcile。
  Reconcile: {
    timer: null,
    async render(el) {
      if (!el) return;
      let r;
      try { r = await SM.get("/api/gate/reconcile"); } catch (e) { return; }
      const c = r.counts || {};
      const aligned = !!r.aligned;
      const chips = [
        ["卷册主档", c.volumes, "（草稿 " + (c.draft_volumes || 0) + "）"],
        ["策略边快照", c.snaps, "（草稿影子签 " + (c.draft_shadow_snaps || 0) + "）"],
        ["升正边主行", c.promotes, "（在放 " + (c.active_promotes || 0) + "）"]
      ].map((x) => "<span class='chip'>" + x[0] + " " + (x[1] == null ? 0 : x[1]) + (x[2] || "") + "</span>").join(" ");
      const drafts = (r.draft_keys || []).length
        ? "<p class='recon-draft-keys'>草稿键：" + (r.draft_keys || []).map((k) => "<code>" + SM.escapeHtml(k) + "</code>").join(" ") + "</p>"
        : "";
      const mism = (r.mismatches || []).length
        ? "<ul class='recon-mismatches'>" + r.mismatches.map((m) =>
            "<li><strong>" + SM.escapeHtml(m.kind || "mismatch") + "</strong> " + SM.escapeHtml(m.ref || m.key || "")
            + "：" + SM.escapeHtml(m.text || m.detail || "") + "</li>").join("") + "</ul>"
        : "<p class='recon-ok'>账实对齐：草稿影子签未计入正式映射，升正主行无双落、无草稿冒升。</p>";
      el.className = "reconcile-box " + (aligned ? "recon-aligned" : "recon-bad");
      el.setAttribute("data-reconcile", aligned ? "aligned" : "mismatch");
      el.innerHTML = "<div class='recon-head'>"
        + (aligned ? "<span class='lamp lamp-go'><span class='lamp-dot'></span>三页对账齐</span>"
                  : "<span class='lamp lamp-draft'><span class='lamp-dot'></span>账实对不齐</span>")
        + "<strong>卷册主档 · 升正边 · 策略边</strong></div>"
        + "<div class='recon-chips'>" + chips + "</div>" + drafts + mism;
    },
    start(el, every) {
      if (!el || el.dataset.reconBound === "1") return;
      el.dataset.reconBound = "1";
      this.render(el);
      this.timer = setInterval(() => this.render(el), every || 5000);
    }
  },

  escapeHtml(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    }[ch]));
  }
};
SM.wireChrome();
SM.Health.start();
