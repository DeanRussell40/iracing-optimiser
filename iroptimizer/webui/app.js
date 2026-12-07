"use strict";
/* Talks to webapp.Api through pywebview (window.pywebview.api). Open index.html?demo to use demo.js instead. */
(() => {
const $ = id => document.getElementById(id);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
let api = null, V = null, lastPrompt = null, screen = "tune";

// ------------------------------------------------------------------ helpers
function toast(text, ok = false) {
  const t = $("toast");
  t.textContent = text; t.className = "toast" + (ok ? " ok" : ""); t.hidden = false;
  clearTimeout(toast.h); toast.h = setTimeout(() => { t.hidden = true; }, ok ? 4000 : 9000);
}
async function call(name, ...args) {
  try { return await api[name](...args); }
  catch (e) {
    if (name !== "log_js") logJs(`call ${name} failed: ${e && e.message || e}`);
    if (name !== "poll") toast("Something went wrong: " + (e && e.message || e));
    return {ok: false, failed: true};
  }
}
/** Modal dialog. Resolves true for OK, false for Cancel/Escape. */
function dialog({title, html, ok = "OK", cancel = "Cancel", prompt = false}) {
  const d = $("dlg");
  d.className = prompt ? "prompt" : "";
  $("dlg-title").textContent = title;
  $("dlg-body").innerHTML = html;
  $("dlg-ok").textContent = ok || "";
  $("dlg-ok").hidden = !ok;
  $("dlg-cancel").textContent = cancel || "";
  $("dlg-cancel").hidden = !cancel;
  return new Promise(res => {
    const done = v => { d.close(); $("dlg-ok").onclick = $("dlg-cancel").onclick = d.oncancel = null; res(v); };
    $("dlg-ok").onclick = () => done(true);
    $("dlg-cancel").onclick = () => done(false);
    d.oncancel = e => { e.preventDefault(); if (cancel) done(null); };  // Escape: neither button
    d.showModal();
    $("dlg-ok").focus();
  });
}
function show(name) {
  screen = name;
  for (const s of ["tune", "mine", "race", "testsview", "audit", "results", "backups"]) {
    $(s).hidden = s !== name;
    document.querySelector(`.nav[data-screen=${s}]`).setAttribute("aria-current", s === name);
  }
  if (name === "results") drawChart();
  if (name === "audit" && !loadAudit.done) loadAudit();
  if (name === "race") racePoll();
  if (name === "mine") loadMine();
  if (name === "tune") loadMaint();
}
// ------------------------------------------------------------------ race monitor
const RC_STATE = {idle: "Not recording", waiting: "Waiting for you to go on track…", recording: "Recording", analysing: "Analysing the session…"};
const num = (x, d = 0) => x == null || isNaN(x) ? "–" : (+x).toFixed(d);
let raceTimer = null, raceKey = "";
function renderRace(r) {
  if (!r) return;
  const busy = r.state !== "idle";
  $("rc-state").textContent = RC_STATE[r.state] || r.state;
  $("rc-auto").checked = !!r.auto;
  $("rc-start").hidden = busy; $("rc-stop").hidden = !busy;
  const L = r.live || {};
  $("rc-live").hidden = r.state !== "recording";
  $("rc-live").innerHTML = [["FPS", num(L.fps)], ["GPU load", L.gpu == null ? "–" : L.gpu + "%"],
    ["Cars near", L.cars_near ?? "–"], ["Time", `${Math.floor((L.elapsed_s || 0) / 60)}:${String((L.elapsed_s || 0) % 60).padStart(2, "0")}`]]
    .map(([a, b]) => `<div><small>${esc(a)}</small><b>${esc(b)}</b></div>`).join("");
  $("rc-log").hidden = !r.logs.length;
  $("rc-log").innerHTML = r.logs.map(l => `<li><span>${esc(l.t)}</span>${esc(l.text)}</li>`).join("");
  const a = r.last;
  $("rc-last").hidden = !a;
  if (!a) return;
  const key = (a.t || "") + (a.csv || "");
  if (key === raceKey) return;  // keep the ticks the user set
  raceKey = key;
  $("rc-title").textContent = `Last session: ${a.track || "track unknown"}${a.car ? ", " + a.car : ""} (${a.session || "session"}, ${num(a.minutes, 1)} min)`;
  $("rc-nums").innerHTML = [["Average", num(a.avg)], ["5% low", num(a.low5)], ["1% low", num(a.low1)],
    ["Smooth", a.smooth ? "Yes" : "No"]]
    .map(([x, y]) => `<div><small>${esc(x)}</small><b>${esc(y)}</b></div>`).join("");
  const LIM = {gpu: "The graphics card was fully used for {p}% of the session. On a fast card at 7680x1440 that's expected, not a fault.",
               cpu: "The processor set the pace for {p}% of the session, so graphics changes move the worst frames little.",
               cap: "Your frame cap held the rate for {p}% of the session."};
  $("rc-limit").textContent = (a.smooth ? `Smooth: the 1% low (${num(a.low1)}) is above the ${num(a.smooth_bar)} FPS bar. ` : `Not smooth: the 1% low (${num(a.low1)}) is under the ${num(a.smooth_bar)} FPS bar. `) +
    (a.limit && LIM[a.limit] ? LIM[a.limit].replace("{p}", num(a.limit_pct)) : "");
  $("rc-recs").innerHTML = a.recs.length ? a.recs.map(c =>
    `<li><span class="pri p${esc(c.priority)}">P${esc(c.priority)}</span><div><strong>${esc(c.title)}</strong>` +
    (c.applicable ? ` <span class="chg">${esc(c.current)} → ${esc(c.proposed)}</span>` : "") +
    `<p>${esc(c.reason)}</p></div>` +
    (c.applicable ? `<label class="toggle"><input type="checkbox" data-rec="${esc(c.id)}"${c.priority === 1 ? " checked" : ""}> Apply</label>` : "<span></span>") + "</li>").join("")
    : `<li><span></span><div>Nothing to change: this session gave no reason to.</div><span></span></li>`;
  $("rc-apply").hidden = !a.recs.some(c => c.applicable);
  $("rc-held").hidden = !a.held;
  $("rc-held").textContent = a.held ? `This session was smooth (1% low ${num(a.low1)}, bar ${num(a.smooth_bar)}), so ${a.held} change${a.held > 1 ? "s" : ""} that would lower picture quality ${a.held > 1 ? "are" : "is"} not suggested.` : "";
  const P = Object.entries(a.profiles || {});
  P.sort(([x], [y]) => (y === a.pick) - (x === a.pick));
  const lowerNote = n => a.smooth && n !== a.pick ? '<p class="note">Lowers picture quality. Not needed: this session was smooth.</p>' : "";
  $("rc-profiles").innerHTML = P.length ? P.map(([n, ch]) => `<div class="card${n === a.pick ? " pick" : ""}"><h3>${esc(n)}${n === a.pick ? ' <span class="tag good">Recommended for this PC</span>' : ""}</h3>${lowerNote(n)}<ul>` +
    (ch.length ? ch.map(c => `<li>${esc(c.key)}: ${esc(c.current)} → ${esc(c.proposed)}</li>`).join("") : "<li>Same as your settings now</li>") +
    `</ul>${ch.length ? `<button class="ghost" data-profile="${esc(n)}">Apply ${esc(n)}</button>` : ""}</div>`).join("") : `<p class="note">No profiles for this session.</p>`;
}
async function racePoll() {
  clearTimeout(raceTimer);
  const r = await call("race");
  if (!r || r.failed) return;
  renderRace(r);
  if (screen === "race") raceTimer = setTimeout(racePoll, r.state === "idle" ? 10000 : 1500);
}
async function raceApply(what, label) {
  if (!await dialog({title: `Apply ${label}?`, html: "<p>Close iRacing first: it rewrites its settings files when it exits. Your current settings are backed up, and Backups puts them back in one click.</p>", ok: "Apply"})) return;
  const r = await call("race_apply", what);
  if (!r.ok) { toast(r.error || "Couldn't apply."); return; }
  toast("Applied. Drive a session and the monitor will check the result.", true);
  refresh();
}
const AU = {data: null, area: "", show: "", closed: new Set()};
const MINE_DOT = {raised: "good", best: "good", top: "good", untested: "warn", unknown: "bad"};
async function loadMine() {
  const r = await call("my_settings");
  if (!r || !r.sections) { $("mine-body").innerHTML = "<p class='note'>Couldn't read your settings.</p>"; return; }
  const c = r.counts || {};
  const good = (c.raised || 0) + (c.best || 0) + (c.top || 0);
  $("mine-sub").textContent = `${good} best measured or at the top. ${c.untested || 0} not tested higher yet. ` +
    `${c.unknown || 0} couldn't be read.`;
  $("mine-body").innerHTML = r.sections.map(s => `<div class="card"><h2>${esc(s.title)}</h2><table><thead><tr>` +
    `<th>Setting</th><th>Now</th><th>Is it the best?</th></tr></thead><tbody>` +
    s.rows.map(x => `<tr><td>${esc(x.name)}</td><td>${esc(x.value)}</td><td><span class="dot ${MINE_DOT[x.status]}"></span>` +
      `${esc(x.status_text)}${x.test ? ` <span class="note">(${esc(x.test)})</span>` : ""}</td></tr>`).join("") +
    `</tbody></table></div>`).join("");
}
async function loadMaint() {
  const r = await call("maintenance");
  if (!r || !r.ok) { $("mt-head").textContent = (r && r.error) || "Couldn't check."; $("mt-body").innerHTML = ""; return; }
  $("mt-head").textContent = r.headline;
  let h = "";
  if (r.drift && r.drift.length) {
    h += `<table><thead><tr><th>Setting</th><th>Measured best</th><th>Now</th></tr></thead><tbody>` +
      r.drift.map(d => `<tr><td>${esc(d.name)}</td><td>${esc(d.was)}</td><td>${esc(d.now)}</td></tr>`).join("") +
      `</tbody></table><p><button class="btn small" id="mt-putback">Put back</button> ` +
      `<button class="ghost small" id="mt-accept">Keep today's settings as my best</button></p>` +
      `<p class="note">Put back writes the measured values again (iRacing must be closed; your files are backed up first). ` +
      `Keep makes today's values the new reference without measuring them.</p>`;
  }
  if (r.updates && r.updates.length) {
    h += `<ul>` + r.updates.map(u => `<li>${esc(u.what)}: ${esc(u.was)} → ${esc(u.now)}</li>`).join("") + `</ul>` +
      `<p><button class="ghost small" data-start="repeat">Measure again (about 15 min)</button></p>`;
  }
  if (r.latest) h += `<p>${esc(r.latest.text)}</p>`;
  if (r.capture && r.capture.length) h += `<p>New capture or overlay tool running since your best: ${esc(r.capture.join(", "))}. ` +
    `These copy or hook frames; close them before racing unless you need them. NOT VERIFIED how much each costs on this PC.</p>`;
  const warn = (r.house || []).filter(x => x.level === "warn");
  if (warn.length) h += `<ul>` + warn.map(x => `<li><strong>${esc(x.name)}:</strong> ${esc(x.value)}. ${esc(x.note)}</li>`).join("") + `</ul>`;
  if (r.trend && r.trend.length > 1) h += `<p class="note">1% low over time (your settings, each test): ` +
    r.trend.map(t => `${esc(String(t.when || "").slice(5, 10))} ${num(t.low1)}`).join(" · ") +
    (r.low1 != null ? `. Measured best ${num(r.low1)}.` : ".") + `</p>`;
  $("mt-body").innerHTML = h;
}
async function loadAudit() {
  loadAudit.done = true;
  $("au-rows").innerHTML = `<tr><td colspan="5" class="empty">Reading your settings…</td></tr>`;
  const r = await call("audit");
  if (!r.ok) { $("au-rows").innerHTML = `<tr><td colspan="5" class="empty">${esc(r.error)}</td></tr>`; return; }
  AU.data = r;
  const c = r.counts;
  $("au-sub").textContent = `${c.attention} need attention, ${c.test} only a test can settle. Nothing is changed.`;
  renderAudit();
}
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
function renderAudit() {
  const r = AU.data;
  if (!r) return;
  const LV = {ok: ["good", "Fine"], info: ["info", "Info"], test: ["info", "Test"], warn: ["warn", "Check"], bad: ["bad", "Fix"]};
  const kind = i => ["bad", "warn"].includes(i.level) ? "attention" : i.level === "test" ? "test" : "fine";
  const rows = r.items.filter(i => (!AU.area || i.area === AU.area) && (!AU.show || kind(i) === AU.show));
  const areas = [...new Set(rows.map(i => i.area))];
  $("au-rows").innerHTML = rows.length ? areas.map(a => {
    const its = rows.filter(i => i.area === a), shut = AU.closed.has(a);
    const att = its.filter(i => kind(i) === "attention" && !i.summary).length;
    const head = `<tr class="group"><th colspan="5"><button class="fold" data-fold="${esc(a)}" aria-expanded="${!shut}">${shut ? "▸" : "▾"} ${esc(a)} <span class="mute">${plural(its.filter(i => !i.summary).length, "setting")}${att ? `, ${att} need attention` : ""}</span></button></th></tr>`;
    return head + (shut ? "" : its.map(i => {
      const [cls, word] = LV[i.level] || LV.info;
      const btn = !i.test ? "" : i.test.auto
        ? `<button class="btn small" data-action="test:${esc(i.test.auto)}">${esc(i.test.label || "Test automatically")}</button>`
        : `<button class="ghost" data-action="test:guided:${esc(i.test.a)}:${esc(i.test.b)}:${esc(i.area)}">Test this</button>`;
      return `<tr${i.summary ? ' class="summary"' : ""}><td>${esc(i.name)}</td><td>${esc(i.value)}</td><td><span class="tag ${cls}">${word}</span></td><td class="why">${esc(i.note)}</td><td class="n">${btn}</td></tr>`;
    }).join(""));
  }).join("") : `<tr><td colspan="5" class="empty">Nothing matches these filters.</td></tr>`;
}
const mins = s => s < 90 ? `${Math.round(s)} s` : `${Math.round(s / 60)} min`;

// ------------------------------------------------------------------ render
function render(v) {
  V = v;
  if (v.error) { toast(v.error); return; }
  $("machine").textContent = v.machine || "";
  $("version").textContent = v.version ? "Version " + v.version : "";
  $("version-top").textContent = v.version ? "v" + v.version.split(" ")[0] : "";
  $("version-top").title = v.version || "";
  $("subtitle").textContent = v.subtitle;
  $("readouts").innerHTML = v.readouts.map(r =>
    `<div><small>${esc(r.label)}</small><b>${esc(r.value)}</b><em class="${r.label === "Limit" ? "mute" : ""}">${esc(r.note)}</em></div>`).join("");
  const bad = v.findings.find(f => f.level === "bad" && f.action);
  $("alert").hidden = !bad;
  if (bad) {
    $("alert").innerHTML = `<p><strong>${esc(bad.title)}.</strong> ${esc(bad.detail)}</p><button class="btn small" data-action="${esc(bad.action.id)}">${esc(bad.action.label)}</button>`;
  }
  $("finds").innerHTML = v.findings.filter(f => f !== bad).map(f =>
    `<li><span class="dot ${esc(f.level)}"></span><div><strong>${esc(f.title)}</strong>${f.detail ? `<p>${esc(f.detail)}</p>` : ""}</div>` +
    (f.action ? `<button class="ghost" data-action="${esc(f.action.id)}">${esc(f.action.label)}</button>` : "<span></span>") + "</li>").join("");
  $("go").textContent = v.next.label;
  $("go-why").textContent = v.next.why;
  renderSteps(v.picker, v.job);
  if (v.notice) toast(v.notice, true);
  // results
  $("headline").textContent = v.headline;
  $("summary").innerHTML = v.summary.map(p => `<p>${esc(p)}</p>`).join("");
  $("test-rows").innerHTML = v.tests.length ? v.tests.map(t => t.kind && t.kind !== "test"
    ? `<tr class="event ${esc(t.kind)}"><td class="nowrap">${esc(t.when)}</td><td colspan="5"><span class="tag ${t.kind === "note" ? "info" : "warn"}">${esc(t.title)}</span> ${esc(t.text)}</td></tr>`
    : `<tr${t.stale ? ' class="stale"' : ""}><td class="nowrap">${esc(t.when)}</td><td>${esc(t.test)}${t.stale ? ' <span class="tag info">Other settings</span>' : ""}</td><td class="n">${esc(t.low1)}</td><td class="n">${esc(t.p99)}</td>` +
    `<td><span class="tag ${esc(t.level)}">${esc(t.verdict)}</span></td>` +
    `<td class="n"><button class="ghost" data-report="${esc(t.id)}">Report</button></td></tr>`).join("")
    : `<tr><td colspan="6" class="empty">No tests yet.</td></tr>`;
  if (screen === "results") drawChart();
  renderBackups(v.backups);
  renderRace(v.race);
  if (v.job) showJob(v.job, true);
}
const STATUS = {not_run: ["info", "Not run yet"], running: ["warn", "Running"], passed: ["good", "Passed"],
                done: ["good", "Done"], failed: ["bad", "Failed"]};
let PK = null;
function renderSteps(p, job) {
  if (!p) return;
  PK = p;
  if (document.activeElement !== $("min-fps")) $("min-fps").value = p.min_fps;
  $("steps-warn").hidden = !p.warn;
  $("steps-warn").innerHTML = p.warn ? `<p>${esc(p.warn)}</p>` : "";
  const busy = !!(job && job.state === "running");
  const done = p.steps.filter(st => st.done).length;
  $("tune-steps-line").textContent = `${done} of ${p.steps.length} done.` + (p.next ? ` Next: ${p.steps.find(st => st.test === p.next).label}.` : " All done.");
  $("stepcards").innerHTML = p.steps.map((st, i) => {
    let [cls, word] = STATUS[st.status] || STATUS.not_run;
    if (st.status === "running" && job && job.eta_s) word = `Running, about ${mins(Math.max(0, job.eta_s - job.elapsed_s))} left`;
    const next = st.test === p.next && !busy;
    const btn = st.status === "running" ? "" : next
      ? `<button class="btn" data-start="${esc(st.test)}">Start this test</button>`
      : `<button class="ghost" data-start="${esc(st.test)}"${busy ? " disabled" : ""}>${st.done || st.status === "failed" ? "Run again" : "Start"}</button>`;
    const pick = st.test === "pick" && p.pick ? `<div class="pickbox"><p><b>${p.pick.applied ? "Applied." : "Latest pick."}</b> ${esc(p.pick.text)}</p>` +
      (p.pick.applied ? "" : `<button class="btn small" id="pick-apply">Apply to iRacing</button>`) + "</div>" : "";
    return `<li class="stepcard card ${next ? "next" : ""} ${esc(st.status)}"><div class="num">${i + 1}</div><div class="body">` +
      `<div class="head"><h2>${esc(st.label)}</h2><span class="tag ${cls}">${esc(word)}</span></div>` +
      `<p>${esc(st.about)}</p>` +
      (st.result ? `<p class="result-line">${esc(st.result)}</p>` : "") +
      `<p class="needs"><b>From you:</b> ${esc(st.needs)}</p><p class="why">${esc(st.takes)}</p>${pick}</div>` +
      `<div class="go">${btn}</div></li>`;
  }).join("");
  document.querySelectorAll("[data-start]").forEach(b => { if (!b.closest("#stepcards")) b.disabled = busy; });
}
async function applyPick() {
  const ok = await dialog({title: "Apply the pick to iRacing?", html: "<p>Close iRacing first. Your current settings are backed up, and you can restore them from the Backups tab.</p>", ok: "Apply"});
  if (!ok) return;
  const r = await call("apply_pick");
  toast(r.ok ? r.text : (r.error || "Couldn't apply the pick."), r.ok);
  refresh();
}
function renderBackups(b) {
  if (!b || !b.available) {
    $("bk-rows").innerHTML = `<tr><td colspan="4" class="empty">${esc(b ? b.text : "")}</td></tr>`;
    $("bk-now").hidden = true;
    return;
  }
  $("bk-now").hidden = false;
  $("bk-rows").innerHTML = b.items.length ? b.items.map(i =>
    `<tr><td>${esc(i.when)}</td><td>${esc(i.why)}${i.original ? ' <span class="tag good">Original</span>' : ""}</td>` +
    `<td>${esc(i.files.join(", "))}</td><td class="n"><button class="ghost" data-restore="${esc(i.id)}">Restore</button></td></tr>`).join("")
    : `<tr><td colspan="4" class="empty">No backups yet.</td></tr>`;
  $("bk-note").textContent = (b.locked ? "This version never changes iRacing settings. " : "") +
    "Restoring saves your current settings first, so it can be undone too. Settings folder: " + b.folder;
}

// ------------------------------------------------------------------ chart (1% low per setup, in test order)
function drawChart() {
  const s = $("chart");
  const pts = (V && V.chart) || [];
  const W = s.clientWidth, H = s.clientHeight;
  if (!W) return;
  if (!pts.length) { s.innerHTML = `<text x="${W / 2}" y="${H / 2}" text-anchor="middle">No measurements yet</text>`; return; }
  const l = 44, r = 24, t = 30, b = 58;
  const top = Math.max(50, Math.ceil(Math.max(...pts.map(p => p.value)) * 1.15 / 25) * 25);
  const n = pts.length, step = (W - l - r) / Math.max(1, n);
  const x = i => l + step * (i + 0.5), y = v => t + (H - t - b) * (1 - v / top);
  let g = "";
  for (let v = 0; v <= top; v += top / 4) {
    g += `<line x1="${l}" x2="${W - r}" y1="${y(v)}" y2="${y(v)}" class="grid"/><text x="${l - 8}" y="${y(v) + 4}" text-anchor="end">${Math.round(v)}</text>`;
  }
  // bars, not a line: setups are separate measurements, not a time series
  const bw = Math.min(56, step * 0.55);
  const lab = (txt, max) => txt.length > max ? txt.slice(0, max - 1) + "…" : txt;
  const maxChars = Math.max(6, Math.floor(step / 7.5));
  pts.forEach((p, i) => {
    // "best" only among tests on the current settings; older settings are drawn faded
    const best = !p.stale && p.value === Math.max(...pts.filter(q => !q.stale).map(q => q.value));
    g += `<rect x="${x(i) - bw / 2}" y="${y(p.value)}" width="${bw}" height="${y(0) - y(p.value)}" rx="4" class="bar${best ? " best" : ""}${p.stale ? " stale" : ""}"><title>${esc(p.label)}: ${p.value} fps (${esc(p.when)})${p.stale ? ", other graphics settings" : ""}</title></rect>`;
    g += `<text x="${x(i)}" y="${y(p.value) - 8}" text-anchor="middle" class="val">${Math.round(p.value)}</text>`;
    g += `<text x="${x(i)}" y="${H - 34}" text-anchor="middle">${esc(lab(p.label, maxChars))}</text><text x="${x(i)}" y="${H - 16}" text-anchor="middle">${esc(lab(p.when, maxChars))}</text>`;
  });
  s.innerHTML = g;
}

// ------------------------------------------------------------------ tests
function lengths() {
  return {seconds: Number($("len-seconds").value), runs: Number($("len-runs").value), warmup: Number($("len-warmup").value)};
}
async function startTest(test, extra = {}) {
  const opts = {...lengths(), ...extra};
  const auto = test === "auto";  // first run: test busy apps straight away if there are any, else measure
  if (auto || test === "background") {
    test = "background";
    const d = $("dlg");
    dialog({title: "Looking for busy apps", html: "<p>Measuring which apps use the processor. This takes 5 seconds…</p>", ok: "", cancel: ""});
    const r = startTest.scan = await call("scan_background");
    d.close();
    if (!r.ok) { toast(r.error || "The scan failed."); return; }
    if (!r.apps.length && auto) test = "repeat";
    else if (!r.apps.length) { await dialog({title: "Nothing to test", html: "<p>No busy background apps were found, so pausing apps can't help.</p>", cancel: ""}); return; }
  }
  if (test === "background") {
    const r = startTest.scan;
    const go = await dialog({title: "Pause these apps for half the runs?",
      // tick only apps that use real CPU: tiny ones can't explain stutter and pausing them only adds risk
      html: "<ul>" + r.apps.map(a => `<li><label><input type="checkbox" ${a.cores >= Math.max(0.25, 0.2 * r.apps[0].cores) ? "checked" : ""} value="${esc(a.name)}"> ${esc(a.name)} <span class="mute">(${a.cores} cores)</span></label></li>`).join("") + "</ul>" +
        "<p>Small ones are left unticked. Tick them only if you suspect them. While paused they stop responding, for example SimHub dashes and wheel LEDs. They are resumed straight after each run and at the end, even if the app crashes.</p>",
      ok: "Start the test", cancel: auto ? "Just measure" : "Cancel"});
    if (go === false && auto) return startTest("repeat", extra);
    if (!go) return;
    opts.names = [...$("dlg-body").querySelectorAll("input:checked")].map(i => i.value);
    if (!opts.names.length) { toast("No apps chosen."); return; }
  }
  if (test === "guided") {
    opts.a = extra.a || $("ab-a").value; opts.b = extra.b || $("ab-b").value;
  }
  let r = await call("start", test, opts);
  if (!r.ok && r.fix === "settings_mismatch") {
    if (!await dialog({title: "Replay and race graphics differ", html: `<p>${esc(r.error)}</p>`, ok: "Test anyway"})) return;
    opts.ignore_settings = true;
    r = await call("start", test, opts);
  }
  if (!r.ok) {
    if (r.fix === "relaunch_admin") {
      if (await dialog({title: "Restart as administrator?", html: `<p>${esc(r.error)}</p>`, ok: "Restart as administrator"})) relaunch();
    } else toast(r.error || "The test didn't start.");
    return;
  }
  $("run-log").innerHTML = "";
  show("testsview");
  showJob({title: r.title, state: "running", progress: 0, elapsed_s: 0, eta_s: r.eta_min * 60, logs: []});
  startLoop();
}
let dismissedJob = null;
const VERDICT = {better: "B is better", worse: "B is worse", mixed: "Mixed result", same: "No meaningful difference"};
function showResult(j) {
  const box = $("run-result");
  if (j.state !== "done" || !j.result) { box.hidden = true; return; }
  const v = (j.result.verdicts || [])[0];
  $("run-verdict").textContent = (j.result.summary || []).length ? "The short version" : v ? (VERDICT[v] || v) : "Measured";
  const lines = (j.result.lines || []).map(l => `<p>${esc(l)}</p>`).join("");
  const sum = j.result.summary || [];
  $("run-lines").innerHTML = sum.length
    ? `<div class="summary">${sum.map(l => `<p>${esc(l)}</p>`).join("")}</div>` +
      `<details><summary>Every change, with its numbers</summary>${lines}</details>`
    : (lines || "<p>Finished.</p>");
  $("run-report").dataset.id = j.result.id || "";
  $("run-report").hidden = !j.result.id;
  box.hidden = false;
}
// Following a test. One loop, at most one request in flight, and every answer is the complete state, numbered by
// the app. (Before: each poll could start two more, so polls multiplied until the window fell minutes behind and
// kept repeating the first run's line.)
let lastSeq = 0, inFlight = false, lastOk = 0, loop = null, finishedSeen = null;
function showJob(j, fromView = false) {
  // from a refresh: show a running job, or a finished one the user hasn't closed yet
  if (fromView && j.state !== "running" && (j.state !== "done" || dismissedJob === j.id)) return;
  if (j.seq !== undefined) {
    if (j.seq <= lastSeq) return;  // older than what's on screen
    lastSeq = j.seq;
  }
  $("run-card").hidden = false;
  $("run-title").textContent = j.title;
  const pct = Math.round((j.progress || 0) * 100);
  $("run-bar").firstElementChild.style.width = pct + "%";
  $("run-bar").setAttribute("aria-valuenow", pct);
  const running = j.state === "running";
  $("run-eta").textContent = running ? `${mins(j.elapsed_s)} of about ${mins(j.eta_s)}${j.run ? ` · ${j.run}` : ""}. Leave the PC alone unless the app asks you to switch something.`
    : {done: "Finished.", stopped: "Stopped. Nothing was changed.", error: "The test failed. See the last line below."}[j.state] || "";
  $("run-stop").hidden = !running; $("run-close").hidden = running;
  $("run-card").dataset.job = j.id || "";
  showResult(j);
  const ul = $("run-log");  // redrawn from the app's own log tail, so a line can never repeat
  ul.innerHTML = (j.logs || []).map(l => `<li><span>${esc(l.t)}</span>${esc(l.text)}</li>`).join("");
  ul.scrollTop = ul.scrollHeight;
  if (running) startLoop();
  if (PK) renderSteps(PK, j);
}
function startLoop() {
  if (!loop) loop = setInterval(tick, 1500);
}
async function tick() {
  if (inFlight) {
    if (Date.now() - lastOk > 30000) logJs("poll has had no answer for 30 s");
    return;
  }
  if (document.hidden && Date.now() - lastOk < 5000) return;  // behind iRacing: every 5 s is enough
  inFlight = true;
  try { await poll(); } finally { inFlight = false; }
}
async function poll() {
  const r = await call("poll");
  if (!r || r.failed || r.error) return;  // the loop tries again
  lastOk = Date.now();
  const j = r.job;
  if (!j) { clearInterval(loop); loop = null; return; }
  showJob(j);
  if (j.prompt && j.prompt.id !== lastPrompt) {
    lastPrompt = j.prompt.id;
    const pid = j.prompt.id, auto = !!j.prompt.auto;
    dialog({title: j.prompt.title, html: `<p>${esc(j.prompt.text)}</p>`, ok: j.prompt.ok || "Done", cancel: "Stop the test", prompt: true})
      .then(ok => ok ? (auto ? null : call("answer", pid)) : call("stop"));
  }
  if (!j.prompt && lastPrompt && $("dlg").open && $("dlg").classList.contains("prompt")) { $("dlg").close(); lastPrompt = null; }
  if (j.state === "running") return;
  clearInterval(loop); loop = null;
  if (finishedSeen === j.id) return;
  finishedSeen = j.id;
  if (j.state === "done" && j.result && screen !== "testsview") show("testsview");
  refresh();  // new results; the result panel stays until Close
}

// ------------------------------------------------------------------ updates
async function watchUpdate(tries = 0) {
  const u = await call("update_status");
  if (u.state === "checking" && tries < 20) { setTimeout(() => watchUpdate(tries + 1), 3000); return; }
  $("update").hidden = !u.available;
}
setInterval(() => { if ($("update").hidden) watchUpdate(); }, 5 * 60 * 1000);  // the app re-checks every 20 min
async function installUpdate() {
  const ok = await dialog({title: "Install the newest build?",
    html: "<p>Downloads it from this app's GitHub page, checks it against the published checksum, replaces this exe and restarts. Your results and backups are kept.</p>",
    ok: "Update and restart"});
  if (!ok) return;
  $("update").innerHTML = "<p>Downloading the newest build…</p>";
  const r = await call("update_install");
  if (!r.ok) { toast(r.error || "Update failed."); watchUpdate(); }
}

async function relaunch() {
  const r = await call("relaunch_admin");
  if (!r.ok) toast(r.error || "Couldn't restart as administrator.");
}
async function refresh() { render(await call("view")); }

// ------------------------------------------------------------------ events
function wire() {
  document.querySelectorAll(".nav").forEach(b => b.addEventListener("click", () => show(b.dataset.screen)));
  $("min-fps").addEventListener("change", e => call("set_min_fps", +e.target.value));
  $("to-tests").addEventListener("click", () => show("testsview"));
  $("go").addEventListener("click", () => {
    const n = V.next;
    startTest(n.test, n.test === "guided" ? {a: n.a, b: n.b} : {});
  });
  $("run-stop").addEventListener("click", () => call("stop"));
  $("run-close").addEventListener("click", () => { dismissedJob = $("run-card").dataset.job; $("run-card").hidden = true; });
  $("run-report").addEventListener("click", async () => {
    const r = await call("open_report", $("run-report").dataset.id);
    if (!r.ok) toast(r.error || "Couldn't open the report.");
  });
  $("run-results").addEventListener("click", () => show("results"));
  $("update-go").addEventListener("click", installUpdate);
  $("classic").addEventListener("click", async () => {
    const r = await call("open_classic");
    if (!r.ok) toast(r.error || "Couldn't open the classic window.");
  });
  $("open-folder").addEventListener("click", () => call("open_results_folder"));
  $("au-refresh").addEventListener("click", loadAudit);
  $("add-note").addEventListener("click", async () => {
    const ok = await dialog({title: "Add a note", html: `<p>For changes the app can't see, like SimHub screen capture off, a new cable or a driver update. It goes on the timeline between your tests.</p><textarea id="note-text" rows="4" maxlength="1000"></textarea>`, ok: "Add note"});
    if (!ok) return;
    const r = await call("add_note", $("note-text").value);
    r.ok ? (toast("Note added.", true), refresh()) : toast(r.error || "Couldn't add the note.");
  });
  document.querySelectorAll(".chip").forEach(b => b.addEventListener("click", () => {
    const k = "area" in b.dataset ? "area" : "show";
    AU[k] = b.dataset[k];
    document.querySelectorAll(`.chip[data-${k}]`).forEach(x => x.setAttribute("aria-pressed", x === b));
    renderAudit();
  }));
  $("au-rows").addEventListener("click", e => {
    const f = e.target.closest("[data-fold]");
    if (!f) return;
    AU.closed.has(f.dataset.fold) ? AU.closed.delete(f.dataset.fold) : AU.closed.add(f.dataset.fold);
    renderAudit();
  });
  $("rc-start").addEventListener("click", async () => { const r = await call("race_start"); if (!r.ok) toast(r.error || "Couldn't start."); racePoll(); });
  $("rc-stop").addEventListener("click", async () => { await call("race_stop"); racePoll(); });
  $("rc-auto").addEventListener("change", e => call("race_auto", e.target.checked));
  $("rc-report").addEventListener("click", async () => { const r = await call("race_report"); if (!r.ok) toast(r.error || "Couldn't open the report."); });
  $("rc-apply").addEventListener("click", () => {
    const ids = [...document.querySelectorAll("[data-rec]:checked")].map(x => +x.dataset.rec);
    if (!ids.length) { toast("Tick at least one change first."); return; }
    raceApply({recs: ids}, `${ids.length} change${ids.length > 1 ? "s" : ""}`);
  });
  $("rc-profiles").addEventListener("click", e => { const b = e.target.closest("[data-profile]"); if (b) raceApply({profile: b.dataset.profile}, `the ${b.dataset.profile} profile`); });
  $("mt-check").addEventListener("click", loadMaint);
  $("mt-body").addEventListener("click", async e => {
    if (e.target.id === "mt-putback") {
      if (!await dialog({title: "Put these settings back?", html: "<p>Close iRacing first: it rewrites its settings file when it exits. Your iRacing files are backed up first.</p>", ok: "Put back"})) return;
      const r = await call("put_back");
      r.ok ? toast(r.text || "Done.", true) : toast(r.error || "Couldn't put them back.");
      loadMaint();
    } else if (e.target.id === "mt-accept") {
      if (!await dialog({title: "Keep today's settings as your best?", html: "<p>The app stops flagging these changes. They haven't been measured: run Make it better or Measure my PC to check them.</p>", ok: "Keep them"})) return;
      const r = await call("save_best");
      r.ok ? toast("Saved as your reference.", true) : toast(r.error || "Couldn't save.");
      loadMaint();
    }
  });
  loadMaint();
  $("bk-now").addEventListener("click", async () => {
    const r = await call("backup_now");
    r.ok ? (toast("Backup saved.", true), refresh()) : toast(r.error || "Backup failed.");
  });
  document.body.addEventListener("click", async e => {
    const st = e.target.closest("[data-start]");
    if (st && !st.disabled) { startTest(st.dataset.start); return; }
    if (e.target.closest("#pick-apply")) { applyPick(); return; }
    const a = e.target.closest("[data-action]"), rep = e.target.closest("[data-report]"), rs = e.target.closest("[data-restore]");
    if (a) {
      const id = a.dataset.action;
      if (id === "relaunch_admin") relaunch();
      else if (id.startsWith("test:")) {
        const [, test, A, B, W] = id.split(":");
        startTest(test, test === "guided" ? {a: A, b: B, where: W} : {});
      }
    } else if (rep) {
      const r = await call("open_report", rep.dataset.report);
      if (!r.ok) toast(r.error || "Couldn't open the report.");
    } else if (rs) {
      const item = V.backups.items.find(i => i.id === rs.dataset.restore);
      if (await dialog({title: "Restore these settings?", html: `<p>Puts back your iRacing settings from ${esc(item.when)}. Close iRacing first.</p><p>Your current settings are saved first, so this can be undone.</p>`, ok: "Restore"})) {
        const r = await call("restore", item.id);
        r.ok ? (toast("Settings restored.", true), refresh()) : toast(r.error || "Restore failed.");
      }
    }
  });
  new ResizeObserver(() => { if (screen === "results") drawChart(); }).observe($("chart"));
}

function logJs(msg) { try { api && api.log_js(String(msg)); } catch (e) { /* nothing more to do */ } }
// back from iRacing, or the window gets focus: catch up with the app at once (it is the only source of truth)
const reconcile = () => { if (!document.hidden) { refresh(); if (loop) tick(); } };
document.addEventListener("visibilitychange", reconcile);
window.addEventListener("focus", reconcile);
window.addEventListener("error", e => logJs(`${e.message} at ${e.filename}:${e.lineno}`));
window.addEventListener("unhandledrejection", e => logJs("unhandled: " + (e.reason && e.reason.stack || e.reason)));
async function boot() {
  wire();
  if (location.search.includes("demo")) {
    await new Promise(res => { const s = document.createElement("script"); s.src = "demo.js"; s.onload = res; document.body.appendChild(s); });
    api = window.DEMO_API;
  } else {
    if (!window.pywebview || !window.pywebview.api) await new Promise(res => window.addEventListener("pywebviewready", res, {once: true}));
    api = window.pywebview.api;
  }
  await refresh();
  watchUpdate();
  const m = location.hash.slice(1);
  if (["tune", "testsview", "audit", "results", "backups"].includes(m)) show(m);
}
boot();
})();
