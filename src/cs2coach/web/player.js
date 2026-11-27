/* 2D replay player on canvas. No dependencies. */
(function () {
  const TEAM = { CT: "#5aa9ff", T: "#ffb454" };
  const DUR = { smoke: 18, molotov: 7, flash: 0.6, he: 0.6 };

  function el(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (k === "class") e.className = v; else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v);
    }
    for (const c of kids) e.append(c);
    return e;
  }

  class Player {
    constructor(container, data, opts = {}) {
      this.data = data; this.mySid = opts.mySid ? String(opts.mySid) : null;
      this.frames = data.frames || []; this.events = data.events || [];
      this.t0 = this.frames.length ? this.frames[0].t : 0;
      this.t1 = this.frames.length ? this.frames[this.frames.length - 1].t : 0;
      this.t = this.t0; this.speed = 1; this.playing = false; this.onlyMine = false;
      this.radar = new Image();
      this.radarOk = false;
      if (data.radar && data.radar.img_url) {
        this.radar.onload = () => { this.radarOk = true; this.draw(); };
        this.radar.src = data.radar.img_url;
      }
      this.audio = null; this.buffers = {}; this.sources = [];
      this.build(container);
      this.loadVoice();
      this.draw();
    }

    build(c) {
      c.replaceChildren();
      this.canvas = el("canvas", { width: 820, height: 820 });
      this.ctx = this.canvas.getContext("2d");
      this.playBtn = el("button", { onclick: () => this.toggle() }, "Пуск");
      this.slider = el("input", { type: "range", min: this.t0, max: this.t1, step: 0.05, value: this.t0 });
      this.slider.addEventListener("input", () => this.seek(parseFloat(this.slider.value)));
      this.speedSel = el("select", {});
      for (const s of [0.5, 1, 2, 4]) this.speedSel.append(el("option", { value: s }, s + "x"));
      this.speedSel.value = "1";
      this.speedSel.addEventListener("change", () => { this.speed = parseFloat(this.speedSel.value); this.restartAudio(); });
      this.mineBtn = el("button", { onclick: () => this.toggleMine() }, "Только мои дуэли");
      if (!this.mySid) this.mineBtn.disabled = true;
      this.timeLbl = el("span", { class: "muted" }, "0.0 с");
      this.voiceLbl = el("span", { class: "voice-off" }, this.data.voice ? "голос: загрузка…" : "голос в демке отсутствует");
      this.feed = el("div", { class: "pl-feed" });
      c.append(this.canvas, el("div", { class: "pl-controls" }, this.playBtn, this.slider, this.timeLbl, this.speedSel, this.mineBtn, this.voiceLbl), this.feed);
    }

    // ---- world -> canvas
    xy(x, y) {
      const r = this.data.radar || {};
      const k = this.canvas.width / 1024;
      return [((x - (r.pos_x || 0)) / (r.scale || 5)) * k, (((r.pos_y || 0) - y) / (r.scale || 5)) * k];
    }

    frameAt(t) {
      const f = this.frames; if (!f.length) return null;
      let lo = 0, hi = f.length - 1;
      while (lo < hi) { const m = (lo + hi + 1) >> 1; if (f[m].t <= t) lo = m; else hi = m - 1; }
      const a = f[lo], b = f[Math.min(lo + 1, f.length - 1)];
      return { a, b, k: b.t > a.t ? Math.min(1, (t - a.t) / (b.t - a.t)) : 0 };
    }

    mineWindows() {
      return this.events.filter(e => e.type === "kill" && (String(e.killer) === this.mySid || String(e.victim) === this.mySid))
        .map(e => [e.t - 3, e.t + 1.5]).sort((x, y) => x[0] - y[0]);
    }

    draw() {
      const g = this.ctx, W = this.canvas.width;
      g.clearRect(0, 0, W, W);
      if (this.radarOk) g.drawImage(this.radar, 0, 0, W, W);
      else { g.fillStyle = "#10151e"; g.fillRect(0, 0, W, W); }
      const t = this.t;
      // utility
      for (const e of this.events) {
        if (!DUR[e.type] || e.x == null) continue;
        const dt = t - e.t; if (dt < 0 || dt > DUR[e.type]) continue;
        const [px, py] = this.xy(e.x, e.y);
        if (Array.isArray(e.path)) {
          g.strokeStyle = "rgba(255,255,255,.35)"; g.beginPath();
          e.path.forEach((p, i) => { const [qx, qy] = this.xy(p[0], p[1]); i ? g.lineTo(qx, qy) : g.moveTo(qx, qy); });
          g.stroke();
        }
        g.beginPath();
        if (e.type === "smoke") { g.fillStyle = "rgba(190,200,215,.55)"; g.arc(px, py, 22, 0, 7); }
        else if (e.type === "molotov") { g.fillStyle = "rgba(255,110,40,.5)"; g.arc(px, py, 18, 0, 7); }
        else if (e.type === "flash") { g.fillStyle = "rgba(255,255,200," + (0.8 * (1 - dt / DUR.flash)) + ")"; g.arc(px, py, 26, 0, 7); }
        else { g.fillStyle = "rgba(255,80,80,.6)"; g.arc(px, py, 14 * (0.5 + dt), 0, 7); }
        g.fill();
      }
      for (const e of this.events) {
        if ((e.type === "bomb_plant" || e.type === "bomb_defuse") && e.x != null && t >= e.t) {
          const [px, py] = this.xy(e.x, e.y); g.fillStyle = e.type === "bomb_plant" ? "#ff4040" : "#40ff80";
          g.fillRect(px - 5, py - 5, 10, 10);
        }
      }
      // players
      const fr = this.frameAt(t);
      if (fr) {
        const win = this.onlyMine ? this.mineWindows().find(w => t >= w[0] && t <= w[1]) : null;
        const involved = new Set([this.mySid]);
        if (win) for (const e of this.events) if (e.type === "kill" && e.t >= win[0] && e.t <= win[1] &&
          (String(e.killer) === this.mySid || String(e.victim) === this.mySid)) { involved.add(String(e.killer)); involved.add(String(e.victim)); }
        const bmap = new Map(fr.b.players.map(p => [p.sid, p]));
        for (const p of fr.a.players) {
          const q = bmap.get(p.sid) || p;
          const x = p.x + (q.x - p.x) * fr.k, y = p.y + (q.y - p.y) * fr.k;
          const [px, py] = this.xy(x, y);
          const dim = this.onlyMine && !involved.has(String(p.sid));
          g.globalAlpha = dim ? 0.18 : 1;
          const col = TEAM[p.team] || "#ccc";
          if (!p.alive) { g.strokeStyle = col; g.beginPath(); g.moveTo(px - 5, py - 5); g.lineTo(px + 5, py + 5); g.moveTo(px + 5, py - 5); g.lineTo(px - 5, py + 5); g.stroke(); g.globalAlpha = 1; continue; }
          const yaw = (p.yaw || 0) * Math.PI / 180;
          g.fillStyle = col + "44"; g.beginPath(); g.moveTo(px, py);
          g.arc(px, py, 38, -yaw - 0.45, -yaw + 0.45); g.closePath(); g.fill();
          g.fillStyle = col; g.beginPath(); g.arc(px, py, 7, 0, 7); g.fill();
          if (String(p.sid) === this.mySid) { g.strokeStyle = "#fff"; g.lineWidth = 2; g.stroke(); g.lineWidth = 1; }
          g.fillStyle = "#222"; g.fillRect(px - 10, py + 10, 20, 3);
          g.fillStyle = p.hp > 40 ? "#3ecf8e" : "#ff6b6b"; g.fillRect(px - 10, py + 10, 20 * Math.max(0, p.hp) / 100, 3);
          g.globalAlpha = 1;
        }
      }
      // timeline marks + killfeed
      this.timeLbl.textContent = (t - this.t0).toFixed(1) + " с";
      this.slider.value = t;
      const names = {}; if (fr) fr.a.players.forEach(p => names[p.sid] = p.name);
      const kills = this.events.filter(e => e.type === "kill" && e.t <= t).slice(-5);
      this.feed.replaceChildren(...kills.map(e => el("div", {},
        `${(e.t - this.t0).toFixed(1)} с  ${names[e.killer] || e.killer} → ${names[e.victim] || e.victim}` +
        (e.weapon ? ` (${e.weapon}${e.headshot ? ", HS" : ""})` : ""))));
    }

    // ---- control
    toggle() { this.playing ? this.pause() : this.play(); }
    play() {
      if (this.t >= this.t1) this.seek(this.t0);
      this.playing = true; this.playBtn.textContent = "Пауза"; this.last = performance.now();
      this.startAudio();
      const loop = (now) => {
        if (!this.playing) return;
        this.t += (now - this.last) / 1000 * this.speed; this.last = now;
        if (this.onlyMine) {
          const w = this.mineWindows();
          if (w.length && !w.some(x => this.t >= x[0] && this.t <= x[1])) {
            const nx = w.find(x => x[0] > this.t);
            if (nx) { this.t = nx[0]; this.restartAudio(); } else this.t = this.t1;
          }
        }
        if (this.t >= this.t1) { this.t = this.t1; this.pause(); }
        this.draw(); this.raf = requestAnimationFrame(loop);
      };
      this.raf = requestAnimationFrame(loop);
    }
    pause() { this.playing = false; this.playBtn.textContent = "Пуск"; cancelAnimationFrame(this.raf); this.stopAudio(); this.draw(); }
    seek(t) { this.t = Math.max(this.t0, Math.min(this.t1, t)); this.restartAudio(); this.draw(); }
    toggleMine() { this.onlyMine = !this.onlyMine; this.mineBtn.classList.toggle("on", this.onlyMine); this.draw(); }
    destroy() { this.playing = false; cancelAnimationFrame(this.raf); this.stopAudio(); if (this.audio) this.audio.close(); }

    // ---- voice (Web Audio), synced by t
    async loadVoice() {
      const v = this.data.voice; if (!v) return;
      const AC = window.AudioContext || window.webkitAudioContext; if (!AC) return;
      this.audio = new AC();
      let ok = 0;
      for (const [sid, url] of Object.entries(v)) {
        try { const r = await fetch(url); this.buffers[sid] = await this.audio.decodeAudioData(await r.arrayBuffer()); ok++; } catch (e) { /* skip */ }
      }
      this.voiceLbl.textContent = ok ? `голос: ${ok} дорожек` : "голос в демке отсутствует";
      if (this.playing) this.restartAudio();
    }
    startAudio() {
      if (!this.audio) return; this.audio.resume();
      const off = this.data.voice_offset || 0, pos = this.t - this.t0 + off;
      for (const buf of Object.values(this.buffers)) {
        if (pos >= buf.duration) continue;
        const s = this.audio.createBufferSource(); s.buffer = buf; s.playbackRate.value = this.speed;
        s.connect(this.audio.destination); s.start(0, Math.max(0, pos)); this.sources.push(s);
      }
    }
    stopAudio() { for (const s of this.sources) { try { s.stop(); } catch (e) {} } this.sources = []; }
    restartAudio() { this.stopAudio(); if (this.playing) this.startAudio(); }
  }

  window.CS2Player = { open: (c, d, o) => new Player(c, d, o) };
})();
