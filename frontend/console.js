/* 账户与审批台前端：登录、账户管理、审批、绩效考核。纯原生，无构建链。 */
(function () {
  const TOKEN_KEY = "logi_token";
  const $ = (id) => document.getElementById(id);
  const esc = (s) =>
    String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const money = (v) =>
    v == null || v === "" ? "—" : Number(v).toLocaleString("zh-CN", { maximumFractionDigits: 2 });
  const pct = (v) => (v == null ? "—" : (Number(v) * 100).toFixed(2) + "%");
  // 前后端分离：config.js 的 apiBase，留空即同域
  const API_BASE = String((window.LOGI_CONFIG || {}).apiBase || "").replace(/\/+$/, "");
  const apiUrl = (path) => (/^https?:\/\//.test(path) ? path : API_BASE + path);

  let me = { role: "normal", anonymous: true, account: null };

  async function api(path, opts) {
    const o = opts || {};
    const headers = {};
    if (o.body) headers["Content-Type"] = "application/json";
    const token = localStorage.getItem(TOKEN_KEY) || "";
    if (token) headers["X-Auth-Token"] = token;
    const resp = await fetch(apiUrl(path), {
      method: o.method || "GET",
      headers,
      body: o.body ? JSON.stringify(o.body) : undefined,
    });
    return resp.json();
  }

  function msg(el, text, bad) {
    el.textContent = text || "";
    el.className = "hint " + (bad ? "bad" : "ok");
  }

  /* ---------------- 身份 ---------------- */
  async function refreshMe() {
    const r = await api("/api/auth/me");
    me = r || { role: "normal", anonymous: true };
    renderWho();
    renderRole();
  }

  function renderWho() {
    const who = $("who");
    if (me.account) {
      who.innerHTML = `
        <span class="role-badge ${esc(me.account.role)}">${esc(me.account.role_name)} · ${esc(me.account.display)}</span>
        <span class="hintline">${esc(me.account.username)}</span>
        <button class="ghost" id="logout">退出</button>`;
      $("logout").addEventListener("click", async () => {
        await api("/api/auth/logout", { method: "POST" });
        localStorage.removeItem(TOKEN_KEY);
        await refreshMe();
      });
    } else {
      who.innerHTML = `<span class="role-badge normal">匿名 · 普通用户</span>`;
    }
  }

  function renderRole() {
    const isSuper = me.role === "super_admin";
    const isAdmin = me.role === "admin" || isSuper;
    $("login-card").classList.toggle("hidden", !!me.account);
    $("accounts-card").classList.toggle("hidden", !isSuper);
    $("approval-card").classList.toggle("hidden", !isAdmin);
    $("perf-card").classList.toggle("hidden", !isSuper);
    if (isSuper) loadAccounts();
    if (isAdmin) loadApprovals();
    if (isSuper) loadPerf();
  }

  /* ---------------- 登录 ---------------- */
  $("login-go").addEventListener("click", async () => {
    const username = $("login-user").value.trim();
    const password = $("login-pass").value;
    if (!username || !password) return msg($("login-msg"), "请填写用户名与口令", true);
    const r = await api("/api/auth/login", { method: "POST", body: { username, password } });
    if (!r.ok) return msg($("login-msg"), r.error || "登录失败", true);
    localStorage.setItem(TOKEN_KEY, r.token);
    $("login-pass").value = "";
    msg($("login-msg"), "登录成功");
    await refreshMe();
  });

  $("login-pass").addEventListener("keydown", (e) => {
    if (e.key === "Enter") $("login-go").click();
  });

  /* ---------------- 账户管理 ---------------- */
  async function loadAccounts() {
    const r = await api("/api/accounts");
    const table = $("acc-table");
    if (!r.ok) {
      table.innerHTML = `<tr><td class="bad">${esc(r.error)}</td></tr>`;
      return;
    }
    const rows = r.data.accounts || [];
    table.innerHTML = `
      <thead><tr><th>用户名</th><th>角色</th><th>显示名</th><th>状态</th><th>创建</th><th>操作</th></tr></thead>
      <tbody>${rows
        .map(
          (a) => `<tr>
            <td>${esc(a.username)}</td>
            <td><span class="role-badge ${esc(a.role)}">${esc(a.role_name)}</span></td>
            <td>${esc(a.display)}</td>
            <td>${a.status === "active" ? '<span class="ok">启用</span>' : '<span class="bad">停用</span>'}</td>
            <td class="hintline">${esc(a.created_at)}<br/>by ${esc(a.created_by || "")}</td>
            <td><div class="row-actions">
              ${
                a.role === "super_admin"
                  ? '<span class="hintline">系统账户</span>'
                  : `<button class="ghost" data-status="${esc(a.username)}" data-to="${a.status === "active" ? "disabled" : "active"}">${a.status === "active" ? "停用" : "启用"}</button>
                     <button class="ghost" data-pwd="${esc(a.username)}">重置口令</button>`
              }
            </div></td>
          </tr>`
        )
        .join("")}</tbody>`;
    table.querySelectorAll("button[data-status]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const r2 = await api(
          `/api/accounts/${encodeURIComponent(btn.dataset.status)}/status?status=${btn.dataset.to}`,
          { method: "POST" }
        );
        msg($("acc-msg"), r2.ok ? `已${btn.dataset.to === "disabled" ? "停用" : "启用"} ${btn.dataset.status}` : r2.error, !r2.ok);
        loadAccounts();
      });
    });
    table.querySelectorAll("button[data-pwd]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const pwd = prompt(`为 ${btn.dataset.pwd} 设置新口令（至少 8 位）`);
        if (!pwd) return;
        const r2 = await api(
          `/api/accounts/${encodeURIComponent(btn.dataset.pwd)}/password?password=${encodeURIComponent(pwd)}`,
          { method: "POST" }
        );
        msg($("acc-msg"), r2.ok ? "口令已重置，该账户旧会话已失效" : r2.error, !r2.ok);
      });
    });
  }

  $("acc-create").addEventListener("click", async () => {
    const body = {
      username: $("acc-user").value.trim(),
      password: $("acc-pass").value,
      role: $("acc-role").value,
      display: $("acc-display").value.trim(),
      note: $("acc-note").value.trim(),
    };
    const r = await api("/api/accounts", { method: "POST", body });
    msg($("acc-msg"), r.ok ? `已创建 ${r.data.username}（${r.data.role_name}）` : r.error, !r.ok);
    if (r.ok) {
      $("acc-pass").value = "";
      loadAccounts();
    }
  });

  /* ---------------- 审批 ---------------- */
  function renderPending(rows) {
    const table = $("ap-pending");
    table.innerHTML = `
      <thead><tr><th>单号</th><th>类型</th><th>提交人</th><th>内容</th><th>成本</th><th>对客报价</th><th>提交时间</th><th>操作</th></tr></thead>
      <tbody>${
        rows.length
          ? rows
              .map(
                (e) => `<tr>
                  <td class="num">${esc(e.id)}</td>
                  <td>${esc(e.kind_name)}</td>
                  <td>${esc(e.submitter)}<br/><span class="hintline">${esc(e.submitter_role)}</span></td>
                  <td>${esc(e.summary || JSON.stringify(e.payload))}</td>
                  <td class="num">${money(e.cost)}</td>
                  <td><input class="num" style="width:110px" id="price-${esc(e.id)}" type="number" min="0" step="0.01" value="${e.customer_price || 0}" /></td>
                  <td class="hintline">${esc(e.created_at)}</td>
                  <td><div class="row-actions">
                    <button class="primary" data-ok="${esc(e.id)}">通过</button>
                    <button class="ghost" data-no="${esc(e.id)}">驳回</button>
                  </div></td>
                </tr>`
              )
              .join("")
          : '<tr><td class="hintline">暂无待确认方案</td></tr>'
      }</tbody>`;
    table.querySelectorAll("button[data-ok]").forEach((btn) => {
      btn.addEventListener("click", () => decide(btn.dataset.ok, "approved"));
    });
    table.querySelectorAll("button[data-no]").forEach((btn) => {
      btn.addEventListener("click", () => decide(btn.dataset.no, "rejected"));
    });
  }

  function renderDone(rows) {
    $("ap-done").innerHTML = `
      <thead><tr><th>单号</th><th>类型</th><th>提交人</th><th>结论</th><th>决定人</th><th>对客报价</th><th>时间</th><th>备注</th></tr></thead>
      <tbody>${
        rows.length
          ? rows
              .map(
                (e) => `<tr>
                  <td class="num">${esc(e.id)}</td>
                  <td>${esc(e.kind_name)}</td>
                  <td>${esc(e.submitter)}</td>
                  <td>${e.status === "approved" ? '<span class="ok">通过</span>' : '<span class="bad">驳回</span>'}</td>
                  <td>${esc(e.decider)}</td>
                  <td class="num">${e.decided_price == null ? "—" : money(e.decided_price)}</td>
                  <td class="hintline">${esc(e.decided_at)}</td>
                  <td>${esc(e.decision_note || "")}</td>
                </tr>`
              )
              .join("")
          : '<tr><td class="hintline">暂无记录</td></tr>'
      }</tbody>`;
  }

  async function loadApprovals() {
    const r = await api("/api/approvals?limit=100");
    if (!r.ok) {
      msg($("ap-msg"), r.error, true);
      return;
    }
    const entries = r.data.entries || [];
    renderPending(entries.filter((e) => e.status === "pending"));
    renderDone(entries.filter((e) => e.status !== "pending").slice(0, 15));
    msg($("ap-msg"), `待确认 ${r.data.pending} 条`);
  }

  async function decide(id, action) {
    const priceEl = $("price-" + id);
    const price = priceEl ? Number(priceEl.value) : null;
    const note = action === "rejected" ? prompt("驳回原因（可选）") || "" : "";
    const r = await api(`/api/approvals/${encodeURIComponent(id)}/decide`, {
      method: "POST",
      body: { action, note, customer_price: price },
    });
    msg($("ap-msg"), r.ok ? `已${action === "approved" ? "通过" : "驳回"} ${id}` : r.error, !r.ok);
    loadApprovals();
    if (me.role === "super_admin") loadPerf();
  }

  $("ap-refresh").addEventListener("click", loadApprovals);

  $("ap-submit").addEventListener("click", async () => {
    const country = $("ap-country").value.trim();
    const carrier = $("ap-carrier").value.trim();
    const cost = Number($("ap-cost").value || 0);
    const price = Number($("ap-price").value || 0);
    if (!country || !carrier) return msg($("ap-msg"), "目的国与承运商必填", true);
    const body = {
      kind: "export",
      payload: { country, carrier, freight_total: cost },
      summary: `${country} / ${carrier} · 运费 ${cost} 元`,
      cost,
      customer_price: price,
      note: "管理台提交，待确认后可用于导出",
    };
    const r = await api("/api/approvals", { method: "POST", body });
    msg($("ap-msg"), r.ok ? `已提交 ${r.data.id}` : r.error, !r.ok);
    if (r.ok) loadApprovals();
  });

  /* ---------------- 绩效 ---------------- */
  async function loadPerf() {
    const days = Number($("perf-days").value || 30);
    const r = await api(`/api/performance?days=${days}`);
    const table = $("perf-table");
    if (!r.ok) {
      table.innerHTML = `<tr><td class="bad">${esc(r.error)}</td></tr>`;
      return;
    }
    const rows = r.admins || [];
    table.innerHTML = `
      <thead><tr><th>管理员</th><th>失误率</th><th>工具调用</th><th>审批单量</th><th>毛利（元）</th><th>毛利率</th><th>落盘报价</th></tr></thead>
      <tbody>${
        rows.length
          ? rows
              .map(
                (a) => `<tr>
                  <td><a href="#" data-perf="${esc(a.username)}">${esc(a.username)}</a><br/><span class="hintline">${esc(a.display)}</span></td>
                  <td class="num ${a.mistake_rate == null ? "" : a.mistake_rate > 0.2 ? "bad" : a.mistake_rate > 0.05 ? "warn" : "ok"}">${a.mistake_rate == null ? "无样本" : pct(a.mistake_rate)}</td>
                  <td class="num">${a.tool_calls}</td>
                  <td class="num">${a.orders}</td>
                  <td class="num">${money(a.gross)}</td>
                  <td class="num">${pct(a.margin_pct)}</td>
                  <td class="num">${a.quotes}</td>
                </tr>`
              )
              .join("")
          : '<tr><td class="hintline">还没有 admin 子账户，先在账户管理里创建</td></tr>'
      }</tbody>`;
    table.querySelectorAll("a[data-perf]").forEach((a) => {
      a.addEventListener("click", (ev) => {
        ev.preventDefault();
        loadPerfDetail(a.dataset.perf);
      });
    });
  }

  async function loadPerfDetail(username) {
    const days = Number($("perf-days").value || 30);
    const r = await api(`/api/performance?account=${encodeURIComponent(username)}&days=${days}`);
    const box = $("perf-detail");
    if (!r.ok) {
      box.innerHTML = `<span class="bad">${esc(r.error)}</span>`;
      return;
    }
    $("perf-detail-title").textContent = `账户明细 · ${username}`;
    const m = r.mistake || {};
    const p = r.pnl || {};
    const act = r.activity || {};
    const samples = (m.samples || [])
      .map((s) => `<li>${esc(s.ts)} · ${esc(s.tool)}（${esc(s.stage)}）${esc(s.reason)}</li>`)
      .join("");
    box.innerHTML = `
      <div class="kv" style="margin-top:10px">
        <div><b class="${m.rate == null ? "" : m.rate > 0.2 ? "bad" : "ok"}">${m.rate == null ? "无样本" : pct(m.rate)}</b><span>失误率</span></div>
        <div><b>${m.failed || 0}/${m.tool_calls || 0}</b><span>失败/工具调用</span></div>
        <div><b>${m.denied || 0}</b><span>被拒（越权/约束/预算）</span></div>
        <div><b>${p.orders || 0}</b><span>已确认报价单</span></div>
        <div><b>${money(p.revenue)}</b><span>对客收入（元）</span></div>
        <div><b>${money(p.cost)}</b><span>承运商成本（元）</span></div>
        <div><b class="${(p.gross || 0) < 0 ? "bad" : "ok"}">${money(p.gross)}</b><span>毛利（元）</span></div>
        <div><b>${pct(p.margin_pct)}</b><span>毛利率</span></div>
        <div><b>${act.sessions || 0}</b><span>会话数</span></div>
        <div><b>${act.requests || 0}</b><span>问答次数</span></div>
        <div><b>${act.quotes || 0}</b><span>落盘报价数</span></div>
        <div><b>${money(act.amount_sum)}</b><span>落盘金额（元）</span></div>
      </div>
      <h3>失败样本（最多 10 条）</h3>
      <ul class="hintline">${samples || "<li>窗口内没有失败记录</li>"}</ul>
      <h3>已确认报价明细</h3>
      <div class="table-wrap"><table>
        <thead><tr><th>单号</th><th>国家</th><th>承运商</th><th>成本</th><th>对客报价</th><th>毛利</th><th>确认人</th><th>时间</th></tr></thead>
        <tbody>${
          (p.rows || []).length
            ? p.rows
                .map(
                  (x) => `<tr><td class="num">${esc(x.id)}</td><td>${esc(x.country)}</td><td>${esc(x.carrier)}</td>
                    <td class="num">${money(x.cost)}</td><td class="num">${money(x.revenue)}</td>
                    <td class="num ${x.gross < 0 ? "bad" : "ok"}">${money(x.gross)}</td>
                    <td>${esc(x.decider)}</td><td class="hintline">${esc(x.decided_at)}</td></tr>`
                )
                .join("")
            : '<tr><td class="hintline">窗口内没有审批通过的报价单</td></tr>'
        }</tbody>
      </table></div>
      <p class="hintline">口径：${esc((r.notes || []).join("；"))}</p>`;
  }

  $("perf-refresh").addEventListener("click", loadPerf);

  refreshMe().catch((e) => msg($("login-msg"), e.message, true));
})();
