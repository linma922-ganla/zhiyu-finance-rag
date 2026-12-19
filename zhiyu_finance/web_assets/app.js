import { dashboard, startSync } from "./sync.js";
import { gettingStarted } from "./guide.js";
import { evaluation } from "./evaluation.js";
import { $, el, icon, button, detail, toast } from "./ui.js";
import { answerView, emptyView } from "./answer.js";

const examples = [
  ["原油收盘", "美油和布油的收盘价与涨跌幅是多少？"],
  ["贵金属行情", "贵金属最近行情怎么样？"],
  ["CPI 预期差", "美国11月CPI同比实际值比预期差多少？"],
  ["沪指成交额", "沪指收盘价和成交额是多少？"],
  ["公司公告", "公司公告汇总里中国石油和中国石化各自有什么消息？"],
  ["证据不足示例", "布伦特原油日内最低价是多少？"],
];
const replay = "2026年11月美国CPI公布后30分钟，现货黄金、美元指数和纳指期货怎么走？";
const input = $("#question");
const send = $("#send");
const mobile = () => matchMedia("(max-width: 820px)").matches;
let status, page = "chat", pending, current = "";
let history = []; // Deliberately memory-only. No account or localStorage needed.

function togglePanel() {
  document.body.classList.toggle(mobile() ? "opened" : "collapsed");
}
function cancel() {
  pending?.abort();
  pending = null;
  inputState();
}
function selectPage(name) {
  page = name;
  cancel();
  document.body.classList.remove("opened");
  document.querySelectorAll("[data-page]").forEach(item => {
    item.classList.toggle("active", item.dataset.page === name);
    if (item.classList.contains("active")) $("#page-name").textContent = item.textContent;
  });
  const wide = !["chat", "review"].includes(name);
  $("main").classList.toggle("wide", wide);
  $("#bottom").hidden = wide;
  $("#evidence").hidden = wide;
  $("#workspace").scrollTop = 0;
  document.documentElement.scrollTop = 0;
}
function drawHistory() {
  const node = $("#history");
  node.replaceChildren();
  $("#clear").hidden = !history.length;
  if (!history.length) node.append(el("p", "quiet", "暂无提问记录"));
  for (const q of history) {
    const b = button("", current === q ? "selected" : "", () => ask(q), "chat");
    b.append(el("span", "", q));
    b.title = q;
    const remove = button("", "remove-question", () => {
      history = history.filter(item => item !== q);
      drawHistory();
      toast("已从最近提问中移除这一条");
    }, "trash");
    remove.title = "删除这条提问";
    remove.setAttribute("aria-label", "删除这条提问：" + q);
    node.append(el("div", "history-row", b, remove));
  }
}
function suggestions() {
  const section = $("#suggestions");
  section.replaceChildren();
  if (!status?.synthetic) return;
  const options = examples.filter(([,q]) => q !== current).slice(0, current ? 3 : 6);
  section.append(el("span", "", icon("bulb"), "试试提问"));
  for (const [label, q] of options) {
    const b = button(label, "chip", () => ask(q));
    b.append(icon("external"));
    b.title = q;
    section.append(b);
  }
}
function fresh() {
  if (!status) return boot();
  current = "";
  selectPage("chat");
  input.value = "";
  $("#day").value = "";
  inputState();
  drawHistory();
  suggestions();
  emptyView(status);
  input.focus();
}
function inputState() {
  const n = input.value.length + ($("#day").value ? 11 : 0);
  $("#counter").textContent = n + " / 512";
  send.disabled = !status || !input.value.trim() || n > 512 || !!pending;
}

async function streamQuestion(question, signal) {
  const response = await fetch("/api/ask/stream", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question }), signal,
  });
  if (!response.ok) throw Error("请求失败，请检查问题长度和服务状态。");
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      const blocks = buffer.split("\n\n");
      buffer = blocks.pop();
      for (const block of blocks) {
        const [header, body] = block.split("\n");
        if (header === "event: result") return JSON.parse(body.slice(6));
        if (header === "event: error") throw Error(JSON.parse(body.slice(6)).detail);
      }
    }
    throw Error("回答传输中断，请重试。");
  } finally {
    await reader.cancel().catch(() => {});
  }
}
const isReplay = q => q.includes("CPI") && /分钟|小时|复盘/.test(q);
async function ask(q) {
  if (!status) return boot();
  selectPage(isReplay(q) ? "review" : "chat");
  current = q;
  const req = pending = new AbortController();
  inputState();
  suggestions();
  $("#evidence").replaceChildren();
  $("#result").replaceChildren(el("h1", "", q), el("p", "loading", "正在检索原文并核对证据…"),
    button("停止等待", "chip", fresh));
  try {
    const result = await streamQuestion(q, req.signal);
    if (pending !== req) return;
    answerView(q, result, status, () => ask(q));
    history = [q, ...history.filter(t => t !== q)].slice(0, 20);
    drawHistory();
  } catch (e) {
    if (req.signal.aborted) return;
    $("#result").replaceChildren(el("h1", "", q), el("p", "warning", e.message),
      button("重试", "chip", () => ask(q)));
  } finally {
    if (pending === req) pending = null;
    inputState();
  }
}
function chooseDate(day) {
  fresh();
  $("#day").value = day;
  inputState();
}
function overview() {
  if (!status) return boot();
  selectPage("data");
  dashboard(status, chooseDate, refreshStatus);
}
function showHelp() {
  const apiDocs = el("a", "", "查看接口定义");
  apiDocs.href = "/openapi.json";
  detail("使用说明",
    gettingStarted(status?.synthetic, overview),
    el("h3", "", "提问与核验"), el("p", "", "尽量写明日期、品种与指标。回车发送，Shift + 回车换行。点击编号或来源卡片展开原文。"),
    el("h3", "", "日期与数据"), el("p", "", "未指定日期时，默认从最近同步日回溯 7 个自然日。日期选择器会在问题前加上所选发布日期。演示语料与日历数据均为虚构。"),
    el("h3", "", "提问记录"), el("p", "", "仅保留本页最近 20 条问题，点选会重新查询。刷新或关闭页面后清空。"),
    apiDocs);
}

$("#toggle").onclick = $("#shade").onclick = togglePanel;
$("#new").onclick = fresh;
$("#dataset").onclick = overview;
$("#clear").onclick = () => {
  if (!history.length || !confirm("清空本页「最近提问」中的全部 " + history.length +
    " 条记录？当前回答和本地新闻库会保留。")) return;
  history = [];
  drawHistory();
  toast("已清空本页最近提问");
};
$("#help").onclick = showHelp;
$("#sync-settings").onclick = overview;
$('[data-page="chat"]').onclick = () => {
  const previous = history.find(q => !isReplay(q));
  if (previous) ask(previous);
  else fresh();
};
$('[data-page="data"]').onclick = overview;
$('[data-page="evaluation"]').onclick = () => {
  selectPage("evaluation");
  evaluation();
};
$('[data-page="review"]').onclick = () => {
  if (status?.synthetic) return ask(replay);
  fresh();
  if (status) { selectPage("review"); input.value = replay; inputState(); }
};
$("#composer").onsubmit = e => {
  e.preventDefault();
  if (send.disabled) return;
  const day = $("#day").value;
  const q = input.value.trim();
  if (day && /(\d{4}[-/年]\d+|\d+月\d+日|昨[日天]|今[日天]|前天)/.test(q)) {
    toast("问题已有日期，请取消日期筛选或删去问题中的日期。");
    return;
  }
  input.value = "";
  $("#day").value = "";
  ask((day ? day + " " : "") + q);
};
input.oninput = $("#day").onchange = inputState;
input.onkeydown = e => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    $("#composer").requestSubmit();
  }
};
document.addEventListener("keydown", e => {
  if (e.key === "Escape") document.body.classList.remove("opened");
});

async function readStatus() {
  const response = await fetch("/api/status");
  if (!response.ok) throw Error();
  status = await response.json();
  const day = $("#day"), selected = day.value;
  day.replaceChildren(new Option("自动识别日期", ""));
  for (const d of [...status.dates].reverse()) day.add(new Option(d, d));
  if (status.dates.includes(selected)) day.value = selected;
  inputState();
}
async function refreshStatus() {
  try {
    await readStatus();
    if (page === "data") dashboard(status, chooseDate, refreshStatus);
    else if (page === "chat" && !current) emptyView(status);
  } catch {
    toast("新闻库状态刷新失败，请稍后重试。");
  }
}
async function boot() {
  try {
    await readStatus();
    $("#connection").textContent = "服务正常";
    $("#connection").className = "connected";
    $("#dataset span").textContent = status.synthetic ? "合成演示库" : "本地新闻库";
    $("#notice").textContent = (status.synthetic ? "当前使用合成演示数据，" : "内容仅供研究参考，") + "不构成投资建议。";
    if (status.remote_model) {
      $("#connection").textContent = "已启用外部模型";
      $("#notice").textContent = "开放问题和召回原文会发送到已配置的外部模型。内容不构成投资建议。";
    }
    if (!status.synthetic) startSync(refreshStatus);
    if (status.synthetic) ask(examples[0][1]);
    else fresh();
  } catch {
    $("#connection").textContent = "服务不可用";
    $("#result").replaceChildren(el("h1", "", "无法连接本地新闻库"),
      el("p", "muted", "请检查服务和数据源配置。"), button("重新连接", "chip", boot));
  }
}
boot();
