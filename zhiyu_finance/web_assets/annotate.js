const $ = selector => document.querySelector(selector);
const radios = [...document.querySelectorAll('input[name=verdict]')];
const entry = new URLSearchParams(location.hash.slice(1)).get("invite");
if (location.hash) history.replaceState(null, "", location.pathname);
// Reopening a personal link on the login screen is a same-document navigation.
window.addEventListener("hashchange", () => {
  if (location.hash.startsWith("#invite=")) location.reload();
});

let tasks, session, privateBatch, state, answers, current;
let timer, pending, dirty = false, submitting = false;
let retryAction;
const done = item => Boolean(item?.verdict && item.reason.trim());
const unfinished = () => tasks.findIndex(task => !done(answers[task.case_id]));

async function api(action, data = {}) {
  const response = await fetch("/api/annotation/" + action, {
    method: "POST", headers: {"Content-Type": "application/json", "X-Zhiyu-Client": "annotation"},
    body: JSON.stringify(data)
  });
  const body = await response.json();
  if (!response.ok) throw Object.assign(new Error(body.detail), {status: response.status});
  return body;
}

function failure(error, retry) {
  $("#alert span").textContent = error.status ? error.message : "未能连接标注服务，请检查网络后重试。";
  retryAction = retry;
  $("#retry").hidden = !retry;
  $("#alert").hidden = false;
  $("#alert").scrollIntoView({block: "nearest"});
}

async function openBatch(code) {
  $("#alert").hidden = true;
  $("#loading").hidden = false;
  $("#enter button").disabled = true;
  try {
    let result = code ? await api("start", {code}) : await api("load");
    if (!result.state && !result.private) result = await api("start");
    if (!result.state) {
      $("#login").hidden = false;
      return;
    }
    $("#login").hidden = true;
    $("#code").value = "";
    tasks = result.cases;
    session = result.session;
    privateBatch = result.private;
    $("#scored").hidden = privateBatch;
    state = result.state;
    answers = Object.assign(Object.create(null), state.answers);
    $("#title").textContent = privateBatch ? "独立标注" : "公开练习 · 金融事实核对";
    $("#intro").textContent = privateBatch
      ? "独立判断，只按题内材料作答。进度自动保存，可凭原邀请链接继续。"
      : "虚构材料 · 进度自动保存在本机服务。练习提交仅供本地复核，不会发到 GitHub。";
    $("nav").replaceChildren(...tasks.map((task, index) => {
      const button = document.createElement("button");
      button.onclick = () => go(index);
      return button;
    }));
    $("#work").hidden = $("#leave").hidden = false;
    $("#saved").textContent = state.revision ? "已恢复进度" : "自动保存已开启";
    show(Math.max(0, unfinished()));
  } catch (error) {
    if (error.status === 401) {
      if (!code) {
        await api("leave").catch(() => {});
        failure(error, () => location.reload());
        return;
      }
      $("#login").hidden = false;
    }
    failure(error, error.status === 401 ? null : () => openBatch(code));
  } finally {
    $("#loading").hidden = true;
    $("#enter button").disabled = false;
  }
}

function progress() {
  const count = tasks.filter(t => done(answers[t.case_id])).length;
  $("progress").max = tasks.length;
  $("progress").value = count;
  $("#count").textContent = "已完成 " + count + " / " + tasks.length;
  [...$("nav").children].forEach((button, index) => {
    const complete = done(answers[tasks[index].case_id]);
    button.textContent = (complete ? "✓ " : "") + String(index + 1).padStart(2, "0");
    button.classList.toggle("done", complete);
    button.setAttribute("aria-current", String(current === index));
    button.setAttribute("aria-label", "第 " + (index + 1) + " 题" + (complete ? "，已完成" : "，未完成"));
  });
  const locked = Boolean(state.receipt);
  $("#limit").textContent = $("#reason").value.length + " / 300";
  $("#prev").disabled = current === 0;
  const last = current === tasks.length - 1;
  $("#next").textContent = last ? "找未完成题" : "下一题";
  $("#next").disabled = last && (unfinished() < 0 || unfinished() === current);
  $("#save").hidden = $("#submit").hidden = locked;
  $("#choices").disabled = locked || submitting;
  $("#reason").readOnly = locked || submitting;
  $("#submit").disabled = submitting || count !== tasks.length;
  $("#hint").textContent = locked ? "只读 · 可切换题号查看你的标注。" :
    count === tasks.length ? "已全部完成，可以检查后提交。" : "每题选一项并写一句理由。可以先跳过，稍后补齐。";
  $("#receipt").hidden = !locked;
  document.querySelectorAll("#evidence button").forEach(b => { b.disabled = locked || submitting; });
  $("article h3 small").hidden = locked;
  if (locked) {
    $("#saved").textContent = "已提交 · 只读";
    $("#confirmation").textContent = privateBatch ? "维护者已收到本批标注。请保留回执编号。" :
      "本机已收到本批练习，不计入独立盲测。";
    $("#number").textContent = state.receipt;
  }
}

function show(index) {
  current = index;
  const item = tasks[index];
  $("#sequence").textContent = "第 " + (index + 1) + " 题" + (privateBatch ? "" : " · " + item.case_id);
  $("#ask").textContent = item.question;
  $("#evidence").replaceChildren(...item.evidence.map(e => {
    const li = document.createElement("li");
    const ref = document.createElement("button");
    ref.textContent = "[" + e.ref + "]";
    ref.title = "将材料编号插入理由";
    ref.setAttribute("aria-label", "引用材料 " + e.ref);
    ref.onclick = () => {
      if (submitting || state.receipt) return;
      const reason = $("#reason");
      const insert = ref.textContent + " ";
      if (reason.value.length + insert.length > reason.maxLength) return;
      reason.setRangeText(insert, reason.selectionStart, reason.selectionEnd, "end");
      reason.focus();
      edit();
    };
    const text = document.createElement("span");
    text.textContent = e.text;
    li.append(ref, text);
    return li;
  }));
  $("#answer").textContent = [item.answer, ...item.citations.map(n => "[" + n + "]")].join(" ");
  const answer = answers[item.case_id];
  for (const radio of radios) radio.checked = radio.value === answer?.verdict;
  $("#reason").value = answer?.reason || "";
  progress();
  const nav = $("nav");
  const button = nav.children[index];
  nav.scrollLeft += button.getBoundingClientRect().left - nav.getBoundingClientRect().left
    + (button.offsetWidth - nav.clientWidth) / 2;
  nav.scrollTop += button.getBoundingClientRect().top - nav.getBoundingClientRect().top
    + (button.offsetHeight - nav.clientHeight) / 2;
}

function edit() {
  answers[tasks[current].case_id] = {
    verdict: radios.find(r => r.checked)?.value || null,
    reason: $("#reason").value
  };
  dirty = true;
  $("#saved").textContent = "待保存";
  progress();
  clearTimeout(timer);
  timer = setTimeout(flush, 400);
}

// Only one write in flight. Edits made during a save form the next revision.
function flush() {
  clearTimeout(timer);
  if (pending) return pending;
  if (!dirty) return Promise.resolve(true);
  pending = (async () => {
    try {
      while (dirty) {
        dirty = false;
        $("#saved").textContent = "正在保存…";
        state = (await api("save", {session, revision: state.revision, answers})).state;
      }
      $("#alert").hidden = true;
      $("#saved").textContent = "已保存";
      return true;
    } catch (error) {
      dirty = true;
      clearTimeout(timer);
      $("#saved").textContent = "未保存";
      failure(error, error.status === 409 ? null : flush);
      return false;
    } finally {
      pending = null;
    }
  })();
  return pending;
}

async function go(index) {
  if (index < 0 || submitting || !await flush()) return;
  show(index);
  $("#ask").focus({preventScroll: true});
  if (matchMedia("(max-width:810px)").matches) $("article").scrollIntoView();
}

async function submit() {
  if (submitting || state.receipt || unfinished() !== -1) return;
  submitting = true;
  progress();
  try {
    if (!await flush()) return;
    state = (await api("submit", {session, revision: state.revision, answers})).state;
    $("#alert").hidden = true;
    window.scrollTo(0, 0);
  } catch (error) {
    failure(error, error.status === 409 ? null : submit);
  } finally {
    submitting = false;
    progress();
  }
}

$("#enter").onsubmit = e => {
  e.preventDefault();
  openBatch($("#code").value.trim());
};
$("#retry").onclick = () => retryAction?.();
$("#guide").onclick = () => $("#rules").showModal();
$("#rules button").onclick = () => $("#rules").close();
$("#prev").onclick = () => go(current - 1);
$("#next").onclick = () => go(current + 1 < tasks.length ? current + 1 : unfinished());
$("#save").onclick = flush;
$("#reason").oninput = edit;
for (const radio of radios) radio.onchange = edit;
$("#submit").onclick = () => {
  const summary = radios.map(r => r.nextElementSibling.textContent + " " +
    Object.values(answers).filter(a => a.verdict === r.value).length + " 题").join("，");
  $("#summary").textContent = summary + "。提交后无法修改。" +
    (privateBatch ? "仅提交给本批维护者。" : "仅提交到本机，不会公开。");
  $("#review").showModal();
};
$("#cancel").onclick = () => $("#review").close();
$("#confirm").onclick = () => { $("#review").close(); submit(); };
$("#leave").onclick = async () => {
  if (submitting || !confirm(privateBatch ? "退出后请用原邀请链接恢复进度。" :
    "退出后本浏览器无法再访问这份练习。已有记录保留在本机，确定退出？")) return;
  if (!await flush()) return;
  try {
    await api("leave");
    location.replace(privateBatch ? "/annotate" : "/");
  } catch (error) { failure(error); }
};
$("#download").onclick = () => {
  const data = {kind: privateBatch ? "private" : "practice", ...state};
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], {type:"application/json"}));
  const link = document.createElement("a");
  link.href = url;
  link.download = "zhiyu-" + state.receipt + ".json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};
window.addEventListener("beforeunload", event => {
  if (dirty || pending || submitting) {
    event.preventDefault();
    event.returnValue = true;
  }
});
document.addEventListener("visibilitychange", () => { if (document.hidden && dirty) flush(); });
openBatch(entry);
