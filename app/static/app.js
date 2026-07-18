/* Grok Credential Manager — multi-site panel */
const $ = (id) => document.getElementById(id);
const TOKEN_KEY = "gcm_panel_token";

const state = {
  token: localStorage.getItem(TOKEN_KEY) || "",
  adapters: [],
  sites: [],
  settings: null,
  activeSite: null,
  ready: false,
};

const VIEW_META = {
  dashboard: {
    title: "总览",
    sub: "账号健康 · 中转同步 · 周额度",
    eyebrow: "CONTROL DECK",
  },
  accounts: {
    title: "账号池",
    sub: "导入 · Mint · 续期 · 类型识别 · 多站同步",
    eyebrow: "ACCOUNT POOL",
  },
  register: {
    title: "注册 / 补号",
    sub: "注册机 + Free 池 · 自动补号 · 一键导入",
    eyebrow: "REGISTER HUB",
  },
  usage: {
    title: "用量 / 推荐",
    sub: "官方周额度 · 选号推荐 · 告警",
    eyebrow: "QUOTA & PICK",
  },
  sites: {
    title: "中转站点",
    sub: "切换 CPA / CLIProxy / 本地 / Webhook",
    eyebrow: "RELAY SITES",
  },
  settings: {
    title: "设置",
    sub: "写入模式 · 告警 · 导出导入",
    eyebrow: "SETTINGS",
  },
};

let _toastTimer = null;
function msg(t, isErr = false) {
  const el = $("msg");
  if (el) {
    el.textContent = t || "";
    el.style.color = isErr ? "#fca5a5" : "#7dd3fc";
  }
  const toast = $("toast");
  if (!toast) return;
  if (!t) {
    toast.className = "toast hidden";
    return;
  }
  toast.textContent = t;
  toast.className = "toast" + (isErr ? " err" : " ok");
  if (_toastTimer) clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => {
    toast.classList.add("hidden");
  }, 4200);
}

function escapeHtml(s) {
  return String(s || "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function getToken() {
  return state.token || localStorage.getItem(TOKEN_KEY) || "";
}

function setToken(token) {
  state.token = token || "";
  if (token) localStorage.setItem(TOKEN_KEY, token);
  else localStorage.removeItem(TOKEN_KEY);
}

async function api(path, opts = {}) {
  const headers = { ...(opts.headers || {}) };
  if (!(opts.body instanceof FormData)) {
    headers["Content-Type"] = headers["Content-Type"] || "application/json";
  }
  const token = getToken();
  if (token) headers["X-Panel-Token"] = token;

  const res = await fetch(path, { ...opts, headers });
  const text = await res.text();
  let data;
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { detail: text };
  }
  if (!res.ok) {
    if (res.status === 401) {
      showAuthGate(true);
    }
    const detail = data.detail || data.message || text || res.statusText;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return data;
}

function remainText(exp) {
  if (!exp) return "-";
  const sec = exp - Math.floor(Date.now() / 1000);
  if (sec <= 0) return "已过期";
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  return `${h}h ${m}m`;
}

function badge(status) {
  const s = status || "unknown";
  const label =
    {
      exhausted: "额度耗尽",
      unavailable: "不可用",
      active: "active",
      error: "error",
      dead: "dead",
    }[s] || s;
  return `<span class="badge ${escapeHtml(s)}">${escapeHtml(label)}</span>`;
}

function typeBadge(a, compact = false) {
  const t = String(a?.account_type || "").toLowerCase() || "unknown";
  const label =
    a?.account_type_label ||
    ({ supergrok: "SuperGrok", free: "Free", team: "Team", unknown: "未知" }[t] || t);
  const short =
    { SuperGrok: "SG", Free: "Free", Team: "Team", 未知: "?" }[label] || label;
  const show = compact ? short : label;
  const tier = a?.account_tier ? ` T${escapeHtml(String(a.account_tier))}` : "";
  const detail = a?.account_type_detail || "";
  const title = detail
    ? escapeHtml(detail)
    : "来自 JWT tier / scope 推断";
  return `<span class="type-chip type-${escapeHtml(t)}" title="${title}"><i></i>${escapeHtml(
    show
  )}${tier}</span>`;
}

function sparkHtml(buckets) {
  const list = Array.isArray(buckets) ? buckets.slice(-18) : [];
  if (!list.length) return `<span class="usage-sub">无数据</span>`;
  const max = Math.max(1, ...list.map((b) => (b.success || 0) + (b.failed || 0)));
  return `<div class="spark" title="近时段请求（蓝=成功 红=失败）">${list
    .map((b) => {
      const s = b.success || 0;
      const f = b.failed || 0;
      const total = s + f;
      const h = Math.max(2, Math.round((total / max) * 26));
      const cls = f > 0 && f >= s ? "f" : "";
      return `<i class="${cls}" style="height:${h}px" title="${b.time || ""} ok=${s} fail=${f}"></i>`;
    })
    .join("")}</div>`;
}

function currentSort() {
  return ($("sortFilter") && $("sortFilter").value) || "remaining_desc";
}

function weeklyBarHtml(weekly, thresholds) {
  const w = weekly || {};
  const th = thresholds || {};
  const warnAt = Number(th.warn_pct ?? w.alert_warn_pct ?? 80);
  const critAt = Number(th.critical_pct ?? w.alert_critical_pct ?? 95);
  const hasUsage = w.usage_percent != null && w.usage_percent !== undefined;
  const hasError = !!(w.error && String(w.error).trim());

  // Hard failure: no usable snapshot at all
  if (hasError && !hasUsage) {
    return `<span class="usage-sub" title="${escapeHtml(w.error)}">拉取失败</span>`;
  }
  if (!hasUsage) {
    return `<span class="usage-sub">未同步</span>`;
  }

  const used = Number(w.usage_percent) || 0;
  const rem =
    w.remaining_percent != null ? Number(w.remaining_percent) : Math.max(0, 100 - used);
  const level =
    w.alert_level || (used >= critAt ? "critical" : used >= warnAt ? "warn" : null);
  // Stale snapshot after a later sync failure still shows last known bar + error mark
  const cls = hasError
    ? "stale"
    : level === "critical"
      ? "hot"
      : level === "warn"
        ? "warm"
        : "ok";
  const end = w.period_end ? String(w.period_end).replace("T", " ").replace("Z", " UTC") : "";
  const parts = (w.breakdown || [])
    .map((b) => `${b.product || b.product_code}: ${Number(b.usage_percent || 0).toFixed(1)}%`)
    .join(" · ");
  const title = [
    `已用 ${used.toFixed(1)}% / 剩余 ${rem.toFixed(1)}%`,
    level ? `告警 ${level}（≥${level === "critical" ? critAt : warnAt}%）` : "",
    end ? `重置 ${end}` : "",
    parts,
    hasError ? `最近同步失败: ${w.error}` : "",
  ]
    .filter(Boolean)
    .join("\n");
  return `
    <div class="weekly ${cls}" title="${escapeHtml(title)}">
      <div class="weekly-top">
        <span class="weekly-pct">${used.toFixed(1)}%${level ? " ⚠" : ""}${hasError ? " !" : ""}</span>
        <span class="usage-sub">剩 ${rem.toFixed(0)}%</span>
      </div>
      <div class="weekly-bar"><i style="width:${Math.min(100, Math.max(0, used))}%"></i></div>
      <div class="usage-sub">${
        hasError
          ? `<span class="weekly-sync-err">同步失败</span>`
          : end
            ? "至 " + end.slice(0, 16)
            : ""
      }</div>
    </div>`;
}

function siteBindingsHtml(bindings) {
  const list = Array.isArray(bindings) ? bindings : [];
  if (!list.length) return `<span class="usage-sub">-</span>`;
  return list
    .map((b) => {
      const st = (b.last_sync_status || "").toLowerCase();
      const ok = st === "ok" || st === "synced";
      const err = st === "error" || st === "failed";
      const cls = ok ? "ok" : err ? "err" : "";
      const title = [
        b.site_name,
        b.adapter,
        b.last_sync_at || "",
        b.last_sync_error || "",
      ]
        .filter(Boolean)
        .join(" · ");
      return `<span class="site-pill ${cls}" title="${escapeHtml(title)}">${escapeHtml(
        b.site_name || "#" + b.site_id
      )}</span>`;
    })
    .join("");
}

function showAuthGate(show) {
  const gate = $("authGate");
  const shell = $("appShell");
  if (!gate) return;
  if (show) {
    gate.classList.remove("hidden");
    if (shell) shell.style.visibility = "hidden";
  } else {
    gate.classList.add("hidden");
    if (shell) shell.style.visibility = "";
  }
}

function showWizard(show) {
  const wiz = $("wizard");
  if (!wiz) return;
  if (show) wiz.classList.remove("hidden");
  else wiz.classList.add("hidden");
}

function switchView(name) {
  document.querySelectorAll(".view").forEach((el) => el.classList.remove("active"));
  document.querySelectorAll(".nav-item").forEach((el) => {
    el.classList.toggle("active", el.dataset.view === name);
  });
  const view = $("view-" + name);
  if (view) view.classList.add("active");
  const meta = VIEW_META[name] || VIEW_META.dashboard;
  if ($("viewTitle")) $("viewTitle").textContent = meta.title;
  if ($("viewSub")) $("viewSub").textContent = meta.sub;
  if ($("viewEyebrow")) $("viewEyebrow").textContent = meta.eyebrow || "GCM";
  if (name === "sites") loadSites().catch((e) => msg(e.message, true));
  if (name === "settings") loadSettings().catch((e) => msg(e.message, true));
  if (name === "usage") loadUsageView().catch((e) => msg(e.message, true));
  if (name === "accounts") loadAccounts().catch((e) => msg(e.message, true));
  if (name === "register") loadRegisterHub().catch((e) => msg(e.message, true));
  if (name === "dashboard") reloadDashboard().catch((e) => msg(e.message, true));
}

function fmtSec(sec) {
  const s = Math.max(0, Number(sec) || 0);
  if (s <= 0) return "—";
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.ceil(s / 60)}m`;
  return `${(s / 3600).toFixed(1)}h`;
}

async function loadRegisterHub() {
  const data = await api("/api/register/hub");
  const c = data.counts || {};
  if ($("regFreeUsable")) $("regFreeUsable").textContent = c.free_usable ?? "-";
  if ($("regFreeExhausted")) $("regFreeExhausted").textContent = c.free_exhausted ?? "-";
  if ($("regFreeTotal")) $("regFreeTotal").textContent = c.free_total ?? "-";
  if ($("regSgActive")) $("regSgActive").textContent = c.supergrok_active ?? "-";
  if ($("regDaily")) {
    const max = data.max_daily || 0;
    $("regDaily").textContent = max ? `${data.daily ?? 0}/${max}` : String(data.daily ?? 0);
  }
  if ($("regCooldown")) $("regCooldown").textContent = fmtSec(data.cooldown_left_sec);

  const plan = data.plan || {};
  if ($("regPlanReason")) {
    $("regPlanReason").textContent = plan.reason || data.quiet_reason || "—";
  }
  if ($("regRunningBadge")) {
    $("regRunningBadge").textContent = data.running
      ? "● 注册中"
      : data.enabled
        ? "自动补号：开"
        : "自动补号：关";
    $("regRunningBadge").style.color = data.running ? "#fbbf24" : data.enabled ? "#6ee7b7" : "#94a3b8";
  }
  if ($("regPathBox")) {
    const ready = data.register_ready ? "就绪" : "未找到注册机";
    $("regPathBox").innerHTML =
      `<strong>注册机路径</strong>：<code>${escapeHtml(data.register_root || data.cpa_xai_path || "—")}</code>` +
      `<br/>状态：${escapeHtml(ready)}` +
      (data.quiet ? `<br/>静默时段：${escapeHtml(data.quiet_reason || "是")}` : "");
  }
  const cfg = data.config || {};
  if ($("regConfigBox")) {
    $("regConfigBox").innerHTML = [
      `自动补号：<b>${data.enabled ? "开启" : "关闭"}</b>`,
      `下限 MIN：<b>${cfg.min_free ?? "-"}</b> · 目标 TARGET：<b>${cfg.target_free ?? "-"}</b>`,
      `每批 BATCH：<b>${cfg.batch ?? "-"}</b> · 检查间隔：<b>${fmtSec(cfg.interval_sec)}</b>`,
      `冷却：<b>${fmtSec(cfg.cooldown_sec || data.cooldown_sec)}</b> · 日上限：<b>${data.max_daily ?? "-"}</b>`,
      `导入：${cfg.import ? "是" : "否"} · 上传中转：${cfg.upload ? "是" : "否"}`,
      `静默：${cfg.quiet_hours_enabled ? `${cfg.quiet_start}:00–${cfg.quiet_end}:00` : "关"}`,
      plan.should_run
        ? `<span style="color:#6ee7b7">当前会触发补号 · batch ${plan.batch}</span>`
        : `<span style="color:#94a3b8">当前不触发：${escapeHtml(plan.reason || "—")}</span>`,
    ].join("<br/>");
  }

  const tbody = $("regFreeTbody");
  if (tbody) {
    const rows = data.free_accounts || [];
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="hint">暂无 Free 账号</td></tr>`;
    } else {
      tbody.innerHTML = rows
        .map((r) => {
          const hold =
            r.hold_left_sec > 0 ? fmtSec(r.hold_left_sec) : r.auto_disabled ? "冷却中" : "—";
          return `<tr>
            <td><code>${escapeHtml(r.email || "")}</code></td>
            <td>${badge(r.status)}</td>
            <td>${r.enabled ? "是" : "否"}</td>
            <td>${escapeHtml(hold)}</td>
            <td class="hint">${escapeHtml((r.last_error || "").slice(0, 80))}</td>
          </tr>`;
        })
        .join("");
    }
  }
  if ($("regLogPath")) $("regLogPath").textContent = data.log_path || "";
  if ($("regLogTail")) {
    $("regLogTail").textContent = data.log_tail || (data.log_exists ? "(空)" : "暂无日志");
  }
  return data;
}

async function runRegister(force) {
  const note = $("regActionMsg");
  const label = force ? "强制补号" : "策略补号";
  msg(`${label}启动中…（可能弹出 Chrome）`);
  if (note) note.textContent = `${label}进行中，请稍候…`;
  try {
    const r = await api(`/api/auto-register/run?force=${force ? "true" : "false"}`, {
      method: "POST",
    });
    const line = r.ran
      ? `${label}${r.ok ? "完成" : "结束"} · batch ${r.batch ?? "?"} · ${r.reason || ""}`
      : `未执行：${r.reason || "条件不满足"}`;
    msg(line, !!(r.ran && !r.ok));
    if (note) note.textContent = line;
    await loadRegisterHub();
    await loadAccounts().catch(() => {});
  } catch (e) {
    msg(String(e.message || e), true);
    if (note) note.textContent = String(e.message || e);
  }
}

async function importLatestRegister() {
  const note = $("regActionMsg");
  msg("导入最新注册结果…");
  try {
    const r = await api("/api/register/import-latest?upload=true", { method: "POST" });
    const emails = (r.emails || []).length;
    const imp = r.import_accounts || {};
    const line = r.error
      ? `导入跳过：${r.error}`
      : `导入完成 · 账号 +${imp.imported || 0} 更新 ${imp.updated || 0} · 文件内 ${emails} 行`;
    msg(line, !!r.error);
    if (note) note.textContent = line;
    await loadRegisterHub();
    await loadAccounts().catch(() => {});
  } catch (e) {
    msg(String(e.message || e), true);
    if (note) note.textContent = String(e.message || e);
  }
}

function adapterByType(type) {
  return (state.adapters || []).find((a) => a.type === type) || null;
}

function renderSchemaFields(containerId, adapterType, values = {}) {
  const box = $(containerId);
  if (!box) return;
  const ad = adapterByType(adapterType);
  const schema = (ad && ad.schema) || [];
  if (!schema.length) {
    box.innerHTML = `<p class="hint">该适配器无额外字段</p>`;
    return;
  }
  box.innerHTML = schema
    .map((f) => {
      const key = f.key;
      const val = values[key] != null ? values[key] : "";
      const type = f.type === "password" ? "password" : f.type === "number" ? "number" : "text";
      const ph = f.placeholder || "";
      const req = f.required ? "required" : "";
      return `<label class="field">${escapeHtml(f.label || key)}
        <input data-cfg="${escapeHtml(key)}" type="${type}" value="${escapeHtml(String(val))}"
          placeholder="${escapeHtml(ph)}" ${req} autocomplete="off" />
      </label>`;
    })
    .join("");
}

function collectSchemaFields(containerId) {
  const box = $(containerId);
  if (!box) return {};
  const cfg = {};
  box.querySelectorAll("[data-cfg]").forEach((inp) => {
    const k = inp.getAttribute("data-cfg");
    let v = inp.value;
    if (inp.type === "number" && v !== "") v = Number(v);
    cfg[k] = v;
  });
  return cfg;
}

function fillAdapterSelect(selectId, selected) {
  const sel = $(selectId);
  if (!sel) return;
  const items = state.adapters || [];
  sel.innerHTML = items
    .map(
      (a) =>
        `<option value="${escapeHtml(a.type)}" ${a.type === selected ? "selected" : ""}>${escapeHtml(
          a.name || a.type
        )}</option>`
    )
    .join("");
}

function updateAdapterHelp(adapterType) {
  const el = $("adapterHelp");
  if (!el) return;
  const ad = adapterByType(adapterType);
  if (!ad) {
    el.textContent = "";
    return;
  }
  el.innerHTML = `<strong>${escapeHtml(ad.name)}</strong><br/>${escapeHtml(ad.description || "")}`;
}

/* ── Auth / bootstrap ─────────────────────────────────────────── */

async function checkAuth() {
  const headers = {};
  if (getToken()) headers["X-Panel-Token"] = getToken();
  const res = await fetch("/api/auth/check", { headers });
  const data = await res.json().catch(() => ({}));
  if (!data.required) {
    showAuthGate(false);
    return true;
  }
  if (data.ok) {
    showAuthGate(false);
    return true;
  }
  showAuthGate(true);
  return false;
}

async function doAuth() {
  const token = ($("authToken") && $("authToken").value.trim()) || "";
  setToken(token);
  $("authErr").textContent = "";
  try {
    const ok = await checkAuth();
    if (!ok) {
      $("authErr").textContent = "令牌无效";
      return;
    }
    await bootstrapApp();
  } catch (e) {
    $("authErr").textContent = String(e.message || e);
  }
}

async function bootstrapApp() {
  const settings = await api("/api/settings");
  state.settings = settings;
  state.adapters = settings.adapters || [];
  state.sites = settings.sites || [];
  state.activeSite = settings.active_site || null;
  state.ready = true;

  if ($("brandTitle")) $("brandTitle").textContent = "GCM";
  if ($("brandSub")) $("brandSub").textContent = settings.app_name || "Credential Manager";
  if ($("versionLabel"))
    $("versionLabel").textContent = `v${settings.app_version || "2.0"}`;
  updateActiveSiteLabel();

  fillAdapterSelect("siteAdapter", "cliproxy_management");
  fillAdapterSelect("wizAdapter", "cliproxy_management");
  renderSchemaFields("siteFields", $("siteAdapter")?.value || "cliproxy_management");
  renderSchemaFields("wizFields", $("wizAdapter")?.value || "cliproxy_management");
  updateAdapterHelp($("siteAdapter")?.value || "cliproxy_management");

  const needWizard =
    !settings.setup_completed && (!state.sites || state.sites.length === 0);
  // also show wizard if only auto local default and no setup
  const onlyLocal =
    state.sites.length === 1 &&
    state.sites[0].adapter === "local_files" &&
    !settings.setup_completed;
  if (needWizard || onlyLocal) {
    showWizard(true);
  } else {
    showWizard(false);
  }

  applySettingsForm(settings);
  await reload();
}

function updateActiveSiteLabel() {
  const s = state.activeSite;
  if ($("activeSiteLabel")) {
    $("activeSiteLabel").textContent = s
      ? `活跃站点：${s.name || s.adapter} (${s.adapter})`
      : "活跃站点：未配置";
  }
  if ($("cpaBase")) {
    $("cpaBase").textContent = s
      ? `${s.name || ""} · ${s.base_url || s.adapter || ""}`
      : "未配置中转站点";
  }
}

/* ── Dashboard / overview ─────────────────────────────────────── */

async function loadOverview() {
  const o = await api("/api/overview");
  if ($("statTotal")) $("statTotal").textContent = o.local?.total ?? "-";
  if ($("statActive")) $("statActive").textContent = o.local?.active ?? "-";
  if ($("statDead")) $("statDead").textContent = o.local?.dead ?? "-";
  if ($("statRemote")) $("statRemote").textContent = o.remote_error ? "ERR" : o.remote_files ?? "-";
  const byType = o.by_type || {};
  if ($("statTypeSG")) $("statTypeSG").textContent = byType.supergrok ?? 0;
  if ($("statTypeFree")) $("statTypeFree").textContent = byType.free ?? 0;
  if ($("statTypeTeam")) $("statTypeTeam").textContent = byType.team ?? 0;
  if (o.active_site) {
    state.activeSite = o.active_site;
    updateActiveSiteLabel();
  }
  if ($("dashSite")) {
    const s = o.active_site;
    if (!s) {
      $("dashSite").textContent = "尚未配置中转站点，请到「中转站点」添加。";
    } else {
      $("dashSite").innerHTML = `
        <div><strong>${escapeHtml(s.name)}</strong> ${s.is_default ? '<span class="tag">默认</span>' : ""}</div>
        <div class="site-meta">适配器：${escapeHtml(s.adapter)}</div>
        <div class="site-meta">${escapeHtml(s.base_url || "")}</div>
        <div class="site-meta">写入模式：${escapeHtml(o.write_sites_mode || "default")}</div>
        ${o.remote_error ? `<div style="color:#fca5a5">远端：${escapeHtml(o.remote_error)}</div>` : `<div>远端凭证：${o.remote_files ?? "-"}</div>`}
      `;
    }
  }
  if (o.remote_error && o.active_site) {
    // non-blocking notice
  }
  if (o.app_name && $("brandSub")) $("brandSub").textContent = o.app_name;
  return o;
}

function applyAlertBanner(data) {
  const el = $("alertBanner");
  if (!el) return;
  const alerts = (data && data.alerts) || [];
  if (!alerts.length) {
    el.className = "alert-banner hidden";
    el.textContent = "";
    return;
  }
  const crit = alerts.filter((a) => a.level === "critical");
  const warn = alerts.filter((a) => a.level === "warn");
  const parts = [];
  if (crit.length) {
    parts.push("严重 " + crit.map((a) => `${a.email} ${a.usage_percent}%`).join(" · "));
  }
  if (warn.length) {
    parts.push("警告 " + warn.map((a) => `${a.email} ${a.usage_percent}%`).join(" · "));
  }
  el.className = "alert-banner" + (crit.length ? " critical" : "");
  el.textContent = "额度告警： " + parts.join(" ｜ ");
}

function renderRecommendList(boxId, data) {
  const box = $(boxId);
  if (!box) return;
  const rec = (data && data.recommend) || data || {};
  const items = rec.items || [];
  const bestEmail = rec.best && rec.best.email;
  if (!items.length) {
    box.innerHTML = `<span class="usage-sub">暂无推荐（先刷新周额度）</span>`;
    return;
  }
  box.innerHTML = items
    .map((it) => {
      const rem =
        it.remaining_percent != null ? `${Number(it.remaining_percent).toFixed(0)}%` : "—";
      const used =
        it.usage_percent != null ? `${Number(it.usage_percent).toFixed(0)}%` : "—";
      const isBest = it.email === bestEmail && it.eligible;
      const cls = ["rec-chip", isBest ? "best" : "", it.eligible ? "" : "muted"]
        .filter(Boolean)
        .join(" ");
      const typeHtml = typeBadge(it, true);
      return `<div class="${cls}" title="${escapeHtml(it.reason || "")}">
      ${isBest ? '<span class="tag">首选</span>' : ""}
      ${typeHtml}
      <span>${escapeHtml(it.email)}</span>
      <span class="pct">剩 ${rem} · 用 ${used}</span>
    </div>`;
    })
    .join("");
}

function applyRecommend(data) {
  const note = $("recommendNote");
  const rec = (data && data.recommend) || {};
  if (note && rec.note) note.textContent = rec.note;
  renderRecommendList("recommendList", data);
}

function applyUsageTotals(data) {
  const t = (data && data.totals) || {};
  if ($("statUsage1h")) $("statUsage1h").textContent = `${t.success_1h ?? 0}/${t.failed_1h ?? 0}`;
  if ($("statUsageAll")) $("statUsageAll").textContent = `${t.success ?? 0}/${t.failed ?? 0}`;
  if ($("statWeekly")) {
    if (t.weekly_avg_usage_percent != null) {
      $("statWeekly").textContent = `${t.weekly_avg_usage_percent}% · ${t.weekly_known ?? 0}号`;
    } else {
      $("statWeekly").textContent = "未同步";
    }
  }
  if ($("statAlerts")) {
    const w = t.alerts_warn ?? 0;
    const c = t.alerts_critical ?? 0;
    $("statAlerts").textContent = c || w ? `${c}严重/${w}警告` : "0";
  }
  if ($("usageNote") && data && data.note) $("usageNote").textContent = data.note;
  applyAlertBanner(data);
  applyRecommend(data);
}

async function loadUsage(refresh = false, weekly = false) {
  const qs = new URLSearchParams();
  if (refresh) qs.set("refresh", "true");
  if (weekly) qs.set("weekly", "true");
  qs.set("sort", currentSort());
  const data = await api("/api/usage?" + qs.toString());
  applyUsageTotals(data);
  return data;
}

async function loadUsageView() {
  const data = await loadUsage(false, false);
  renderRecommendList("recommendList2", data);
  const detail = $("usageDetail");
  if (detail) {
    const items = data.items || [];
    if (!items.length) {
      detail.textContent = "暂无账号";
      return;
    }
    detail.innerHTML = `<div class="table-wrap"><table>
      <thead><tr><th>邮箱</th><th>状态</th><th>周额度</th><th>中转累计</th><th>近1h</th></tr></thead>
      <tbody>${items
        .map((u) => {
          const weekly = u.weekly || {};
          return `<tr>
            <td>${escapeHtml(u.email)}</td>
            <td>${badge(u.status)}</td>
            <td>${weeklyBarHtml(weekly, data.thresholds)}</td>
            <td>${u.success ?? 0} / ${u.failed ?? 0}</td>
            <td>${u.success_1h ?? 0} / ${u.failed_1h ?? 0}</td>
          </tr>`;
        })
        .join("")}</tbody></table></div>`;
  }
}

function applyTypeStats(items) {
  const list = Array.isArray(items) ? items : [];
  let sg = 0,
    free = 0,
    team = 0;
  for (const a of list) {
    const t = String(a.account_type || "").toLowerCase();
    if (t === "supergrok") sg += 1;
    else if (t === "team") team += 1;
    else if (t === "free") free += 1;
  }
  if ($("statTypeSG")) $("statTypeSG").textContent = String(sg);
  if ($("statTypeFree")) $("statTypeFree").textContent = String(free);
  if ($("statTypeTeam")) $("statTypeTeam").textContent = String(team);
}

async function loadAccounts() {
  if (!$("tbody")) return;
  const q = ($("q") && $("q").value.trim()) || "";
  const status = ($("statusFilter") && $("statusFilter").value) || "";
  const qs = new URLSearchParams();
  if (q) qs.set("q", q);
  if (status) qs.set("status", status);

  const usageQs = new URLSearchParams({ sort: currentSort() });
  const [data, usageData] = await Promise.all([
    api("/api/accounts?" + qs.toString()),
    api("/api/usage?" + usageQs.toString()).catch(() => ({ items: [] })),
  ]);

  const usageByEmail = {};
  for (const u of usageData.items || []) {
    if (u.email) usageByEmail[u.email] = u;
  }
  applyUsageTotals(usageData);
  const thresholds = usageData.thresholds || {};
  const bestEmail = usageData.recommend?.best?.email;

  let accountItems = data.items || [];
  applyTypeStats(accountItems);
  const usageOrder = (usageData.items || []).map((u) => u.email).filter(Boolean);
  if (usageOrder.length) {
    const rank = Object.fromEntries(usageOrder.map((e, i) => [e, i]));
    accountItems = [...accountItems].sort((a, b) => {
      const ra = rank[a.email] ?? 9999;
      const rb = rank[b.email] ?? 9999;
      return ra - rb;
    });
  }

  const tbody = $("tbody");
  tbody.innerHTML = "";
  for (const a of accountItems) {
    const u = usageByEmail[a.email] || {};
    const s1h = u.success_1h ?? a.usage_success_1h ?? 0;
    const f1h = u.failed_1h ?? a.usage_failed_1h ?? 0;
    const buckets = u.recent_requests || [];
    const weekly = u.weekly || {
      usage_percent: a.weekly_usage_pct >= 0 ? a.weekly_usage_pct : null,
      remaining_percent: a.weekly_remaining_pct >= 0 ? a.weekly_remaining_pct : null,
      period_end: a.weekly_period_end || "",
      error: a.weekly_error || "",
    };
    const level = weekly.alert_level;
    const tr = document.createElement("tr");
    if (level === "critical") tr.classList.add("row-alert-critical");
    else if (level === "warn") tr.classList.add("row-alert-warn");
    if (bestEmail && a.email === bestEmail) tr.classList.add("row-best");
    const bestTag =
      bestEmail && a.email === bestEmail
        ? `<span class="tag" style="margin-left:6px">首选</span>`
        : "";
    tr.innerHTML = `
      <td>
        <div class="email-line">
          <span class="email-text">${escapeHtml(a.email)}</span>
          ${typeBadge(a)}
          ${bestTag}
        </div>
        <div style="color:#93a0b8;font-size:11px">${escapeHtml(a.label || a.cpa_name || "")}</div>
      </td>
      <td>${typeBadge(a)}</td>
      <td>${badge(a.status)}</td>
      <td>${remainText(a.access_exp)}</td>
      <td class="usage-cell">${weeklyBarHtml(weekly, thresholds)}</td>
      <td class="usage-cell">${siteBindingsHtml(a.site_bindings)}</td>
      <td class="usage-cell">${a.cpa_success || 0} / ${a.cpa_failed || 0}</td>
      <td class="usage-cell">
        <div>${s1h} / ${f1h}</div>
        <div class="usage-sub">成功/失败</div>
        ${sparkHtml(buckets)}
      </td>
      <td>${a.has_password ? "有" : "无"}</td>
      <td class="ops">
        <button class="btn sm" data-act="refresh" data-email="${escapeHtml(a.email)}">续期</button>
        <button class="btn sm" data-act="mint" data-email="${escapeHtml(a.email)}">Mint</button>
        <button class="btn sm" data-act="upload" data-email="${escapeHtml(a.email)}">上传</button>
        <button class="btn sm danger" data-act="del" data-email="${escapeHtml(a.email)}">删除</button>
      </td>
    `;
    tbody.appendChild(tr);
  }
}

async function classifyTypes() {
  const note = $("typeClassifyMsg");
  msg("识别账号类型中…");
  try {
    const r = await api("/api/accounts/classify-types", { method: "POST" });
    const line = `类型识别 ok ${r.ok ?? 0} · fail ${r.fail ?? 0} · 跳过 ${r.skipped ?? 0}`;
    msg(line);
    if (note) note.textContent = line;
    await loadAccounts();
  } catch (e) {
    msg(String(e.message || e), true);
    if (note) note.textContent = String(e.message || e);
  }
}

async function loadEvents() {
  if (!$("events")) return;
  const data = await api("/api/events?limit=40");
  $("events").innerHTML = (data.items || [])
    .map(
      (e) =>
        `<div class="event"><span class="lv-${e.level}">[${e.level}]</span> ${escapeHtml(
          e.created_at
        )} ${escapeHtml(e.source)} ${escapeHtml(e.email || "")} — ${escapeHtml(
          e.message
        )}</div>`
    )
    .join("");
}

async function reloadDashboard() {
  await Promise.all([loadOverview(), loadUsage(false), loadEvents()]);
}

async function reload() {
  await Promise.all([
    loadOverview(),
    loadAccounts().catch(() => {}),
    loadEvents(),
    loadUsage(false).catch(() => {}),
  ]);
}

/* ── Sites ────────────────────────────────────────────────────── */

async function loadSites() {
  const data = await api("/api/sites");
  state.sites = data.items || [];
  state.activeSite = data.active || null;
  state.adapters = data.adapters || state.adapters;
  updateActiveSiteLabel();
  fillAdapterSelect("siteAdapter", $("siteAdapter")?.value || "cliproxy_management");

  const box = $("sitesList");
  if (!box) return;
  if (!state.sites.length) {
    box.innerHTML = `<p class="hint">暂无站点。右侧添加一个中转，或使用本地文件导出。</p>`;
    return;
  }
  box.innerHTML = state.sites
    .map((s) => {
      const def = s.is_default ? '<span class="tag">默认</span>' : "";
      const en = s.enabled ? "" : '<span class="badge disabled">disabled</span>';
      const testMsg = s.last_test_message
        ? `<div class="site-meta">上次测试：${s.last_test_ok ? "✓" : "✗"} ${escapeHtml(
            s.last_test_message
          )}</div>`
        : "";
      return `<div class="site-card ${s.is_default ? "default" : ""}" data-id="${s.id}">
        <div class="site-card-h">
          <div>
            <h3>${escapeHtml(s.name)} ${def} ${en}</h3>
            <div class="site-meta">${escapeHtml(s.adapter)} · ${escapeHtml(s.base_url || "")}</div>
            ${s.notes ? `<div class="site-meta">${escapeHtml(s.notes)}</div>` : ""}
            ${testMsg}
          </div>
        </div>
        <div class="site-actions">
          <button class="btn sm" data-site="default" data-id="${s.id}">设为默认</button>
          <button class="btn sm" data-site="test" data-id="${s.id}">测试连接</button>
          <button class="btn sm" data-site="sync" data-id="${s.id}">同步</button>
          <button class="btn sm" data-site="push" data-id="${s.id}">推送全部</button>
          <button class="btn sm" data-site="edit" data-id="${s.id}">编辑</button>
          <button class="btn sm danger" data-site="del" data-id="${s.id}">删除</button>
        </div>
      </div>`;
    })
    .join("");
}

function resetSiteForm() {
  if ($("siteEditId")) $("siteEditId").value = "";
  if ($("siteFormTitle")) $("siteFormTitle").textContent = "添加站点";
  if ($("siteName")) $("siteName").value = "";
  if ($("siteNotes")) $("siteNotes").value = "";
  if ($("siteDefault")) $("siteDefault").checked = false;
  if ($("siteEnabled")) $("siteEnabled").checked = true;
  if ($("siteAdapter")) $("siteAdapter").value = "cliproxy_management";
  renderSchemaFields("siteFields", "cliproxy_management");
  updateAdapterHelp("cliproxy_management");
  if ($("siteFormMsg")) $("siteFormMsg").textContent = "";
}

function editSite(id) {
  const s = state.sites.find((x) => String(x.id) === String(id));
  if (!s) return;
  $("siteEditId").value = String(s.id);
  $("siteFormTitle").textContent = "编辑站点 #" + s.id;
  $("siteName").value = s.name || "";
  $("siteNotes").value = s.notes || "";
  $("siteDefault").checked = !!s.is_default;
  $("siteEnabled").checked = !!s.enabled;
  $("siteAdapter").value = s.adapter || "cliproxy_management";
  renderSchemaFields("siteFields", s.adapter, s.config || {});
  updateAdapterHelp(s.adapter);
  // secrets are masked; leave password fields empty unless user re-enters
  const box = $("siteFields");
  if (box) {
    box.querySelectorAll('input[type="password"]').forEach((inp) => {
      inp.value = "";
      inp.placeholder = "留空保持原密钥";
    });
  }
}

async function saveSite() {
  const editId = ($("siteEditId") && $("siteEditId").value) || "";
  const body = {
    name: ($("siteName") && $("siteName").value.trim()) || "Site",
    adapter: ($("siteAdapter") && $("siteAdapter").value) || "cliproxy_management",
    config: collectSchemaFields("siteFields"),
    enabled: $("siteEnabled") ? $("siteEnabled").checked : true,
    notes: ($("siteNotes") && $("siteNotes").value) || "",
  };
  try {
    if (editId) {
      await api("/api/sites/" + editId, {
        method: "PATCH",
        body: JSON.stringify({
          name: body.name,
          adapter: body.adapter,
          config: body.config,
          enabled: body.enabled,
          notes: body.notes,
        }),
      });
      if ($("siteDefault") && $("siteDefault").checked) {
        await api("/api/sites/" + editId + "/default", { method: "POST" });
      }
      msg("站点已更新");
    } else {
      body.is_default = $("siteDefault") ? $("siteDefault").checked : false;
      await api("/api/sites", { method: "POST", body: JSON.stringify(body) });
      msg("站点已创建");
    }
    if ($("siteFormMsg")) $("siteFormMsg").textContent = "已保存";
    resetSiteForm();
    await loadSites();
    await loadOverview();
  } catch (e) {
    if ($("siteFormMsg")) $("siteFormMsg").textContent = String(e.message || e);
    msg(String(e.message || e), true);
  }
}

async function onSiteAction(act, id) {
  try {
    if (act === "default") {
      await api("/api/sites/" + id + "/default", { method: "POST" });
      msg("已设为默认活跃站");
    } else if (act === "test") {
      msg("测试连接中…");
      const r = await api("/api/sites/" + id + "/test", { method: "POST" });
      msg(r.ok ? `连接成功：${r.message || "ok"}` : `失败：${r.message || "error"}`, !r.ok);
    } else if (act === "sync") {
      msg("同步站点中…");
      const r = await api("/api/sites/" + id + "/sync", { method: "POST" });
      msg(`已同步 ${r.remote_files ?? 0} 个远端凭证`);
    } else if (act === "push") {
      if (!confirm("将本地有 auth_cache 的账号全部推送到该站点？")) return;
      msg("推送中…");
      const r = await api("/api/sites/" + id + "/push-all", { method: "POST" });
      msg(`推送完成 ok=${r.ok} fail=${r.fail} skip=${r.skipped}`);
    } else if (act === "edit") {
      editSite(id);
      return;
    } else if (act === "del") {
      if (!confirm("删除该站点？绑定记录会一并清除。")) return;
      await api("/api/sites/" + id, { method: "DELETE" });
      msg("站点已删除");
    }
    await loadSites();
    await loadOverview();
  } catch (e) {
    msg(String(e.message || e), true);
  }
}

/* ── Settings / export ────────────────────────────────────────── */

function applySettingsForm(s) {
  if (!s) return;
  if ($("setWriteMode")) $("setWriteMode").value = s.write_sites_mode || "default";
  if ($("setWarn")) $("setWarn").value = s.alert_warn_pct ?? 80;
  if ($("setCrit")) $("setCrit").value = s.alert_critical_pct ?? 95;
  if ($("setNotify")) $("setNotify").checked = !!s.enable_desktop_notify;
  if ($("setTgChat")) $("setTgChat").value = s.telegram_chat_id || "";
  if ($("setWebhook")) $("setWebhook").value = s.alert_webhook_url || "";
  if ($("setTgToken")) {
    $("setTgToken").value = "";
    $("setTgToken").placeholder = s.telegram_bot_token_set
      ? `已配置 ${s.telegram_bot_token_masked || "****"} · 留空不改`
      : "123456:ABC… 留空不改";
  }
  if ($("aboutText")) {
    $("aboutText").textContent = `${s.app_name || "GCM"} v${s.app_version || ""} — 可接入任意兼容中转站的本地账号池。`;
  }
  // remint status
  const rs = $("remintStatus");
  if (rs) {
    const coolH = Math.round((s.remint_cooldown_sec || 0) / 3600);
    const openH = Math.round((s.remint_circuit_open_sec || 0) / 3600);
    const circuits = s.remint_open_circuits || [];
    const quiet = s.remint_quiet_hours_enabled
      ? `静默 ${String(s.remint_quiet_start_hour).padStart(2, "0")}:00–${String(s.remint_quiet_end_hour).padStart(2, "0")}:00`
      : "静默关";
    rs.innerHTML = `<strong>自动 Remint 保险丝</strong><br/>
      开关：${s.auto_remint ? "开" : "关"} · 冷却 ${coolH}h · 连续失败 ${s.remint_max_failures} 次熔断 ${openH}h · ${quiet}<br/>
      当前熔断：${circuits.length ? circuits.map((c) => escapeHtml(c.email)).join(", ") : "无"}`;
  }
  // backups
  const bs = $("backupStatus");
  if (bs) {
    const last = s.backup_last_ok_at
      ? new Date(Number(s.backup_last_ok_at) * 1000).toLocaleString()
      : "尚未备份";
    bs.textContent = `自动备份：${s.enable_backup_worker ? "开" : "关"} · 间隔 ${Math.round((s.backup_interval_sec || 86400) / 3600)}h · 保留 ${s.backup_keep || 14} 份 · 上次 ${last}`;
  }
  const bl = $("backupList");
  if (bl) {
    const items = s.backups || [];
    if (!items.length) bl.textContent = "暂无备份文件";
    else {
      bl.innerHTML = items
        .map((b) => {
          const t = new Date((b.mtime || 0) * 1000).toLocaleString();
          const kb = Math.round((b.size || 0) / 1024);
          return `<div>${escapeHtml(b.name)} · ${kb} KB · ${t}</div>`;
        })
        .join("");
    }
  }
}

async function loadSettings() {
  const s = await api("/api/settings");
  state.settings = s;
  state.sites = s.sites || state.sites;
  state.activeSite = s.active_site || state.activeSite;
  state.adapters = s.adapters || state.adapters;
  applySettingsForm(s);
  updateActiveSiteLabel();
}

async function saveSettings() {
  try {
    const body = {
      write_sites_mode: $("setWriteMode")?.value || "default",
      alert_warn_pct: Number($("setWarn")?.value || 80),
      alert_critical_pct: Number($("setCrit")?.value || 95),
      enable_desktop_notify: !!$("setNotify")?.checked,
    };
    const s = await api("/api/settings", { method: "PUT", body: JSON.stringify(body) });
    state.settings = s;
    applySettingsForm(s);
    if ($("setMsg")) $("setMsg").textContent = "已保存";
    msg("设置已保存");
  } catch (e) {
    if ($("setMsg")) $("setMsg").textContent = String(e.message || e);
    msg(String(e.message || e), true);
  }
}

async function saveAlerts() {
  try {
    const body = {
      telegram_chat_id: $("setTgChat")?.value.trim() || "",
      alert_webhook_url: $("setWebhook")?.value.trim() || "",
    };
    const tok = $("setTgToken")?.value.trim() || "";
    if (tok && !tok.startsWith("*")) body.telegram_bot_token = tok;
    const s = await api("/api/settings", { method: "PUT", body: JSON.stringify(body) });
    state.settings = s;
    applySettingsForm(s);
    if ($("alertMsg")) $("alertMsg").textContent = "告警通道已保存";
    msg("告警通道已保存");
  } catch (e) {
    if ($("alertMsg")) $("alertMsg").textContent = String(e.message || e);
    msg(String(e.message || e), true);
  }
}

async function testNotify() {
  try {
    msg("发送测试通知…");
    const r = await api("/api/notify/test", { method: "POST" });
    const parts = [
      r.desktop ? "桌面✓" : "桌面—",
      r.telegram ? "Telegram✓" : r.telegram_configured ? "Telegram✗" : "Telegram未配",
      r.webhook ? "Webhook✓" : r.webhook_configured ? "Webhook✗" : "Webhook未配",
    ];
    if ($("alertMsg")) $("alertMsg").textContent = parts.join(" · ");
    msg("测试结果：" + parts.join(" · "));
  } catch (e) {
    msg(String(e.message || e), true);
  }
}

async function backupNow() {
  try {
    msg("备份中…");
    const r = await api("/api/backups", { method: "POST" });
    msg(`备份完成 ${r.name || ""} (${Math.round((r.size || 0) / 1024)} KB)`);
    await loadSettings();
  } catch (e) {
    msg(String(e.message || e), true);
  }
}

async function remintResetAll() {
  if (!confirm("清除全部账号的 remint 冷却/熔断状态？")) return;
  try {
    const r = await api("/api/remint/reset", { method: "POST" });
    msg(`已清除 remint 状态 ${r.cleared} 项`);
    await loadSettings();
  } catch (e) {
    msg(String(e.message || e), true);
  }
}

async function doExport() {
  try {
    const data = await api("/api/export", {
      method: "POST",
      body: JSON.stringify({
        include_secrets: !!$("expSecrets")?.checked,
        include_passwords: !!$("expPasswords")?.checked,
      }),
    });
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `gcm-export-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(a.href);
    if ($("bundleMsg")) $("bundleMsg").textContent = "已下载导出文件";
    msg("导出完成");
  } catch (e) {
    msg(String(e.message || e), true);
  }
}

async function doImportBundle() {
  try {
    const raw = ($("importBundle") && $("importBundle").value.trim()) || "";
    if (!raw) throw new Error("请粘贴 JSON");
    const data = JSON.parse(raw);
    const r = await api("/api/import/bundle", {
      method: "POST",
      body: JSON.stringify(data),
    });
    if ($("bundleMsg"))
      $("bundleMsg").textContent = `导入站点 ${r.sites} · 账号 ${r.accounts}` +
        (r.errors?.length ? ` · 错误 ${r.errors.length}` : "");
    msg("Bundle 导入完成");
    await loadSites();
    await reload();
  } catch (e) {
    if ($("bundleMsg")) $("bundleMsg").textContent = String(e.message || e);
    msg(String(e.message || e), true);
  }
}

/* ── Wizard ───────────────────────────────────────────────────── */

async function saveWizard() {
  const skip = $("wizSkip") && $("wizSkip").checked;
  const wizMsg = $("wizMsg");
  try {
    if (!skip) {
      const body = {
        name: ($("wizName") && $("wizName").value.trim()) || "My Relay",
        adapter: ($("wizAdapter") && $("wizAdapter").value) || "cliproxy_management",
        config: collectSchemaFields("wizFields"),
        enabled: true,
        is_default: true,
        notes: "created by setup wizard",
      };
      await api("/api/sites", { method: "POST", body: JSON.stringify(body) });
    }
    await api("/api/settings", {
      method: "PUT",
      body: JSON.stringify({ setup_completed: true }),
    });
    if (wizMsg) wizMsg.textContent = "完成";
    showWizard(false);
    await bootstrapApp();
  } catch (e) {
    if (wizMsg) wizMsg.textContent = String(e.message || e);
  }
}

/* ── Account actions ──────────────────────────────────────────── */

async function refreshAll() {
  msg("批量续期中…");
  try {
    const r = await api("/api/refresh-all?force=false", { method: "POST" });
    msg(`续期完成 ok=${r.ok} fail=${r.fail} skipped=${r.skipped}`);
    await reload();
  } catch (e) {
    msg(String(e.message || e), true);
  }
}

async function mintBatch() {
  if (
    !confirm(
      "将对本地「有密码且状态异常」的账号执行 Mint（可能弹浏览器 / 需过验证码）。继续？"
    )
  )
    return;
  msg("批量 Mint 中，请留意浏览器窗口…");
  try {
    const r = await api("/api/mint-batch", { method: "POST", body: "{}" });
    msg(`Mint 完成 ok=${r.ok} fail=${r.fail}`);
    await reload();
  } catch (e) {
    msg(String(e.message || e), true);
  }
}

async function syncCpa() {
  msg("同步活跃站…");
  try {
    const r = await api("/api/sync", { method: "POST" });
    msg(`已同步远端 ${r.remote_files ?? 0} 个凭证${r.site_name ? " @ " + r.site_name : ""}`);
    await reload();
  } catch (e) {
    msg(String(e.message || e), true);
  }
}

async function refreshUsage() {
  // Weekly quota only — do NOT pull full CPA sync here (that is btnSync).
  msg("拉取官方周额度中…");
  try {
    const r = await api("/api/usage/weekly?force=true", { method: "POST" });
    const sync = r.sync || {};
    const usage = r.usage || r;
    applyUsageTotals(usage);
    if (document.querySelector(".nav-item.active")?.dataset?.view === "usage") {
      // re-render usage page from returned payload without a second network hop when possible
      try {
        await loadUsageView();
      } catch (_) {
        /* ignore */
      }
    }
    await loadAccounts();
    await loadOverview().catch(() => {});
    const ms = sync.elapsed_ms != null ? `${sync.elapsed_ms}ms` : "";
    const parts = [
      `周额度 ok ${sync.ok ?? 0}`,
      `fail ${sync.fail ?? 0}`,
      sync.skipped ? `跳过 ${sync.skipped}` : "",
      ms,
    ].filter(Boolean);
    msg(parts.join(" · "));
  } catch (e) {
    msg(String(e.message || e), true);
  }
}

async function onAction(email, act) {
  try {
    if (act === "refresh") {
      msg(`续期 ${email}…`);
      const r = await api(`/api/accounts/${encodeURIComponent(email)}/refresh`, {
        method: "POST",
      });
      msg(`${email} 续期成功，剩余 ${Math.floor((r.remain || 0) / 3600)}h`);
    } else if (act === "mint") {
      if (!confirm(`Mint ${email}？可能打开浏览器并需要过 Turnstile`)) return;
      msg(`Mint ${email}…`);
      await api(`/api/accounts/${encodeURIComponent(email)}/mint`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      msg(`${email} mint+上传成功`);
    } else if (act === "upload") {
      msg(`上传 ${email}…`);
      const r = await api(`/api/accounts/${encodeURIComponent(email)}/upload`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      const n = (r.sites || []).filter((x) => x.ok).length;
      msg(`${email} 已上传到 ${n} 个站点`);
    } else if (act === "del") {
      if (!confirm(`删除本地账号 ${email}？`)) return;
      const remote = confirm("同时从中转站点删除凭证？");
      await api(
        `/api/accounts/${encodeURIComponent(email)}?remote=${remote}`,
        { method: "DELETE" }
      );
      msg(`已删除 ${email}`);
    }
    await reload();
  } catch (e) {
    msg(String(e.message || e), true);
  }
}

async function doImport() {
  try {
    const r = await api("/api/import", {
      method: "POST",
      body: JSON.stringify({
        text: $("importText")?.value || "",
        default_proxy: $("defaultProxy")?.value || "",
      }),
    });
    msg(
      `导入完成 +${r.imported} 更新 ${r.updated}` +
        (r.errors?.length ? ` 错误 ${r.errors.length}` : "")
    );
    if ($("importText")) $("importText").value = "";
    await reload();
  } catch (e) {
    msg(String(e.message || e), true);
  }
}

async function doAuthJsonImport() {
  const note = $("authJsonMsg");
  try {
    const text = ($("authJsonText") && $("authJsonText").value.trim()) || "";
    if (!text) {
      msg("请粘贴 Auth JSON，或使用下方多文件选择", true);
      return;
    }
    const r = await api("/api/import/auth-json", {
      method: "POST",
      body: JSON.stringify({
        text,
        password: $("authJsonPassword")?.value || "",
        proxy: $("authJsonProxy")?.value || "",
        upload: !!($("authJsonUpload") && $("authJsonUpload").checked),
        label: "from-auth-json",
      }),
    });
    const line =
      `Auth JSON +${r.imported || 0} 更新 ${r.updated || 0} 上传 ${r.uploaded || 0}` +
      (r.errors?.length ? ` · 错误 ${r.errors.length}` : "");
    msg(line, !!(r.errors && r.errors.length && !(r.imported || r.updated)));
    if (note) {
      note.textContent =
        line +
        (r.errors?.length ? `\n${r.errors.slice(0, 5).join("\n")}` : "");
    }
    if ($("authJsonText")) $("authJsonText").value = "";
    await reload();
  } catch (e) {
    msg(String(e.message || e), true);
    if (note) note.textContent = String(e.message || e);
  }
}

async function doAuthJsonFiles(fileList) {
  const note = $("authJsonMsg");
  const files = Array.from(fileList || []);
  if (!files.length) return;
  try {
    const fd = new FormData();
    for (const f of files) fd.append("files", f);
    // FastAPI bool query/form: send as form fields
    fd.append("password", $("authJsonPassword")?.value || "");
    fd.append("proxy", $("authJsonProxy")?.value || "");
    fd.append("label", "from-auth-json");
    fd.append("upload", ($("authJsonUpload") && $("authJsonUpload").checked) ? "true" : "false");
    const headers = {};
    if (getToken()) headers["X-Panel-Token"] = getToken();
    const res = await fetch("/api/import/auth-json/files", {
      method: "POST",
      body: fd,
      headers,
    });
    const r = await res.json();
    if (!res.ok) throw new Error(r.detail || "auth-json import failed");
    const line =
      `Auth JSON 文件 +${r.imported || 0} 更新 ${r.updated || 0} 上传 ${r.uploaded || 0}` +
      (r.errors?.length ? ` · 错误 ${r.errors.length}` : "");
    msg(line, !!(r.errors && r.errors.length && !(r.imported || r.updated)));
    if (note) {
      note.textContent =
        line +
        (r.errors?.length ? `\n${r.errors.slice(0, 5).join("\n")}` : "");
    }
    await reload();
  } catch (e) {
    msg(String(e.message || e), true);
    if (note) note.textContent = String(e.message || e);
  }
}

async function addOne() {
  try {
    await api("/api/accounts", {
      method: "POST",
      body: JSON.stringify({
        email: $("oneEmail")?.value.trim() || "",
        password: $("onePassword")?.value || "",
        proxy: $("oneProxy")?.value.trim() || "",
        label: $("oneLabel")?.value.trim() || "",
      }),
    });
    msg("已保存账号");
    if ($("onePassword")) $("onePassword").value = "";
    await reload();
  } catch (e) {
    msg(String(e.message || e), true);
  }
}

/* ── Bind UI ──────────────────────────────────────────────────── */

function bind() {
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.onclick = () => switchView(btn.dataset.view);
  });

  if ($("btnAuth")) $("btnAuth").onclick = doAuth;
  if ($("authToken")) {
    $("authToken").onkeydown = (e) => {
      if (e.key === "Enter") doAuth();
    };
  }
  if ($("btnWizSave")) $("btnWizSave").onclick = saveWizard;
  if ($("wizAdapter")) {
    $("wizAdapter").onchange = () => {
      renderSchemaFields("wizFields", $("wizAdapter").value);
    };
  }

  if ($("btnReload")) $("btnReload").onclick = () => reload().catch((e) => msg(e.message, true));
  if ($("btnSync")) $("btnSync").onclick = syncCpa;
  if ($("btnUsage")) $("btnUsage").onclick = refreshUsage;
  if ($("btnUsage2")) $("btnUsage2").onclick = refreshUsage;
  if ($("btnRefreshAll")) $("btnRefreshAll").onclick = refreshAll;
  if ($("btnMintBatch")) $("btnMintBatch").onclick = mintBatch;
  if ($("btnImport")) $("btnImport").onclick = doImport;
  if ($("btnClassifyTypes")) $("btnClassifyTypes").onclick = classifyTypes;
  if ($("btnRegRun")) $("btnRegRun").onclick = () => runRegister(false);
  if ($("btnRegForce")) $("btnRegForce").onclick = () => {
    if (!confirm("强制补一批？将忽略可用 Free 数量门槛，并可能弹出 Chrome。")) return;
    runRegister(true);
  };
  if ($("btnRegImport")) $("btnRegImport").onclick = importLatestRegister;
  if ($("btnRegRefresh")) $("btnRegRefresh").onclick = () =>
    loadRegisterHub().catch((e) => msg(e.message, true));
  if ($("btnAuthJsonImport")) $("btnAuthJsonImport").onclick = doAuthJsonImport;
  if ($("fileAuthJson")) {
    $("fileAuthJson").onchange = async (e) => {
      const list = e.target.files;
      await doAuthJsonFiles(list);
      e.target.value = "";
    };
  }
  if ($("btnAdd")) $("btnAdd").onclick = addOne;
  if ($("q")) $("q").onkeydown = (e) => {
    if (e.key === "Enter") loadAccounts();
  };
  if ($("statusFilter")) $("statusFilter").onchange = () => loadAccounts();
  if ($("sortFilter")) $("sortFilter").onchange = () => loadAccounts();
  if ($("tbody")) {
    $("tbody").onclick = (e) => {
      const btn = e.target.closest("button[data-act]");
      if (!btn) return;
      onAction(btn.dataset.email, btn.dataset.act);
    };
  }
  if ($("fileImport")) {
    $("fileImport").onchange = async (e) => {
      const f = e.target.files?.[0];
      if (!f) return;
      const fd = new FormData();
      fd.append("file", f);
      try {
        const headers = {};
        if (getToken()) headers["X-Panel-Token"] = getToken();
        const res = await fetch("/api/import/file", { method: "POST", body: fd, headers });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "import failed");
        msg(`文件导入 +${data.imported} 更新 ${data.updated}`);
        await reload();
      } catch (err) {
        msg(String(err.message || err), true);
      }
    };
  }

  if ($("siteAdapter")) {
    $("siteAdapter").onchange = () => {
      renderSchemaFields("siteFields", $("siteAdapter").value);
      updateAdapterHelp($("siteAdapter").value);
    };
  }
  if ($("btnSiteSave")) $("btnSiteSave").onclick = saveSite;
  if ($("btnSiteReset")) $("btnSiteReset").onclick = resetSiteForm;
  if ($("sitesList")) {
    $("sitesList").onclick = (e) => {
      const btn = e.target.closest("button[data-site]");
      if (!btn) return;
      onSiteAction(btn.dataset.site, btn.dataset.id);
    };
  }

  if ($("btnSaveSettings")) $("btnSaveSettings").onclick = saveSettings;
  if ($("btnSaveAlerts")) $("btnSaveAlerts").onclick = saveAlerts;
  if ($("btnTestNotify")) $("btnTestNotify").onclick = testNotify;
  if ($("btnBackupNow")) $("btnBackupNow").onclick = backupNow;
  if ($("btnRemintReset")) $("btnRemintReset").onclick = remintResetAll;
  if ($("btnExport")) $("btnExport").onclick = doExport;
  if ($("btnImportBundle")) $("btnImportBundle").onclick = doImportBundle;
}

/* ── Boot ─────────────────────────────────────────────────────── */

bind();

(async () => {
  try {
    const ok = await checkAuth();
    if (ok) await bootstrapApp();
  } catch (e) {
    msg(String(e.message || e), true);
  }
})();

setInterval(() => {
  if (!state.ready) return;
  loadOverview().catch(() => {});
  loadEvents().catch(() => {});
  loadUsage(false).catch(() => {});
}, 15000);
