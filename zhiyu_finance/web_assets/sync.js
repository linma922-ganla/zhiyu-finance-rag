import { $, el, icon, button, detail, toast } from "./ui.js";
import { tokenSteps } from "./guide.js";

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
  if (disconnected && state?.enabled) {
    panel.hidden = false;
    panel.replaceChildren(el("p", "warning", "暂时无法获取同步进度。请检查本机工作台服务是否运行，10 秒后自动重试。"));
    return;
  }
  panel.hidden = !visible;
  if (!visible) return;

  const { configured, can_save, running, auto, interval, verifying, result, last_sync, message } = state;
  if (running) {
    const progress = el("progress", "sync-bar");
    progress.setAttribute("aria-label", "金十数据同步中");
    const info = el("div", "sync-running", el("strong", "", "正在同步金十数据"), progress,
      el("small", "", "同步完成后会自动刷新覆盖日期。下方统计以最近一次刷新为准。"));
    info.setAttribute("role", "status");
    panel.replaceChildren(info);
    return;
  }
  const blocked = updating || verifying;
  const badge = el("span", configured ? "badge" : "badge partial", configured ? "已配置" : "未配置");
  const auth = button(configured ? "更换 Token" : "配置 Token", "sync-action", tokenDialog, "check");
  auth.disabled = blocked;
  const description = state.token_source === "env" ? "正在使用环境配置，请在服务端更换 Token。" :
    !can_save ? "请在服务端配置金十 Token。" :
    configured ? "凭据由当前 Windows 账户加密保存。" : "先验证并保存金十 MCP Token，再同步新闻。";
  const authRow = el("div", "sync-row", el("div", "",
    el("h3", "", "金十数据", badge), el("small", "", description)));
  if (can_save) authRow.append(auth);
  if (!running && !configured) {
    authRow.firstChild.append(el("small", "", can_save ?
      "还没有 Token？点「配置 Token」查看申请步骤和官方入口。" :
      "请在启动服务的环境中设置 JIN10_MCP_TOKEN 后重启。"));
  } else if (configured && !running && !last_sync) {
    authRow.firstChild.append(el("small", "", "先选「今天」并点击「立即同步」，再点有记录的日期提问。"));
  }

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
    el("small", "", "首次扫描两路可用历史，重启和定时更新时从上次进度补拉。")),
    el("div", "filters", frequency, toggle));

  const manual = el("div", "sync-row", el("strong", "", "手动同步"));
  const range = el("select", "filter");
  range.setAttribute("aria-label", "手动同步范围");
  for (const n of [1, 3, 7]) range.add(new Option(n === 1 ? "今天" : "近 " + n + " 天", n));
  range.value = String(days);
  range.onchange = () => { days = Number(range.value); };
  const start = button("立即同步", "sync-action primary", () => change("", { days }), "redo");
  start.disabled = blocked || !configured;
  range.disabled = blocked;
  manual.append(el("div", "filters", range, start));

  const file = el("input", "");
  file.type = "file";
  file.hidden = true;
  file.accept = ".csv,.jsonl";
  file.onchange = () => file.files.length && addHistory(file.files[0]);
  const upload = button("导入历史", "sync-action", () => file.click(), "document");
  upload.disabled = blocked;
  const history = el("div", "sync-row", el("div", "", el("strong", "", "授权历史补缺"),
    el("small", "", "CSV / JSONL · 最多 16 MiB。仅追加授权记录，不改变完整覆盖天数。")), file, upload);
  panel.replaceChildren(authRow, route, automatic, manual, history);
  const time = last_sync ? " · " + hours.format(new Date(last_sync)) : "";
  const note = el("div", "sync-note", icon(result === "error" ? "warn" : "timer"),
    el("span", "", (labels[result] ?? "同步状态待更新") + time, message ? "　" + message :
      result === "error" ? "　请检查网络和金十授权，再选择「今天」重试。" : ""));
  if (result === "error" || result === "partial") note.classList.add("warning");
  if (state.retry_at) note.append(el("span", "", hours.format(new Date(state.retry_at)) + " 自动重试"));
  panel.append(note);
}

async function addHistory(file) {
  const format = file.name.split(".").pop().toLowerCase();
  if (!["csv", "jsonl"].includes(format) || file.size > 16 * 1024 * 1024) {
    toast("请选择不超过 16 MiB 的 CSV 或 JSONL 文件。");
    return;
  }
  if (updating || !confirm("请确认有权使用该文件。将去重后追加到当前本地新闻库，保留已有记录。")) return;
  updating = true;
  ++request;
  clearTimeout(timer);
  updateControls();
  try {
    const content = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
    const report = await api("/import", { format, content });
    toast("已导入 " + report.articles + " 条，跳过 " + report.duplicates + " 条重复记录。");
    await onFinish();
  } catch (error) {
    toast(error instanceof TypeError ? "请检查 UTF-8 编码及本地服务连接。" : error.message);
  } finally {
    updating = false;
    updateControls();
    poll();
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
  detail("金十授权设置", el("div", "sync-auth", tokenSteps(), el("label", "", "金十 MCP Token", token),
    el("p", "", "验证通过后由当前 Windows 账户加密保存。更换失败会保留原配置。请勿将 Token 发到聊天或 Issue。"), feedback, save));
  $("#dialog").addEventListener("close", () => { token.value = ""; }, { once: true });
  token.focus();
}

export function startSync(onRefresh) {
  onFinish = onRefresh;
  poll();
}

const dayName = { complete: "完整", partial: "部分", missing: "缺失", demo: "样例" };
const shift = (day, n) => new Date(Date.parse(day) + n * 86400000).toISOString().slice(0, 10);
const spans = rows => rows?.map(([a, b]) => a + "–" + b).join("、") || "无可证区间";

export function modelLabel(status) {
  if (status.synthetic) return "离线演示";
  if (status.mode === "snapshot") return "本地快照 · 无模型";
  const kind = status.mode === "local" ? "本地模型" : status.remote_model ? "外部 API" : "本机 API";
  const state = { checked: "启动自检通过", error: "调用失败", untested: "未自检" };
  return kind + " · " + (state[status.model_state] || "未自检");
}

export function dashboard(status, choose, refresh) {
  const { dates, synthetic, timezone, articles, coverage } = status;
  const today = (synthetic && dates.at(-1)) || coverage?.today ||
    new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10);
  const available = new Set(dates);
  const info = date => coverage?.days?.[date] ||
    { status: available.has(date) ? (synthetic ? "demo" : "partial") : "missing" };
  const metric = (title, value, label) => el("div", "", title, el("strong", "", value), el("small", "", label));
  const reload = button("刷新", "chip", async () => {
    reload.disabled = true;
    await refresh();
    reload.disabled = false;
  }, "redo");
  const panel = el("article", "report");
  panel.id = "sync-panel";
  panel.hidden = true;
  const strip = el("div", "week-strip");
  const detailBox = el("div", "coverage-detail");
  const back = button("前 7 天", "chip", () => showWeek(shift(end, -7)));
  const next = button("后 7 天", "chip", () => showWeek(shift(end, 7)));
  const heading = el("h3", "");
  let end = today;
  function describe(date) {
    const item = info(date);
    for (const b of strip.children) b.setAttribute("aria-pressed", String(b.dataset.date === date));
    const header = el("div", "filters", el("strong", "", date + " · " + dayName[item.status]));
    if (available.has(date) && item.articles !== 0) {
      header.append(button("按此日提问", "chip", () => choose(date), "calendar"));
    }
    detailBox.replaceChildren(header);
    if (synthetic) return;
    if (item.status === "missing") {
      detailBox.append(el("p", "", "没有可确认的扫描区间或本地记录。"));
      return;
    }
    detailBox.append(el("p", "", "双路共同覆盖　" + spans(item.intervals)),
      el("p", "", "快讯　" + spans(item.flash)), el("p", "", "资讯　" + spans(item.news)),
      el("p", "muted", (item.articles == null ? "本地条数暂无统计" : "本地 " + item.articles + " 条") +
        (item.imported == null ? "，导入条数暂无统计。" : "，含导入 " + item.imported + " 条。") +
        (item.articles === 0 ? "该区间没有新闻记录。" : "")));
  }
  function showWeek(last) {
    end = last > today ? today : last;
    next.disabled = end === today;
    const week = Array.from({ length: 7 }, (_, i) => shift(end, i - 6));
    heading.textContent = week[0] + " 至 " + end;
    strip.replaceChildren();
    for (const date of week) {
      const cls = info(date).status;
      const day = button(date.slice(5), cls, () => describe(date));
      day.dataset.date = date;
      day.append(el("small", "", dayName[cls]));
      strip.append(day);
    }
    describe(end);
  }
  showWeek(today);
  const choices = el("div", "options");
  for (const day of [...dates].reverse()) {
    if (info(day).articles !== 0) choices.append(button(day, "chip", () => choose(day), "calendar"));
  }
  const range = el("article", "report", el("div", "sync-row", heading, el("div", "filters", back, next)),
    strip, detailBox, el("p", "muted", synthetic ? "演示日期仅对应合成样例。" :
      "北京时间 · 仅两路从零点连续覆盖至次日零点才算完整。导入和旧库记录不证明整日覆盖。"));
  if (choices.childElementCount) range.append(el("h3", "", "按发布日期提问"), choices);
  const scores = el("div", "scores",
    metric(synthetic ? "演示记录" : "本地累计", (coverage?.articles ?? articles).toLocaleString("zh-CN"),
      synthetic ? "条合成快讯与资讯" : "金十 " + (coverage?.api ?? "—") + " · 导入 " + (coverage?.imported ?? "—")),
    metric("完整覆盖", coverage?.complete ?? "—", "个自然日"),
    metric("部分覆盖", coverage?.partial ?? "—", "个自然日"),
    metric("今天双路截至", info(today).through || "—", "UTC+8 · 断档见下方"));
  const root = el("section", "dashboard",
    el("div", "eval-head", el("h1", "", "数据概览"), reload),
    el("p", "muted", modelLabel(status) + (synthetic ? " · 所有报价和事件仅用于演示。" : " · " + timezone)),
    scores, panel, range);
  $("#result").replaceChildren(root);
  updateControls();
  if (!synthetic) poll();
}
