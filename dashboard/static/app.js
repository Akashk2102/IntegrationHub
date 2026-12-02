/**
 * IntegrationHub Dashboard Frontend
 * Communicates directly with the FastAPI /api/v1 REST endpoints.
 */
(() => {
  const API_BASE = "/api/v1";
  const TOKEN_KEY = "ih_access_token";
  const REFRESH_KEY = "ih_refresh_token";

  let authMode = "login";
  let cachedIntegrations = [];
  let cachedServices = [];

  // ── Utilities ──────────────────────────────────────────────────────────────

  function escapeHtml(str) {
    if (str === null || str === undefined) return "";
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatDate(iso) {
    if (!iso) return "—";
    try {
      return new Date(iso).toLocaleString();
    } catch {
      return String(iso);
    }
  }

  function statusPill(status) {
    const val = String(status || "").toLowerCase();
    let cls = "pill-neutral";
    if (["active", "success", "processed"].includes(val)) cls = "pill-success";
    else if (["pending", "received", "processing", "in_flight"].includes(val)) cls = "pill-warning";
    else if (["error", "failed", "dead", "disconnected"].includes(val)) cls = "pill-danger";
    return `<span class="pill ${cls}">${escapeHtml(val)}</span>`;
  }

  function showToast(message, type = "success") {
    const el = document.getElementById("global-toast");
    el.textContent = message;
    el.className = `alert ${type === "error" ? "alert-error" : "alert-success"}`;
    el.classList.remove("hidden");
    setTimeout(() => el.classList.add("hidden"), 4500);
  }

  async function apiFetch(path, options = {}, retryOn401 = true) {
    const token = localStorage.getItem(TOKEN_KEY);
    const headers = { ...(options.headers || {}) };
    if (token) headers["Authorization"] = `Bearer ${token}`;
    if (options.body && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }

    const res = await fetch(`${API_BASE}${path}`, { ...options, headers });

    if (res.status === 401 && retryOn401 && localStorage.getItem(REFRESH_KEY)) {
      const refreshed = await tryRefreshToken();
      if (refreshed) {
        return apiFetch(path, options, false);
      }
      signOut();
      throw new Error("Session expired. Please sign in again.");
    }

    if (res.status === 204) return null;

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || `Request failed (${res.status})`);
    }
    return data;
  }

  async function tryRefreshToken() {
    const refreshToken = localStorage.getItem(REFRESH_KEY);
    if (!refreshToken) return false;
    try {
      const res = await fetch(`${API_BASE}/auth/refresh`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: refreshToken }),
      });
      if (!res.ok) return false;
      const tokens = await res.json();
      localStorage.setItem(TOKEN_KEY, tokens.access_token);
      localStorage.setItem(REFRESH_KEY, tokens.refresh_token);
      return true;
    } catch {
      return false;
    }
  }

  // ── Health Probe ───────────────────────────────────────────────────────────

  async function checkHealth() {
    const pill = document.getElementById("health-pill");
    try {
      const res = await fetch("/health/ready");
      const data = await res.json();
      pill.textContent = `API: ${data.status} (DB: ${data.database})`;
      pill.className = `pill ${res.ok ? "pill-success" : "pill-warning"}`;
    } catch {
      pill.textContent = "API: unreachable";
      pill.className = "pill pill-danger";
    }
  }

  // ── Auth State ─────────────────────────────────────────────────────────────

  function signOut() {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(REFRESH_KEY);
    document.getElementById("dashboard-view").classList.add("hidden");
    document.getElementById("auth-view").classList.remove("hidden");
    document.getElementById("logout-btn").classList.add("hidden");
    document.getElementById("refresh-all-btn").classList.add("hidden");
    document.getElementById("user-email-label").classList.add("hidden");
  }

  async function enterDashboard() {
    try {
      const me = await apiFetch("/auth/me");
      document.getElementById("user-email-label").textContent = me.email;
      document.getElementById("user-email-label").classList.remove("hidden");
      document.getElementById("logout-btn").classList.remove("hidden");
      document.getElementById("refresh-all-btn").classList.remove("hidden");
      document.getElementById("auth-view").classList.add("hidden");
      document.getElementById("dashboard-view").classList.remove("hidden");
      await loadAllDashboardData();
    } catch {
      signOut();
    }
  }

  // ── Data Loaders ───────────────────────────────────────────────────────────

  async function loadAllDashboardData() {
    await Promise.all([
      loadServicesCatalog(),
      loadSummaryAndHealth(),
      loadRequestHistory(),
      loadWebhookHistory(),
    ]);
  }

  async function loadServicesCatalog() {
    cachedServices = await apiFetch("/integrations/services");
    const select = document.getElementById("ci-service");
    select.innerHTML = cachedServices
      .map((s) => `<option value="${escapeHtml(s.service_name)}">${escapeHtml(s.display_name)}</option>`)
      .join("");
    syncServiceAuthOptions();
  }

  function syncServiceAuthOptions() {
    const svcName = document.getElementById("ci-service").value;
    const svc = cachedServices.find((s) => s.service_name === svcName);
    const authSelect = document.getElementById("ci-auth-type");
    if (svc && svc.supported_auth_types.length) {
      authSelect.innerHTML = svc.supported_auth_types
        .map((t) => `<option value="${escapeHtml(t)}">${escapeHtml(t.toUpperCase())}</option>`)
        .join("");
    }
    toggleApiKeyField();
  }

  function toggleApiKeyField() {
    const authType = document.getElementById("ci-auth-type").value;
    const apiKeyGroup = document.getElementById("ci-apikey-field");
    if (authType === "oauth2") {
      apiKeyGroup.classList.add("hidden");
    } else {
      apiKeyGroup.classList.remove("hidden");
    }
  }

  async function loadSummaryAndHealth() {
    const [summary, healthItems, stats, integrations] = await Promise.all([
      apiFetch("/monitor/summary"),
      apiFetch("/monitor/integrations"),
      apiFetch("/monitor/requests/stats"),
      apiFetch("/integrations"),
    ]);

    cachedIntegrations = integrations;
    populatePlaygroundIntegrations(integrations);

    // KPIs
    document.getElementById("kpi-integrations").textContent = summary.total_integrations;
    document.getElementById("kpi-integrations-sub").textContent =
      `${summary.active_integrations} active · ${summary.error_integrations} error · ${summary.pending_integrations} pending`;
    document.getElementById("kpi-requests").textContent = summary.total_requests;
    document.getElementById("kpi-success-rate").textContent = `${summary.success_rate_pct}% success rate`;
    document.getElementById("kpi-latency").textContent = `${summary.avg_latency_ms} ms`;
    document.getElementById("kpi-retries").textContent = `${summary.total_retries} retries executed`;
    document.getElementById("kpi-webhooks").textContent = summary.total_webhooks;
    document.getElementById("kpi-webhooks-sub").textContent =
      `${summary.processed_webhooks} processed · ${summary.failed_webhooks} failed`;

    renderIntegrationsTable(healthItems, integrations);
    renderStatusCodeBars(stats.status_code_breakdown, stats.total_requests);
    renderFailuresTable(stats.recent_failures);
  }

  function populatePlaygroundIntegrations(integrations) {
    const sel = document.getElementById("pg-integration");
    if (!integrations.length) {
      sel.innerHTML = `<option value="">No integrations configured</option>`;
      return;
    }
    sel.innerHTML = integrations
      .map(
        (i) =>
          `<option value="${escapeHtml(i.id)}">${escapeHtml(i.display_name || i.service_name)} (${escapeHtml(i.service_name)} · ${escapeHtml(i.status)})</option>`
      )
      .join("");
  }

  function renderIntegrationsTable(healthItems, integrations) {
    const tbody = document.getElementById("integrations-tbody");
    if (!healthItems.length) {
      tbody.innerHTML = `<tr><td colspan="9" style="text-align:center;color:var(--muted)">No integrations connected yet. Click "+ New Integration" to add one.</td></tr>`;
      return;
    }

    const intById = Object.fromEntries(integrations.map((i) => [i.id, i]));
    tbody.innerHTML = healthItems
      .map((item) => {
        const meta = intById[item.id] || {};
        const oauthBtn =
          item.auth_type === "oauth2"
            ? `<button class="btn btn-secondary btn-sm" onclick="window.__ih.startOAuth('${escapeHtml(item.id)}')">OAuth</button>`
            : "";
        return `
          <tr>
            <td><strong>${escapeHtml(item.service_name)}</strong></td>
            <td>${escapeHtml(item.display_name || "—")}</td>
            <td class="mono">${escapeHtml(item.auth_type)}</td>
            <td>${statusPill(item.status)}</td>
            <td>
              ${item.has_credential ? `<span class="pill pill-success">Creds</span>` : `<span class="pill pill-warning">Missing</span>`}
              ${item.has_webhook_secret ? `<span class="pill pill-neutral">HMAC</span>` : ""}
            </td>
            <td>${item.total_requests} req · ${item.total_webhooks} wh</td>
            <td>${item.success_rate_pct}%</td>
            <td>${item.avg_latency_ms} ms</td>
            <td>
              <div class="action-group">
                <button class="btn btn-secondary btn-sm" onclick="window.__ih.testConnection('${escapeHtml(item.id)}')">Test</button>
                ${oauthBtn}
                <button class="btn btn-secondary btn-sm" onclick='window.__ih.inspectConfig(${JSON.stringify(meta)})'>Config</button>
                <button class="btn btn-danger btn-sm" onclick="window.__ih.deleteIntegration('${escapeHtml(item.id)}')">Delete</button>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");
  }

  function renderStatusCodeBars(breakdown, total) {
    const container = document.getElementById("status-code-bars");
    if (!breakdown.length) {
      container.innerHTML = `<p style="color:var(--muted);font-size:13px">No request status codes recorded yet.</p>`;
      return;
    }
    const maxCount = Math.max(...breakdown.map((b) => b.count), 1);
    container.innerHTML = breakdown
      .map((b) => {
        const pct = Math.round((b.count / maxCount) * 100);
        const cls = b.status_code < 400 ? "ok" : b.status_code < 500 ? "warn" : "err";
        return `
          <div class="bar-row">
            <span class="mono">HTTP ${b.status_code}</span>
            <div class="bar-track"><div class="bar-fill ${cls}" style="width:${pct}%"></div></div>
            <span class="mono">${b.count}</span>
          </div>
        `;
      })
      .join("");
  }

  async function loadRequestHistory() {
    const statusFilter = document.getElementById("req-status-filter").value;
    const qs = statusFilter ? `?status=${encodeURIComponent(statusFilter)}` : "";
    const requests = await apiFetch(`/requests${qs}`);
    const tbody = document.getElementById("requests-tbody");

    if (!requests.length) {
      tbody.innerHTML = `<tr><td colspan="9" style="text-align:center;color:var(--muted)">No API requests recorded yet.</td></tr>`;
      return;
    }

    tbody.innerHTML = requests
      .map((r) => {
        const canRetry = r.status === "failed" || r.status === "dead";
        const retryBtn = canRetry
          ? `<button class="btn btn-primary btn-sm" onclick="window.__ih.retryRequest('${escapeHtml(r.id)}')">Retry</button>`
          : "";
        return `
          <tr>
            <td>${escapeHtml(r.service_name || "—")}</td>
            <td class="mono"><strong>${escapeHtml(r.method)}</strong></td>
            <td class="mono">${escapeHtml(r.url)}</td>
            <td class="mono">${r.response_status_code ?? "—"}</td>
            <td>${statusPill(r.status)}</td>
            <td>${r.retry_count}</td>
            <td>${r.duration_ms ?? 0} ms</td>
            <td>${escapeHtml(formatDate(r.created_at))}</td>
            <td>
              <div class="action-group">
                <button class="btn btn-secondary btn-sm" onclick="window.__ih.inspectRequest('${escapeHtml(r.id)}')">Inspect</button>
                ${retryBtn}
              </div>
            </td>
          </tr>
        `;
      })
      .join("");
  }

  function renderFailuresTable(failures) {
    const tbody = document.getElementById("failures-tbody");
    if (!failures.length) {
      tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;color:var(--muted)">No failed requests! All systems healthy.</td></tr>`;
      return;
    }

    tbody.innerHTML = failures
      .map(
        (r) => `
        <tr>
          <td>${escapeHtml(r.service_name || "—")}</td>
          <td class="mono"><strong>${escapeHtml(r.method)}</strong></td>
          <td class="mono">${escapeHtml(r.url)}</td>
          <td class="mono">${r.response_status_code ?? "—"}</td>
          <td>${statusPill(r.status)}</td>
          <td>${r.retry_count}</td>
          <td>${escapeHtml(formatDate(r.created_at))}</td>
          <td>
            <div class="action-group">
              <button class="btn btn-secondary btn-sm" onclick="window.__ih.inspectRequest('${escapeHtml(r.id)}')">Logs</button>
              <button class="btn btn-primary btn-sm" onclick="window.__ih.retryRequest('${escapeHtml(r.id)}')">Retry</button>
            </div>
          </td>
        </tr>
      `
      )
      .join("");
  }

  async function loadWebhookHistory() {
    const events = await apiFetch("/webhooks/events");
    const tbody = document.getElementById("webhooks-tbody");

    if (!events.length) {
      tbody.innerHTML = `<tr><td colspan="7" style="text-align:center;color:var(--muted)">No webhook events received yet.</td></tr>`;
      return;
    }

    tbody.innerHTML = events
      .map(
        (e) => `
        <tr>
          <td><strong>${escapeHtml(e.service_name)}</strong></td>
          <td class="mono">${escapeHtml(e.event_type || "—")}</td>
          <td class="mono">${escapeHtml(e.external_event_id || "—")}</td>
          <td>${e.signature_verified ? `<span class="pill pill-success">HMAC Verified</span>` : `<span class="pill pill-warning">Unsigned</span>`}</td>
          <td>${statusPill(e.status)}</td>
          <td>${escapeHtml(formatDate(e.created_at))}</td>
          <td>
            <button class="btn btn-secondary btn-sm" onclick="window.__ih.inspectWebhook('${escapeHtml(e.id)}')">Payload</button>
          </td>
        </tr>
      `
      )
      .join("");
  }

  // ── Interactive Actions ────────────────────────────────────────────────────

  window.__ih = {
    async testConnection(integrationId) {
      try {
        const res = await apiFetch(`/integrations/${integrationId}/test`, { method: "POST" });
        showToast(res.message, res.success ? "success" : "error");
        await loadSummaryAndHealth();
      } catch (err) {
        showToast(err.message, "error");
      }
    },

    async startOAuth(integrationId) {
      try {
        const res = await apiFetch(`/integrations/${integrationId}/oauth/authorize`);
        openDetailModal(
          "OAuth 2.0 Authorization URL",
          `<p style="margin-bottom:10px">Open the generated consent URL to authorize this integration:</p>
           <pre>${escapeHtml(res.authorization_url)}</pre>
           <a class="btn btn-primary" target="_blank" rel="noopener noreferrer" href="${escapeHtml(res.authorization_url)}">Open Consent Page</a>`
        );
      } catch (err) {
        showToast(err.message, "error");
      }
    },

    inspectConfig(integration) {
      const webhookUrl = `${window.location.origin}/api/v1/webhooks/${integration.service_name}/${integration.id}`;
      openDetailModal(
        `Integration Config — ${integration.display_name || integration.service_name}`,
        `<p><strong>Integration ID:</strong> <span class="mono">${escapeHtml(integration.id)}</span></p>
         <p style="margin-top:8px"><strong>Webhook Receiver URL:</strong></p>
         <pre>${escapeHtml(webhookUrl)}</pre>
         <p><strong>Configuration JSON:</strong></p>
         <pre>${escapeHtml(JSON.stringify(integration.config || {}, null, 2))}</pre>`
      );
    },

    async deleteIntegration(integrationId) {
      if (!confirm("Delete this integration and all associated credentials, request logs, and webhooks?")) {
        return;
      }
      try {
        await apiFetch(`/integrations/${integrationId}`, { method: "DELETE" });
        showToast("Integration deleted.");
        await loadAllDashboardData();
      } catch (err) {
        showToast(err.message, "error");
      }
    },

    async retryRequest(requestId) {
      try {
        const res = await apiFetch(`/requests/${requestId}/retry`, { method: "POST" });
        showToast(
          `Retry finished: ${res.status.toUpperCase()} (HTTP ${res.status_code})`,
          res.status === "success" ? "success" : "error"
        );
        await loadAllDashboardData();
      } catch (err) {
        showToast(err.message, "error");
      }
    },

    async inspectRequest(requestId) {
      try {
        const [detail, retries] = await Promise.all([
          apiFetch(`/requests/${requestId}`),
          apiFetch(`/requests/${requestId}/retries`),
        ]);

        const retryHtml = retries.length
          ? retries
              .map(
                (r) => `
              <div class="timeline-item">
                <strong>Attempt #${r.attempt_number}</strong> · ${statusPill(r.outcome)} · HTTP ${r.response_status_code ?? "N/A"} · ${r.duration_ms ?? 0}ms (backoff ${r.delay_before_ms ?? 0}ms)
                ${r.error_message ? `<div style="color:var(--muted)">${escapeHtml(r.error_message)}</div>` : ""}
              </div>`
              )
              .join("")
          : `<p style="color:var(--muted);margin-bottom:14px">Executed in single attempt (no retries recorded).</p>`;

        openDetailModal(
          `Request ${detail.method} — ${detail.status.toUpperCase()}`,
          `<p><strong>URL:</strong> <span class="mono">${escapeHtml(detail.url)}</span></p>
           <p style="margin:6px 0 12px"><strong>Status Code:</strong> ${detail.response_status_code ?? "—"} · <strong>Latency:</strong> ${detail.duration_ms ?? 0}ms</p>
           <h4>Retry History</h4>
           <div style="margin:8px 0 14px">${retryHtml}</div>
           <h4>Request Headers</h4>
           <pre>${escapeHtml(JSON.stringify(detail.request_headers || {}, null, 2))}</pre>
           <h4>Request Body</h4>
           <pre>${escapeHtml(JSON.stringify(detail.request_body, null, 2))}</pre>
           <h4>Response Body</h4>
           <pre>${escapeHtml(JSON.stringify(detail.response_body, null, 2))}</pre>`
        );
      } catch (err) {
        showToast(err.message, "error");
      }
    },

    async inspectWebhook(eventId) {
      try {
        const detail = await apiFetch(`/webhooks/events/${eventId}`);
        openDetailModal(
          `Webhook Event — ${detail.service_name} (${detail.event_type || "event"})`,
          `<p><strong>External Event ID:</strong> <span class="mono">${escapeHtml(detail.external_event_id || "—")}</span></p>
           <p style="margin:6px 0 12px"><strong>Signature Verified:</strong> ${detail.signature_verified ? "Yes (HMAC valid)" : "No"}</p>
           <h4>Headers</h4>
           <pre>${escapeHtml(JSON.stringify(detail.headers || {}, null, 2))}</pre>
           <h4>Raw Payload</h4>
           <pre>${escapeHtml(JSON.stringify(detail.raw_payload, null, 2))}</pre>`
        );
      } catch (err) {
        showToast(err.message, "error");
      }
    },
  };

  // ── Modals & Event Wiring ──────────────────────────────────────────────────

  function openDetailModal(title, htmlContent) {
    document.getElementById("detail-modal-title").textContent = title;
    document.getElementById("detail-modal-body").innerHTML = htmlContent;
    document.getElementById("detail-modal").classList.remove("hidden");
  }

  function closeModal(id) {
    document.getElementById(id).classList.add("hidden");
  }

  document.addEventListener("DOMContentLoaded", () => {
    checkHealth();

    // Auth tabs
    document.querySelectorAll("[data-auth-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        authMode = btn.dataset.authTab;
        document.querySelectorAll("[data-auth-tab]").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        const isRegister = authMode === "register";
        document.getElementById("full-name-group").classList.toggle("hidden", !isRegister);
        document.getElementById("auth-submit-btn").textContent = isRegister ? "Create Account" : "Sign In";
        document.getElementById("auth-error").classList.add("hidden");
      });
    });

    // Auth submit
    document.getElementById("auth-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const errEl = document.getElementById("auth-error");
      errEl.classList.add("hidden");

      const email = document.getElementById("auth-email").value.trim();
      const password = document.getElementById("auth-password").value;
      const fullName = document.getElementById("auth-full-name").value.trim();

      try {
        if (authMode === "register") {
          await apiFetch("/auth/register", {
            method: "POST",
            body: JSON.stringify({ email, password, full_name: fullName || null }),
          });
        }
        const tokens = await apiFetch("/auth/login", {
          method: "POST",
          body: JSON.stringify({ email, password }),
        });
        localStorage.setItem(TOKEN_KEY, tokens.access_token);
        localStorage.setItem(REFRESH_KEY, tokens.refresh_token);
        await enterDashboard();
      } catch (err) {
        errEl.textContent = err.message;
        errEl.classList.remove("hidden");
      }
    });

    // Section navigation
    document.querySelectorAll("[data-section]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.dataset.section;
        document.querySelectorAll("[data-section]").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        document.querySelectorAll(".tab-section").forEach((sec) => sec.classList.add("hidden"));
        document.getElementById(`section-${target}`).classList.remove("hidden");
      });
    });

    // Modals close
    document.querySelectorAll("[data-close-modal]").forEach((el) => {
      el.addEventListener("click", () => closeModal(el.dataset.closeModal));
    });

    document.getElementById("open-create-integration-btn").addEventListener("click", () => {
      document.getElementById("create-integration-modal").classList.remove("hidden");
    });

    document.getElementById("ci-service").addEventListener("change", syncServiceAuthOptions);
    document.getElementById("ci-auth-type").addEventListener("change", toggleApiKeyField);

    // Create Integration Submit
    document.getElementById("create-integration-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const rawCfg = document.getElementById("ci-config").value.trim();
      let config = {};
      if (rawCfg) {
        try {
          config = JSON.parse(rawCfg);
        } catch {
          showToast("Invalid JSON in configuration field.", "error");
          return;
        }
      }

      const payload = {
        service_name: document.getElementById("ci-service").value,
        display_name: document.getElementById("ci-display-name").value.trim() || null,
        auth_type: document.getElementById("ci-auth-type").value,
        api_key: document.getElementById("ci-api-key").value.trim() || null,
        webhook_secret: document.getElementById("ci-webhook-secret").value.trim() || null,
        config,
      };

      try {
        await apiFetch("/integrations", { method: "POST", body: JSON.stringify(payload) });
        closeModal("create-integration-modal");
        e.target.reset();
        showToast("Integration saved securely.");
        await loadAllDashboardData();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    // Playground Execute Request
    document.getElementById("playground-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const integrationId = document.getElementById("pg-integration").value;
      if (!integrationId) {
        showToast("Please create an integration first.", "error");
        return;
      }

      const rawBody = document.getElementById("pg-body").value.trim();
      let body = null;
      if (rawBody) {
        try {
          body = JSON.parse(rawBody);
        } catch {
          body = rawBody;
        }
      }

      const payload = {
        integration_id: integrationId,
        method: document.getElementById("pg-method").value,
        path: document.getElementById("pg-path").value.trim(),
        idempotency_key: document.getElementById("pg-idempotency").value.trim() || null,
        auto_retry: document.getElementById("pg-auto-retry").checked,
        body,
      };

      try {
        const res = await apiFetch("/requests", { method: "POST", body: JSON.stringify(payload) });
        const box = document.getElementById("pg-result");
        document.getElementById("pg-result-pre").textContent = JSON.stringify(res, null, 2);
        box.classList.remove("hidden");
        await loadAllDashboardData();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("req-status-filter").addEventListener("change", loadRequestHistory);
    document.getElementById("refresh-all-btn").addEventListener("click", loadAllDashboardData);
    document.getElementById("logout-btn").addEventListener("click", signOut);

    if (localStorage.getItem(TOKEN_KEY)) {
      enterDashboard();
    }
  });
})();
