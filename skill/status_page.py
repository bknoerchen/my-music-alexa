"""LAN-only live status and listening history page (/status and /barney)."""

from __future__ import annotations

import html

_DASHBOARD_TEMPLATE = """<!DOCTYPE html>
<html lang="de">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>__TITLE__ — Live &amp; Verlauf</title>
  <style>
    :root {
      --bg: #121417;
      --card: #1b1f24;
      --card-hover: #232830;
      --border: #2a3038;
      --text: #eef1f5;
      --muted: #98a2b3;
      --accent: #3b82f6;
      --accent-soft: rgba(59, 130, 246, 0.16);
      --ok: #22c55e;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.45;
    }
    .wrap {
      max-width: 960px;
      margin: 0 auto;
      padding: 24px 16px 48px;
    }
    header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      margin-bottom: 20px;
    }
    h1 {
      margin: 0;
      font-size: 1.4rem;
      display: flex;
      align-items: center;
      gap: 10px;
    }
    .dot {
      width: 10px;
      height: 10px;
      border-radius: 50%;
      background: var(--muted);
      display: inline-block;
    }
    .dot.live {
      background: var(--ok);
      box-shadow: 0 0 10px var(--ok);
    }
    .sub-link {
      color: var(--muted);
      text-decoration: none;
      font-size: 0.9rem;
      padding: 6px 12px;
      border: 1px solid var(--border);
      border-radius: 8px;
    }
    .sub-link:hover { color: var(--text); border-color: var(--accent); }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 20px;
      margin-bottom: 20px;
    }
    .section-title {
      margin: 0 0 14px;
      font-size: 0.85rem;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      color: var(--muted);
      display: flex;
      justify-content: space-between;
      align-items: center;
    }
    .now-grid {
      display: grid;
      grid-template-columns: 140px 1fr;
      gap: 20px;
      align-items: center;
    }
    @media (max-width: 560px) {
      .now-grid { grid-template-columns: 96px 1fr; gap: 14px; }
    }
    .cover-lg {
      width: 100%;
      aspect-ratio: 1;
      border-radius: 10px;
      object-fit: cover;
      background: #252a32;
      display: block;
    }
    .cover-placeholder {
      width: 100%;
      aspect-ratio: 1;
      border-radius: 10px;
      background: #252a32;
      display: flex;
      align-items: center;
      justify-content: center;
      color: var(--muted);
      font-size: 2rem;
    }
    .track-title {
      font-size: 1.45rem;
      font-weight: 700;
      margin: 0 0 4px;
    }
    .track-artist {
      font-size: 1.05rem;
      color: #cbd5e1;
      margin: 0 0 10px;
    }
    .badges {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-bottom: 14px;
    }
    .badge {
      font-size: 0.78rem;
      padding: 3px 9px;
      border-radius: 999px;
      background: var(--accent-soft);
      color: #93c5fd;
      border: 1px solid rgba(59, 130, 246, 0.25);
    }
    .badge.neutral {
      background: rgba(148, 163, 184, 0.12);
      color: var(--muted);
      border-color: var(--border);
    }
    .progress-wrap {
      display: flex;
      align-items: center;
      gap: 10px;
      font-size: 0.8rem;
      color: var(--muted);
    }
    .bar {
      flex: 1;
      height: 6px;
      background: #2b313a;
      border-radius: 999px;
      overflow: hidden;
    }
    .bar-fill {
      height: 100%;
      background: var(--accent);
      width: 0%;
      transition: width 0.4s linear;
    }
    .two-col {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 20px;
    }
    @media (max-width: 780px) {
      .two-col { grid-template-columns: 1fr; }
    }
    .list {
      list-style: none;
      margin: 0;
      padding: 0;
    }
    .item {
      display: grid;
      grid-template-columns: 44px 1fr auto;
      gap: 12px;
      align-items: center;
      padding: 8px 6px;
      border-radius: 8px;
    }
    .item:hover { background: var(--card-hover); }
    .thumb {
      width: 44px;
      height: 44px;
      border-radius: 6px;
      object-fit: cover;
      background: #252a32;
    }
    .item-title {
      font-weight: 600;
      font-size: 0.94rem;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .item-sub {
      color: var(--muted);
      font-size: 0.82rem;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .item-meta {
      color: var(--muted);
      font-size: 0.78rem;
      text-align: right;
      white-space: nowrap;
    }
    .empty {
      color: var(--muted);
      font-size: 0.92rem;
      padding: 8px 0;
    }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <h1><span id="live-dot" class="dot"></span> __TITLE__</h1>
      <a class="sub-link" href="/navidrome/" target="_blank" rel="noopener">Navidrome öffnen</a>
    </header>

    <section class="card">
      <div class="section-title">
        <span>Läuft gerade</span>
        <span id="queue-mode"></span>
      </div>
      <div id="now-playing" class="empty">Gerade läuft keine Wiedergabe über Alexa.</div>
    </section>

    <div class="two-col">
      <section class="card">
        <div class="section-title">
          <span>Als Nächstes</span>
          <span id="up-next-count"></span>
        </div>
        <ul id="up-next" class="list"></ul>
      </section>

      <section class="card">
        <div class="section-title">
          <span>Zuletzt gehört</span>
          <span id="recent-count"></span>
        </div>
        <ul id="recent" class="list"></ul>
      </section>
    </div>
  </div>

  <script>
    function esc(s) {
      return String(s || "").replace(/[&<>"']/g, c => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
      }[c]));
    }
    function fmtTime(sec) {
      if (!sec || sec < 0) return "0:00";
      const m = Math.floor(sec / 60);
      const s = Math.floor(sec % 60);
      return m + ":" + String(s).padStart(2, "0");
    }
    function fmtPlayedAt(iso) {
      if (!iso) return "";
      const d = new Date(iso);
      if (isNaN(d.getTime())) return "";
      const now = new Date();
      const sameDay = d.toDateString() === now.toDateString();
      const time = d.toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" });
      if (sameDay) return time;
      const date = d.toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit" });
      return date + " " + time;
    }
    function modeLabel(q) {
      if (!q || !q.mode) return "";
      if (q.mode === "genre" && q.genre) return "Genre: " + q.genre;
      if (q.mode === "artist") return "Künstler-Mix";
      if (q.mode === "all") return "Alles zufällig";
      if (q.mode === "single") return "Einzellied";
      return "";
    }
    const API_BASE = "__BASE_PATH__";
    function coverHtml(coverId, cls) {
      if (coverId) {
        return `<img class="${cls}" src="${API_BASE}/cover/${encodeURIComponent(coverId)}" alt="" loading="lazy" />`;
      }
      return cls === "cover-lg"
        ? `<div class="cover-placeholder">♪</div>`
        : `<div class="thumb" style="display:flex;align-items:center;justify-content:center;color:#64748b;">♪</div>`;
    }

    function render(data) {
      const dot = document.getElementById("live-dot");
      const npEl = document.getElementById("now-playing");
      const modeEl = document.getElementById("queue-mode");
      modeEl.textContent = modeLabel(data.queue);

      const np = data.nowPlaying;
      if (np) {
        dot.classList.add("live");
        const dur = np.duration || 0;
        const pos = np.positionSec || 0;
        const pct = dur > 0 ? Math.min(100, Math.round((pos / dur) * 100)) : 0;
        const badges = [];
        if (np.genre) badges.push(`<span class="badge">${esc(np.genre)}</span>`);
        if (np.year) badges.push(`<span class="badge neutral">${esc(np.year)}</span>`);
        if (np.bitRate) badges.push(`<span class="badge neutral">${esc(np.bitRate)} kbps</span>`);
        const progress = dur > 0
          ? `<div class="progress-wrap">
               <span>${fmtTime(pos)}</span>
               <div class="bar"><div class="bar-fill" style="width:${pct}%"></div></div>
               <span>${fmtTime(dur)}</span>
             </div>`
          : "";
        npEl.className = "now-grid";
        npEl.innerHTML = `
          ${coverHtml(np.coverArt, "cover-lg")}
          <div>
            <div class="track-title">${esc(np.title)}</div>
            <div class="track-artist">${esc(np.artist)}</div>
            <div class="badges">${badges.join("")}</div>
            ${progress}
          </div>`;
      } else {
        dot.classList.remove("live");
        npEl.className = "empty";
        npEl.textContent = "Gerade läuft keine Wiedergabe über Alexa.";
      }

      const upNext = data.upNext || [];
      document.getElementById("up-next-count").textContent = upNext.length ? `${upNext.length} Titel` : "";
      document.getElementById("up-next").innerHTML = upNext.length
        ? upNext.map((s, idx) => `
            <li class="item">
              ${coverHtml(s.coverArt, "thumb")}
              <div style="min-width:0">
                <div class="item-title">${esc(s.title)}</div>
                <div class="item-sub">${esc(s.artist)}</div>
              </div>
              <div class="item-meta">#${idx + 1}${s.genre ? "<br>" + esc(s.genre) : ""}</div>
            </li>`).join("")
        : `<li class="empty">Keine weiteren Lieder in der Warteschlange.</li>`;

      const recent = data.recentlyPlayed || [];
      document.getElementById("recent-count").textContent = recent.length ? `${recent.length} Titel` : "";
      document.getElementById("recent").innerHTML = recent.length
        ? recent.map(s => `
            <li class="item">
              ${coverHtml(s.coverArt, "thumb")}
              <div style="min-width:0">
                <div class="item-title">${esc(s.title)}</div>
                <div class="item-sub">${esc(s.artist)}</div>
              </div>
              <div class="item-meta">${fmtPlayedAt(s.played)}${s.playCount ? "<br>" + esc(s.playCount) + "×" : ""}</div>
            </li>`).join("")
        : `<li class="empty">Noch keine abgeschlossenen Lieder.</li>`;
    }

    async function refresh() {
      try {
        const res = await fetch(API_BASE + "/api/status", { cache: "no-store" });
        if (res.ok) render(await res.json());
      } catch (_err) {
        // Retry on next interval
      }
    }

    refresh();
    setInterval(refresh, 4000);
  </script>
</body>
</html>
"""


def render_dashboard_html(display_name: str = "My Music", base_path: str = "/status") -> str:
    """Render the dashboard HTML with the configured skill display name and route prefix."""
    safe_title = html.escape(display_name, quote=True)
    clean_base = "/" + base_path.strip("/")
    return (
        _DASHBOARD_TEMPLATE.replace("__TITLE__", safe_title).replace(
            "__BASE_PATH__", clean_base
        )
    )
