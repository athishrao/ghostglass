"""Self-contained zero-dependency local web dashboard for GhostGlass."""

from __future__ import annotations

DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>GhostGlass — Local Redaction Dashboard</title>
  <style>
    :root {
      --bg: #07090e;
      --surface: rgba(16, 20, 30, 0.86);
      --surface-hover: rgba(24, 30, 44, 0.92);
      --border: rgba(148, 163, 184, 0.14);
      --border-strong: rgba(148, 163, 184, 0.28);
      --text: #eef2ff;
      --muted: #94a3b8;
      --subtle: #64748b;
      --accent: #38bdf8;
      --accent-soft: rgba(56, 189, 248, 0.14);
      --emerald: #34d399;
      --emerald-soft: rgba(52, 211, 153, 0.14);
      --rose: #fb7185;
      --rose-soft: rgba(251, 113, 133, 0.14);
      --amber: #fbbf24;
      --radius: 14px;
      --font: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Inter", system-ui, sans-serif;
      --mono: "SF Mono", ui-monospace, Menlo, Monaco, Consolas, monospace;
    }

    * { box-sizing: border-box; }

    body {
      margin: 0;
      min-height: 100vh;
      font-family: var(--font);
      color: var(--text);
      background:
        radial-gradient(900px 500px at 12% -10%, rgba(56, 189, 248, 0.12), transparent 60%),
        radial-gradient(700px 420px at 90% 0%, rgba(52, 211, 153, 0.09), transparent 55%),
        var(--bg);
      line-height: 1.45;
      -webkit-font-smoothing: antialiased;
    }

    .container {
      max-width: 1180px;
      margin: 0 auto;
      padding: 28px 24px 56px;
    }

    /* Header */
    .topbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      flex-wrap: wrap;
      margin-bottom: 26px;
    }

    .brand {
      display: flex;
      align-items: center;
      gap: 12px;
    }

    .brand-icon {
      width: 38px;
      height: 38px;
      border-radius: 10px;
      display: grid;
      place-items: center;
      background: linear-gradient(135deg, rgba(56, 189, 248, 0.22), rgba(52, 211, 153, 0.18));
      border: 1px solid rgba(56, 189, 248, 0.35);
      box-shadow: 0 8px 24px rgba(0, 0, 0, 0.35);
    }

    .brand h1 {
      margin: 0;
      font-size: 1.25rem;
      font-weight: 650;
      letter-spacing: -0.02em;
    }

    .brand p {
      margin: 1px 0 0;
      font-size: 0.82rem;
      color: var(--muted);
    }

    .controls {
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }

    .pill {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      padding: 6px 12px;
      border-radius: 999px;
      font-size: 0.78rem;
      font-weight: 550;
      border: 1px solid rgba(52, 211, 153, 0.32);
      background: var(--emerald-soft);
      color: var(--emerald);
    }

    .dot {
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: var(--emerald);
      box-shadow: 0 0 10px var(--emerald);
    }

    .btn {
      appearance: none;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      padding: 7px 13px;
      border-radius: 10px;
      font-size: 0.82rem;
      font-weight: 550;
      cursor: pointer;
      transition: background 140ms ease, border-color 140ms ease;
    }

    .btn:hover {
      background: var(--surface-hover);
      border-color: var(--border-strong);
    }

    .toggle {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      font-size: 0.8rem;
      color: var(--muted);
      cursor: pointer;
      user-select: none;
      padding: 6px 10px;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--surface);
    }

    .toggle input {
      accent-color: var(--accent);
      cursor: pointer;
    }

    /* KPI grid */
    .kpi-grid {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 14px;
      margin-bottom: 18px;
    }

    @media (max-width: 860px) {
      .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    }
    @media (max-width: 500px) {
      .kpi-grid { grid-template-columns: 1fr; }
    }

    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 18px 20px;
      backdrop-filter: blur(12px);
      box-shadow: 0 12px 32px rgba(0, 0, 0, 0.25);
    }

    .kpi-label {
      font-size: 0.78rem;
      color: var(--muted);
      text-transform: uppercase;
      letter-spacing: 0.06em;
      margin-bottom: 8px;
    }

    .kpi-value {
      font-size: 1.9rem;
      font-weight: 700;
      letter-spacing: -0.03em;
      line-height: 1.1;
      font-variant-numeric: tabular-nums;
    }

    .kpi-sub {
      margin-top: 6px;
      font-size: 0.78rem;
      color: var(--subtle);
    }

    .val-rose { color: var(--rose); }
    .val-accent { color: var(--accent); }
    .val-emerald { color: var(--emerald); }

    /* Main 2-column layout */
    .main-grid {
      display: grid;
      grid-template-columns: 1fr 1.25fr;
      gap: 14px;
      margin-bottom: 18px;
    }

    @media (max-width: 960px) {
      .main-grid { grid-template-columns: 1fr; }
    }

    .card-header {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 12px;
      margin-bottom: 14px;
    }

    .card-title {
      margin: 0;
      font-size: 0.96rem;
      font-weight: 620;
    }

    .card-meta {
      font-size: 0.78rem;
      color: var(--subtle);
    }

    /* Category bars */
    .bars {
      display: flex;
      flex-direction: column;
      gap: 11px;
    }

    .bar-row {
      display: grid;
      grid-template-columns: 138px 1fr 56px;
      align-items: center;
      gap: 10px;
      font-size: 0.82rem;
    }

    .bar-label {
      font-family: var(--mono);
      font-size: 0.76rem;
      color: var(--text);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .bar-track {
      height: 8px;
      border-radius: 999px;
      background: rgba(148, 163, 184, 0.12);
      overflow: hidden;
    }

    .bar-fill {
      height: 100%;
      border-radius: 999px;
      background: linear-gradient(90deg, var(--accent), var(--emerald));
      transition: width 280ms ease;
    }

    .bar-count {
      text-align: right;
      font-family: var(--mono);
      font-size: 0.76rem;
      color: var(--muted);
      font-variant-numeric: tabular-nums;
    }

    .empty {
      padding: 26px 12px;
      text-align: center;
      color: var(--subtle);
      font-size: 0.84rem;
      border: 1px dashed var(--border);
      border-radius: 10px;
    }

    /* Interactive Image Lab */
    .dropzone {
      border: 1.5px dashed rgba(56, 189, 248, 0.35);
      background: rgba(56, 189, 248, 0.04);
      border-radius: 12px;
      padding: 18px;
      text-align: center;
      cursor: pointer;
      transition: border-color 140ms ease, background 140ms ease;
    }

    .dropzone.dragover {
      border-color: var(--accent);
      background: rgba(56, 189, 248, 0.12);
    }

    .dropzone strong {
      display: block;
      font-size: 0.88rem;
      margin-bottom: 4px;
    }

    .dropzone span {
      font-size: 0.78rem;
      color: var(--muted);
    }

    .lab-status {
      margin-top: 12px;
      font-size: 0.8rem;
      color: var(--muted);
      min-height: 20px;
    }

    .preview-grid {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 10px;
      margin-top: 12px;
    }

    .preview-grid.hidden { display: none; }

    .preview-box {
      border: 1px solid var(--border);
      border-radius: 10px;
      overflow: hidden;
      background: #04060a;
    }

    .preview-box header {
      padding: 6px 10px;
      font-size: 0.74rem;
      color: var(--muted);
      border-bottom: 1px solid var(--border);
      display: flex;
      justify-content: space-between;
    }

    .preview-box img {
      display: block;
      width: 100%;
      max-height: 260px;
      object-fit: contain;
      background: #04060a;
    }

    .tag-row {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin-top: 10px;
    }

    .tag {
      font-family: var(--mono);
      font-size: 0.72rem;
      padding: 3px 8px;
      border-radius: 999px;
      background: var(--rose-soft);
      border: 1px solid rgba(251, 113, 133, 0.3);
      color: var(--rose);
    }

    .tag-safe {
      background: var(--emerald-soft);
      border-color: rgba(52, 211, 153, 0.3);
      color: var(--emerald);
    }

    /* Events Table */
    .table-wrap {
      overflow-x: auto;
    }

    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 0.8rem;
    }

    th, td {
      text-align: left;
      padding: 10px 10px;
      border-bottom: 1px solid var(--border);
      white-space: nowrap;
    }

    th {
      font-size: 0.72rem;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--subtle);
      font-weight: 600;
    }

    td {
      color: var(--text);
      font-variant-numeric: tabular-nums;
    }

    tbody tr:hover {
      background: rgba(148, 163, 184, 0.04);
    }

    .mono { font-family: var(--mono); font-size: 0.75rem; }
    .badge {
      display: inline-block;
      padding: 2px 7px;
      border-radius: 6px;
      font-size: 0.71rem;
      font-family: var(--mono);
      background: var(--accent-soft);
      color: var(--accent);
    }
    .badge-img {
      background: var(--rose-soft);
      color: var(--rose);
    }
    .badge-hit {
      background: var(--emerald-soft);
      color: var(--emerald);
    }

    .footer-note {
      margin-top: 14px;
      font-size: 0.76rem;
      color: var(--subtle);
      text-align: right;
    }
  </style>
</head>
<body>
  <div class="container">
    <header class="topbar">
      <div class="brand">
        <div class="brand-icon" aria-hidden="true">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none">
            <path d="M12 3l7 3v5c0 5-3.4 9.2-7 10-3.6-.8-7-5-7-10V6l7-3z"
                  stroke="#38bdf8" stroke-width="1.8" stroke-linejoin="round"/>
            <path d="M8.5 11.5h7v2.5h-7z" fill="#34d399"/>
          </svg>
        </div>
        <div>
          <h1>GhostGlass</h1>
          <p>Local vision-redaction proxy observability</p>
        </div>
      </div>
      <div class="controls">
        <span class="pill"><span class="dot"></span>Zero-Cloud Local</span>
        <label class="toggle">
          <input type="checkbox" id="autoRefresh" checked />
          Auto-refresh (5s)
        </label>
        <button class="btn" id="refreshBtn" type="button">Refresh</button>
      </div>
    </header>

    <section class="kpi-grid">
      <div class="card">
        <div class="kpi-label">Redacted Today</div>
        <div class="kpi-value val-rose" id="kpiToday">—</div>
        <div class="kpi-sub">Secrets &amp; PII blocked (UTC day)</div>
      </div>
      <div class="card">
        <div class="kpi-label">Total Audit Events</div>
        <div class="kpi-value" id="kpiEvents">—</div>
        <div class="kpi-sub">Metadata-only records stored</div>
      </div>
      <div class="card">
        <div class="kpi-label">Avg OCR Latency</div>
        <div class="kpi-value val-accent" id="kpiLatency">—</div>
        <div class="kpi-sub">Target &lt; 150 ms warm Vision</div>
      </div>
      <div class="card">
        <div class="kpi-label">Cache Hit Rate</div>
        <div class="kpi-value val-emerald" id="kpiCache">—</div>
        <div class="kpi-sub">SHA-256 repeated frame reuse</div>
      </div>
    </section>

    <section class="main-grid">
      <div class="card">
        <div class="card-header">
          <h2 class="card-title">Categories Blocked</h2>
          <span class="card-meta" id="catMeta">0 categories</span>
        </div>
        <div id="categoryBars" class="bars">
          <div class="empty">No redactions recorded yet. Send a request or run a local test.</div>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <h2 class="card-title">Local Redaction Lab</h2>
          <span class="card-meta">Runs locally · Never leaves machine</span>
        </div>
        <div class="dropzone" id="dropzone" role="button" tabindex="0">
          <strong>Drop a screenshot here or click to choose</strong>
          <span>PNG / JPEG / WEBP · Compares original vs redacted with exact W×H</span>
          <input type="file" id="fileInput" accept="image/png,image/jpeg,image/webp" hidden />
        </div>
        <div class="lab-status" id="labStatus"></div>
        <div class="tag-row" id="labTags"></div>
        <div class="preview-grid hidden" id="previewGrid">
          <div class="preview-box">
            <header><span>Original</span><span id="origDims"></span></header>
            <img id="origImg" alt="Original preview" />
          </div>
          <div class="preview-box">
            <header><span>Redacted</span><span id="redDims"></span></header>
            <img id="redImg" alt="Redacted preview" />
          </div>
        </div>
      </div>
    </section>

    <section class="card">
      <div class="card-header">
        <h2 class="card-title">Recent Redaction Events</h2>
        <span class="card-meta" id="lastUpdated">Waiting for data…</span>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Time (UTC)</th>
              <th>Category</th>
              <th>Type</th>
              <th>Endpoint</th>
              <th>Model</th>
              <th>Count</th>
              <th>Latency</th>
              <th>Cache</th>
              <th>BBox</th>
            </tr>
          </thead>
          <tbody id="eventsBody">
            <tr><td colspan="9" class="empty">No events yet.</td></tr>
          </tbody>
        </table>
      </div>
      <div class="footer-note">
        Zero-secret invariant: audit logs never store raw matched strings, prompts,
        or unredacted images.
      </div>
    </section>
  </div>

  <script>
    const fmtTime = (iso) => {
      if (!iso) return "—";
      const d = new Date(iso);
      return Number.isNaN(d.getTime()) ? iso : d.toISOString().replace("T", " ").slice(0, 19);
    };

    const escapeHtml = (s) =>
      String(s ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");

    function renderBars(byCategory) {
      const entries = Object.entries(byCategory || {}).sort((a, b) => b[1] - a[1]);
      document.getElementById("catMeta").textContent =
        entries.length === 1 ? "1 category" : `${entries.length} categories`;
      const container = document.getElementById("categoryBars");
      if (!entries.length) {
        container.innerHTML =
          '<div class="empty">No redactions recorded yet. ' +
          'Send a request or run a local test.</div>';
        return;
      }
      const maxVal = Math.max(...entries.map(([, v]) => v), 1);
      container.innerHTML = entries
        .map(([cat, count]) => {
          const pct = Math.max(4, Math.round((count / maxVal) * 100));
          return `
            <div class="bar-row">
              <span class="bar-label" title="${escapeHtml(cat)}">${escapeHtml(cat)}</span>
              <div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>
              <span class="bar-count">${count}</span>
            </div>`;
        })
        .join("");
    }

    function renderEvents(events) {
      const body = document.getElementById("eventsBody");
      if (!events || !events.length) {
        body.innerHTML = '<tr><td colspan="9" class="empty">No events yet.</td></tr>';
        return;
      }
      body.innerHTML = events
        .map((ev) => {
          const typeClass = ev.media_type === "image" ? "badge badge-img" : "badge";
          const cacheCell = ev.cache_hit
            ? '<span class="badge badge-hit">HIT</span>'
            : '<span class="mono" style="color:var(--subtle)">miss</span>';
          const bboxCell = ev.bbox ? `[${ev.bbox.join(", ")}]` : "—";
          const latCell =
            ev.media_type === "image" ? `${Number(ev.latency_ms).toFixed(1)} ms` : "—";
          return `
            <tr>
              <td class="mono">${escapeHtml(fmtTime(ev.timestamp))}</td>
              <td><span class="mono">${escapeHtml(ev.category)}</span></td>
              <td><span class="${typeClass}">${escapeHtml(ev.media_type)}</span></td>
              <td class="mono">${escapeHtml(ev.endpoint)}</td>
              <td class="mono">${escapeHtml(ev.model)}</td>
              <td class="mono">${escapeHtml(ev.count)}</td>
              <td class="mono">${latCell}</td>
              <td>${cacheCell}</td>
              <td class="mono" style="color:var(--muted)">${escapeHtml(bboxCell)}</td>
            </tr>`;
        })
        .join("");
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
          s.avg_latency_ms > 0 ? `${Number(s.avg_latency_ms).toFixed(1)} ms` : "—";
        document.getElementById("kpiCache").textContent =
          `${((s.cache_hit_rate ?? 0) * 100).toFixed(0)}%`;
        renderBars(s.by_category);
        renderEvents(data.recent_events || []);
        document.getElementById("lastUpdated").textContent =
          `Updated ${new Date().toLocaleTimeString()}`;
      } catch (err) {
        document.getElementById("lastUpdated").textContent = `Error: ${err.message}`;
      }
    }

    // Local image lab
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
          document.getElementById("redImg").src =
            `data:${payload.media_type};base64,${payload.redacted_base64}`;
          const dims = `${payload.width}×${payload.height}`;
          document.getElementById("origDims").textContent = dims;
          document.getElementById("redDims").textContent = dims;
          previewGrid.classList.remove("hidden");

          const boxes = payload.boxes || [];
          labStatus.textContent =
            `Done in ${Number(payload.latency_ms).toFixed(1)} ms · ` +
            `${boxes.length} region${boxes.length === 1 ? "" : "s"} redacted`;
          if (!boxes.length) {
            labTags.innerHTML = '<span class="tag tag-safe">No secrets detected</span>';
          } else {
            labTags.innerHTML = boxes
              .map((b) => `<span class="tag">${escapeHtml(b.category)}</span>`)
              .join("");
          }
        } catch (err) {
          labStatus.textContent = `Request failed: ${err.message}`;
        }
      };
      reader.readAsDataURL(file);
    }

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
