// One decision produces both the numeric grade and the binary verdict.
const $ = s => document.querySelector(s);
function el(tag, text = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}
function buttons(selector, options, handler) {
  $(selector).replaceChildren(...Object.entries(options).map(([key,text]) => {
    const node = el("button",text);
    node.dataset.value = key;
    node.onclick = () => handler(key);
    return node;
  }));
}
const ability = {FULL:"全部可答",PARTIAL:"部分可答",NONE:"不可答",AMBIGUOUS:"有歧义"};
const verdicts = {PASS:"通过",FAIL:"不通过",UNSURE:"待讨论"};
const grades = {1:"1",2:"2",3:"3",4:"4",5:"5"};
const dimensions = {factuality:"事实准确性",faithfulness:"证据忠实度",completeness:"完整性",
  relevance:"相关性",citation_quality:"引用质量",refusal_correct:"拒答合理性"};
const dimOptions = {
  citation_quality:{supported:"引用支持",wrong:"引用错误",missing:"缺引用",redundant:"冗余",na:"不适用"},
  refusal_correct:{true:"合理",false:"不合理"}
};
const support = {S:"证据支持",C:"证据矛盾",U:"无依据"};
const code = new URLSearchParams(location.hash.slice(1)).get("invite");
if (location.hash) history.replaceState(null,"",location.pathname);
window.onhashchange = () => { if (location.hash.startsWith("#invite=")) location.reload(); };

let tasks, schema, session, state, answers, pos, item, personal;
let dirty = false, pending, timer, busy = false;
const reviewer = () => state.role === "reviewer";
const locked = () => Boolean(state.receipt && !state.can_revise);
const done = t => Boolean(answers[t.case_id] && !Object.hasOwn(state.issues,t.case_id));
const firstMissing = () => tasks.findIndex(t => !done(t));
const metric = n => n == null ? "—" : n.toFixed(3);
const percent = n => n == null ? "—" : (n * 100).toFixed(1) + "%";

async function api(action, data = {}) {
  const response = await fetch("/api/panel/" + action, {
    method:"POST", headers:{"Content-Type":"application/json","X-Zhiyu-Client":"annotation"},
    body:JSON.stringify(data)
  });
  const body = await response.json();
  if (!response.ok) throw Object.assign(new Error(body.detail), {status:response.status});
  $("#alert").hidden = true;
  return body;
}
function warn(err, retry) {
  $("#alert span").textContent = err.status ? err.message : "暂时无法连接，保留本页并重试。";
  $("#retry").hidden = !retry || err.status === 409;
  $("#retry").onclick = retry;
  $("#alert").hidden = false;
}

function select(parent,name,options,value,set,blank=true) {
  const label = el("label",name), box = el("select");
  if (blank) box.add(new Option("未评",""));
  for (const [k,v] of Object.entries(options)) box.add(new Option(v,k));
  box.value = value ?? "";
  box.onchange = () => { set(box.value); edit(); };
  label.append(box);
  parent.append(label);
}

function claimFields() {
  $("#claims").replaceChildren();
  const refs = Object.fromEntries(tasks[pos].evidence.map(e => [e.ref,"材料 " + e.ref]));
  for (const [i,c] of (item.claims || []).entries()) {
    const row = el("section");
    row.append(el("b","断言 " + (i+1)));
    const input = (name,text,set) => {
      const box = el("input");
      box.placeholder = name;
      box.setAttribute("aria-label", name);
      box.value = text;
      box.oninput = () => { set(box.value); edit(); };
      row.append(box);
    };
    const button = (text,handler) => {
      const b = el("button",text);
      b.onclick = () => { handler(); claimFields(); edit(); };
      row.append(b);
    };
    const addRef = () => { c.evidence_refs.push(tasks[pos].evidence[0].ref); c.quotes.push(""); };
    input("从回答中摘录原文",c.text,v => c.text = v);
    select(row,"材料关系",support,c.label,v => {
      c.label = v;
      if (v !== "U" && !c.quotes.length && tasks[pos].evidence.length) addRef();
      claimFields();
    },false);
    c.evidence_refs.forEach((ref,j) => {
      select(row,"依据 "+(j+1),refs,ref,v => c.evidence_refs[j] = +v,false);
      input("从材料中摘录原文",c.quotes[j],v => c.quotes[j] = v);
    });
    if (tasks[pos].evidence.length) button("增加依据",addRef);
    if (c.quotes.length > (c.label === "U" ? 0 : 1))
      button("移除末条依据",() => { c.evidence_refs.pop(); c.quotes.pop(); });
    button("移除断言",() => {
      item.claims.splice(i,1);
      item.claims.forEach((other,j) => other.id = "c" + (j+1));
      if (!item.claims.length) delete item.claims;
    });
    $("#claims").append(row);
  }
  $("#add").disabled = item.claims?.length >= 50;
}

$("#add").onclick = () => {
  item.claims ??= [];
  const ref = tasks[pos].evidence[0]?.ref;
  item.claims.push({id:"c"+(item.claims.length+1),text:"",label:ref ? "S":"U",
                    evidence_refs:ref ? [ref]:[],quotes:ref ? [""]:[]});
  claimFields();
  edit();
};

function dashboard() {
  $("#quality").hidden = !reviewer();
  $("#work").hidden = reviewer() && !state.ready;
  if (!reviewer()) return;
  $("#split").textContent = {dev:"开发",selection:"选拔",blind:"盲测"}[state.split];
  $("#waiting").textContent = "独立标注已交 " + state.returned + " / 2" +
    (state.ready ? " · 一致性基于仲裁前原稿，— 表示无法估计。" : " · 收齐两份后才能查看和裁决。");
  $("#more").hidden = $("#conflict").hidden = !state.ready;
  if (!state.ready) return;
  const q = state.quality, m = q.agreement;
  const stats = {"有效配对":m.valid+"/"+m.total,"判词一致":percent(m.agreement),
    "判词 κ":metric(m.kappa),"加权 κ":metric(m.weighted_kappa),"分歧题":q.conflicts.length,
    "未决裁决":q.unresolved};
  $("#metrics").replaceChildren(...Object.entries(stats).map(([name,value]) => {
    const card = el("div",name);
    card.append(el("b",value));
    return card;
  }));
  $("#distribution").textContent = "已核验 " + q.reviewed + " 题 · 裁决分布（1 → 5 分） " +
    q.scores.join(" / ") + " · 待讨论不计分";
  $("#detail").textContent = [
    "独立双标覆盖 100% · 可评分 " + percent(m.coverage) + " · 至少一人待讨论 " + m.unsure + " 题",
    "可选分项未对齐 " + q.unmatched_optional.length + " 题（缺项本身不计分歧）",
    "判词 α " + metric(m.alpha) + " · 有序 α " + metric(m.alpha_ordinal) + " · 评分一致 " + percent(m.score_agreement),
    "乙减甲均差 " + metric(m.bias) + " 分 · MAE " + metric(m.mae) + " · RMSE " + metric(m.rmse),
    "同题面重复 " + (m.total-q.distinct) + " · 有定位引文的断言 " + q.verified_quotes + " / " + q.claims,
    "裁决错误类型（可多选） " + (Object.entries(q.errors).map(([k,n]) => schema.errors[k]+" "+n).join("、") || "暂无"),
    "一致性不代表正确性。冻结前请核查标注者独立性、事件同源和证据质量。"
  ].join("\n");
  $("#conflict").disabled = !q.conflicts.length;
  $("#freeze").hidden = !locked() || state.frozen;
}

function peers(id) {
  $("#reviews").hidden = !reviewer();
  if (!reviewer()) return;
  $("#peers").replaceChildren(...state.reviews.map((rows,i) => {
    const a = rows[id], block = el("section");
    block.append(el("b",(i ? "乙":"甲")+" · "+ability[a.answerability]+" · "+
      (a.overall_score ? a.overall_score+" 分 · ":"")+verdicts[a.verdict]));
    const lines = [a.error_types.map(c => schema.errors[c]).join("、"), a.reason];
    for (const [k,v] of Object.entries(a.dimensions || {}))
      if (v != null) lines.push(dimensions[k]+" "+(dimOptions[k] || grades)[v]);
    for (const c of a.claims || [])
      lines.push(c.text+" · "+support[c.label]+" "+c.quotes.map((q,j) => "["+c.evidence_refs[j]+"] "+q).join("、"));
    block.append(el("p",lines.filter(Boolean).join("\n")));
    return block;
  }));
}

function update() {
  dashboard();
  if ($("#work").hidden) return;
  const n = tasks.filter(done).length;
  $("#count").textContent = "已完成 "+n+" / "+tasks.length;
  $("progress").max = tasks.length;
  $("progress").value = n;
  [...$("nav").children].forEach((btn,i) => {
    const ok = done(tasks[i]);
    btn.textContent = (ok ? "✓ ":"")+String(i+1).padStart(2,"0");
    btn.classList.toggle("done",ok);
    btn.classList.toggle("flag",state.quality?.conflicts.includes(tasks[i].case_id) || false);
    btn.setAttribute("aria-current",i === pos);
  });
  const mark = (area,values) => document.querySelectorAll(area+" button").forEach(
    b => b.setAttribute("aria-pressed",values.includes(b.dataset.value)));
  mark("#ability",[item.answerability]);
  mark("#grades",[item.verdict === "UNSURE" ? "skip" : String(item.overall_score)]);
  mark("#errors",item.error_types);
  $("#faults").hidden = item.verdict !== "FAIL";
  $("#decision").textContent = verdicts[item.verdict] || "未评分";
  $("#decision").classList.toggle("fail",item.verdict === "FAIL");
  $("#anchor").textContent = item.overall_score ? schema.scores[item.overall_score-1] :
    item.verdict === "UNSURE" ? "待讨论不计分，请说明争议。" : "1–3 分不通过，4–5 分通过。合理拒答也可得满分。";
  $("#limit").textContent = item.reason.length+" / 300";
  $("#controls").disabled = locked() || busy;
  $("#prev").disabled = !pos || busy;
  const last = pos === tasks.length-1;
  $("#next").textContent = last ? "找未完成题":"下一题";
  $("#next").disabled = busy || (last && (firstMissing()<0 || firstMissing()===pos));
  $("#save").hidden = $("#submit").hidden = locked();
  $("#submit").disabled = n !== tasks.length || busy || dirty || Boolean(pending);
  $("#issue").textContent = dirty ? "" : state.issues[tasks[pos].case_id] || "";
  $("#hint").textContent = locked() ? "本批已锁定，可切换题号查看。" :
    reviewer() ? "橙色下划线表示两人分歧或待讨论。请独立核对每题并写下裁决依据。" : "可先跳过，全部填齐后再提交。";
  $("#receipt").hidden = !state.receipt;
  if (state.receipt) {
    $("#receipt-title").textContent = state.frozen ? "已冻结" : state.can_revise ? "已记录待讨论，仍需复核" : "已提交";
    $("#confirmation").textContent = state.digest ? "版本指纹 "+state.digest :
      state.can_revise ? "修改待讨论题并重新提交，解决全部争议后才能冻结。" :
      !personal ? "仅为本机练习，不进入金标。" : "请保留回执。请勿公开个人链接和标注内容。";
    $("#number").textContent = state.receipt;
  }
  $("#saved").textContent = locked() ? "已锁定" : pending ? "正在保存…" : dirty ? "未保存" :
    state.revision ? "已保存" : "自动保存已开启";
  document.querySelectorAll("#evidence button").forEach(b => b.disabled = locked() || busy);
}

function show(index) {
  pos = index;
  const t = tasks[pos];
  item = answers[t.case_id] || {answerability:null,overall_score:null,verdict:null,reason:"",error_types:[]};
  $("#sequence").textContent = "第 "+(pos+1)+" 题";
  $("#ask").textContent = t.question;
  $("#answer").textContent = [t.answer,...t.citations.map(i => "["+i+"]")].join(" ");
  $("#evidence").replaceChildren(...t.evidence.map(e => {
    const li = el("li"), ref = el("button","["+e.ref+"]");
    ref.onclick = () => {
      const box = $("#reason");
      if (box.value.length + ref.textContent.length + 1 > 300) return;
      box.setRangeText(ref.textContent+" ",box.selectionStart,box.selectionEnd,"end");
      box.focus();
      edit();
    };
    li.append(ref,el("span",e.text));
    return li;
  }));
  $("#reason").value = item.reason;
  $("#dimensions").replaceChildren();
  for (const [key,name] of Object.entries(dimensions)) {
    select($("#dimensions"),name,dimOptions[key] || grades,item.dimensions?.[key],v => {
      item.dimensions ??= {};
      if (!v) delete item.dimensions[key];
      else item.dimensions[key] = key === "refusal_correct" ? v === "true" :
        key === "citation_quality" ? v : +v;
      if (!Object.keys(item.dimensions).length) delete item.dimensions;
    });
  }
  $("#expert").open = Boolean(item.dimensions || item.claims?.length);
  claimFields();
  peers(t.case_id);
  update();
  const nav = $("nav"), btn = nav.children[pos];
  nav.scrollLeft += btn.getBoundingClientRect().left - nav.getBoundingClientRect().left +
    (btn.offsetWidth - nav.clientWidth) / 2;
  nav.scrollTop += btn.getBoundingClientRect().top - nav.getBoundingClientRect().top +
    (btn.offsetHeight - nav.clientHeight) / 2;
}

async function enter(token) {
  $("#enter button").disabled = true;
  try {
    let response = token ? await api("start",{code:token}) : await api("load");
    if (!response.private && !response.state) response = await api("start");
    if (!response.state) { $("#login").hidden = false; return; }
    ({cases:tasks,schema,session,state,private:personal} = response);
    answers = Object.assign(Object.create(null),state.answers);
    $("#code").value = "";
    $("#login").hidden = true;
    $("#desk").hidden = $("#leave").hidden = false;
    $("#title").textContent = reviewer() ? "复核与仲裁" : personal ? "独立标注" : "五级评分练习";
    $("#intro").textContent = reviewer() ? "先核查原始证据，再逐题裁决。两份独立记录会保留。" :
      personal ? "仅依据题内材料，请独立判断。凭原链接可继续。" : "公开合成题 · 仅在本机练习，结果不参与教师选拔。";
    $("#anchors").replaceChildren(...schema.scores.map((s,i) => el("li",(i+1)+" 分  "+s)));
    buttons("#ability",ability,key => {
      item.answerability = key;
      if (key === "AMBIGUOUS") choose("skip");
      else edit();
    });
    buttons("#grades",{...grades,skip:"待讨论"},choose);
    buttons("#errors",schema.errors,key => {
      const selected = new Set(item.error_types);
      if (selected.has(key)) selected.delete(key); else selected.add(key);
      item.error_types = [...selected];
      edit();
    });
    $("nav").replaceChildren(...tasks.map((t,i) => {
      const b = el("button");
      b.onclick = () => go(i);
      b.setAttribute("aria-label","第 "+(i+1)+" 题");
      return b;
    }));
    dashboard();
    if (!$("#work").hidden) {
      const unresolved = state.can_revise ? tasks.findIndex(t => answers[t.case_id].verdict === "UNSURE") : -1;
      show(Math.max(0,unresolved >= 0 ? unresolved : firstMissing()));
    }
  } catch (e) {
    if (e.status === 401) {
      if (!token) await api("leave").catch(() => {});
      $("#login").hidden = false;
    }
    warn(e,e.status === 401 ? () => location.reload() : () => enter(token));
  } finally {
    $("#enter button").disabled = false;
    $("#loading").hidden = true;
  }
}

function choose(key) {
  item.overall_score = key === "skip" ? null : Number(key);
  item.verdict = key === "skip" ? "UNSURE" : Number(key) >= 4 ? "PASS" : "FAIL";
  if (item.verdict !== "FAIL") item.error_types = [];
  edit();
}

function edit() {
  item.reason = $("#reason").value;
  answers[tasks[pos].case_id] = item;
  state.issues[tasks[pos].case_id] = "";
  dirty = true;
  update();
  clearTimeout(timer);
  timer = setTimeout(flush,350);
}

// Serialize edits against a revision. A late response must not replace newer typing.
function flush() {
  clearTimeout(timer);
  if (pending) return pending;
  if (!dirty) return Promise.resolve(true);
  pending = (async () => {
    try {
      while (dirty) {
        dirty = false;
        state = (await api("save",{session,revision:state.revision,answers})).state;
      }
      return true;
    } catch (e) {
      clearTimeout(timer);
      dirty = true;
      warn(e,flush);
      return false;
    } finally {
      pending = null;
      update();
    }
  })();
  update();
  return pending;
}

async function go(index) {
  if (busy || index < 0 || !await flush()) return;
  show(index);
  $("#ask").focus({preventScroll:true});
  if (matchMedia("(max-width:810px)").matches) $("article").scrollIntoView();
}

async function commit(action) {
  if (busy || !await flush()) return;
  busy = true;
  update();
  try {
    state = (await api(action,{session,revision:state.revision,
      ...(action === "submit" ? {answers} : {})})).state;
    window.scrollTo(0,0);
  } catch (e) {
    warn(e,() => confirmAction(action));
  } finally {
    busy = false;
    update();
  }
}

function confirmAction(action) {
  const freeze = action === "freeze";
  $("#confirm-title").textContent = freeze ? "冻结本批金标？" : "确认提交本批？";
  const summary = Object.entries(verdicts).map(([value,label]) => label+" "+
    Object.values(answers).filter(a => a.verdict === value).length+" 题").join("，");
  $("#summary").textContent = summary+"。"+(freeze ?
    "请确认两位标注者相互独立、已检查同源泄漏及所有分歧。冻结后不可覆盖。" :
    reviewer() ? "无待讨论题的裁决提交后不可修改。有未决题时需修订后重交。" : "提交后仅可查看。");
  $("#confirm").textContent = freeze ? "确认冻结" : "确认提交";
  $("#confirm").onclick = () => { $("#confirm-box").close(); commit(action); };
  $("#confirm-box").showModal();
}

$("#enter").onsubmit = e => { e.preventDefault(); enter($("#code").value.trim()); };
$("#refresh").onclick = async () => { if (!busy && await flush()) location.reload(); };
$("#conflict").onclick = () => {
  const flags = state.quality.conflicts;
  const i = tasks.findIndex((t,n) => n > pos && flags.includes(t.case_id));
  go(i >= 0 ? i : tasks.findIndex(t => flags.includes(t.case_id)));
};
$("#reason").oninput = edit;
$("#save").onclick = flush;
$("#next").onclick = () => go(pos+1 === tasks.length ? firstMissing() : pos+1);
$("#prev").onclick = () => go(pos-1);
$("#submit").onclick = () => confirmAction("submit");
$("#freeze").onclick = () => confirmAction("freeze");
$("#guide").onclick = () => $("#rules").showModal();
$("#rules button").onclick = () => $("#rules").close();
$("#cancel").onclick = () => $("#confirm-box").close();
$("#leave").onclick = async () => {
  if (busy || !confirm(personal ? "退出后请用原链接重新进入。" : "退出后将无法恢复这份练习，确定退出？")) return;
  if (!await flush()) return;
  try {
    await api("leave");
    location.replace(personal ? "/annotate" : "/");
  } catch (e) { warn(e); }
};
$("#download").onclick = () => {
  const data = {rubric_version:schema.version,receipt:state.receipt,submitted_at:state.submitted_at,
    kind:personal ? "individual" : "practice",answers:state.answers};
  const url = URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));
  const link = el("a");
  link.href = url;
  link.download = "scores-"+state.receipt+".json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url),1000);
};
window.addEventListener("beforeunload",event => {
  if (dirty || pending || busy) { event.preventDefault(); event.returnValue = true; }
});
document.addEventListener("visibilitychange",() => { if (document.hidden && dirty) flush(); });
enter(code);
