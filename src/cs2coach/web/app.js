(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const ST = { queued: "в очереди", downloading: "скачивание", unpacking: "распаковка", parsing: "разбор демки",
    analyzing: "анализ", reporting: "отчёт", done: "готово", error: "ошибка" };

  function h(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (k === "class") e.className = v; else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else if (k === "style") e.style.cssText = v; else e.setAttribute(k, v);
    }
    for (const c of kids) if (c != null) e.append(c);
    return e;
  }
  async function api(path, opts) {
    const r = await fetch(path, opts);
    if (!r.ok) { let d = r.statusText; try { d = (await r.json()).detail || d; } catch (e) {} throw new Error(d); }
    return r.json();
  }
  const pct = (x) => x == null ? "—" : (x * 100).toFixed(1) + "%";

  // ---- tabs
  function showTab(name) {
    document.querySelectorAll(".tab").forEach(t => t.classList.toggle("active", t.id === "tab-" + name));
    document.querySelectorAll("nav button").forEach(b => b.classList.toggle("active", b.dataset.tab === name));
    if (name === "settings") loadSettings();
    if (name === "compare") renderCompareEmpty();
  }
  document.querySelectorAll("nav button").forEach(b => b.addEventListener("click", () => showTab(b.dataset.tab)));

  // ---- analyze
  function msg(t, err) { const m = $("msg"); m.textContent = t; m.className = "msg" + (err ? " err" : ""); }
  async function submit(fd) {
    try { await api("/api/jobs", { method: "POST", body: fd }); msg("Задание добавлено"); refreshJobs(); }
    catch (e) { msg(e.message, true); }
  }
  $("go").addEventListener("click", () => {
    const q = $("query").value.trim(); if (!q) return msg("Введите ссылку или ник", true);
    const fd = new FormData(); fd.append("query", q); fd.append("count", $("count").value || "30"); submit(fd);
  });
  const drop = $("drop");
  drop.addEventListener("click", () => $("file").click());
  $("file").addEventListener("change", (e) => { if (e.target.files.length) inspect([...e.target.files]); e.target.value = ""; });
  ["dragenter", "dragover"].forEach(ev => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach(ev => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (e) => { if (e.dataTransfer.files.length) inspect([...e.dataTransfer.files]); });

  // ---- player picker (upload -> /api/inspect -> choose nick -> /api/jobs)
  let upload = null, pickedSid = null;
  const teamBadge = (t) => t ? h("span", { class: "badge " + t.toLowerCase() }, t) : null;
  async function inspect(files) {
    if (files.some(f => f.size > 4 * 1024 ** 3)) return msg("Файл больше 4 ГБ", true);
    msg("Загрузка и разбор демок… это может занять минуту");
    $("picker").hidden = true;
    const fd = new FormData(); files.forEach(f => fd.append("files", f));
    try { upload = await api("/api/inspect", { method: "POST", body: fd }); }
    catch (e) { return msg(e.message, true); }
    msg("");
    pickedSid = upload.suggested || null;
    const maps = [...new Set(upload.demos.map(d => d.map))].join(", ");
    $("pk-info").textContent = `Демок: ${upload.demos.length} (${maps}). Игроков: ${upload.players.length}.`;
    $("pk-search").value = "";
    renderPlayers(); $("picker").hidden = false;
    $("picker").scrollIntoView({ behavior: "smooth" });
  }
  function playerCard(p, sel, onpick, total) {
    const mine = upload && upload.suggested === p.steamid;
    return h("div", { class: "pcard" + (sel ? " sel" : ""), onclick: () => onpick(p) },
      h("b", {}, p.name), h("small", {}, p.steamid), h("div", {},
        teamBadge(p.team_at_start), mine ? h("span", { class: "badge me" }, "это вы?") : null,
        h("span", { class: "badge" }, total > 1 || p.demos > 1 ? `в ${p.demos} демках` : "в 1 демке"),
        p.kills || p.deaths ? h("span", { class: "badge" }, `${p.kills}/${p.deaths} K/D`) : null));
  }
  function renderPlayers() {
    const q = $("pk-search").value.trim().toLowerCase();
    let list = upload.players.filter(p => !q || p.name.toLowerCase().includes(q) || p.steamid.includes(q));
    list = list.slice().sort((a, b) => (b.steamid === upload.suggested) - (a.steamid === upload.suggested));
    $("pk-list").replaceChildren(...list.map(p => playerCard(p, p.steamid === pickedSid,
      (x) => { pickedSid = x.steamid; renderPlayers(); }, upload.demos.length)));
    if (!list.length) $("pk-list").replaceChildren(h("div", { class: "muted" }, "Никого не найдено"));
    $("pk-go").disabled = !pickedSid;
  }
  $("pk-search").addEventListener("input", () => upload && renderPlayers());
  $("pk-cancel").addEventListener("click", () => { $("picker").hidden = true; upload = null; });
  $("pk-go").addEventListener("click", async () => {
    if (!upload || !pickedSid) return;
    const fd = new FormData(); fd.append("upload_id", upload.upload_id); fd.append("steamid", pickedSid);
    await submit(fd); $("picker").hidden = true;
  });
  $("pk-compare").addEventListener("click", () => { if (upload) openCompare({ upload_id: upload.upload_id }, "Загрузка"); });

  async function refreshJobs() {
    let jobs; try { jobs = await api("/api/jobs"); } catch (e) { return; }
    const box = $("jobs");
    if (!jobs.length) { box.replaceChildren(h("div", { class: "muted" }, "Пока пусто")); return; }
    box.replaceChildren(...jobs.map(j => {
      const title = j.kind === "faceit" ? "Faceit: " + (j.query || "") : (j.name || j.path || j.kind);
      const rid = j.report_id || j.id;
      return h("div", { class: "job" },
        h("div", {}, h("div", {}, title), j.error ? h("small", { class: "st-error" }, j.error) : null),
        h("div", { class: "st-" + j.status }, ST[j.status] || j.status),
        h("div", { class: "bar" }, h("i", { style: `width:${Math.max(0, Math.min(100, j.progress || 0))}%` })),
        h("div", { class: "row" },
          j.status === "done" ? h("button", { onclick: () => openReport(rid) }, "Отчёт") : null,
          j.status === "done" && j.kind === "file" ? h("button", { onclick: () => openCompare({ job_id: j.id }, title) }, "Сравнить") : null));
    }));
  }
  setInterval(refreshJobs, 2000); refreshJobs();

  // ---- report
  let currentPlayer = null, currentReport = null;
  async function openReport(id) {
    try { currentReport = await api("/api/report/" + encodeURIComponent(id)); }
    catch (e) { msg(e.message, true); return; }
    renderReport(currentReport); showTab("report");
  }
  function sliceLabel(k) {
    return Object.values(k || {}).filter(v => v != null && v !== "").join(" / ");
  }
  function evidence(list) {
    const w = h("div", {});
    (list || []).slice(0, 8).forEach((ev, i) => w.append(h("span", { class: "ev",
      onclick: () => openReplay(ev) }, `раунд ${ev.round} ▶`)));
    return w;
  }
  function items(box, arr, withEv) {
    box.replaceChildren(...(arr || []).map(i => h("div", { class: "item" },
      h("b", {}, i.title || ""), h("div", {}, i.why || ""),
      i.drill ? h("div", { class: "drill" }, "Тренировка: " + i.drill) : null,
      withEv ? evidence(i.evidence) : null)));
    if (!arr || !arr.length) box.append(h("div", { class: "muted" }, "Нет данных"));
  }
  function gapColor(g) {
    if (g == null) return "transparent";
    const a = Math.min(0.55, Math.abs(g) * 2.2);
    return g >= 0 ? `rgba(62,207,142,${a})` : `rgba(255,107,107,${a})`;
  }
  function renderReport(r) {
    $("report-empty").hidden = true; $("report").hidden = false;
    const t = r.totals || {}, m = r.mechanics || {};
    $("r-head").replaceChildren(h("h2", {}, (r.player && r.player.nickname) || "Игрок"),
      h("div", { class: "stats" },
        stat("Дуэлей", t.duels), stat("Побед", t.wins), stat("Винрейт", pct(t.winrate)),
        stat("Демок", (r.demos || []).length),
        stat("Реакция, мс", m.reaction_ms_median != null ? Math.round(m.reaction_ms_median) : "—"),
        stat("HS", m.hs_pct != null ? Math.round(m.hs_pct * (m.hs_pct <= 1 ? 100 : 1)) + "%" : "—")));
    const keep = (r.keep || []).map(i => h("li", {}, i.title + (i.why ? " — " + i.why : "")));
    $("r-keep").replaceChildren(...(keep.length ? keep : [h("li", {}, "Недостаточно данных")]));
    const weak = (r.develop || []).map(i => h("li", {}, i.title + (i.why ? " — " + i.why : "")));
    $("r-weak").replaceChildren(...(weak.length ? weak : [h("li", {}, "Недостаточно данных")]));
    items($("r-develop"), r.develop, true); items($("r-ignore"), r.ignore, false);
    const tb = $("r-slices");
    tb.replaceChildren(h("tr", {}, ...["Срез", "N", "Победы", "Винрейт", "База", "Разрыв", "Влияние"].map(x => h("th", {}, x))));
    for (const s of r.slices || []) {
      tb.append(h("tr", {}, h("td", {}, sliceLabel(s.key)), h("td", { class: "num" }, String(s.n)),
        h("td", { class: "num" }, String(s.wins)), h("td", { class: "num" }, pct(s.winrate_shrunk)),
        h("td", { class: "num" }, pct(s.baseline)),
        h("td", { class: "num" }, h("span", { class: "pill", style: "background:" + gapColor(s.gap) },
          s.gap == null ? "—" : (s.gap > 0 ? "+" : "") + (s.gap * 100).toFixed(1) + " п.п.")),
        h("td", { class: "num" }, s.impact == null ? "—" : s.impact.toFixed(2))));
    }
    const ins = r.insufficient || [];
    $("r-insuff").textContent = ins.length ? "Мало данных (n<15): " + ins.map(sliceLabel).join("; ") : "";
    $("r-text-card").hidden = !r.llm_text; if (r.llm_text) $("r-text").textContent = r.llm_text;
    closePlayer();
  }
  function stat(label, v) { return h("div", { class: "stat" }, h("b", {}, v == null ? "—" : String(v)), h("span", { class: "muted" }, label)); }

  // ---- replay
  function closePlayer() { if (currentPlayer) currentPlayer.destroy(); currentPlayer = null; $("player-card").hidden = true; }
  $("p-close").addEventListener("click", closePlayer);
  async function openReplay(ev) {
    try {
      const data = await api(`/api/replay/${encodeURIComponent(ev.demo_id)}/${encodeURIComponent(ev.round)}`);
      if (currentPlayer) currentPlayer.destroy();
      $("player-card").hidden = false;
      $("p-title").textContent = `Реплей: ${data.map || ""}, раунд ${ev.round}`;
      currentPlayer = CS2Player.open($("player"), data, { mySid: currentReport && currentReport.player && currentReport.player.steamid });
      if (ev.t != null) currentPlayer.seek(ev.t);
      $("player-card").scrollIntoView({ behavior: "smooth" });
    } catch (e) { alert("Реплей недоступен: " + e.message); }
  }

  // ---- settings
  async function loadSettings() {
    try {
      const s = await api("/api/settings");
      $("s-key").value = ""; $("s-key").placeholder = s.faceit_api_key_set ? "сохранён (оставьте пустым, чтобы не менять)" : "не задан";
      $("s-dl").value = ""; $("s-dl").placeholder = s.downloads_token_set ? "сохранён" : "пока нет";
      $("s-dirs").value = (s.watch_dirs || []).join("\n");
      $("s-count").value = s.demo_count; $("s-llm").checked = !!s.llm_enabled;
      $("count").value = s.demo_count; $("s-sid").value = s.last_steamid || "";
    } catch (e) { $("s-msg").textContent = e.message; }
    try {
      const hw = await api("/api/hardware");
      $("hw").replaceChildren(
        h("div", {}, "Видеокарта: " + (hw.gpu_name || "не найдена") + (hw.vram_mb ? ` (${hw.vram_mb} МБ)` : "")),
        h("div", {}, "Бэкенд: " + hw.backend),
        h("div", {}, "Модель: " + hw.model.name + ` (~${hw.model.size_mb} МБ)`));
    } catch (e) { $("hw").textContent = e.message; }
  }
  $("s-save").addEventListener("click", async () => {
    const body = { watch_dirs: $("s-dirs").value.split("\n").map(x => x.trim()).filter(Boolean),
      demo_count: parseInt($("s-count").value || "30", 10), llm_enabled: $("s-llm").checked,
      last_steamid: $("s-sid").value.trim(), faceit_api_key: $("s-key").value, downloads_token: $("s-dl").value };
    try {
      await api("/api/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      $("s-msg").textContent = "Сохранено"; loadSettings();
    } catch (e) { $("s-msg").textContent = e.message; }
  });
  $("s-pick").addEventListener("click", async () => {
    $("s-pick-msg").textContent = "Разбираю последнюю демку…";
    try {
      const r = await api("/api/watch/last-players");
      $("s-pick-msg").textContent = `Демка: ${r.demo.name} (${r.demo.map}). Выберите себя:`;
      $("s-players").replaceChildren(...r.players.map(p => playerCard(p, p.steamid === $("s-sid").value.trim(),
        (x) => { $("s-sid").value = x.steamid; $("s-players").replaceChildren(); }, 1)));
    } catch (e) { $("s-pick-msg").textContent = e.message; }
  });

  // ---- compare
  const METRICS = [
    ["duels", "Дуэлей", "int", false], ["winrate", "Винрейт дуэлей", "pct", false],
    ["kd", "K/D", "num2", false], ["crosshair_err_median", "Ошибка прицела (медиана)", "deg", true],
    ["counter_strafe_pct", "Контрстрейф", "pct", false], ["first_shot_acc", "Точность первого выстрела", "pct", false],
    ["hs_pct", "Хедшоты", "pct", false], ["opening_winrate", "Винрейт в опенингах", "pct", false],
    ["trade_rate", "Доля разменов", "pct", false], ["winrate_ct", "Винрейт за CT", "pct", false],
    ["winrate_t", "Винрейт за T", "pct", false], ["rifle_winrate", "Винрейт с винтовок", "pct", false]];
  const MINFO = Object.fromEntries(METRICS.map(m => [m[0], m]));
  // reliable: либо bool, либо словарь по метрикам (compare.py)
  function rel(p, k) { const r = p.reliable; return r && typeof r === "object" ? r[k] !== false : r !== false; }
  function fmt(kind, v) {
    if (v == null || typeof v !== "number" || !isFinite(v)) return "—";
    if (kind === "pct") return (Math.abs(v) <= 1 ? v * 100 : v).toFixed(1) + "%";
    if (kind === "deg") return v.toFixed(2) + "°";
    if (kind === "num2") return v.toFixed(2);
    return String(Math.round(v));
  }
  let cmpData = null, cmpParams = null;
  function renderCompareEmpty() { if (!cmpData) { $("cmp-empty").hidden = false; $("cmp").hidden = true; } }
  async function openCompare(params, title) {
    showTab("compare");
    $("cmp-empty").hidden = false; $("cmp").hidden = true;
    $("cmp-empty").textContent = "Считаю сравнение…";
    try { cmpData = await api("/api/compare?" + new URLSearchParams(params)); }
    catch (e) { cmpData = null; $("cmp-empty").textContent = "Сравнение недоступно: " + e.message; return; }
    cmpParams = params; $("cmp-empty").hidden = true; $("cmp").hidden = false;
    $("cmp-title").textContent = "Сравнение игроков: " + (title || "");
    renderCompare();
  }
  function ranking(key) {  // {best:Set, worst:Set} of steamids
    const lead = cmpData.leaders && cmpData.leaders[key];
    if (lead) return { best: new Set((lead.best || []).map(x => String(x.steamid))), worst: new Set((lead.worst || []).map(x => String(x.steamid))) };
    const lower = (MINFO[key] || [])[3];
    const ps = cmpData.players.filter(p => rel(p, key) && typeof p[key] === "number");
    if (ps.length < 2) return { best: new Set(), worst: new Set() };
    const vals = ps.map(p => p[key]), mx = Math.max(...vals), mn = Math.min(...vals);
    const [b, w] = lower ? [mn, mx] : [mx, mn];
    return { best: new Set(ps.filter(p => p[key] === b).map(p => p.steamid)), worst: new Set(ps.filter(p => p[key] === w).map(p => p.steamid)) };
  }
  function renderCompare() {
    const ps = (cmpData.players || []).slice().sort((a, b) => (b.duels || 0) - (a.duels || 0));
    const rk = Object.fromEntries(METRICS.map(m => [m[0], ranking(m[0])]));
    const tb = $("cmp-table");
    tb.replaceChildren(h("tr", {}, h("th", {}, "Игрок"), ...METRICS.map(m => h("th", {}, m[1]))));
    for (const p of ps) {
      const sid = String(p.steamid);
      tb.append(h("tr", { class: (p.n_demos && p.duels < 10) ? "lowdata" : "" },
        h("td", {}, p.name || sid, h("span", { class: "badge" }, `${p.n_demos || 0} дем.`),
          (p.duels < 10) ? h("span", { class: "badge" }, "мало данных") : null),
        ...METRICS.map(([k, , kind]) => {
          const cls = !rel(p, k) ? "" : rk[k].best.has(sid) ? " best" : rk[k].worst.has(sid) ? " worst" : "";
          return h("td", { class: "num" + cls }, fmt(kind, p[k]));
        })));
    }
    const lb = $("cmp-leaders"); lb.replaceChildren();
    const keys = [...METRICS.map(m => m[0]).filter(k => cmpData.leaders && cmpData.leaders[k]),
      ...Object.keys(cmpData.leaders || {}).filter(k => !MINFO[k])];
    for (const k of keys) {
      const info = MINFO[k] || [k, k, "num2", false], L = cmpData.leaders[k];
      const lines = (arr, cls) => (arr || []).map(x => h("div", { class: cls }, h("span", {}, x.name || String(x.steamid)), h("b", {}, fmt(info[2], x.value))));
      lb.append(h("div", { class: "lcard" }, h("h4", {}, info[1] + (info[3] ? " (меньше — лучше)" : "")),
        ...lines(L.best, "good"), ...lines(L.worst, "bad")));
    }
    if (!keys.length) lb.append(h("div", { class: "muted" }, "Нет данных"));
    for (const id of ["cmp-a", "cmp-b"]) {
      const sel = $(id), prev = sel.value;
      sel.replaceChildren(...ps.map(p => { const o = h("option", {}, p.name || String(p.steamid)); o.value = String(p.steamid); return o; }));
      if (ps.some(p => String(p.steamid) === prev)) sel.value = prev;
    }
    if (ps.length > 1 && $("cmp-a").value === $("cmp-b").value) $("cmp-b").value = String(ps[1].steamid);
    renderPair();
  }
  async function renderPair() {
    const A = cmpData.players.find(p => String(p.steamid) === $("cmp-a").value);
    const B = cmpData.players.find(p => String(p.steamid) === $("cmp-b").value);
    const tb = $("cmp-pair"); $("cmp-extra").textContent = "";
    if (!A || !B) { tb.replaceChildren(); return; }
    tb.replaceChildren(h("tr", {}, h("th", {}, "Метрика"), h("th", {}, A.name || A.steamid), h("th", {}, B.name || B.steamid), h("th", {}, "Лучше")));
    for (const [k, label, kind, lower] of METRICS) {
      const a = A[k], b = B[k];
      let win = "—", ca = "", cb = "";
      if (typeof a === "number" && typeof b === "number" && a !== b && k !== "duels") {
        const aBetter = lower ? a < b : a > b;
        win = aBetter ? (A.name || "A") : (B.name || "B");
        if (aBetter) ca = " best"; else cb = " best";
      }
      tb.append(h("tr", {}, h("td", {}, label), h("td", { class: "num" + ca }, fmt(kind, a)),
        h("td", { class: "num" + cb }, fmt(kind, b)), h("td", {}, win)));
    }
    if (A === B) return;
    const token = A.steamid + "|" + B.steamid; renderPair.token = token;
    try {
      const r = await api("/api/compare?" + new URLSearchParams({ ...cmpParams, a: String(A.steamid), b: String(B.steamid) }));
      if (renderPair.token !== token || !r.pair) return;
      const rows = [];
      (function walk(o, pre, d) {
        for (const [k, v] of Object.entries(o || {})) {
          if (v != null && typeof v === "object" && !Array.isArray(v) && d < 2) walk(v, pre + k + ".", d + 1);
          else if (v == null || typeof v !== "object") rows.push(pre + k + ": " + (typeof v === "number" ? Math.round(v * 1000) / 1000 : v));
        }
      })(r.pair, "", 0);
      $("cmp-extra").textContent = rows.length ? "Подробности: " + rows.slice(0, 30).join("; ") : "";
    } catch (e) { /* details are optional */ }
  }
  $("cmp-a").addEventListener("change", renderPair); $("cmp-b").addEventListener("change", renderPair);
  loadSettings();
})();
