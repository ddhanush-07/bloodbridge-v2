/* ==========================================================================
   BloodBridge — Frontend Application Logic (Connected to Flask REST APIs)
   ========================================================================== */

(function () {
  "use strict";

  const BB = {};
  const CFG = window.BLOODBRIDGE_CONFIG || {};
  const IS_ADMIN = Boolean(CFG.isAdmin);
  const CSRF_TOKEN = CFG.csrfToken || "";
  const BLOOD_GROUPS = CFG.bloodGroups || [
    "A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"
  ];

  // ── Utilities ───────────────────────────────────────────────────────────
  function escapeHtml(value) {
    if (value === null || value === undefined) return "";
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatDateTime(iso) {
    if (!iso) return "—";
    try {
      const d = new Date(iso);
      return d.toLocaleString(undefined, {
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit"
      });
    } catch {
      return iso;
    }
  }

  function toast(message, type = "info") {
    const container = document.getElementById("toast-container");
    if (!container) return;
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.innerHTML = `<span>${escapeHtml(message)}</span><button type="button" style="background:none;border:none;color:#cbd5e1;cursor:pointer;font-size:1rem;padding:0;" aria-label="Close">×</button>`;
    el.querySelector("button").addEventListener("click", () => el.remove());
    container.appendChild(el);
    setTimeout(() => el.remove(), 4800);
  }

  async function apiFetch(url, options = {}) {
    const method = (options.method || "GET").toUpperCase();
    const extraHeaders = {};
    if (["POST", "PUT", "PATCH", "DELETE"].includes(method) && CSRF_TOKEN) {
      extraHeaders["X-CSRF-Token"] = CSRF_TOKEN;
    }
    const cfg = {
      headers: { "Content-Type": "application/json", ...extraHeaders, ...(options.headers || {}) },
      ...options
    };
    const resp = await fetch(url, cfg);
    let data = {};
    try {
      data = await resp.json();
    } catch {
      data = { ok: false, error: `Invalid server response (HTTP ${resp.status})` };
    }
    if (!resp.ok || data.ok === false) {
      throw new Error(data.error || `Request failed with HTTP ${resp.status}`);
    }
    return data;
  }

  function openModal(id) {
    const el = document.getElementById(id);
    if (el) {
      el.classList.add("open");
      el.setAttribute("aria-hidden", "false");
    }
  }

  function closeModal(id) {
    const el = document.getElementById(id);
    if (el) {
      el.classList.remove("open");
      el.setAttribute("aria-hidden", "true");
    }
  }

  function badgeClass(val) {
    const v = String(val || "").toLowerCase();
    return `badge badge-${v}`;
  }

  function notifItemHtml(n) {
    const isLive = n.channel === "SNS_LIVE";
    return `
      <div class="notif-item">
        <div class="notif-head">
          <span class="notif-subject">${escapeHtml(n.subject)}</span>
          <span class="badge ${isLive ? "badge-aws" : "badge-sim"}">${escapeHtml(n.status)} · ${escapeHtml(n.event_type)}</span>
        </div>
        <p class="notif-msg">${escapeHtml(n.message)}</p>
        <div class="notif-meta">
          <span>ID: <code class="mono">${escapeHtml(n.notification_id)}</code></span>
          ${n.blood_group ? `<span>Group: <strong>${escapeHtml(n.blood_group)}</strong></span>` : ""}
          ${n.city ? `<span>City: <strong>${escapeHtml(n.city)}</strong></span>` : ""}
          <span>Recipients: <strong>${escapeHtml(n.recipients_count ?? 0)}</strong></span>
          <span>${escapeHtml(formatDateTime(n.created_at))}</span>
        </div>
      </div>
    `;
  }

  // Global navbar & modal close listeners
  document.addEventListener("DOMContentLoaded", () => {
    const toggle = document.getElementById("navToggle");
    const links = document.getElementById("navLinks");
    if (toggle && links) {
      toggle.addEventListener("click", () => links.classList.toggle("open"));
    }

    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.getAttribute("data-close-modal")));
    });

    document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
      backdrop.addEventListener("click", (e) => {
        if (e.target === backdrop) closeModal(backdrop.id);
      });
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        document.querySelectorAll(".modal-backdrop.open").forEach((m) => closeModal(m.id));
      }
    });
  });

  // ── 1. Dashboard Page ───────────────────────────────────────────────────
  BB.initDashboard = async function () {
    const heroForm = document.getElementById("heroSearchForm");
    if (heroForm) {
      heroForm.addEventListener("submit", (e) => {
        e.preventDefault();
        const bg = document.getElementById("heroBloodGroup").value;
        const city = document.getElementById("heroCity").value.trim();
        const params = new URLSearchParams({ blood_group: bg, include_compatible: "true", available: "Available" });
        if (city) params.set("city", city);
        window.location.href = `/donors?${params.toString()}`;
      });
    }

    async function loadDashboardData() {
      try {
        const data = await apiFetch("/api/dashboard");
        const k = data.kpis;
        document.getElementById("kpiAvailableDonors").textContent = k.available_donors;
        document.getElementById("kpiTotalDonorsSub").textContent = `${k.total_donors} total registered donors`;
        document.getElementById("kpiActiveRequests").textContent = k.active_requests;
        document.getElementById("kpiCriticalSub").textContent = `${k.critical_alerts} critical emergency alert(s)`;
        document.getElementById("kpiUnitsSaved").textContent = k.units_saved;
        document.getElementById("kpiFulfilledSub").textContent = `${k.fulfilled_requests} request(s) fulfilled`;
        document.getElementById("kpiNotifsSent").textContent = k.notifications_sent;
        document.getElementById("kpiHospitalsSub").textContent = `${k.partner_hospitals} partner hospitals linked`;

        // Blood matrix
        const matrix = document.getElementById("bloodMatrix");
        matrix.innerHTML = data.blood_summary.map((item) => `
          <a class="blood-tile ${escapeHtml(item.stock_level)}" href="/donors?blood_group=${encodeURIComponent(item.blood_group)}&include_compatible=true&available=Available">
            <div class="blood-tile-badge">${escapeHtml(item.blood_group)}</div>
            <div class="count">${escapeHtml(item.donors_available)}</div>
            <div class="meta">donors ready</div>
            <div class="meta" style="margin-top:0.25rem;">${escapeHtml(item.stock_units)} bank units</div>
            ${item.open_requests ? `<div class="badge badge-critical" style="margin-top:0.35rem;">${escapeHtml(item.open_requests)} open req</div>` : ""}
          </a>
        `).join("");

        // Recent requests
        const tbody = document.getElementById("recentRequestsBody");
        if (!data.recent_requests.length) {
          tbody.innerHTML = `<tr><td colspan="6" class="empty-state">No blood requests yet.</td></tr>`;
        } else {
          tbody.innerHTML = data.recent_requests.map((r) => `
            <tr>
              <td><a href="/requests/${encodeURIComponent(r.request_id)}" style="color:var(--bb-primary);font-weight:700;">${escapeHtml(r.request_id)}</a></td>
              <td><span class="blood-pill">${escapeHtml(r.blood_group)}</span></td>
              <td><strong>${escapeHtml(r.hospital_name)}</strong><div class="entity-sub">${escapeHtml(r.city)} · ${escapeHtml(r.units_needed)} unit(s)</div></td>
              <td><span class="${badgeClass(r.urgency)}">${escapeHtml(r.urgency)}</span></td>
              <td><span class="${badgeClass(r.status)}">${escapeHtml(r.status)}</span></td>
              <td><a class="btn btn-outline btn-sm" href="/requests/${encodeURIComponent(r.request_id)}">Track →</a></td>
            </tr>
          `).join("");
        }

        // Recent notifications
        const notifEl = document.getElementById("recentNotificationsBody");
        if (!data.recent_notifications.length) {
          notifEl.innerHTML = `<div class="empty-state">No SNS notifications recorded yet.</div>`;
        } else {
          notifEl.innerHTML = data.recent_notifications.map(notifItemHtml).join("");
        }

        // Compatibility table
        const compatBody = document.querySelector("#compatibilityTable tbody");
        if (compatBody && data.compatibility) {
          compatBody.innerHTML = BLOOD_GROUPS.map((rec) => {
            const allowed = data.compatibility[rec] || [];
            const cols = BLOOD_GROUPS.map((donor) =>
              allowed.includes(donor)
                ? `<td class="compat-yes" title="${escapeHtml(donor)} can donate to ${escapeHtml(rec)}">✓</td>`
                : `<td class="compat-no">·</td>`
            ).join("");
            return `<tr><th style="text-align:left;">${escapeHtml(rec)}</th>${cols}</tr>`;
          }).join("");
        }

        const badge = document.getElementById("liveRefreshBadge");
        if (badge) {
          const t = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
          badge.textContent = `● Live Sync · ${t}`;
        }
      } catch (err) {
        toast(`Failed to load dashboard: ${err.message}`, "error");
      }
    }

    const refreshBtn = document.getElementById("manualRefreshBtn");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", async () => {
        refreshBtn.disabled = true;
        await loadDashboardData();
        refreshBtn.disabled = false;
      });
    }

    await loadDashboardData();
    // Silent async auto-refresh every 30s (does not reload page or reset scroll)
    setInterval(() => {
      if (!document.hidden) loadDashboardData();
    }, 30000);
  };

  // ── 2. Donors Page ──────────────────────────────────────────────────────
  BB.initDonorsPage = function () {
    const grid = document.getElementById("donorsGrid");
    const countEl = document.getElementById("donorResultCount");
    const compatNote = document.getElementById("donorCompatNote");
    const filterForm = document.getElementById("donorFilterForm");
    const donorForm = document.getElementById("donorForm");

    let currentDonors = [];

    // Apply URL query parameters on load
    const urlParams = new URLSearchParams(window.location.search);
    if (urlParams.get("blood_group")) document.getElementById("donorFilterGroup").value = urlParams.get("blood_group");
    if (urlParams.get("city")) document.getElementById("donorFilterCity").value = urlParams.get("city");
    if (urlParams.get("available")) document.getElementById("donorFilterAvail").value = urlParams.get("available");
    if (urlParams.get("include_compatible") === "false") document.getElementById("donorIncludeCompat").checked = false;

    async function loadDonors() {
      const bg = document.getElementById("donorFilterGroup").value;
      const city = document.getElementById("donorFilterCity").value.trim();
      const avail = document.getElementById("donorFilterAvail").value;
      const search = document.getElementById("donorFilterSearch").value.trim();
      const compat = document.getElementById("donorIncludeCompat").checked;

      const qs = new URLSearchParams();
      if (bg) qs.set("blood_group", bg);
      if (city) qs.set("city", city);
      if (avail) qs.set("available", avail);
      if (search) qs.set("search", search);
      if (bg) qs.set("include_compatible", compat ? "true" : "false");

      grid.innerHTML = `<div class="empty-state" style="grid-column:1/-1;">Searching donors...</div>`;
      try {
        const data = await apiFetch(`/api/donors?${qs.toString()}`);
        currentDonors = data.donors || [];
        countEl.textContent = `${data.count} donor(s) found`;
        compatNote.textContent = bg && compat ? `Showing exact & RBC-compatible donors for ${bg}` : "";

        if (!currentDonors.length) {
          grid.innerHTML = `<div class="empty-state" style="grid-column:1/-1;">No donors match your filters. Try enabling "Include compatible donors" or broadening the city filter.</div>`;
          return;
        }

        grid.innerHTML = currentDonors.map((d) => {
          const matchBadge = d.match_type
            ? `<span class="badge ${d.match_type === "Exact" ? "badge-exact" : "badge-compatible"}">${escapeHtml(d.match_type)} Match</span>`
            : "";
          const sameCityBadge = d.same_city
            ? `<span class="badge badge-fulfilled">Same City</span>`
            : "";
          const lastText = d.last_donation_date
            ? `${escapeHtml(d.last_donation_date)} (${escapeHtml(d.days_since_donation)}d ago)`
            : "No prior donation logged";

          return `
            <article class="entity-card">
              <div class="entity-top">
                <div>
                  <h3 class="entity-title">${escapeHtml(d.full_name)}</h3>
                  <div class="entity-sub">${escapeHtml(d.donor_id)} · ${escapeHtml(d.city)}${d.state ? ", " + escapeHtml(d.state) : ""}</div>
                </div>
                <span class="blood-pill">${escapeHtml(d.blood_group)}</span>
              </div>
              <div style="display:flex;flex-wrap:wrap;gap:0.35rem;">
                <span class="${badgeClass(d.availability)}">${escapeHtml(d.availability)}</span>
                ${matchBadge}
                ${sameCityBadge}
                ${d.sns_subscribed ? `<span class="badge badge-aws">SNS Subscribed</span>` : ""}
              </div>
              <div class="entity-meta">
                <span>📞 ${escapeHtml(d.phone)}</span>
                ${d.email ? `<span>✉ ${escapeHtml(d.email)}</span>` : ""}
                <span>Age: <strong>${escapeHtml(d.age)}</strong> · ${escapeHtml(d.weight_kg)} kg</span>
                <span>Donations: <strong>${escapeHtml(d.donations_count || 0)}</strong></span>
                <span>Last: ${lastText}</span>
              </div>
              <div class="entity-actions">
                ${IS_ADMIN ? `
                <button class="btn btn-outline btn-sm" type="button" data-toggle-avail="${escapeHtml(d.donor_id)}" data-current-avail="${escapeHtml(d.availability)}">
                  ${d.availability === "Available" ? "Set Unavailable" : "Mark Available"}
                </button>
                <button class="btn btn-info-soft btn-sm" type="button" data-edit-donor="${escapeHtml(d.donor_id)}">Edit</button>
                <button class="btn btn-danger-soft btn-sm" type="button" data-del-donor="${escapeHtml(d.donor_id)}">Delete</button>
                ` : `<span class="entity-sub">Admin login required to modify donor records.</span>`}
              </div>
            </article>
          `;
        }).join("");
      } catch (err) {
        grid.innerHTML = `<div class="empty-state" style="grid-column:1/-1;color:var(--bb-primary);">Error: ${escapeHtml(err.message)}</div>`;
        toast(err.message, "error");
      }
    }

    function openNewDonorModal() {
      donorForm.reset();
      document.getElementById("donorIdField").value = "";
      document.getElementById("donorModalTitle").textContent = "Register Blood Donor";
      document.getElementById("donorSnsSub").checked = true;
      openModal("donorModal");
    }

    function openEditDonorModal(donorId) {
      const d = currentDonors.find((x) => x.donor_id === donorId);
      if (!d) return;
      document.getElementById("donorIdField").value = d.donor_id;
      document.getElementById("donorModalTitle").textContent = `Edit Donor — ${d.donor_id}`;
      document.getElementById("donorName").value = d.full_name || "";
      document.getElementById("donorBloodGroup").value = d.blood_group || "O+";
      document.getElementById("donorCity").value = d.city || "";
      document.getElementById("donorState").value = d.state || "";
      document.getElementById("donorPhone").value = d.phone || "";
      document.getElementById("donorEmail").value = d.email || "";
      document.getElementById("donorAge").value = d.age || 28;
      document.getElementById("donorWeight").value = d.weight_kg || 65;
      document.getElementById("donorAvailability").value = d.availability || "Available";
      document.getElementById("donorLastDate").value = d.last_donation_date || "";
      document.getElementById("donorSnsSub").checked = Boolean(d.sns_subscribed);
      openModal("donorModal");
    }

    document.getElementById("openDonorModalBtn").addEventListener("click", openNewDonorModal);
    filterForm.addEventListener("submit", (e) => { e.preventDefault(); loadDonors(); });
    document.getElementById("donorResetBtn").addEventListener("click", () => {
      filterForm.reset();
      document.getElementById("donorIncludeCompat").checked = true;
      loadDonors();
    });

    donorForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const donorId = document.getElementById("donorIdField").value;
      const payload = {
        full_name: document.getElementById("donorName").value.trim(),
        blood_group: document.getElementById("donorBloodGroup").value,
        city: document.getElementById("donorCity").value.trim(),
        state: document.getElementById("donorState").value.trim(),
        phone: document.getElementById("donorPhone").value.trim(),
        email: document.getElementById("donorEmail").value.trim(),
        age: Number(document.getElementById("donorAge").value),
        weight_kg: Number(document.getElementById("donorWeight").value),
        availability: document.getElementById("donorAvailability").value,
        last_donation_date: document.getElementById("donorLastDate").value,
        sns_subscribed: document.getElementById("donorSnsSub").checked
      };

      const btn = document.getElementById("donorSubmitBtn");
      btn.disabled = true;
      try {
        if (donorId) {
          await apiFetch(`/api/donors/${encodeURIComponent(donorId)}`, { method: "PUT", body: JSON.stringify(payload) });
          toast("Donor profile updated.", "success");
        } else {
          await apiFetch("/api/donors", { method: "POST", body: JSON.stringify(payload) });
          toast("Donor registered successfully! SNS welcome alert dispatched.", "success");
        }
        closeModal("donorModal");
        await loadDonors();
      } catch (err) {
        toast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });

    grid.addEventListener("click", async (e) => {
      const toggleBtn = e.target.closest("[data-toggle-avail]");
      if (toggleBtn) {
        const id = toggleBtn.getAttribute("data-toggle-avail");
        const cur = toggleBtn.getAttribute("data-current-avail");
        const next = cur === "Available" ? "Unavailable" : "Available";
        try {
          await apiFetch(`/api/donors/${encodeURIComponent(id)}/availability`, {
            method: "PATCH",
            body: JSON.stringify({ availability: next })
          });
          toast(`Donor ${id} marked ${next}.`, "success");
          await loadDonors();
        } catch (err) {
          toast(err.message, "error");
        }
        return;
      }

      const editBtn = e.target.closest("[data-edit-donor]");
      if (editBtn) {
        openEditDonorModal(editBtn.getAttribute("data-edit-donor"));
        return;
      }

      const delBtn = e.target.closest("[data-del-donor]");
      if (delBtn) {
        const id = delBtn.getAttribute("data-del-donor");
        if (!window.confirm(`Remove donor ${id} from the registry?`)) return;
        try {
          await apiFetch(`/api/donors/${encodeURIComponent(id)}`, { method: "DELETE" });
          toast(`Donor ${id} removed.`, "success");
          await loadDonors();
        } catch (err) {
          toast(err.message, "error");
        }
      }
    });

    if (urlParams.get("register") === "1") openNewDonorModal();
    loadDonors();
  };

  // ── 3. Blood Requests Page ──────────────────────────────────────────────
  BB.initRequestsPage = async function () {
    const tbody = document.getElementById("requestsTableBody");
    const countEl = document.getElementById("requestResultCount");
    const filterForm = document.getElementById("requestFilterForm");
    const reqForm = document.getElementById("requestForm");
    const hospSelect = document.getElementById("reqHospitalSelect");

    let hospitals = [];
    let currentRequests = [];

    async function loadHospitalsDropdown() {
      try {
        const data = await apiFetch("/api/hospitals");
        hospitals = data.hospitals || [];
        hospSelect.innerHTML = `<option value="">— Custom / Other Hospital —</option>` +
          hospitals.map((h) => `<option value="${escapeHtml(h.hospital_id)}">${escapeHtml(h.name)} (${escapeHtml(h.city)})</option>`).join("");
      } catch {
        // Non-blocking
      }
    }

    hospSelect.addEventListener("change", () => {
      const h = hospitals.find((x) => x.hospital_id === hospSelect.value);
      if (h) {
        document.getElementById("reqHospitalName").value = h.name;
        document.getElementById("reqCity").value = h.city;
        document.getElementById("reqContactPhone").value = h.phone;
      }
    });

    async function loadRequests() {
      const qs = new URLSearchParams();
      const status = document.getElementById("reqFilterStatus").value;
      const urgency = document.getElementById("reqFilterUrgency").value;
      const bg = document.getElementById("reqFilterGroup").value;
      const city = document.getElementById("reqFilterCity").value.trim();
      const search = document.getElementById("reqFilterSearch").value.trim();
      if (status) qs.set("status", status);
      if (urgency) qs.set("urgency", urgency);
      if (bg) qs.set("blood_group", bg);
      if (city) qs.set("city", city);
      if (search) qs.set("search", search);

      tbody.innerHTML = `<tr><td colspan="8" class="empty-state">Loading blood requests...</td></tr>`;
      try {
        const data = await apiFetch(`/api/requests?${qs.toString()}`);
        currentRequests = data.requests || [];
        countEl.textContent = `${data.count} blood request(s)`;
        if (!currentRequests.length) {
          tbody.innerHTML = `<tr><td colspan="8" class="empty-state">No blood requests match the selected filters.</td></tr>`;
          return;
        }

        tbody.innerHTML = currentRequests.map((r) => {
          const matchCount = (r.matched_donor_ids || []).length;
          const bank = r.best_bank_match;
          const bankLine = bank
            ? `<div class="entity-sub" style="margin-top:0.15rem;">🏦 ${escapeHtml(bank.name)} (${escapeHtml(bank.units_available)}u${bank.same_city ? ", Local" : ""})</div>`
            : "";
          const donorInfo = r.accepted_donor_name
            ? `<strong style="color:var(--bb-info);">${escapeHtml(r.accepted_donor_name)}</strong><div class="entity-sub">Accepted</div>${bankLine}`
            : `<span>${matchCount} matched donor(s)</span>${bankLine}`;

          const canAct = r.status !== "Fulfilled" && r.status !== "Cancelled";
          return `
            <tr>
              <td>
                <a href="/requests/${encodeURIComponent(r.request_id)}" style="color:var(--bb-primary);font-weight:700;">${escapeHtml(r.request_id)}</a>
                <div class="entity-sub">${escapeHtml(r.patient_ref)}</div>
              </td>
              <td><span class="blood-pill">${escapeHtml(r.blood_group)}</span><div class="entity-sub">${escapeHtml(r.units_needed)} unit(s)</div></td>
              <td><strong>${escapeHtml(r.hospital_name)}</strong><div class="entity-sub">${escapeHtml(r.city)} · ${escapeHtml(r.requested_by)}</div></td>
              <td><span class="${badgeClass(r.urgency)}">${escapeHtml(r.urgency)}</span></td>
              <td><span class="${badgeClass(r.status)}">${escapeHtml(r.status)}</span></td>
              <td>${donorInfo}</td>
              <td>${escapeHtml(r.required_by || "—")}</td>
              <td>
                <div style="display:flex;flex-wrap:wrap;gap:0.35rem;">
                  <a class="btn btn-dark btn-sm" href="/requests/${encodeURIComponent(r.request_id)}">Track</a>
                  ${IS_ADMIN && canAct ? `<button class="btn btn-info-soft btn-sm" type="button" data-match-req="${escapeHtml(r.request_id)}">Match</button>` : ""}
                  ${IS_ADMIN && r.status === "Accepted" ? `<button class="btn btn-success btn-sm" type="button" data-fulfill-req="${escapeHtml(r.request_id)}">Fulfill</button>` : ""}
                  ${IS_ADMIN ? `<button class="btn btn-danger-soft btn-sm" type="button" data-del-req="${escapeHtml(r.request_id)}">Delete</button>` : ""}
                </div>
              </td>
            </tr>
          `;
        }).join("");
      } catch (err) {
        tbody.innerHTML = `<tr><td colspan="8" class="empty-state" style="color:var(--bb-primary);">${escapeHtml(err.message)}</td></tr>`;
        toast(err.message, "error");
      }
    }

    function openNewRequestModal(prefillHospitalId) {
      reqForm.reset();
      document.getElementById("reqIdField").value = "";
      document.getElementById("reqModalTitle").textContent = "Create Emergency Blood Request";
      document.getElementById("reqRequiredBy").value = new Date().toISOString().slice(0, 10);
      if (prefillHospitalId) {
        hospSelect.value = prefillHospitalId;
        hospSelect.dispatchEvent(new Event("change"));
      }
      openModal("requestModal");
    }

    document.getElementById("openRequestModalBtn").addEventListener("click", () => openNewRequestModal());
    filterForm.addEventListener("submit", (e) => { e.preventDefault(); loadRequests(); });
    document.getElementById("reqResetBtn").addEventListener("click", () => { filterForm.reset(); loadRequests(); });

    reqForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = {
        hospital_id: hospSelect.value,
        hospital_name: document.getElementById("reqHospitalName").value.trim(),
        patient_ref: document.getElementById("reqPatientRef").value.trim(),
        blood_group: document.getElementById("reqBloodGroup").value,
        units_needed: Number(document.getElementById("reqUnits").value),
        city: document.getElementById("reqCity").value.trim(),
        urgency: document.getElementById("reqUrgency").value,
        requested_by: document.getElementById("reqRequestedBy").value.trim(),
        contact_phone: document.getElementById("reqContactPhone").value.trim(),
        required_by: document.getElementById("reqRequiredBy").value,
        notes: document.getElementById("reqNotes").value.trim()
      };
      const btn = document.getElementById("reqSubmitBtn");
      btn.disabled = true;
      try {
        const res = await apiFetch("/api/requests", { method: "POST", body: JSON.stringify(payload) });
        const matched = (res.matched_donors || []).length;
        toast(`Request ${res.request.request_id} created! Matched ${matched} donor(s) and dispatched SNS alerts.`, "success");
        closeModal("requestModal");
        await loadRequests();
      } catch (err) {
        toast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });

    tbody.addEventListener("click", async (e) => {
      const matchBtn = e.target.closest("[data-match-req]");
      if (matchBtn) {
        const id = matchBtn.getAttribute("data-match-req");
        try {
          const res = await apiFetch(`/api/requests/${encodeURIComponent(id)}/match`, { method: "POST" });
          toast(`Matched ${res.matched_donors.length} compatible available donor(s) for ${id}.`, "success");
          await loadRequests();
        } catch (err) {
          toast(err.message, "error");
        }
        return;
      }

      const fulfillBtn = e.target.closest("[data-fulfill-req]");
      if (fulfillBtn) {
        const id = fulfillBtn.getAttribute("data-fulfill-req");
        if (!window.confirm(`Mark request ${id} as Fulfilled? This will record the donation and place the accepted donor on cooldown.`)) return;
        try {
          await apiFetch(`/api/requests/${encodeURIComponent(id)}/status`, {
            method: "PATCH",
            body: JSON.stringify({ status: "Fulfilled" })
          });
          toast(`Request ${id} marked Fulfilled! SNS confirmation sent.`, "success");
          await loadRequests();
        } catch (err) {
          toast(err.message, "error");
        }
        return;
      }

      const delBtn = e.target.closest("[data-del-req]");
      if (delBtn) {
        const id = delBtn.getAttribute("data-del-req");
        if (!window.confirm(`Delete blood request ${id}?`)) return;
        try {
          await apiFetch(`/api/requests/${encodeURIComponent(id)}`, { method: "DELETE" });
          toast(`Request ${id} deleted.`, "success");
          await loadRequests();
        } catch (err) {
          toast(err.message, "error");
        }
      }
    });

    await loadHospitalsDropdown();
    await loadRequests();

    const params = new URLSearchParams(window.location.search);
    if (params.get("new") === "1") openNewRequestModal(params.get("hospital_id") || "");
  };

  // ── 4. Request Detail & Tracking Page ───────────────────────────────────
  BB.initRequestDetailPage = function (requestId) {
    const stepOrder = ["Open", "Matched", "Accepted", "Fulfilled"];

    async function loadDetail() {
      try {
        const data = await apiFetch(`/api/requests/${encodeURIComponent(requestId)}`);
        const r = data.request;

        document.getElementById("detailTitle").textContent = `${r.request_id} — ${r.blood_group} Needed (${r.units_needed} Unit${r.units_needed > 1 ? "s" : ""})`;
        document.getElementById("detailSubtitle").textContent = `${r.hospital_name} · ${r.city} · Requested by ${r.requested_by}`;
        document.getElementById("detailUpdated").textContent = `Last updated: ${formatDateTime(r.updated_at)}`;
        document.getElementById("compatGroupsText").textContent = (data.compatible_groups || []).join(", ");

        document.getElementById("detailBadges").innerHTML = `
          <span class="blood-pill">${escapeHtml(r.blood_group)}</span>
          <span class="${badgeClass(r.urgency)}">${escapeHtml(r.urgency)} Urgency</span>
          <span class="${badgeClass(r.status)}">Status: ${escapeHtml(r.status)}</span>
        `;

        // Actions
        const actionsEl = document.getElementById("detailActions");
        const btns = [];
        if (IS_ADMIN && r.status !== "Fulfilled" && r.status !== "Cancelled") {
          btns.push(`<button class="btn btn-info-soft btn-sm" id="btnReMatch" type="button">↻ Re-Match Donors</button>`);
          if (r.status === "Accepted" || r.status === "Matched") {
            btns.push(`<button class="btn btn-success btn-sm" id="btnMarkFulfilled" type="button">✓ Mark Fulfilled</button>`);
          }
          btns.push(`<button class="btn btn-danger-soft btn-sm" id="btnCancelReq" type="button">Cancel Request</button>`);
        }
        actionsEl.innerHTML = btns.join("");

        const reMatch = document.getElementById("btnReMatch");
        if (reMatch) reMatch.addEventListener("click", async () => {
          try {
            const res = await apiFetch(`/api/requests/${encodeURIComponent(requestId)}/match`, { method: "POST" });
            toast(`Matched ${res.matched_donors.length} compatible donor(s).`, "success");
            loadDetail();
          } catch (err) { toast(err.message, "error"); }
        });

        const fulfill = document.getElementById("btnMarkFulfilled");
        if (fulfill) fulfill.addEventListener("click", async () => {
          if (!window.confirm(`Mark request ${requestId} as Fulfilled? This will update the donor's donation history and cooldown status.`)) return;
          try {
            await apiFetch(`/api/requests/${encodeURIComponent(requestId)}/status`, {
              method: "PATCH",
              body: JSON.stringify({ status: "Fulfilled" })
            });
            toast("Request fulfilled and donor history updated!", "success");
            loadDetail();
          } catch (err) { toast(err.message, "error"); }
        });

        const cancel = document.getElementById("btnCancelReq");
        if (cancel) cancel.addEventListener("click", async () => {
          if (!window.confirm("Cancel this blood request?")) return;
          try {
            await apiFetch(`/api/requests/${encodeURIComponent(requestId)}/status`, {
              method: "PATCH",
              body: JSON.stringify({ status: "Cancelled", note: "Cancelled by hospital coordinator." })
            });
            toast("Request cancelled; SNS notice sent.", "warning");
            loadDetail();
          } catch (err) { toast(err.message, "error"); }
        });

        // Stepper
        const curIdx = stepOrder.indexOf(r.status);
        document.querySelectorAll("#statusStepper .step-item").forEach((el) => {
          el.classList.remove("done", "current");
          const sIdx = stepOrder.indexOf(el.getAttribute("data-step"));
          if (curIdx >= 0 && sIdx < curIdx) el.classList.add("done");
          else if (sIdx === curIdx) el.classList.add("current");
        });

        // Info Grid
        document.getElementById("detailInfoGrid").innerHTML = `
          <div><div class="kpi-label">Patient Reference</div><strong>${escapeHtml(r.patient_ref)}</strong></div>
          <div><div class="kpi-label">Required By</div><strong>${escapeHtml(r.required_by || "Immediate")}</strong></div>
          <div><div class="kpi-label">Coordinator Phone</div><strong>${escapeHtml(r.contact_phone)}</strong></div>
          <div><div class="kpi-label">Accepted Donor</div><strong>${escapeHtml(r.accepted_donor_name || "Awaiting donor acceptance")}</strong></div>
          <div class="form-group full"><div class="kpi-label">Notes</div><div>${escapeHtml(r.notes || "No additional clinical notes.")}</div></div>
        `;

        // Compatible Donors
        const donorsEl = document.getElementById("detailDonorsList");
        if (!data.compatible_donors.length) {
          donorsEl.innerHTML = `<div class="empty-state">No compatible donors registered yet.</div>`;
        } else {
          donorsEl.innerHTML = data.compatible_donors.map((d) => {
            const isAccepted = r.accepted_donor_id === d.donor_id;
            const canAccept = r.status !== "Fulfilled" && r.status !== "Cancelled" && !isAccepted;
            return `
              <div class="notif-item" style="margin-bottom:0.65rem;">
                <div class="notif-head">
                  <div>
                    <span class="blood-pill" style="margin-right:0.45rem;">${escapeHtml(d.blood_group)}</span>
                    <strong>${escapeHtml(d.full_name)}</strong>
                    <span class="entity-sub" style="margin-left:0.35rem;">${escapeHtml(d.city)}</span>
                  </div>
                  <div style="display:flex;gap:0.3rem;flex-wrap:wrap;">
                    <span class="badge ${d.match_type === "Exact" ? "badge-exact" : "badge-compatible"}">${escapeHtml(d.match_type)}</span>
                    <span class="${badgeClass(d.availability)}">${escapeHtml(d.availability)}</span>
                    ${d.same_city ? `<span class="badge badge-fulfilled">Same City</span>` : ""}
                  </div>
                </div>
                <div class="notif-meta" style="margin-top:0.2rem;">
                  <span>📞 ${escapeHtml(d.phone)}</span>
                  <span>Donations: ${escapeHtml(d.donations_count || 0)}</span>
                </div>
                <div style="display:flex;gap:0.45rem;margin-top:0.45rem;flex-wrap:wrap;">
                  ${isAccepted ? `<span class="badge badge-accepted">✓ Assigned / Accepted Donor</span>` : ""}
                  ${IS_ADMIN && canAccept ? `<button class="btn btn-success btn-sm" type="button" data-accept-donor="${escapeHtml(d.donor_id)}">Accept as Donor</button>` : ""}
                  ${IS_ADMIN ? `<button class="btn btn-outline btn-sm" type="button" data-alert-donor="${escapeHtml(d.donor_id)}">🔔 Send Direct Alert</button>` : ""}
                </div>
              </div>
            `;
          }).join("");
        }

        // Matching Blood Banks (same city prioritized)
        const banksEl = document.getElementById("detailBanksList");
        if (banksEl) {
          const banks = data.matching_banks || [];
          banksEl.innerHTML = banks.length
            ? banks.slice(0, 4).map((b) => `
                <div class="notif-item" style="margin-bottom:0.55rem;">
                  <div class="notif-head">
                    <strong>${escapeHtml(b.name)}</strong>
                    <span class="badge ${b.sufficient_stock ? "badge-fulfilled" : "badge-high"}">${escapeHtml(b.units_available)} unit(s) ${escapeHtml(b.blood_group)}</span>
                  </div>
                  <div class="notif-meta">
                    <span>${escapeHtml(b.city)}${b.same_city ? " · Same City" : ""}</span>
                    <span>📞 ${escapeHtml(b.phone)}</span>
                    ${b.emergency_24x7 ? `<span>24×7 ER</span>` : ""}
                  </div>
                </div>
              `).join("")
            : `<div class="empty-state">No partner blood bank currently holds ${escapeHtml(r.blood_group)} stock.</div>`;
        }

        // Timeline
        const timelineEl = document.getElementById("detailTimeline");
        const hist = r.status_history || [];
        timelineEl.innerHTML = hist.length
          ? hist.slice().reverse().map((h) => `
              <li>
                <div><strong>${escapeHtml(h.status)}</strong> — ${escapeHtml(h.note)}</div>
                <div class="time">${escapeHtml(formatDateTime(h.timestamp))}</div>
              </li>
            `).join("")
          : `<li class="empty-state">No timeline entries.</li>`;

        // Notifications
        const notifsEl = document.getElementById("detailNotifsList");
        notifsEl.innerHTML = data.notifications.length
          ? data.notifications.map(notifItemHtml).join("")
          : `<div class="empty-state">No SNS notifications logged for this request yet.</div>`;
      } catch (err) {
        toast(`Error loading request: ${err.message}`, "error");
        document.getElementById("detailSubtitle").textContent = err.message;
      }
    }

    const alertAllBtn = document.getElementById("alertAllDonorsBtn");
    if (alertAllBtn) {
      alertAllBtn.addEventListener("click", async () => {
        try {
          const res = await apiFetch(`/api/requests/${encodeURIComponent(requestId)}/alert`, { method: "POST", body: JSON.stringify({}) });
          toast(`SNS alert broadcast to ${res.notification.recipients_count} compatible donor(s)!`, "success");
          loadDetail();
        } catch (err) { toast(err.message, "error"); }
      });
    }

    document.getElementById("detailDonorsList").addEventListener("click", async (e) => {
      const acceptBtn = e.target.closest("[data-accept-donor]");
      if (acceptBtn) {
        const donorId = acceptBtn.getAttribute("data-accept-donor");
        try {
          await apiFetch(`/api/requests/${encodeURIComponent(requestId)}/status`, {
            method: "PATCH",
            body: JSON.stringify({ status: "Accepted", donor_id: donorId })
          });
          toast("Donor accepted the request! SNS notification sent to hospital.", "success");
          loadDetail();
        } catch (err) { toast(err.message, "error"); }
        return;
      }

      const alertBtn = e.target.closest("[data-alert-donor]");
      if (alertBtn) {
        const donorId = alertBtn.getAttribute("data-alert-donor");
        try {
          await apiFetch(`/api/requests/${encodeURIComponent(requestId)}/alert`, {
            method: "POST",
            body: JSON.stringify({ donor_id: donorId })
          });
          toast(`Direct urgent SNS alert sent to donor ${donorId}.`, "success");
          loadDetail();
        } catch (err) { toast(err.message, "error"); }
      }
    });

    loadDetail();
  };

  // ── 5. Hospitals & Blood Bank Stock Page ────────────────────────────────
  BB.initHospitalsPage = function () {
    const grid = document.getElementById("hospitalsGrid");
    const filterForm = document.getElementById("hospitalFilterForm");
    const hospForm = document.getElementById("hospitalForm");
    let currentHospitals = [];

    async function loadHospitals() {
      const qs = new URLSearchParams();
      const city = document.getElementById("hospFilterCity").value.trim();
      const search = document.getElementById("hospFilterSearch").value.trim();
      if (city) qs.set("city", city);
      if (search) qs.set("search", search);

      grid.innerHTML = `<div class="empty-state" style="grid-column:1/-1;">Loading hospitals...</div>`;
      try {
        const data = await apiFetch(`/api/hospitals?${qs.toString()}`);
        currentHospitals = data.hospitals || [];
        if (!currentHospitals.length) {
          grid.innerHTML = `<div class="empty-state" style="grid-column:1/-1;">No hospitals found.</div>`;
          return;
        }
        grid.innerHTML = currentHospitals.map((h) => {
          const stock = h.blood_stock || {};
          const stockHtml = BLOOD_GROUPS.map((bg) => {
            const qty = Number(stock[bg] ?? 0);
            const lvl = qty <= 2 ? "critical" : qty <= 5 ? "low" : "healthy";
            return `
              <div class="stock-chip ${lvl}">
                <div class="grp">${escapeHtml(bg)}</div>
                <div class="qty">${qty}</div>
                ${IS_ADMIN ? `
                <div class="adj">
                  <button type="button" data-stock-hosp="${escapeHtml(h.hospital_id)}" data-stock-bg="${escapeHtml(bg)}" data-stock-delta="-1" title="Decrease">−</button>
                  <button type="button" data-stock-hosp="${escapeHtml(h.hospital_id)}" data-stock-bg="${escapeHtml(bg)}" data-stock-delta="1" title="Increase">+</button>
                </div>` : ""}
              </div>
            `;
          }).join("");

          return `
            <article class="entity-card">
              <div class="entity-top">
                <div>
                  <h3 class="entity-title">${escapeHtml(h.name)}</h3>
                  <div class="entity-sub">${escapeHtml(h.city)}${h.state ? ", " + escapeHtml(h.state) : ""} · License: ${escapeHtml(h.license_no)}</div>
                </div>
                ${h.emergency_24x7 ? `<span class="badge badge-fulfilled">24×7 ER</span>` : ""}
              </div>
              <div class="entity-meta">
                <span>📞 ${escapeHtml(h.phone)}</span>
                ${h.address ? `<span>📍 ${escapeHtml(h.address)}</span>` : ""}
              </div>
              <div>
                <div style="font-size:0.74rem;font-weight:700;color:var(--bb-muted);text-transform:uppercase;margin-bottom:0.4rem;">Blood Bank Units${IS_ADMIN ? " (Click − / + to adjust)" : ""}</div>
                <div class="stock-grid">${stockHtml}</div>
              </div>
              <div class="entity-actions">
                <a class="btn btn-primary btn-sm" href="/requests?new=1&hospital_id=${encodeURIComponent(h.hospital_id)}">+ Request Blood</a>
                ${IS_ADMIN ? `
                <button class="btn btn-info-soft btn-sm" type="button" data-edit-hosp="${escapeHtml(h.hospital_id)}">Edit</button>
                <button class="btn btn-danger-soft btn-sm" type="button" data-del-hosp="${escapeHtml(h.hospital_id)}">Delete</button>
                ` : ""}
              </div>
            </article>
          `;
        }).join("");
      } catch (err) {
        grid.innerHTML = `<div class="empty-state" style="grid-column:1/-1;color:var(--bb-primary);">${escapeHtml(err.message)}</div>`;
        toast(err.message, "error");
      }
    }

    const openHospBtn = document.getElementById("openHospitalModalBtn");
    if (openHospBtn) {
      openHospBtn.addEventListener("click", () => {
        hospForm.reset();
        document.getElementById("hospIdField").value = "";
        document.getElementById("hospitalModalTitle").textContent = "Add Partner Hospital";
        document.getElementById("hosp24x7").checked = true;
        openModal("hospitalModal");
      });
    }

    filterForm.addEventListener("submit", (e) => { e.preventDefault(); loadHospitals(); });
    document.getElementById("hospResetBtn").addEventListener("click", () => { filterForm.reset(); loadHospitals(); });

    hospForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const id = document.getElementById("hospIdField").value;
      const payload = {
        name: document.getElementById("hospName").value.trim(),
        city: document.getElementById("hospCity").value.trim(),
        state: document.getElementById("hospState").value.trim(),
        address: document.getElementById("hospAddress").value.trim(),
        phone: document.getElementById("hospPhone").value.trim(),
        email: document.getElementById("hospEmail").value.trim(),
        license_no: document.getElementById("hospLicense").value.trim(),
        emergency_24x7: document.getElementById("hosp24x7").checked
      };
      try {
        if (id) {
          await apiFetch(`/api/hospitals/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify(payload) });
          toast("Hospital details updated.", "success");
        } else {
          await apiFetch("/api/hospitals", { method: "POST", body: JSON.stringify(payload) });
          toast("Partner hospital added.", "success");
        }
        closeModal("hospitalModal");
        loadHospitals();
      } catch (err) { toast(err.message, "error"); }
    });

    grid.addEventListener("click", async (e) => {
      const stockBtn = e.target.closest("[data-stock-hosp]");
      if (stockBtn) {
        const hid = stockBtn.getAttribute("data-stock-hosp");
        const bg = stockBtn.getAttribute("data-stock-bg");
        const delta = Number(stockBtn.getAttribute("data-stock-delta"));
        try {
          await apiFetch(`/api/hospitals/${encodeURIComponent(hid)}/stock`, {
            method: "PATCH",
            body: JSON.stringify({ blood_group: bg, delta })
          });
          loadHospitals();
        } catch (err) { toast(err.message, "error"); }
        return;
      }

      const editBtn = e.target.closest("[data-edit-hosp]");
      if (editBtn) {
        const h = currentHospitals.find((x) => x.hospital_id === editBtn.getAttribute("data-edit-hosp"));
        if (!h) return;
        document.getElementById("hospIdField").value = h.hospital_id;
        document.getElementById("hospitalModalTitle").textContent = `Edit Hospital — ${h.hospital_id}`;
        document.getElementById("hospName").value = h.name || "";
        document.getElementById("hospCity").value = h.city || "";
        document.getElementById("hospState").value = h.state || "";
        document.getElementById("hospAddress").value = h.address || "";
        document.getElementById("hospPhone").value = h.phone || "";
        document.getElementById("hospEmail").value = h.email || "";
        document.getElementById("hospLicense").value = h.license_no || "";
        document.getElementById("hosp24x7").checked = Boolean(h.emergency_24x7);
        openModal("hospitalModal");
        return;
      }

      const delBtn = e.target.closest("[data-del-hosp]");
      if (delBtn) {
        const id = delBtn.getAttribute("data-del-hosp");
        if (!window.confirm(`Remove hospital ${id}?`)) return;
        try {
          await apiFetch(`/api/hospitals/${encodeURIComponent(id)}`, { method: "DELETE" });
          toast(`Hospital ${id} deleted.`, "success");
          loadHospitals();
        } catch (err) { toast(err.message, "error"); }
      }
    });

    loadHospitals();
  };

  // ── 6. SNS Notification Center Page ─────────────────────────────────────
  BB.initNotificationsPage = function () {
    const feed = document.getElementById("notificationsFeed");
    const countEl = document.getElementById("notifCount");
    const arnEl = document.getElementById("snsTopicArn");
    const filterEl = document.getElementById("notifFilterType");

    async function loadNotifs() {
      const qs = new URLSearchParams();
      if (filterEl.value) qs.set("event_type", filterEl.value);
      try {
        const data = await apiFetch(`/api/notifications?${qs.toString()}`);
        arnEl.textContent = data.topic_arn || "Not configured";
        countEl.textContent = data.count;
        feed.innerHTML = data.notifications.length
          ? data.notifications.map(notifItemHtml).join("")
          : `<div class="empty-state">No notifications match this filter.</div>`;
      } catch (err) {
        feed.innerHTML = `<div class="empty-state" style="color:var(--bb-primary);">${escapeHtml(err.message)}</div>`;
        toast(err.message, "error");
      }
    }

    filterEl.addEventListener("change", loadNotifs);
    document.getElementById("refreshNotifsBtn").addEventListener("click", loadNotifs);

    const testNotifForm = document.getElementById("testNotifForm");
    if (testNotifForm) {
      testNotifForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const payload = {
          blood_group: document.getElementById("notifBloodGroup").value,
          city: document.getElementById("notifCity").value.trim(),
          subject: document.getElementById("notifSubject").value.trim(),
          message: document.getElementById("notifMessage").value.trim()
        };
        try {
          const res = await apiFetch("/api/notifications/test", { method: "POST", body: JSON.stringify(payload) });
          toast(`SNS alert published (${res.notification.status}) to ${res.matched_recipients} matched donor(s)!`, "success");
          loadNotifs();
        } catch (err) { toast(err.message, "error"); }
      });
    }

    loadNotifs();
  };

  window.BloodBridge = BB;
})();
