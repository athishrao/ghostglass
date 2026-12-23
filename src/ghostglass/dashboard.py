# ruff: noqa: E501  (embedded HTML, CSS and JS)
"""Self-contained zero-dependency local web dashboard for GhostGlass."""

from __future__ import annotations

_SHARED_CSS = """
    :root {
      color-scheme: light dark;
      --bg: #f4f4f2; --surface: #fcfcfb; --sunken: #efefec;
      --ink: #0b0b0b; --ink-2: #52514e; --ink-3: #77766f;
      --line: #e2e1dc; --line-2: #c9c8c2;
      --data: #2a78d6;
      --good: #0a7d0a; --warn: #8a5a00; --bad: #c22f2f;
      --font: -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif;
      --mono: "SF Mono", ui-monospace, Menlo, Consolas, monospace;
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: #111110; --surface: #1a1a19; --sunken: #141413;
        --ink: #ffffff; --ink-2: #c3c2b7; --ink-3: #94938a;
        --line: #2c2c2a; --line-2: #44433f;
        --data: #3987e5;
        --good: #3fbf3f; --warn: #fab219; --bad: #f26d6d;
      }
    }
    * { box-sizing: border-box; }
    body { margin: 0; background: var(--bg); color: var(--ink); font: 14px/1.5 var(--font); }
    .container { max-width: 1120px; margin: 0 auto; padding: 24px 20px 48px; }
    h1, h2 { margin: 0; text-wrap: balance; }
    h1 { font-size: 1.15rem; letter-spacing: -0.01em; display: flex; align-items: center; gap: 10px; }
    h2 { font-size: 0.95rem; }
    .topbar, .card-header, .controls {
      display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
    }
    .topbar { margin-bottom: 16px; }
    /* App icon in the top bar. */
    .brand-icon { width: 28px; height: 28px; border-radius: 7px; flex-shrink: 0; display: block; }
    .muted, .card-meta { color: var(--ink-3); font-size: 0.8rem; }
    .btn, .toggle {
      font: inherit; font-size: 0.8rem; color: var(--ink); background: var(--surface);
      border: 1px solid var(--line-2); border-radius: 8px; padding: 6px 12px; cursor: pointer;
      text-decoration: none; display: inline-flex; align-items: center; gap: 6px;
    }
    .btn:hover { background: var(--sunken); }
    .btn-primary { background: var(--ink); color: var(--surface); border-color: var(--ink); }
    .btn-primary:hover { opacity: 0.88; background: var(--ink); }
    .btn-danger { color: var(--bad); border-color: var(--bad); }
    .banner { border-left: 4px solid var(--warn); display: flex; align-items: center;
      justify-content: space-between; gap: 12px; flex-wrap: wrap; }
    .banner strong { color: var(--warn); }
    :focus-visible { outline: 2px solid var(--data); outline-offset: 2px; }

    .card { background: var(--surface); border: 1px solid var(--line); border-radius: 12px;
      padding: 16px 18px; margin-bottom: 14px; min-width: 0; }
    .card-header { margin-bottom: 12px; }
    .empty { padding: 22px 12px; text-align: center; color: var(--ink-3); }
    .hidden { display: none !important; }
"""

_SHARED_JS = """
    const escapeHtml = (s) =>
      String(s ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");

    const LABELS = {
      AWS_KEY: "AWS key", OPENAI_KEY: "OpenAI key", ANTHROPIC_KEY: "Anthropic key",
      GITHUB_TOKEN: "GitHub token", STRIPE_KEY: "Stripe key", SLACK_TOKEN: "Slack token",
      GCP_KEY: "Google key", PRIVATE_KEY: "Private key", AUTH_TOKEN: "Auth token",
      URL_CREDENTIAL: "Password in URL", GENERIC_SECRET: "Password or secret",
      CREDIT_CARD: "Card number", EMAIL: "Email address", PHONE: "Phone number", SSN: "SSN",
      DENY_KEYWORD: "Blocked keyword",
    };
    const label = (cat) => LABELS[cat] || cat;
"""

DASHBOARD_HTML = (
    """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>GhostGlass — Local Redaction Dashboard</title>
  <link rel="icon" type="image/png" href="/dashboard/icon.png" />
  <style>
"""
    + _SHARED_CSS
    + """
    .status { display: flex; gap: 14px; align-items: flex-start; border-left: 4px solid var(--line-2); }
    .status[data-level="good"] { border-left-color: var(--good); }
    .status[data-level="warn"] { border-left-color: var(--warn); }
    .status[data-level="bad"] { border-left-color: var(--bad); }
    .status-icon { font-size: 1.3rem; line-height: 1.2; }
    [data-level="good"] .status-icon { color: var(--good); }
    [data-level="warn"] .status-icon { color: var(--warn); }
    [data-level="bad"] .status-icon { color: var(--bad); }
    .status strong { display: block; }
    .status p { margin: 0; color: var(--ink-2); font-size: 0.85rem; }

    .kpi-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; }
    .kpi-grid, .main-grid { margin-bottom: 14px; }
    .kpi-grid .card, .main-grid .card { margin: 0; }
    .kpi-label { color: var(--ink-2); font-size: 0.82rem; }
    .kpi-value { font-size: 1.9rem; font-weight: 650; letter-spacing: -0.02em; }
    .live-grid { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 14px; }
    .live-stat-label { color: var(--ink-2); font-size: 0.78rem; }
    .live-stat-value { font-size: 1.25rem; font-weight: 600; font-variant-numeric: tabular-nums; }
    .live-stat-value.warn { color: var(--warn); }
    .live-dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%;
      margin-right: 6px; background: var(--line-2); vertical-align: middle; }
    .live-dot[data-state="active"] { background: var(--good); }
    .live-dot[data-state="seen"] { background: var(--data); }
    .main-grid { display: grid; grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr); gap: 14px; }

    .days { display: flex; align-items: flex-end; gap: 2px; height: 150px;
      border-bottom: 1px solid var(--line-2); }
    .day { flex: 1; height: 100%; display: flex; flex-direction: column; justify-content: flex-end;
      align-items: center; min-width: 0; }
    .day i { display: block; width: 100%; max-width: 28px; background: var(--data);
      border-radius: 4px 4px 0 0; }
    .day:hover, .day:focus-visible { background: var(--sunken); }
    .day b { font-size: 0.72rem; font-weight: 500; color: var(--ink-2); }
    .axis { display: flex; justify-content: space-between; margin-top: 4px; }

    .bar-row { display: grid; grid-template-columns: 150px 1fr 40px; gap: 10px; align-items: center;
      margin-bottom: 8px; font-size: 0.82rem; }
    .bar-label { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .bar-fill { height: 10px; background: var(--data); border-radius: 0 4px 4px 0; }
    .bar-count { text-align: right; color: var(--ink-2); font-variant-numeric: tabular-nums; }

    .table-wrap { overflow-x: auto; }
    table { width: 100%; border-collapse: collapse; font-size: 0.8rem; }
    th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--line);
      white-space: nowrap; }
    th { color: var(--ink-3); font-weight: 500; }
    td { font-variant-numeric: tabular-nums; }
    .mono { font-family: var(--mono); font-size: 0.74rem; }

    @media (max-width: 860px) {
      .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .live-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .main-grid { grid-template-columns: minmax(0, 1fr); }
    }
  </style>
</head>
<body>
  <div class="container">
    <header class="topbar">
      <div>
        <h1><img class="brand-icon" src="/dashboard/icon.png" alt="" width="28" height="28" />GhostGlass</h1>
        <span class="muted">Runs on this machine. Nothing here is sent anywhere.</span>
      </div>
      <div class="controls">
        <label class="toggle"><input type="checkbox" id="autoRefresh" checked /> Refresh every 5s</label>
        <button class="btn" id="refreshBtn" type="button">Refresh now</button>
        <a class="btn" href="/settings">Settings</a>
        <a class="btn btn-primary" href="/dashboard/preview">Preview redaction</a>
      </div>
    </header>

    <section class="card banner hidden" id="pauseBanner" role="alert">
      <div><strong id="pauseTitle">Protection paused</strong> — <span class="muted" id="pauseDetail"></span></div>
      <a class="btn" href="/settings">Manage in Settings</a>
    </section>

    <section class="card status" id="status" role="status">
      <span class="status-icon" id="statusIcon" aria-hidden="true">…</span>
      <div><strong id="statusTitle">Checking protection…</strong><p id="statusDetail"></p></div>
    </section>

    <section class="kpi-grid">
      <div class="card"><div class="kpi-label">Redacted today</div>
        <div class="kpi-value" id="kpiToday">—</div><div class="muted">New secrets, UTC day</div></div>
      <div class="card"><div class="kpi-label">Audit events</div>
        <div class="kpi-value" id="kpiEvents">—</div><div class="muted">Metadata only</div></div>
      <div class="card"><div class="kpi-label">Average OCR time</div>
        <div class="kpi-value" id="kpiLatency">—</div><div class="muted">Per new screenshot</div></div>
      <div class="card"><div class="kpi-label">Cache hit rate</div>
        <div class="kpi-value" id="kpiCache">—</div><div class="muted">Resent screenshots</div></div>
    </section>

    <section class="card" id="liveCard">
      <div class="card-header">
        <h2><span class="live-dot" id="liveDot" data-state="idle" aria-hidden="true"></span>Gemini Live</h2>
        <span class="card-meta" id="liveMeta">No traffic yet</span>
      </div>
      <div class="live-grid">
        <div><div class="live-stat-label">Last seen (UTC)</div>
          <div class="live-stat-value mono" id="liveLastSeen">Never</div>
          <div class="muted" id="liveSessions">0 sessions</div></div>
        <div><div class="live-stat-label">Frames forwarded</div>
          <div class="live-stat-value" id="liveFrames">0</div>
          <div class="muted" id="liveFramesMeta">0 redacted</div></div>
        <div><div class="live-stat-label">Frames dropped</div>
          <div class="live-stat-value" id="liveDropped">0</div>
          <div class="muted">Failed OCR</div></div>
        <div><div class="live-stat-label">Audio passed</div>
          <div class="live-stat-value" id="liveAudio">0</div>
          <div class="muted">Voice not redacted</div></div>
        <div><div class="live-stat-label">Blocked messages</div>
          <div class="live-stat-value" id="liveRejected">0</div>
          <div class="muted">Unknown schema</div></div>
      </div>
    </section>

    <section class="main-grid">
      <div class="card">
        <div class="card-header"><h2>Redactions per day</h2>
          <span class="card-meta">Last 14 days (UTC)</span></div>
        <div class="days" id="dayBars"></div>
        <div class="axis muted"><span id="dayFirst"></span><span id="dayLast"></span></div>
      </div>
      <div class="card">
        <div class="card-header"><h2>What was caught</h2>
          <span class="card-meta" id="catMeta"></span></div>
        <div id="categoryBars"></div>
      </div>
    </section>

    <section class="card">
      <div class="card-header"><h2>Recent events</h2>
        <span class="card-meta" id="lastUpdated">Waiting for data…</span></div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Time (UTC)</th><th>Category</th><th>Type</th><th>Endpoint</th>
            <th>Model</th><th>Count</th><th>OCR time</th><th>Seen before</th><th>Box</th></tr></thead>
          <tbody id="eventsBody"></tbody>
        </table>
      </div>
      <p class="muted">The audit log never stores matched strings, prompts or images.</p>
    </section>
  </div>

  <script>
"""
    + _SHARED_JS
    + """
    const fmtTime = (iso) => {
      if (!iso) return "—";
      const d = new Date(iso);
      return Number.isNaN(d.getTime()) ? iso : d.toISOString().replace("T", " ").slice(0, 19);
    };

    function renderBars(byCategory) {
      const entries = Object.entries(byCategory || {}).sort((a, b) => b[1] - a[1]);
      document.getElementById("catMeta").textContent = "All time";
      const container = document.getElementById("categoryBars");
      if (!entries.length) {
        container.innerHTML = '<div class="empty">Nothing caught yet.</div>';
        return;
      }
      const max = entries[0][1];
      container.innerHTML = entries
        .map(([cat, count]) => `
          <div class="bar-row" title="${escapeHtml(cat)}: ${escapeHtml(count)}">
            <span class="bar-label">${escapeHtml(label(cat))}</span>
            <div><div class="bar-fill" style="width:${Math.max(2, (count / max) * 100)}%"></div></div>
            <span class="bar-count">${escapeHtml(count)}</span>
          </div>`)
        .join("");
    }

    function renderDays(byDay) {
      const entries = Object.entries(byDay || {});
      if (!entries.length) return;
      const max = Math.max(...entries.map(([, v]) => v), 1);
      document.getElementById("dayBars").innerHTML = entries
        .map(([day, n]) => {
          const tip = `${day}: ${n} redaction${n === 1 ? "" : "s"}`;
          const bar = n ? `<i style="height:${Math.max(2, (n / max) * 85)}%"></i>` : "";
          // Label only the peak; every value is in the tooltip.
          const peak = n === max ? `<b>${escapeHtml(n)}</b>` : "";
          return `<div class="day" tabindex="0" title="${tip}" aria-label="${tip}">${peak}${bar}</div>`;
        })
        .join("");
      document.getElementById("dayFirst").textContent = entries[0][0];
      document.getElementById("dayLast").textContent = entries[entries.length - 1][0];
    }

    function renderStatus(p) {
      if (!p) return;
      let level = "good", icon = "✓", title = "Protecting screenshots and text";
      const notes = [];
      if (p.images === "off") {
        level = "bad"; icon = "✕"; title = "Screenshots are NOT being redacted";
        notes.push("Image redaction is off, so screenshots are forwarded as they are.");
      } else if (p.images === "unavailable") {
        level = "bad"; icon = "✕"; title = "The OCR worker is missing";
        notes.push("Run scripts/install.sh to build it.");
        notes.push(p.on_error === "block"
          ? "Until then, requests with screenshots are refused."
          : "Until then, screenshots are forwarded unredacted.");
      } else if (p.images === "blocked") {
        level = "warn"; icon = "!"; title = "Screenshots are refused";
        notes.push("No OCR backend is configured, so requests with images are blocked.");
      }
      if (!p.text) notes.push("Text redaction is off.");
      if (p.on_error === "passthrough") notes.push("If redaction fails, the original is sent.");
      if (p.remote_images === "passthrough") notes.push("Remote image URLs are not inspected.");
      if (level === "good" && notes.length) {
        level = "warn"; icon = "!"; title = "Protection is reduced by your config";
      }
      if (!notes.length) notes.push("Anything that cannot be inspected is blocked.");
      document.getElementById("status").dataset.level = level;
      document.getElementById("statusIcon").textContent = icon;
      document.getElementById("statusTitle").textContent = title;
      document.getElementById("statusDetail").textContent = notes.join(" ");
    }

    function renderGeminiLive(live) {
      const card = document.getElementById("liveCard");
      if (!live) {
        card.classList.add("hidden");
        return;
      }
      card.classList.remove("hidden");
      const active = live.active_sessions ?? 0;
      const total = live.total_sessions ?? 0;
      const dot = document.getElementById("liveDot");
      const meta = document.getElementById("liveMeta");
      if (active > 0) {
        dot.dataset.state = "active";
        meta.textContent = `Active · ${active} session${active === 1 ? "" : "s"}`;
      } else if (live.last_seen_at) {
        dot.dataset.state = "seen";
        meta.textContent = "Idle";
      } else {
        dot.dataset.state = "idle";
        meta.textContent = "No traffic yet";
      }
      document.getElementById("liveLastSeen").textContent =
        live.last_seen_at ? fmtTime(live.last_seen_at) : "Never";
      document.getElementById("liveSessions").textContent =
        `${total} session${total === 1 ? "" : "s"} total`;
      document.getElementById("liveFrames").textContent = live.frames_forwarded ?? 0;
      const superseded = live.frames_superseded ?? 0;
      document.getElementById("liveFramesMeta").textContent =
        `${live.frames_redacted ?? 0} redacted` + (superseded ? ` · ${superseded} skipped` : "");
      const dropped = live.frames_dropped ?? 0;
      const droppedEl = document.getElementById("liveDropped");
      droppedEl.textContent = dropped;
      droppedEl.classList.toggle("warn", dropped > 0);
      document.getElementById("liveAudio").textContent = live.audio_chunks_passed ?? 0;
      const rejected = live.rejected_messages ?? 0;
      const rejectedEl = document.getElementById("liveRejected");
      rejectedEl.textContent = rejected;
      rejectedEl.classList.toggle("warn", rejected > 0);
    }

    function renderEvents(events) {
      const body = document.getElementById("eventsBody");
      if (!events || !events.length) {
        body.innerHTML = '<tr><td colspan="9" class="empty">No events yet.</td></tr>';
        return;
      }
      body.innerHTML = events
        .map((ev) => {
          const cacheCell = ev.cache_hit ? "Yes" : "No";
          const bboxCell = ev.bbox ? `[${ev.bbox.join(", ")}]` : "—";
          const latCell =
            ev.media_type === "image" ? `${Number(ev.latency_ms).toFixed(1)} ms` : "—";
          return `
            <tr>
              <td class="mono">${escapeHtml(fmtTime(ev.timestamp))}</td>
              <td>${escapeHtml(label(ev.category))}</td>
              <td>${escapeHtml(ev.media_type)}</td>
              <td class="mono">${escapeHtml(ev.endpoint)}</td>
              <td class="mono">${escapeHtml(ev.model)}</td>
              <td class="mono">${escapeHtml(ev.count)}</td>
              <td class="mono">${latCell}</td>
              <td>${cacheCell}</td>
              <td class="mono">${escapeHtml(bboxCell)}</td>
            </tr>`;
        })
        .join("");
    }

    function renderPauseBanner(rp) {
      const banner = document.getElementById("pauseBanner");
      if (!rp || rp.mode !== "paused") {
        banner.classList.add("hidden");
        return;
      }
      banner.classList.remove("hidden");
      document.getElementById("pauseDetail").textContent = rp.pause_next_request
        ? "Next request will pass through unredacted."
        : `Resumes automatically in ${rp.remaining_seconds ?? 0}s.`;
    }

    async function loadStats() {
      try {
        const res = await fetch("/api/dashboard/stats", { cache: "no-store" });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        const s = data.summary || {};
        document.getElementById("kpiToday").textContent = s.redactions_today ?? 0;
        document.getElementById("kpiEvents").textContent = s.total_events ?? 0;
        document.getElementById("kpiLatency").textContent =
          s.avg_latency_ms > 0 ? `${Number(s.avg_latency_ms).toFixed(0)} ms` : "—";
        document.getElementById("kpiCache").textContent =
          `${((s.cache_hit_rate ?? 0) * 100).toFixed(0)}%`;
        renderStatus(data.protection);
        renderPauseBanner(data.runtime_policy);
        renderGeminiLive(data.gemini_live);
        renderDays(s.by_day);
        renderBars(s.by_category);
        renderEvents(data.recent_events || []);
        document.getElementById("lastUpdated").textContent =
          `Updated ${new Date().toLocaleTimeString()}`;
      } catch (err) {
        document.getElementById("lastUpdated").textContent = `Error: ${err.message}`;
        renderStatus(null);
        document.getElementById("status").dataset.level = "bad";
        document.getElementById("statusIcon").textContent = "✕";
        document.getElementById("statusTitle").textContent = "Cannot reach the proxy";
        document.getElementById("statusDetail").textContent = "Is ghostglass serve still running?";
      }
    }

    document.getElementById("refreshBtn").addEventListener("click", loadStats);
    const autoBox = document.getElementById("autoRefresh");
    setInterval(() => {
      if (autoBox.checked) loadStats();
    }, 5000);

    loadStats();
  </script>
</body>
</html>
"""
)

PREVIEW_HTML = (
    """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>GhostGlass — Preview Redaction</title>
  <link rel="icon" type="image/png" href="/dashboard/icon.png" />
  <style>
"""
    + _SHARED_CSS
    + """
    .dropzone { border: 1.5px dashed var(--line-2); border-radius: 10px; padding: 28px 20px;
      text-align: center; cursor: pointer; background: var(--sunken); }
    .dropzone.dragover { border-color: var(--data); }
    .dropzone strong { display: block; }
    .lab-status { margin-top: 10px; min-height: 20px; color: var(--ink-2); font-size: 0.82rem; }
    .tag-row { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
    .tag { font: 0.72rem var(--mono); padding: 2px 8px; border-radius: 4px;
      background: var(--ink); color: var(--surface); }
    .tag-safe { background: none; color: var(--good); border: 1px solid var(--good); }

    .compare { position: relative; margin-top: 12px; border: 1px solid var(--line);
      border-radius: 8px; overflow: hidden; }
    .compare img { display: block; width: 100%; height: auto; }
    .compare #redImg { position: absolute; inset: 0; clip-path: inset(0 0 0 var(--wipe, 0%)); }
    .compare-divider { position: absolute; top: 0; bottom: 0; left: var(--wipe, 0%); width: 2px;
      margin-left: -1px; background: var(--data); }
    .compare-controls { display: flex; align-items: center; gap: 10px; margin-top: 8px; }
    .compare-controls input { flex: 1; accent-color: var(--data); }
  </style>
</head>
<body>
  <div class="container">
    <header class="topbar">
      <div>
        <h1><img class="brand-icon" src="/dashboard/icon.png" alt="" width="28" height="28" />Preview redaction</h1>
        <span class="muted">Runs locally on this machine. Nothing is logged or sent upstream.</span>
      </div>
      <div class="controls">
        <a class="btn" href="/dashboard">&larr; Back to dashboard</a>
      </div>
    </header>

    <section class="card">
      <div class="card-header"><h2>Check a screenshot</h2>
        <span class="card-meta">See what the model would receive before you trust it</span></div>
      <div class="dropzone" id="dropzone" role="button" tabindex="0">
        <strong>Drop a screenshot here, or click to choose one</strong>
        <span class="muted">PNG, JPEG or WEBP</span>
        <input type="file" id="fileInput" accept="image/png,image/jpeg,image/webp" hidden />
      </div>
      <div class="lab-status" id="labStatus" aria-live="polite"></div>
      <div class="tag-row" id="labTags"></div>
      <div id="previewGrid" class="hidden">
        <div class="compare" id="compare">
          <img id="origImg" alt="Original screenshot" />
          <img id="redImg" alt="Redacted screenshot" />
          <div class="compare-divider"></div>
        </div>
        <div class="compare-controls muted">
          <span>Redacted</span>
          <input type="range" id="wipe" min="0" max="100" value="0"
                 aria-label="Reveal the original from the left" />
          <span>Original</span>
          <a class="btn" id="downloadLink" download="redacted">Download redacted</a>
        </div>
      </div>
    </section>
  </div>

  <script>
"""
    + _SHARED_JS
    + """
    const dropzone = document.getElementById("dropzone");
    const fileInput = document.getElementById("fileInput");
    const labStatus = document.getElementById("labStatus");
    const labTags = document.getElementById("labTags");
    const previewGrid = document.getElementById("previewGrid");

    async function testImageFile(file) {
      if (!file) return;
      labStatus.textContent = "Running local OCR + redaction…";
      labTags.innerHTML = "";
      previewGrid.classList.add("hidden");

      const reader = new FileReader();
      reader.onload = async () => {
        const dataUrl = String(reader.result || "");
        const match = dataUrl.match(/^data:([^;]+);base64,(.+)$/);
        if (!match) {
          labStatus.textContent = "Unsupported image file.";
          return;
        }
        const mediaType = match[1];
        const b64 = match[2];
        try {
          const res = await fetch("/api/dashboard/test-image", {
            method: "POST",
            headers: { "content-type": "application/json" },
            body: JSON.stringify({ image_base64: b64, media_type: mediaType }),
          });
          const payload = await res.json();
          if (!res.ok) {
            labStatus.textContent = payload?.error?.message || `Error HTTP ${res.status}`;
            return;
          }
          document.getElementById("origImg").src = dataUrl;
          const redacted = `data:${payload.media_type};base64,${payload.redacted_base64}`;
          document.getElementById("redImg").src = redacted;
          document.getElementById("downloadLink").href = redacted;
          // Open on what the model will see; the slider reveals the original.
          document.getElementById("wipe").value = 0;
          document.getElementById("compare").style.removeProperty("--wipe");
          previewGrid.classList.remove("hidden");

          const boxes = payload.boxes || [];
          labStatus.textContent =
            `Done in ${Number(payload.latency_ms).toFixed(1)} ms · ` +
            `${boxes.length} region${boxes.length === 1 ? "" : "s"} redacted · ` +
            `${payload.width}×${payload.height}, unchanged`;
          if (!boxes.length) {
            labTags.innerHTML = '<span class="tag tag-safe">No secrets detected</span>';
          } else {
            labTags.innerHTML = boxes
              .map((b) => `<span class="tag">${escapeHtml(label(b.category))}</span>`)
              .join("");
          }
        } catch (err) {
          labStatus.textContent = `Request failed: ${err.message}`;
        }
      };
      reader.readAsDataURL(file);
    }

    document.getElementById("wipe").addEventListener("input", (e) => {
      document.getElementById("compare").style.setProperty("--wipe", `${e.target.value}%`);
    });

    dropzone.addEventListener("click", () => fileInput.click());
    dropzone.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        fileInput.click();
      }
    });
    fileInput.addEventListener("change", () => testImageFile(fileInput.files?.[0]));
    dropzone.addEventListener("dragover", (e) => {
      e.preventDefault();
      dropzone.classList.add("dragover");
    });
    dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
    dropzone.addEventListener("drop", (e) => {
      e.preventDefault();
      dropzone.classList.remove("dragover");
      testImageFile(e.dataTransfer?.files?.[0]);
    });
  </script>
</body>
</html>
"""
)

SETTINGS_HTML = (
    """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>GhostGlass — Settings</title>
  <link rel="icon" type="image/png" href="/dashboard/icon.png" />
  <style>
"""
    + _SHARED_CSS
    + """
    .status { display: flex; gap: 14px; align-items: center; justify-content: space-between;
      flex-wrap: wrap; border-left: 4px solid var(--good); }
    .status[data-mode="paused"] { border-left-color: var(--warn); }
    .pause-actions { display: flex; gap: 8px; flex-wrap: wrap; }
    .pending-row { display: flex; align-items: center; justify-content: space-between; gap: 12px;
      flex-wrap: wrap; padding: 10px 0; border-top: 1px solid var(--line); }
    .pending-row:first-child { border-top: 0; padding-top: 2px; }
    .mono { font-family: var(--mono); font-size: 0.78rem; }
    .pill { display: inline-block; font-size: 0.72rem; padding: 1px 7px; border-radius: 999px;
      border: 1px solid var(--line-2); color: var(--ink-2); margin-right: 4px; }
    .msg { min-height: 1.2em; color: var(--ink-2); font-size: 0.82rem; margin-top: 8px; }
    .unlock-row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-top: 8px; }
    .token-input { font: 0.85rem var(--mono); color: var(--ink); background: var(--sunken);
      border: 1px solid var(--line-2); border-radius: 8px; padding: 6px 10px; min-width: 240px; flex: 1; }
  </style>
</head>
<body>
  <div class="container">
    <header class="topbar">
      <div>
        <h1><img class="brand-icon" src="/dashboard/icon.png" alt="" width="28" height="28" />Settings</h1>
        <span class="muted">In-memory overrides only. Restarting GhostGlass always resumes enforcing.</span>
      </div>
      <div class="controls">
        <a class="btn" href="/dashboard">Back to dashboard</a>
      </div>
    </header>

    <section class="card" id="unlockCard">
      <strong>Unlock controls</strong>
      <div class="muted">
        Enter the control token printed when <code>ghostglass serve</code> started (or open the full link with <code>#token</code>).
      </div>
      <form class="unlock-row" id="unlockForm">
        <input class="token-input" id="tokenInput" type="password" autocomplete="off" placeholder="Paste control token" />
        <button class="btn btn-primary" type="submit">Unlock</button>
      </form>
      <div class="msg" id="unlockMsg" role="status"></div>
    </section>

    <section class="card status" id="policyCard" data-mode="enforce">
      <div>
        <strong id="policyTitle">Protection is active</strong>
        <div class="muted" id="policyDetail">All requests and screenshots are being inspected.</div>
      </div>
      <div class="pause-actions">
        <button class="btn" type="button" data-pause="60">Pause 1m</button>
        <button class="btn" type="button" data-pause="300">Pause 5m</button>
        <button class="btn" type="button" data-pause="900">Pause 15m</button>
        <button class="btn" type="button" id="pauseOnceBtn">Next request only</button>
        <button class="btn btn-primary hidden" type="button" id="resumeBtn">Resume now</button>
      </div>
    </section>

    <section class="card">
      <div class="card-header">
        <h2>Allow once queue</h2>
        <span class="card-meta" id="pendingMeta">0 waiting</span>
      </div>
      <p class="muted" style="margin: 0 0 10px;">
        Recently blocked or redacted items appear here for 5 minutes (metadata only, no secrets stored).
        Granting <strong>Allow once</strong> lets the next matching retry through unmodified.
      </p>
      <div id="pendingList"><div class="empty">Nothing waiting right now.</div></div>
      <div class="msg" id="feedback" role="status"></div>
    </section>
  </div>

  <script>
"""
    + _SHARED_JS
    + """
    const feedback = document.getElementById("feedback");
    const unlockCard = document.getElementById("unlockCard");
    const unlockMsg = document.getElementById("unlockMsg");
    const say = (text) => { feedback.textContent = text; };
    let isUnlocked = false;

    function setUnlocked(unlocked) {
      isUnlocked = Boolean(unlocked);
      unlockCard.classList.toggle("hidden", isUnlocked);
      document.querySelectorAll("[data-pause], #pauseOnceBtn, #resumeBtn").forEach((el) => {
        el.disabled = !isUnlocked;
      });
    }

    async function unlockWithToken(token) {
      const res = await fetch("/api/settings/unlock", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.error?.message || `HTTP ${res.status}`);
      }
      setUnlocked(true);
      unlockMsg.textContent = "";
      say("Controls unlocked.");
      await refresh();
    }

    function renderPolicy(s) {
      setUnlocked(s && s.unlocked);
      const card = document.getElementById("policyCard");
      const resumeBtn = document.getElementById("resumeBtn");
      const paused = s && s.mode === "paused";
      card.dataset.mode = paused ? "paused" : "enforce";
      resumeBtn.classList.toggle("hidden", !paused);
      if (!paused) {
        document.getElementById("policyTitle").textContent = "Protection is active";
        document.getElementById("policyDetail").textContent =
          "All requests and screenshots are being inspected.";
      } else if (s.pause_next_request) {
        document.getElementById("policyTitle").textContent = "Paused for next request only";
        document.getElementById("policyDetail").textContent =
          "The next request will pass through unredacted, then protection resumes automatically.";
      } else {
        document.getElementById("policyTitle").textContent = "Protection is paused";
        document.getElementById("policyDetail").textContent =
          `Resumes automatically in ${s.remaining_seconds ?? 0}s.`;
      }
    }

    function renderPending(items) {
      document.getElementById("pendingMeta").textContent = `${items.length} waiting`;
      const container = document.getElementById("pendingList");
      if (!items.length) {
        container.innerHTML = '<div class="empty">Nothing waiting right now.</div>';
        return;
      }
      container.innerHTML = items.map((item) => {
        const cats = (item.categories || []).map((c) => `<span class="pill">${escapeHtml(label(c))}</span>`).join("");
        const route = item.route ? ` · <span class="mono">${escapeHtml(item.route)}</span>` : "";
        return `
          <div class="pending-row">
            <div>
              <div><strong>${escapeHtml(item.kind)}</strong> — ${escapeHtml(item.reason)}${route}</div>
              <div class="muted"><span class="mono">${escapeHtml(item.sha256_prefix)}</span> · expires in ${escapeHtml(item.expires_in_seconds)}s ${cats}</div>
            </div>
            <div class="pause-actions">
              <button class="btn btn-primary" type="button" data-allow="${escapeHtml(item.id)}"${isUnlocked ? "" : " disabled"}>Allow once</button>
              <button class="btn btn-danger" type="button" data-dismiss="${escapeHtml(item.id)}"${isUnlocked ? "" : " disabled"}>Dismiss</button>
            </div>
          </div>`;
      }).join("");
    }

    async function refresh() {
      const [sRes, pRes] = await Promise.all([
        fetch("/api/settings", { cache: "no-store" }),
        fetch("/api/settings/pending", { cache: "no-store" }),
      ]);
      if (sRes.ok) renderPolicy(await sRes.json());
      if (pRes.ok) renderPending((await pRes.json()).items || []);
    }

    async function postJson(url, body) {
      const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: body ? JSON.stringify(body) : "{}",
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.error?.message || `HTTP ${res.status}`);
      }
      return res.json();
    }

    document.querySelectorAll("[data-pause]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await postJson("/api/settings/pause", { duration_seconds: Number(btn.dataset.pause) });
          say("Protection paused.");
          await refresh();
        } catch (err) {
          say(`Error: ${err.message}`);
        }
      });
    });

    document.getElementById("pauseOnceBtn").addEventListener("click", async () => {
      try {
        await postJson("/api/settings/pause", { next_request_only: true });
        say("Next request will pass through unredacted.");
        await refresh();
      } catch (err) {
        say(`Error: ${err.message}`);
      }
    });

    document.getElementById("resumeBtn").addEventListener("click", async () => {
      try {
        await postJson("/api/settings/resume");
        say("Protection resumed.");
        await refresh();
      } catch (err) {
        say(`Error: ${err.message}`);
      }
    });

    document.getElementById("pendingList").addEventListener("click", async (e) => {
      const allowId = e.target?.dataset?.allow;
      const dismissId = e.target?.dataset?.dismiss;
      try {
        if (allowId) {
          await postJson(`/api/settings/allow-once/${encodeURIComponent(allowId)}`);
          say("Allowed once — retry the matching request or image.");
          await refresh();
        } else if (dismissId) {
          const res = await fetch(`/api/settings/pending/${encodeURIComponent(dismissId)}`, { method: "DELETE" });
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          say("Dismissed.");
          await refresh();
        }
      } catch (err) {
        say(`Error: ${err.message}`);
      }
    });

    document.getElementById("unlockForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const input = document.getElementById("tokenInput");
      const token = input.value.trim();
      if (!token) {
        unlockMsg.textContent = "Paste the control token from your terminal.";
        return;
      }
      try {
        await unlockWithToken(token);
        input.value = "";
      } catch (err) {
        unlockMsg.textContent = `Error: ${err.message}`;
      }
    });

    (async () => {
      const hashToken = location.hash ? location.hash.slice(1).trim() : "";
      if (hashToken) {
        history.replaceState(null, "", location.pathname + location.search);
        try {
          await unlockWithToken(hashToken);
          return;
        } catch (err) {
          unlockMsg.textContent = `Link token invalid: ${err.message}`;
        }
      }
      await refresh();
    })();
    setInterval(refresh, 3000);
  </script>
</body>
</html>
"""
)
