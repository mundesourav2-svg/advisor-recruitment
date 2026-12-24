"use strict";
const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const link = (u) => (/^https:\/\//.test(u || "") ? esc(u) : "");
const plural = (n, one, many = one + "s") => `${n} ${n === 1 ? one : many}`;

const STOPS = [["uploaded", "Uploaded"], ["reached", "Spoken to"], ["qualified", "Qualified"], ["booked", "Visit booked"], ["confirmed", "Confirmed"]];
const SIDINGS = [["review", "Needs review"], ["stopped", "Not going ahead"]];
const STATUS = {
  NEW: ["Not called yet", "off"], NO_ANSWER: ["No answer", "warn"], CALLBACK: ["Call back later", "warn"],
  NEEDS_REVIEW: ["Needs review", "warn"], QUALIFIED: ["Qualified, no visit yet", "warn"], BOOKED: ["Visit booked", "good"],
  CONFIRMED: ["Visit confirmed", "good"], NOT_INTERESTED: ["Not interested", "off"], NOT_ELIGIBLE: ["Does not qualify", "off"],
  WRONG_NUMBER: ["Wrong number", "off"], DO_NOT_CALL: ["Do not call", "bad"], CANCELLED: ["Visit cancelled", "off"],
};
const WORK = { SCREEN: "screening", BOOK: "booking", CONFIRM: "confirmation" };
const LANG = { HINDI: "Hindi", ENGLISH: "English", MARATHI: "Marathi" };

let state = null, stage = "uploaded", tab = "candidates", openLead = null, draft = null;
const painted = {};

function paint(id, html) {            // only touch the page when something changed
  if (painted[id] === html) return false;
  painted[id] = html; $(id).innerHTML = html; return true;
}
function toast(text, bad) {
  $("toast").textContent = text; $("toast").className = "show" + (bad ? " bad" : "");
  clearTimeout(toast.t); toast.t = setTimeout(() => ($("toast").className = ""), bad ? 6000 : 3000);
}
async function api(path, method = "GET", body) {
  const opt = { method, headers: { "X-Requested-With": "console" } };
  if (body instanceof FormData) opt.body = body;
  else if (body) { opt.body = JSON.stringify(body); opt.headers["Content-Type"] = "application/json"; }
  const r = await fetch(path, opt);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Check the values you entered and try again.");
  return data;
}
async function attempt(work) {
  try { await work(); } catch (e) { toast(e.message, true); }
  await refresh();
}
function ask(head, text, yes) {
  $("askhead").textContent = head; $("asktext").textContent = text; $("askyes").textContent = yes;
  $("ask").returnValue = "no"; $("ask").showModal();
  return new Promise((done) => $("ask").addEventListener("close", () => done($("ask").returnValue === "yes"), { once: true }));
}
const when = (iso) => new Date(iso).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
const clock = (t) => new Date(`2000-01-01T${t}`).toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" });
const dayName = (d) => new Date(`${d}T12:00`).toLocaleDateString("en-IN", { weekday: "long", day: "numeric", month: "long" });

// ---- header and line map ------------------------------------------------------------------
function drawTop() {
  const s = state, live = s.mode === "live";
  $("company").textContent = s.company;
  $("mode").textContent = live ? "Live: real phone calls" : "Simulated: no real calls";
  $("mode").className = "mode" + (live ? " live" : "");
  const busy = s.on_call || s.waiting.n;
  $("calling").textContent = s.paused ? "Calling is paused"
    : !s.calling_open ? `Calling opens ${when(s.next_open)}`
    : s.on_call ? `${plural(s.on_call, "call")} in progress` : s.waiting.n ? `Next call ${when(s.waiting.at)}` : "No calls in progress";
  $("pause").hidden = !busy && !s.paused;
  $("pause").textContent = s.paused ? "Resume calling" : "Pause calling";
  $("alert").hidden = !s.alert; $("alert").textContent = s.alert || "";
  const stop = ([key, name], cls) => `<button class="stop ${cls}" data-stage="${key}" aria-pressed="${stage === key}"><b>${s.counts[key]}</b><i></i><span>${name}</span></button>`;
  paint("line", STOPS.map((x, i) => stop(x, i === 0 ? "first" : i === STOPS.length - 1 ? "last" : "")).join("") + "<span></span>" + SIDINGS.map((x) => stop(x, "side")).join(""));
}

// ---- candidates ---------------------------------------------------------------------------
function drawCandidates(rows) {
  const none = state.counts.uploaded === 0;
  $("empty").hidden = !none; $("tablewrap").hidden = none || !rows.length;
  document.querySelector(".bar").hidden = none; $("reset").hidden = none;
  $("sample").hidden = state.mode === "live";
  $("start").hidden = !state.not_started;
  $("start").textContent = `Start calling ${plural(state.not_started, "candidate")}`;
  $("confirm").disabled = state.counts.booked === state.counts.confirmed;
  $("none").hidden = none || rows.length > 0;
  $("none").textContent = $("search").value ? "No candidate matches this search." : "Nobody is at this stage yet.";
  paint("rows", rows.map((r) => {
    const [name, tone] = STATUS[r.status];
    const kind = r.calling && WORK[r.calling][0].toUpperCase() + WORK[r.calling].slice(1);
    const now = r.calling ? (["INITIATED", "RINGING", "IN_PROGRESS"].includes(r.call_status) ? `<span class="oncall">On ${WORK[r.calling]} call</span>`
        : r.call_status === "COMPLETED" ? `${kind} call ended, waiting for the result` : `${kind} call waiting for Hunar to dial`)
      : r.next_workflow ? `${WORK[r.next_workflow][0].toUpperCase() + WORK[r.next_workflow].slice(1)} call ${new Date(r.next_at) <= Date.now() ? "queued" : when(r.next_at)}` : "";
    return `<tr class="row" data-lead="${r.id}"><td><button class="link">${esc(r.name)}</button><small>${esc(r.phone)}, ${LANG[r.language]}</small></td>
      <td>${esc(r.area)}</td><td><span class="s ${tone}">${name}</span></td><td>${r.status === "BOOKED" ? "" : esc(r.reason)}</td><td>${esc(r.visit || "")}</td><td>${now}</td></tr>`;
  }).join(""));
}
async function send(file) {
  if (!file) return;
  const form = new FormData(); form.append("file", file);
  await attempt(async () => showReport(await api("/api/leads/upload", "POST", form)));
  $("file").value = $("file2").value = "";
}
function showReport(r) {
  const skipped = r.rejected.length;
  $("report").innerHTML = `<div class="report"><strong>${esc(r.file)}: ${plural(r.added, "candidate")} added${skipped ? `, ${plural(skipped, "row")} skipped` : ""}.</strong>
    ${skipped ? `<ul>${r.rejected.slice(0, 20).map((x) => `<li>Row ${x.row}${x.name ? `, ${esc(x.name)}` : ""}: ${esc(x.problem.toLowerCase())}</li>`).join("")}${skipped > 20 ? `<li>and ${skipped - 20} more</li>` : ""}</ul>` : ""}</div>`;
}

// ---- one candidate ------------------------------------------------------------------------
async function drawLead() {
  if (!openLead) return;
  const d = await api(`/api/leads/${openLead}`);
  const [name, tone] = STATUS[d.status], busy = d.calls.some((c) => !c.done);
  const open = state.slots.filter((s) => s.open && s.booked < s.capacity && new Date(`${s.date}T${s.time}+05:30`) > Date.now());
  const pairs = (o) => Object.entries(o).filter(([, v]) => v !== "" && v != null).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("");
  const pretty = (k) => k.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()).replace(/\bAi\b/i, "AI");
  const html = `<header><div><h2>${esc(d.name)}</h2><p>${esc(d.phone)}</p><p><span class="s ${tone}">${name}</span>${d.reason ? `. ${esc(d.reason)}` : ""}</p></div><button data-close>Close</button></header>
  <div class="body">
    ${d.status === "DO_NOT_CALL" ? "" : `<div class="inline">
      ${d.status === "NEEDS_REVIEW" ? `<button class="primary" data-act="approve" ${busy ? "disabled" : ""}>Approve and call to book</button>` : ""}
      <button data-act="call_again" ${busy ? "disabled" : ""}>Call again</button>
      ${d.visit ? `<button data-act="cancel_visit" ${busy ? "disabled" : ""}>Cancel visit</button>` : ""}
      <button data-act="do_not_call" ${busy ? "disabled" : ""}>Mark do not call</button></div>
      <label>${d.visit ? "Move visit to" : "Book a visit yourself"}<select data-book ${busy ? "disabled" : ""}><option value="">Choose a time</option>${open.map((s) => `<option value="${s.id}">${esc(s.label)}</option>`).join("")}</select></label>`}
    ${d.visit ? `<div><h3>Visit</h3><p>${esc(d.visit.label)}</p><p>${esc(state.setup.venue)}</p></div>` : ""}
    ${Object.keys(d.facts).length ? `<div><h3>What they told us</h3><dl>${pairs(d.facts)}</dl></div>` : ""}
    <div>${d.calls.map((c) => {
      const res = c.result || {}, { call_summary, ...rest } = res;
      const scored = c.checks.filter((k) => k.result !== "skipped");
      return `<div class="call"><h3>${esc(c.title)}, attempt ${c.attempt}</h3><p class="hint">${when(c.created_at)}${c.duration ? `, ${Math.round(c.duration)} seconds` : ""}${c.done ? "" : `, ${esc(c.status.toLowerCase().replace(/_/g, " "))}`}</p>
        <p>${esc(call_summary || c.outcome || "")}</p>
        ${link(c.recording_url) ? `<audio controls preload="none" src="${link(c.recording_url)}"></audio>` : ""}
        ${scored.length ? `<ul>${scored.map((k) => `<li><span class="${k.result}">${k.result === "pass" ? "Passed" : "Failed"}</span> ${esc(k.result === "fail" ? k.problem : k.name)}</li>`).join("")}</ul>` : ""}
        <details><summary>Data from this call</summary>${c.offered.length ? `<p>Times offered: ${c.offered.map(esc).join("; ")}</p>` : ""}<dl>${pairs(Object.fromEntries(Object.entries(rest).map(([k, v]) => [pretty(k), v])))}</dl></details></div>`;
    }).join("")}</div>
    <div><h3>History</h3><dl>${d.events.map((e) => `<dt>${when(e.at)}</dt><dd>${esc(e.text)}</dd>`).join("")}</dl></div>
  </div>`;
  if (painted.drawer === html || $("drawer").contains(document.activeElement) && document.activeElement.tagName === "SELECT") return;
  const opened = [...$("drawer").querySelectorAll("details")].map((x) => x.open), top = $("drawer").scrollTop;
  paint("drawer", html);
  [...$("drawer").querySelectorAll("details")].reverse().forEach((x, i) => (x.open = opened[opened.length - 1 - i] || false));
  $("drawer").scrollTop = top;
}

// ---- visits -------------------------------------------------------------------------------
function drawVisits() {
  const people = {}; state.visits.forEach((v) => (people[v.slot_id] ??= []).push(v));
  const days = {}; state.slots.forEach((s) => (days[s.date] ??= []).push(s));
  paint("calendar", Object.entries(days).map(([d, list]) => `<div class="day"><h2>${dayName(d)}</h2>${list.map((s) => {
    const who = people[s.id] || [];
    const seats = s.capacity > 24 ? `${s.booked} of ${s.capacity}` : Array.from({ length: Math.max(s.capacity, who.length) }, (_, i) => `<i class="${who[i] ? who[i].status.toLowerCase() : ""}"></i>`).join("");
    return `<div class="slot"><strong>${clock(s.time)}</strong><div class="seats" title="${s.booked} of ${s.capacity} places taken">${seats}</div>
      <div class="people">${who.map((v) => `<button data-lead="${v.id}">${esc(v.name)}</button>`).join("") || `<span class="hint">${s.open ? "No visits yet" : "Closed"}</span>`}</div></div>`;
  }).join("")}</div>`).join("") + `<p class="hint">Yellow squares are booked visits. Violet squares are confirmed.</p>`);
  if (!draft) {
    draft = { dates: [...state.setup.dates], times: [...state.setup.times] };
    $("setup").venue.value = state.setup.venue; $("setup").capacity.value = state.setup.capacity; drawChips();
  }
}
function drawChips() {
  const chip = (kind, v, text) => `<button type="button" data-remove="${kind}" data-value="${v}" aria-label="Remove ${text}">${text} ×</button>`;
  $("dates").innerHTML = draft.dates.sort().map((d) => chip("dates", d, new Date(`${d}T12:00`).toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" }))).join("");
  $("times").innerHTML = draft.times.sort().map((t) => chip("times", t, clock(t))).join("");
}

// ---- quality ------------------------------------------------------------------------------
async function drawQuality() {
  const q = await api("/api/quality"), ok = q.scenarios.filter((s) => s.pass).length;
  const mark = (r) => ({ pass: "Passed", fail: "Failed", warn: "Look at this", skipped: "Not needed" }[r]);
  const html = `
  <div><h2>Finished conversations</h2><p>Every call that connects is checked automatically. ${q.scored ? `${plural(q.scored, "conversation")} checked so far.` : "Results appear after the first calls."}</p>
    ${q.tally.length ? `<div class="scroll"><table><thead><tr><th>Check</th><th class="num">Passed</th><th class="num">Failed</th></tr></thead><tbody>${q.tally.map((t) => `<tr><td>${esc(t.name)}</td><td class="num">${t.pass}</td><td class="num ${t.fail ? "fail" : ""}">${t.fail}</td></tr>`).join("")}</tbody></table></div>` : ""}
    ${q.flagged.length ? `<h3 style="margin-top:18px">Listen to these</h3><div class="scroll"><table><thead><tr><th>Candidate</th><th>Call</th><th>What failed</th></tr></thead><tbody>${q.flagged.map((f) => `<tr class="row" data-lead="${f.lead_id}"><td><button class="link">${esc(f.name)}</button></td><td>${esc(f.call)}</td><td>${f.failed.map(esc).join("<br>")}</td></tr>`).join("")}</tbody></table></div>` : ""}</div>
  <div><h2>Test scenarios: ${ok} of ${q.scenarios.length} pass</h2><p>Scripted call results run through the same decision code that live calls use. Calling cannot start unless all of them pass.</p>
    <details><summary>See every scenario</summary><div class="scroll"><table><thead><tr><th>Scenario</th><th>Call</th><th>Expected</th><th>Result</th></tr></thead><tbody>${q.scenarios.map((s) => `<tr><td>${esc(s.name)}</td><td>${WORK[s.workflow]}</td><td>${s.expected.status ? STATUS[s.expected.status][0] : "Booking unchanged"}${s.expected.slot ? `, ${esc(s.expected.slot)}` : ""}</td><td class="${s.pass ? "pass" : "fail"}">${s.pass ? "Passed" : `Got ${esc(s.got.status || "no change")}`}</td></tr>`).join("")}</tbody></table></div></details></div>
  <div><h2>Voice agents</h2><p>Hunar writes each agent's prompt from our description. The result is checked before the agent may call anyone.</p>
    ${q.agents.map((a) => `<details><summary>${esc(a.title)}, ${LANG[a.language]}: ${a.checks.some((c) => c.result === "fail") ? '<span class="fail">failed a check</span>' : '<span class="pass">ready</span>'}</summary><ul>${a.checks.map((c) => `<li><span class="${c.result}">${mark(c.result)}</span> ${esc(c.name)}</li>`).join("")}</ul><pre>${esc(a.prompt)}</pre></details>`).join("") || '<p class="hint">Agents are created the first time they are needed.</p>'}</div>
  <div><h2>Hunar Eval API</h2><p>${q.hunar_eval_connected ? "Connected." : "Not connected. Hunar's published API reference has no Eval endpoints, so all the checks on this page run inside this app."}</p></div>`;
  const opened = [...$("quality").querySelectorAll("details")].map((x) => x.open);
  if (paint("quality", html)) [...$("quality").querySelectorAll("details")].forEach((x, i) => (x.open = opened[i] || false));
}

// ---- loop ---------------------------------------------------------------------------------
async function refresh() {
  try {
    state = await api("/api/state");
    drawTop();
    if (tab === "candidates") drawCandidates(await api(`/api/leads?${new URLSearchParams({ stage, q: $("search").value })}`));
    if (tab === "visits") drawVisits();
    if (tab === "quality") await drawQuality();
    await drawLead();
  } catch (e) { toast(e instanceof TypeError ? "The app is not responding. Check that it is still running." : e.message, true); }
}
function show(name) {
  tab = name;
  document.querySelectorAll("[role=tab]").forEach((b) => b.setAttribute("aria-selected", b.dataset.tab === name));
  document.querySelectorAll("[role=tabpanel]").forEach((p) => (p.hidden = p.id !== name));
  refresh();
}

document.addEventListener("click", async (e) => {
  const t = e.target.closest("[data-stage],[data-tab],[data-lead],[data-close],[data-act],[data-remove]");
  if (!t) return;
  if (t.dataset.stage) { stage = t.dataset.stage; show("candidates"); }
  else if (t.dataset.tab) show(t.dataset.tab);
  else if (t.dataset.lead) { openLead = +t.dataset.lead; painted.drawer = null; await attempt(drawLead); if (!$("drawer").open) $("drawer").showModal(); }
  else if ("close" in t.dataset) $("drawer").close();
  else if (t.dataset.act) attempt(async () => { await api(`/api/leads/${openLead}/action`, "POST", { action: t.dataset.act }); toast("Done"); });
  else if (t.dataset.remove) { draft[t.dataset.remove] = draft[t.dataset.remove].filter((v) => v !== t.dataset.value); drawChips(); }
});
$("drawer").addEventListener("close", () => (openLead = null));
$("drawer").addEventListener("click", (e) => { if (e.target === $("drawer")) $("drawer").close(); });
$("drawer").addEventListener("change", (e) => {
  if (!("book" in e.target.dataset) || !e.target.value) return;
  const slot_id = +e.target.value; e.target.blur();
  attempt(async () => { await api(`/api/leads/${openLead}/action`, "POST", { action: "book", slot_id }); toast("Visit booked"); });
});
$("file").onchange = (e) => send(e.target.files[0]);
$("file2").onchange = (e) => send(e.target.files[0]);
$("candidates").addEventListener("dragover", (e) => { e.preventDefault(); $("empty").classList.add("over"); });
$("candidates").addEventListener("dragleave", () => $("empty").classList.remove("over"));
$("candidates").addEventListener("drop", (e) => { e.preventDefault(); $("empty").classList.remove("over"); send(e.dataTransfer.files[0]); });
$("sample").onclick = () => attempt(async () => showReport(await api("/api/leads/sample", "POST")));
$("search").oninput = () => refresh();
$("start").onclick = async () => {
  if (state.mode === "live" && !(await ask("Place real phone calls?", `Up to ${plural(state.not_started, "candidate")} will be called through Hunar. Only numbers on your allowed list are dialled.`, "Start calling"))) return;
  attempt(async () => { const r = await api("/api/launch", "POST"); toast(`${plural(r.queued, "candidate")} queued${r.held ? `. ${r.held} held: not on the allowed list` : ""}`); $("report").innerHTML = ""; });
};
$("confirm").onclick = async () => {
  if (state.mode === "live" && !(await ask("Call to confirm visits?", "Everyone with a booked visit that is not confirmed yet will be called now.", "Call them"))) return;
  attempt(async () => { const r = await api("/api/confirmations", "POST"); toast(r.queued ? `${plural(r.queued, "confirmation call")} queued` : "Everyone with a booked visit has already been called"); });
};
$("pause").onclick = () => attempt(() => api(state.paused ? "/api/resume" : "/api/pause", "POST"));
$("test").onclick = $("test2").onclick = () => {
  $("testnote").textContent = state.mode === "live" ? "This rings a real phone. The number must be on your allowed list." : "Simulated mode: no phone rings. The answers are made up.";
  $("testdialog").showModal();
};
$("testform").onsubmit = (e) => {
  if (e.submitter?.value !== "go") return;
  const f = $("testform");
  attempt(async () => { await api("/api/test-call", "POST", { name: f.elements.name.value, phone: f.elements.phone.value, language: f.elements.language.value }); toast("Test call queued"); });
};
$("adddate").onclick = () => { const v = $("newdate").value; if (v && !draft.dates.includes(v)) draft.dates.push(v); drawChips(); };
$("addtime").onclick = () => { const v = $("newtime").value; if (v && !draft.times.includes(v)) draft.times.push(v); drawChips(); };
$("setup").onsubmit = (e) => {
  e.preventDefault();
  if (!draft.dates.length || !draft.times.length) return toast("Add at least one day and one time.", true);
  attempt(async () => { await api("/api/setup", "PUT", { venue: e.target.venue.value, capacity: +e.target.capacity.value, ...draft }); draft = null; toast("Visit days saved"); });
};
$("reset").onclick = async () => {
  if (await ask("Clear all candidates?", "This deletes every candidate, call record and visit in this app. The do-not-call list is kept. It cannot be undone.", "Clear all"))
    attempt(async () => { await api("/api/reset", "POST"); $("report").innerHTML = ""; stage = "uploaded"; toast("Cleared"); });
};
(async function loop() { await refresh(); setTimeout(loop, 1500); })();
