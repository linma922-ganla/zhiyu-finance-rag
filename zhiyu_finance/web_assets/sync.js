import { $, el, icon, button, detail, toast } from "./ui.js";

const hours = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
});
const labels = { success: "已完成", partial: "部分完成", error: "同步失败", idle: "本次启动后尚未同步" };
let state, timer, request = 0, updating = false, onFinish;
let days = 1, disconnected = false;

async function api(path, body) {
  const headers = { "X-Zhiyu-Client": "workbench" };
  const options = { headers, cache: "no-store", redirect: "error" };
  if (body) {
    headers["Content-Type"] = "application/json";
    options.method = "POST";
    options.body = JSON.stringify(body);
  }
  const response = await fetch("/api/sync" + path, options);
  const data = await response.json().catch(() => { throw Error("服务响应异常，请稍后再试。"); });
  if (!response.ok) throw Error(typeof data.detail === "string" ? data.detail : "请求失败，请稍后再试。");
  return data;
}

function updateControls() {
  const visible = !!state?.enabled && !disconnected;
  $("#sync-settings").hidden = !visible;
  $("#sync-progress").hidden = !visible || !state.running;
  const panel = $("#sync-panel");
  if (!panel) return;
  panel.hidden = !visible;
  if (!visible) return;

  const { configured, can_save, running, auto, interval, verifying, result, last_sync, message } = state;
  const blocked = updating || verifying || running;
  const badge = el("span", configured ? "badge" : "badge partial", configured ? "已配置" : "未配置");
  const auth = button(configured ? "更换 Token" : "配置 Token", "sync-action", tokenDialog, "check");
  auth.disabled = blocked;
  const description = state.token_source === "env" ? "正在使用环境配置，请在服务端更换 Token。" :
    !can_save ? "请在服务端配置金十 Token。" :
    configured ? "凭据由当前 Windows 账户加密保存。" : "先验证并保存金十 MCP Token，再同步新闻。";
  const authRow = el("div", "sync-row", el("div", "",
    el("h3", "", "金十数据", badge), el("small", "", description)));
  if (can_save) authRow.append(auth);

  const direct = state.direct !== false;
  const network = el("select", "filter");
  network.setAttribute("aria-label", "金十连接方式");
  network.add(new Option("直连（默认）", "direct"));
  network.add(new Option("系统代理", "proxy"));
  network.disabled = blocked;
  network.value = direct ? "direct" : "proxy";
  network.onchange = () => change("/settings", { auto, interval, direct: network.value === "direct" });
  const route = el("div", "sync-row", el("div", "", el("strong", "", "连接方式"),
    el("small", "", "仅用于金十新闻同步与 Token 验证。")), network);

  const toggle = button("", "auto-switch", () => change("/settings", { auto: !auto, interval, direct }));
  toggle.setAttribute("role", "switch");
  toggle.setAttribute("aria-label", "自动同步");
  toggle.setAttribute("aria-checked", String(auto));
  toggle.disabled = updating || verifying || (!auto && (!configured || running));
  const frequency = el("select", "filter");
  frequency.setAttribute("aria-label", "自动同步频率");
  for (const n of [15, 30, 60, 180]) frequency.add(new Option("每 " + (n < 60 ? n + " 分钟" : n / 60 + " 小时"), n));
  frequency.value = String(interval);
  frequency.disabled = blocked || !configured;
  frequency.onchange = () => change("/settings", { auto, direct, interval: Number(frequency.value) });
  const automatic = el("div", "sync-row", el("div", "", el("strong", "", "自动同步"),
    el("small", "", "开启或启动服务时立即同步当天数据，随后按设定间隔更新。")),
    el("div", "filters", frequency, toggle));

  const manual = el("div", "sync-row", el("strong", "", running ? "数据同步" : "手动同步"));
  if (running) {
    const progress = el("progress", "sync-bar");
    progress.setAttribute("aria-label", "金十数据同步中");
    manual.append(progress);
  } else {
    const range = el("select", "filter");
    range.setAttribute("aria-label", "手动同步范围");
    for (const n of [1, 3, 7]) range.add(new Option(n === 1 ? "今天" : "近 " + n + " 天", n));
    range.value = String(days);
    range.onchange = () => { days = Number(range.value); };
    const start = button("立即同步", "sync-action primary", () => change("", { days }), "redo");
    start.disabled = blocked || !configured;
    range.disabled = blocked;
    manual.append(el("div", "filters", range, start));
  }

  panel.replaceChildren(authRow, route, automatic, manual);
  if (!running) {
    const time = last_sync ? " · " + hours.format(new Date(last_sync)) : "";
    const note = el("div", "sync-note", icon(result === "error" ? "warn" : "timer"),
      el("span", "", labels[result] + time, message ? "　" + message : ""));
    if (result === "error" || result === "partial") note.classList.add("warning");
    if (state.retry_at) note.append(el("span", "", hours.format(new Date(state.retry_at)) + " 自动重试"));
    panel.append(note);
  }
}

function accept(next) {
  const done = next.enabled && !next.running && (state?.running ||
    (state?.enabled && next.last_sync !== state.last_sync));
  const changed = disconnected || JSON.stringify(state) !== JSON.stringify(next);
  disconnected = false;
  state = next;
  if (changed) updateControls();
  if (done) onFinish();
  clearTimeout(timer);
  if (state.enabled) timer = setTimeout(poll, state.running || state.verifying ? 1200 : 15000);
}

async function poll() {
  if (updating) return;
  const id = ++request;
  try {
    const next = await api("");
    if (id === request) accept(next);
  } catch {
    if (id !== request) return;
    clearTimeout(timer);
    timer = setTimeout(poll, 10000);
    if (state?.enabled && !disconnected) {
      // Keep the previous job marker so a completion during an outage still refreshes dates.
      disconnected = true;
      updateControls();
      toast("暂时无法读取同步状态，稍后自动重试。");
    }
  }
}

async function change(path, body, feedback) {
  if (updating) return;
  updating = true;
  ++request;
  clearTimeout(timer);
  updateControls();
  try {
    const next = await api(path, body);
    updating = false;
    accept(next);
    if (feedback) {
      if (feedback.isConnected && $("#dialog").open) $("#dialog").close();
      toast("Token 已验证并保存。");
    }
  } catch (error) {
    updating = false;
    const message = error instanceof TypeError ? "未能连接服务，请重试。" : error.message;
    if (feedback?.isConnected && $("#dialog").open) feedback.textContent = message;
    else toast(message);
    poll();
  } finally {
    updateControls();
  }
}

function tokenDialog() {
  const token = el("input", "filter");
  token.type = "password";
  token.autocomplete = "new-password";
  token.spellcheck = false;
  token.maxLength = 4096;
  token.placeholder = state.configured ? "输入新的 Token" : "粘贴金十 MCP Token";
  const feedback = el("div", "warning");
  feedback.setAttribute("role", "status");
  const save = button("验证并保存", "sync-action primary", async () => {
    if (save.disabled) return;
    const value = token.value.trim();
    token.value = "";
    token.disabled = save.disabled = true;
    feedback.textContent = "正在验证…";
    await change("/token", { token: value }, feedback);
    token.disabled = false;
    token.focus();
  });
  save.disabled = true;
  token.oninput = () => { save.disabled = !token.value.trim(); };
  token.onkeydown = e => { if (e.key === "Enter" && !e.isComposing) save.click(); };
  detail("金十授权设置", el("div", "sync-auth", el("label", "", "金十 MCP Token", token),
    el("p", "", "验证通过后由 Windows 加密保存。更换失败会保留原有配置。"), feedback, save));
  $("#dialog").addEventListener("close", () => { token.value = ""; }, { once: true });
  token.focus();
}

export function startSync(onRefresh) {
  onFinish = onRefresh;
  poll();
}

export function dashboard(status, choose, refresh) {
  const { dates, synthetic, timezone, mode, articles } = status;
  const today = (synthetic && dates.at(-1)) || new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10);
  const week = Array.from({ length: 7 }, (_, i) =>
    new Date(Date.parse(today) - (6 - i) * 86400000).toISOString().slice(0, 10));
  const available = new Set(dates);
  const count = week.filter(day => available.has(day)).length;
  const metric = (title, value, label) => el("div", "", title, el("strong", "", value), el("small", "", label));
  const reload = button("刷新", "chip", async () => {
    reload.disabled = true;
    await refresh();
    reload.disabled = false;
  }, "redo");
  const panel = el("article", "report");
  panel.id = "sync-panel";
  const strip = el("div", "week-strip");
  for (const date of week) {
    const day = button(date.slice(5), "", () => choose(date));
    day.disabled = !available.has(date);
    day.title = date + (day.disabled ? " 未覆盖" : " 按此日期提问");
    strip.append(day);
  }
  const choices = el("div", "options");
  for (const day of [...dates].reverse()) choices.append(button(day, "chip", () => choose(day), "calendar"));
  const range = el("article", "report", el("h3", "", "近 7 日覆盖",
    el("span", "muted", count + " / 7 天")), strip,
    el("p", "muted", synthetic ? "以演示库最后一天为准，灰色日期无同步记录。" :
      "按北京时间统计，灰色日期无同步记录。当天数据截至最近一次同步。"));
  if (dates.length) range.append(el("h3", "", "按发布日期提问"), choices);
  const root = el("section", "dashboard",
    el("div", "eval-head", el("h1", "", "数据概览"), reload),
    el("p", "muted", synthetic ? "合成演示库 · 所有报价和事件仅用于演示。" : "本地新闻库 · " + timezone),
    el("div", "scores", metric("新闻记录", articles.toLocaleString("zh-CN"), "条快讯与资讯"),
      metric("同步日数", dates.length, "天有记录"), metric("最近同步日", dates.at(-1) || "暂无", timezone),
      metric("运行模式", ({ snapshot: "本地快照", local: "本地模型", compatible: "兼容接口", demo: "合成演示" })[mode], mode)),
    panel, range);
  $("#result").replaceChildren(root);
  updateControls();
  if (!synthetic) poll();
}
