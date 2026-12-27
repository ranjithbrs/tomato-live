from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter(include_in_schema=False)

_HOME_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Tomato Live — Order Dispatch &amp; Tracking API</title>
  <style>
    :root {
      --bg: #f8fafc;
      --surface: #ffffff;
      --border: #e2e8f0;
      --text: #0f172a;
      --muted: #475569;
      --accent: #dc2626;
      --ok: #15803d;
      --ok-bg: #dcfce7;
      --warn: #b45309;
      --warn-bg: #fef3c7;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }
    .wrap {
      max-width: 920px;
      margin: 0 auto;
      padding: 40px 20px 64px;
    }
    header {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      padding-bottom: 24px;
      border-bottom: 1px solid var(--border);
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 12px;
    }
    .mark {
      width: 12px;
      height: 12px;
      border-radius: 3px;
      background: var(--accent);
    }
    h1 {
      margin: 0;
      font-size: 22px;
      font-weight: 600;
      letter-spacing: -0.02em;
    }
    .subtitle {
      margin: 4px 0 0;
      color: var(--muted);
      font-size: 14px;
    }
    .actions {
      display: flex;
      gap: 10px;
      align-items: center;
    }
    .btn {
      display: inline-block;
      padding: 8px 14px;
      border-radius: 6px;
      font-size: 13px;
      font-weight: 500;
      text-decoration: none;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
    }
    .btn-primary {
      background: var(--text);
      border-color: var(--text);
      color: #ffffff;
    }
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 14px;
      margin-top: 24px;
    }
    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 16px 18px;
    }
    .label {
      font-size: 12px;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: var(--muted);
      margin-bottom: 6px;
    }
    .value {
      font-size: 16px;
      font-weight: 600;
      display: flex;
      align-items: center;
      gap: 8px;
    }
    .pill {
      display: inline-block;
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 600;
    }
    .pill-ok { background: var(--ok-bg); color: var(--ok); }
    .pill-warn { background: var(--warn-bg); color: var(--warn); }
    section {
      margin-top: 28px;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 8px;
      overflow: hidden;
    }
    .section-head {
      padding: 14px 18px;
      border-bottom: 1px solid var(--border);
      font-size: 14px;
      font-weight: 600;
    }
    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 13px;
    }
    th, td {
      text-align: left;
      padding: 10px 18px;
      border-bottom: 1px solid var(--border);
    }
    tr:last-child td { border-bottom: none; }
    th { color: var(--muted); font-weight: 500; }
    code {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 12px;
      background: #f1f5f9;
      padding: 2px 6px;
      border-radius: 4px;
    }
    .method {
      display: inline-block;
      min-width: 44px;
      font-weight: 600;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 12px;
    }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div>
        <div class="brand">
          <span class="mark"></span>
          <h1>Tomato Live API</h1>
        </div>
        <p class="subtitle">Order lifecycle, HMAC payment webhooks, Redis GEO location tracking, and async rider dispatch.</p>
      </div>
      <div class="actions">
        <a class="btn btn-primary" href="/docs">OpenAPI / Swagger</a>
        <a class="btn" href="/redoc">ReDoc</a>
        <a class="btn" href="/health">Health JSON</a>
      </div>
    </header>

    <div class="grid">
      <div class="card">
        <div class="label">Service Status</div>
        <div class="value"><span id="api-status" class="pill pill-warn">Checking...</span></div>
      </div>
      <div class="card">
        <div class="label">PostgreSQL</div>
        <div class="value" id="db-status">Checking...</div>
      </div>
      <div class="card">
        <div class="label">Redis (GEO &amp; Queue)</div>
        <div class="value" id="redis-status">Checking...</div>
      </div>
      <div class="card">
        <div class="label">Dispatch Surge</div>
        <div class="value" id="surge-status">Checking...</div>
      </div>
    </div>

    <section>
      <div class="section-head">Core API Endpoints</div>
      <table>
        <thead>
          <tr><th>Endpoint</th><th>Purpose</th></tr>
        </thead>
        <tbody>
          <tr><td><span class="method">POST</span> <code>/api/auth/register</code> &amp; <code>/login</code></td><td>JWT authentication across customer, restaurant, rider, and admin roles</td></tr>
          <tr><td><span class="method">POST</span> <code>/api/orders</code></td><td>Idempotent order creation with server-side totals (<code>Idempotency-Key</code>)</td></tr>
          <tr><td><span class="method">POST</span> <code>/api/orders/{id}/status</code></td><td>Enforced state machine (<code>PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED</code>)</td></tr>
          <tr><td><span class="method">POST</span> <code>/api/payments/webhook</code></td><td>Raw-body HMAC-SHA256 verification and replay protection</td></tr>
          <tr><td><span class="method">POST</span> <code>/api/riders/{id}/location</code></td><td>High-frequency Redis GEO location updates with 60s offline detection</td></tr>
          <tr><td><span class="method">GET</span> <code>/api/riders/{id}/offers</code></td><td>Active delivery offers with 30-second acceptance deadlines</td></tr>
          <tr><td><span class="method">POST</span> <code>/api/riders/{id}/offers/{offerId}/accept</code></td><td>Row-locked atomic rider assignment and capacity reservation</td></tr>
          <tr><td><span class="method">GET</span> <code>/api/orders/{id}/track</code></td><td>Server-Sent Events (SSE) stream with live rider coordinates and ETA</td></tr>
          <tr><td><span class="method">POST</span> <code>/api/support/ask</code></td><td>Tool-grounded order support and operational delay classification</td></tr>
          <tr><td><span class="method">GET</span> <code>/api/dispatch/surge</code></td><td>Real-time demand ratio and surge multiplier telemetry</td></tr>
        </tbody>
      </table>
    </section>
  </div>

  <script>
    async function loadStatus() {
      try {
        const res = await fetch('/health');
        const data = await res.json();
        const apiEl = document.getElementById('api-status');
        apiEl.textContent = data.status === 'ok' ? 'Operational' : 'Degraded';
        apiEl.className = 'pill ' + (data.status === 'ok' ? 'pill-ok' : 'pill-warn');
        document.getElementById('db-status').textContent = data.database === 'up' ? 'Connected' : 'Unavailable';
        document.getElementById('redis-status').textContent = data.redis === 'up' ? 'Connected' : 'Unavailable';
      } catch (e) {
        document.getElementById('api-status').textContent = 'Unavailable';
      }

      try {
        const sRes = await fetch('/api/dispatch/surge');
        const sData = await sRes.json();
        document.getElementById('surge-status').textContent = `${sData.surge_multiplier}x (${sData.surge_level})`;
      } catch (e) {
        document.getElementById('surge-status').textContent = 'Unavailable';
      }
    }
    loadStatus();
  </script>
</body>
</html>
"""


@router.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
def service_home() -> str:
    """Render a clean service status and API overview page at the root URL."""
    return _HOME_HTML
