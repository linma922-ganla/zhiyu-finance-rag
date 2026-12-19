import { $, el, icon, button, detail, tool, toast } from "./ui.js";

const badges = {
  verified: ["check", "事实已核验"],
  sourced: ["book", "已引用原文"],
  partial: ["warn", "部分证据缺失"],
  refused: ["warn", "证据不足"],
};
const timestamp = iso => iso.slice(0, 16).replace("T", " ");
const sign = value => Number(value) > 0 ? "+" + value : value;
const tone = value => Number(value) > 0 ? "rise" : Number(value) < 0 ? "fall" : "";

function sourceLabel(row) {
  const origin = row.source_id?.startsWith("local:") ? "历史导入 · " :
    row.source_id?.startsWith("jin10:") ? "金十 · " : "";
  return origin + (row.feed === "news" ? "资讯" : "快讯");
}

function sourceDetail(row, result) {
  const nodes = [
    el("div", "muted", sourceLabel(row), " · ", timestamp(row.published_at), "  ·  UTC+8"),
    el("blockquote", "", row.text),
  ];
  const facts = result.facts.filter(f => f.ref === row.ref);
  for (const f of facts) {
    nodes.push(el("div", "detail-row", f.entity + " · " + f.metric, el("strong", "", f.value + " " + f.unit)));
  }
  if (row.source_id) nodes.push(el("code", "", row.source_id));
  detail("[" + row.ref + "] " + (row.title || "快讯原文"), ...nodes);
}

function citation(ref, result) {
  const row = result.sources.find(s => s.ref === ref);
  if (!row) return el("span", "", "[" + ref + "]");
  const b = button(String(ref), "ref", () => sourceDetail(row, result));
  b.setAttribute("aria-label", "查看来源 " + ref);
  b.title = row.title || "查看原文";
  return b;
}

function showSources(result, status) {
  const box = $("#evidence");
  const sources = result?.sources || [];
  box.replaceChildren(el("h3", "", icon("book"), "引用来源", el("small", "count", String(sources.length))));
  if (!sources.length) {
    box.append(el("p", "placeholder", result ? "本次没有可引用的新闻原文。" : "提问后可在这里核对原文和发布时间。"));
  }
  for (const row of sources) {
    const card = button("", "source", () => sourceDetail(row, result));
    card.append(
      el("div", "source-line", el("span", "ref", String(row.ref)),
        el("strong", "", row.title || "事件快讯"), icon("external")),
      el("p", "", row.text),
      el("div", "source-meta", sourceLabel(row),
        el("span", "", "·"), timestamp(row.published_at))
    );
    box.append(card);
  }
  if (result?.status === "verified") {
    const n = result.facts.length;
    box.append(el("div", "verify-info", icon("check"), el("div", "",
      el("strong", "", n + " 项事实均有原文依据"),
      el("p", "", "核对主体、日期、指标、数值与单位。点击编号查看对应原句。"))));
  }
  const note = result?.answer.split("\n")[0];
  if (note?.startsWith("新闻发布时间范围")) {
    box.append(el("div", "scope", el("strong", "", icon("calendar"), "检索范围"),
      el("p", "", note.replace("新闻发布时间范围：", ""))));
  } else if (result?.review) {
    const { event, start, end } = result.review;
    box.append(el("div", "scope", el("strong", "", icon("timer"), "行情窗口"),
      el("p", "", event.source + " · " + timestamp(event.published_at) + " 公布（UTC+8）"),
      el("p", "", start.slice(11,16) + " 和 " + end.slice(11,16) + " 两个分钟收盘价，不代表窗口内的完整走势。")));
  } else if (!result) {
    box.append(el("p", "muted", status.dates.length ? "最近同步日  " + status.dates.at(-1) : "暂无新闻，请先查看数据概览。"));
  }
}

function groupQuotes(facts) {
  const groups = new Map();
  for (const f of facts) {
    const key = JSON.stringify([f.date, f.entity, f.period, f.scope]);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(f);
  }
  return Array.from(groups.values());
}

// Exact decimal subtraction for the derived price comparison.
function difference(a, b) {
  const digits = s => s.split(".")[1]?.length || 0;
  const scale = Math.max(digits(a), digits(b));
  const integer = s => BigInt(s.replace(".", "") + "0".repeat(scale - digits(s)));
  const delta = integer(a) - integer(b);
  const raw = (delta < 0n ? -delta : delta).toString().padStart(scale + 1, "0");
  return scale ? raw.slice(0, -scale) + "." + raw.slice(-scale) : raw;
}

function quotes(result) {
  const groups = groupQuotes(result.facts);
  const container = el("section", "facts");
  const grid = el("div", "quote-grid");
  for (const group of groups) {
    const f = group[0];
    const change = group.find(i => i.metric === "涨跌幅");
    const main = group.find(i => i.metric !== "涨跌幅") || f;
    const refs = [...new Set(group.map(i => i.ref))];
    const symbol = f.entity === "WTI原油" ? "oil" : f.entity === "布伦特原油" ? "barrel" : "chart";
    const title = el("div", "quote-name", el("i", "symbol", icon(symbol)),
      el("strong", "", f.entity), el("span","spacer"), ...refs.map(r => citation(r, result)));
    const card = el("article", "quote", title,
      el("div", "metric", f.period + f.scope + main.metric),
      el("div", "price", el("b", main === change ? tone(main.value) : "",
        main === change ? sign(main.value) : main.value), el("span", "", main.unit)));
    for (const extra of group.filter(i => i !== main)) {
      const direction = Number(extra.value) > 0 ? "↑ " : Number(extra.value) < 0 ? "↓ " : "";
      card.append(el("div", "submetric", extra.metric,
        el("b", extra === change ? tone(extra.value) : "",
          (extra === change ? direction : "") + extra.value.replace(/^-/, extra === change ? "" : "-") + extra.unit)));
    }
    grid.append(card);
  }
  const dates = [...new Set(result.facts.map(f => f.date))];
  container.append(el("div", "as-of", icon("calendar"), "新闻发布日期  " + dates.join(" · ")), grid);
  const closing = result.facts.filter(f => f.metric === "收盘价");
  if (closing.length === 2 && dates.length === 1 && closing.every(f => f.unit === "美元/桶")) {
    const [high, low] = closing.sort((a, b) => Number(b.value) - Number(a.value));
    const spread = difference(high.value, low.value);
    const calc = el("div", "calculation", icon("pulse"), el("div", "",
      "收盘价差 ", el("strong", "", spread + " 美元/桶"),
      el("small", "", high.entity + " " + high.value + " − " + low.entity + " " + low.value)));
    container.append(calc);
  }
  return container;
}

function reviewCard(review) {
  const { event, movements, minutes, start, end } = review;
  const result = el("section", "review", el("h3", "", event.period.slice(0,7) + " 美国 CPI 同比"),
    el("div", "muted", timestamp(event.published_at) + " 公布 · UTC+8"));
  const indicators = el("div", "indicators");
  for (const [label, value] of [["实际值", event.actual], ["市场预期", event.consensus], ["前值", event.previous]]) {
    indicators.append(el("div", "", label, el("b", "", value == null ? "—" : value + "%")));
  }
  result.append(indicators, el("h3", "", "公布后 " + minutes + " 分钟"));
  for (const item of movements) {
    const change = item.missing ? "证据不足" : item.change_pct + "%";
    const row = el("div", "movement",
      el("strong", "", item.label, el("small", "", item.code)),
      el("span", "", item.missing || item.before + "  →  " + item.after + " " + item.unit.replaceAll("", "\u2060")),
      el("b", item.missing ? "muted" : tone(item.change_pct), change));
    result.append(row);
  }
  if (movements.some(m => m.source)) result.append(el("p", "muted", "按 " + start.slice(11,16) + " 与 " + end.slice(11,16) +
    " 的分钟收盘价计算。数据源为" + [...new Set(movements.map(m => m.source).filter(Boolean))].join("、") + "。"));
  return result;
}

function excerpt(result) {
  const node = el("div", "excerpt");
  const lines = result.answer.split("\n").filter(line => !line.startsWith("新闻发布时间范围"));
  for (const line of lines) {
    const row = el("p", line.includes("证据不足") ? "warning" : "");
    for (const part of line.split(/(\[\d+\])/)) {
      row.append(/^\[\d+\]$/.test(part) ? citation(Number(part.slice(1, -1)), result) : part);
    }
    node.append(row);
  }
  for (const item of result.comparisons || []) {
    const unit = ["百分点", "基点"].includes(item.unit) ? "个" + item.unit : item.unit;
    const right = /^[−+-]/.test(item.right_value) ? "(" + item.right_value + ")" : item.right_value;
    node.append(el("div", "calculation", icon("pulse"), el("div", "",
      "差值 ", el("strong", "", item.difference + " " + unit),
      el("small", "", item.left_field + " " + item.left_value + " − " + item.right_field + " " + right)),
      citation(item.ref, result)));
  }
  return node;
}

export function answerView(question, result, status, retry) {
  const [symbol, label] = badges[result.status];
  const report = el("article", "report");
  const copy = async () => {
    const text = [question, result.answer, ...result.sources.map(s =>
      "[" + s.ref + "] " + timestamp(s.published_at) + " " + s.text)].join("\n");
    const content = result.synthetic ? "【合成演示数据】\n" + text : text;
    try {
      await navigator.clipboard.writeText(content);
      toast("已复制回答与原文");
    } catch {
      detail("复制回答", el("pre", "", content));
    }
  };
  const brand = el("img", "mini-mark");
  brand.src = "/assets/mark.svg";
  brand.alt = "";
  report.append(el("div", "answer-line", brand, el("strong", "", "知域回答"),
    el("span", "badge " + result.status, icon(symbol), label), el("span", "spacer"),
    tool("copy", "复制回答与原文", copy), tool("redo", "重新提问", retry)));
  report.append(result.facts.length ? quotes(result) : result.review ? reviewCard(result.review) : excerpt(result));
  if (result.review || result.facts.length) {
    const raw = el("details", "raw", el("summary", "", "完整回答"), el("pre", "", result.answer));
    report.append(raw);
  }
  const meta = el("div", "meta", icon("timer"), result.elapsed_ms + " ms",
    el("span", "", "·"), result.sources.length + " 条引用");
  if (result.synthetic) meta.append(el("span", "", "·"), "合成演示数据");
  $("#result").replaceChildren(el("h1", "", question), report, meta);
  showSources(result, status);
}

export function emptyView(status) {
  $("#result").replaceChildren(el("h1", "", "从一个金融问题开始"),
    el("p", "muted", "可以指定日期、品种和指标。遇到未同步的日期或缺少的指标，系统会说明证据缺口。"));
  if (!status.synthetic && !status.articles) {
    $("#result").append(el("section", "start-guide report", el("h3", "", "本机还没有新闻"),
      el("p", "muted", "先了解如何获取个人金十 Token，再同步第一批新闻。"),
      button("查看接入步骤", "sync-action primary", () => $("#help").click(), "help")));
  }
  showSources(null, status);
}
