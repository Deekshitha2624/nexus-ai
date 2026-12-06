/* NEXUS AI dashboard — dependency-free. All server/web text goes through esc(). */
(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const view = $("#view");
  const TITLES = { overview: "Overview", leads: "Verified leads", campaigns: "Campaigns", outreach: "Outreach" };
  const state = {
    leads: { q: "", country: "", minScore: 60, verifiedOnly: true, includeLikely: true, contactReady: false },
    timer: null,
    route: null,
  };

  // ---------- helpers ----------
  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }
  function safeHref(url) {
    try {
      const u = new URL(url);
      return u.protocol === "http:" || u.protocol === "https:" ? esc(u.href) : null;
    } catch (_) {
      return null;
    }
  }
  function link(url, text) {
    const href = safeHref(url);
    return href ? `<a href="${href}" target="_blank" rel="noopener noreferrer">${esc(text ?? url)}</a>` : esc(text ?? "");
  }
  function num(n) {
    return Number(n || 0).toLocaleString();
  }
  function toast(message, kind = "ok") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = message;
    $("#toasts").appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }
  async function api(path, options = {}) {
    const init = { method: options.method || "GET", headers: {} };
    if (options.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(options.body);
    }
    const res = await fetch(path, init);
    let data = null;
    try { data = await res.json(); } catch (_) { /* empty body */ }
    if (!res.ok) {
      const detail = data && data.detail ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : res.statusText;
      throw new Error(detail || `Request failed (${res.status})`);
    }
    return data;
  }
  function setView(html) {
    view.innerHTML = html;
    view.classList.remove("view");
    void view.offsetWidth;
    view.classList.add("view");
  }
  function errorBox(err) {
    return `<div class="empty"><div class="big">⚠</div><div>${esc(err.message || err)}</div></div>`;
  }
  function stopTimer() {
    if (state.timer) { clearInterval(state.timer); state.timer = null; }
  }
  function scoreStyle(score) {
    const p = Math.max(0, Math.min(100, Number(score) || 0));
    return `--p:${p}`;
  }
  function classPill(cls) {
    const map = { "HIGH PRIORITY": "ok", POTENTIAL: "accent", REVIEW: "warn", "LOW PRIORITY": "bad" };
    return `<span class="pill ${map[cls] || ""}">${esc(cls || "UNSCORED")}</span>`;
  }

  // ---------- routing ----------
  function currentRoute() {
    const raw = (location.hash || "#/overview").replace(/^#\/?/, "");
    const [name, ...rest] = raw.split("/");
    return { name: TITLES[name] ? name : "overview", arg: rest.join("/") };
  }
  function setActiveNav(name) {
    document.querySelectorAll("[data-nav]").forEach((a) => a.classList.toggle("active", a.dataset.nav === name));
    $("#page-title").textContent = TITLES[name];
  }
  async function route() {
    const r = currentRoute();
    state.route = r;
    stopTimer();
    setActiveNav(r.name);
    $("#top-actions").innerHTML = "";
    setView('<div class="skeleton"></div>');
    try {
      if (r.name === "overview") await renderOverview();
      if (r.name === "leads") await renderLeads();
      if (r.name === "campaigns") await renderCampaigns();
      if (r.name === "outreach") await renderOutreach();
    } catch (err) {
      setView(errorBox(err));
    }
  }

  async function pingApi() {
    const dot = $("#api-status");
    try {
      await api("/api/leads/summary");
      dot.innerHTML = '<span class="dot ok"></span><span>API online</span>';
    } catch (_) {
      dot.innerHTML = '<span class="dot bad"></span><span>API unreachable</span>';
    }
  }

  // ---------- overview ----------
  async function renderOverview() {
    const [s, funnel, daily, cycle] = await Promise.all([
      api("/api/leads/summary"),
      api("/api/leads/funnel?min_score=60"),
      api("/api/pipeline/daily"),
      api("/api/pipeline/status"),
    ]);
    const L = s.leads;
    const verifiedPct = L.companies_total ? Math.round((L.verified / L.companies_total) * 100) : 0;
    const reasons = L.failure_reasons.length
      ? L.failure_reasons.map((r) => `
          <div class="progress-row" style="margin-bottom:10px">
            <div><div style="font-weight:600">${esc(r.label)}</div>
            <div class="bar" style="margin-top:6px"><span style="width:${L.unverified ? Math.round((r.count / L.unverified) * 100) : 0}%"></span></div></div>
            <div class="pill">${num(r.count)}</div>
          </div>`).join("")
      : '<div class="muted">Nothing blocking verification yet.</div>';

    setView(`
      <div class="grid kpis">
        <div class="card kpi"><div class="label">Companies found</div><div class="value">${num(L.companies_total)}</div><div class="hint">All discovered, any status</div></div>
        <div class="card kpi good"><div class="label">Verified leads</div><div class="value">${num(L.verified)}</div><div class="hint">${num(L.likely)} more likely (name unconfirmed)</div></div>
        <div class="card kpi good"><div class="label">Contact-ready</div><div class="value">${num(L.contact_ready)}</div><div class="hint">Verified + publicly listed email</div></div>
        <div class="card kpi"><div class="label">Emails sent</div><div class="value">${num(s.pipeline.emails_sent)}</div><div class="hint">${num(s.pipeline.replies)} replies</div></div>
        <div class="card kpi warn"><div class="label">Awaiting approval</div><div class="value">${num(s.pipeline.drafts_pending_approval)}</div><div class="hint">Nothing sends without your OK</div></div>
      </div>
      <div class="grid cols-2" style="margin-top:16px">
        <div class="card">
          <h2>Verification rate</h2>
          <div class="progress-row"><div class="bar"><span style="width:${verifiedPct}%"></span></div><div class="pill ok">${verifiedPct}%</div></div>
          <p class="muted small" style="margin:12px 0 0">A company counts as verified only when the identity check passed, AI scoring qualified it at ≥ ${s.min_score}, and at least one page on its own domain backs it up.</p>
          <div style="margin-top:18px"><a class="btn primary sm" href="#/leads">Browse verified leads →</a></div>
        </div>
        <div class="card">
          <h2>Why companies are not verified yet</h2>
          ${reasons}
        </div>
      </div>
      <div class="card" style="margin-top:16px">
        <div style="display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap">
          <h2 style="margin:0">Today's pipeline · ${esc(daily.day)}</h2>
          <button class="btn primary sm" id="run-cycle" ${cycle.running ? "disabled" : ""}>${cycle.running ? "Cycle running…" : "▶ Run discovery cycle"}</button>
        </div>
        <div style="margin-top:12px;display:grid;gap:10px">
          ${daily.objectives.map((o) => `
            <div class="item">
              <div style="display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap">
                <b>${esc(o.label)}</b>
                <span><span class="pill ${o.status === "ON_TRACK" || o.status === "DONE" ? "ok" : o.status === "SHORT" || o.status === "PENDING" ? "warn" : ""}">${esc(o.status.replace(/_/g, " "))}</span>
                  <b style="margin-left:8px">${num(o.actual)}${o.target !== null ? " / " + num(o.target) : ""}</b></span>
              </div>
              <div class="excerpt">${esc(o.note)}</div>
            </div>`).join("")}
        </div>
        <div class="muted small" style="margin-top:10px">Queue: ${num(daily.queue.queued)} waiting · ${num(daily.queue.researched)} researched · ${num(daily.queue.failed)} failed</div>
      </div>
      <div class="card" style="margin-top:16px">
        <h2>Pipeline funnel</h2>
        ${renderFunnel(funnel)}
      </div>
      <div class="card" style="margin-top:16px">
        <h2>Pipeline</h2>
        <div class="grid kpis" style="grid-template-columns:repeat(auto-fit,minmax(150px,1fr))">
          ${Object.entries(s.campaigns_by_status).map(([k, v]) => `<div><div class="muted small">Campaigns · ${esc(k)}</div><div style="font-size:20px;font-weight:800">${num(v)}</div></div>`).join("") || '<div class="muted">No campaigns yet. Create one under Campaigns.</div>'}
        </div>
        <div class="muted small" style="margin-top:14px">Gmail: ${s.gmail.connected ? `<span class="pill ok">connected · ${esc(s.gmail.email_address || "")}</span>` : '<span class="pill warn">not connected</span>'}</div>
      </div>`);
    const runBtn = $("#run-cycle");
    if (runBtn) runBtn.addEventListener("click", () => startCycle(runBtn));
  }

  function renderFunnel(f) {
    const top = Math.max(1, ...f.stages.map((st) => st.count));
    const rows = f.stages.map((st) => `
      <div class="progress-row" style="margin-bottom:10px">
        <div><div style="font-weight:600">${esc(st.key.replace(/_/g, " "))}</div>
          <div class="bar" style="margin-top:6px"><span style="width:${Math.round((st.count / top) * 100)}%"></span></div></div>
        <div class="pill">${num(st.count)}</div>
      </div>`).join("");
    const drop = f.biggest_drop
      ? `<div class="notice">Biggest loss: <b>${esc(f.biggest_drop.between.replace(/_/g, " "))}</b> (${num(f.biggest_drop.lost)} companies). Start tuning there.</div>`
      : '<div class="muted small">Run a campaign to see where companies drop out.</div>';
    return `${rows}${drop}`;
  }

  async function startCycle(btn) {
    btn.disabled = true;
    try {
      const r = await api("/api/pipeline/cycle", { method: "POST", body: {} });
      toast(r.started ? "Discovery cycle started in the background" : r.reason, r.started ? "ok" : "err");
    } catch (err) {
      toast(err.message, "err");
    }
    setTimeout(() => { if (state.route && state.route.name === "overview") route(); }, 1500);
  }

  // ---------- leads ----------
  async function renderLeads() {
    const f = state.leads;
    const qs = new URLSearchParams({
      min_score: String(f.minScore),
      verified_only: String(f.verifiedOnly),
      include_likely: String(f.includeLikely),
      contact_ready: String(f.contactReady),
      limit: "200",
    });
    if (f.q) qs.set("q", f.q);
    if (f.country) qs.set("country", f.country);
    const [data, summary] = await Promise.all([api(`/api/leads?${qs}`), api(`/api/leads/summary?min_score=${f.minScore}`)]);
    const countries = Array.from(new Set(data.items.map((l) => l.country).filter(Boolean))).sort();

    setView(`
      <div class="toolbar">
        <input type="search" id="f-q" placeholder="Search company, domain or industry" value="${esc(f.q)}">
        <select id="f-country"><option value="">All countries</option>${countries.map((c) => `<option ${c === f.country ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>
        <label class="field" style="min-width:170px">Min score: <span id="f-score-label">${f.minScore}</span>
          <input type="range" id="f-score" min="0" max="100" step="5" value="${f.minScore}"></label>
        <label class="check-toggle"><input type="checkbox" id="f-verified" ${f.verifiedOnly ? "checked" : ""}> Verified only</label>
        <label class="check-toggle"><input type="checkbox" id="f-likely" ${f.includeLikely ? "checked" : ""}> Include likely</label>
        <label class="check-toggle"><input type="checkbox" id="f-contact" ${f.contactReady ? "checked" : ""}> Contact-ready</label>
      </div>
      <div class="notice" style="margin-bottom:16px">
        Showing <b>${num(data.total)}</b> of ${num(summary.leads.companies_total)} companies ·
        <b>${num(summary.leads.verified)}</b> verified · <b>${num(summary.leads.contact_ready)}</b> contact-ready.
        Verification is evidence-based: open a lead to see every check and the page it came from.
      </div>
      ${data.items.length ? `<div class="grid leads">${data.items.map(leadCard).join("")}</div>`
        : `<div class="empty"><div class="big">🔎</div><div style="font-weight:700;color:var(--text)">No leads match these filters</div>
           <div>Try lowering the minimum score, or run a campaign under Campaigns.</div></div>`}`);

    const rerender = debounce(() => renderLeads().catch((e) => toast(e.message, "err")), 300);
    $("#f-q").addEventListener("input", (e) => { state.leads.q = e.target.value.trim(); rerender(); });
    $("#f-country").addEventListener("change", (e) => { state.leads.country = e.target.value; renderLeads().catch((er) => toast(er.message, "err")); });
    $("#f-score").addEventListener("input", (e) => { $("#f-score-label").textContent = e.target.value; });
    $("#f-score").addEventListener("change", (e) => { state.leads.minScore = Number(e.target.value); renderLeads().catch((er) => toast(er.message, "err")); });
    $("#f-verified").addEventListener("change", (e) => { state.leads.verifiedOnly = e.target.checked; renderLeads().catch((er) => toast(er.message, "err")); });
    $("#f-likely").addEventListener("change", (e) => { state.leads.includeLikely = e.target.checked; renderLeads().catch((er) => toast(er.message, "err")); });
    $("#f-contact").addEventListener("change", (e) => { state.leads.contactReady = e.target.checked; renderLeads().catch((er) => toast(er.message, "err")); });
  }

  function leadCard(l) {
    const status = l.contact_ready ? '<span class="pill ok">Contact-ready</span>'
      : l.tier === "VERIFIED" ? '<span class="pill accent">Verified</span>'
      : l.tier === "LIKELY" ? '<span class="pill warn">Likely · name unconfirmed</span>'
      : '<span class="pill">Unverified</span>';
    return `
      <article class="card lead" data-lead="${l.id}" tabindex="0" role="button" aria-label="Open ${esc(l.company_name)}">
        <div class="lead-head">
          <div class="score" style="${scoreStyle(l.total_score)};background:var(--panel-2)"><span>${l.total_score}</span></div>
          <div style="min-width:0">
            <div class="lead-name">${esc(l.company_name)}</div>
            <div class="lead-meta">${esc(l.domain || "no domain")} · ${esc(l.country || "—")}${l.industry ? " · " + esc(l.industry) : ""}</div>
          </div>
        </div>
        <div class="chips">${classPill(l.classification)} ${status}
          ${l.employee_count ? `<span class="pill">~${num(l.employee_count)} staff</span>` : ""}</div>
        <div class="lead-foot">
          <span>${num(l.own_evidence_count)} page(s) · ${num(l.contacts.length)} contact(s)</span>
          <span style="color:var(--accent);font-weight:700">Open →</span>
        </div>
      </article>`;
  }

  async function openLead(id) {
    const drawer = $("#drawer");
    const body = $("#drawer-body");
    $("#drawer-title").textContent = "Loading…";
    body.innerHTML = '<div class="skeleton" style="height:160px"></div>';
    drawer.classList.add("open");
    drawer.setAttribute("aria-hidden", "false");
    $("#scrim").classList.add("open");
    try {
      const l = await api(`/api/leads/${id}?min_score=${state.leads.minScore}`);
      $("#drawer-title").textContent = l.company_name;
      body.innerHTML = `
        <div class="chips">${classPill(l.classification)}
          <span class="pill ${l.tier === "VERIFIED" ? "ok" : l.tier === "LIKELY" ? "warn" : ""}">${esc(l.tier === "VERIFIED" ? "Verified" : l.tier === "LIKELY" ? "Likely (name not confirmed)" : "Unverified")}</span>
          ${l.contact_ready ? '<span class="pill ok">Contact-ready</span>' : ""}</div>
        <div class="muted small">${esc(l.description || "No description extracted.")}</div>
        <div><div class="muted small">Website</div>${link(l.website, l.website || "—")}</div>
        <div class="checks">${l.checks.map((c) => `
          <div class="check ${c.passed ? "pass" : "fail"}">
            <div class="mark">${c.passed ? "✓" : "✕"}</div>
            <div><div style="font-weight:650">${esc(c.label)}</div><div class="cdetail">${esc(c.detail)}</div></div>
          </div>`).join("")}</div>
        <div><h2>Contacts (${l.contacts.length})</h2>
          ${l.contacts.length ? l.contacts.map((ct) => `
            <div class="item">
              <div style="font-weight:650">${esc(ct.person_name || "Unnamed contact")} ${ct.job_title ? `<span class="muted">· ${esc(ct.job_title)}</span>` : ""}</div>
              ${ct.email ? `<div class="mono">${esc(ct.email)} · <span class="pill ${ct.email_status === "PUBLICLY_LISTED" ? "ok" : ""}">${esc(ct.email_status)}</span></div>
                 <div class="small">Source: ${link(ct.email_source_url, ct.email_source_url || "—")}</div>` : ""}
              ${ct.phone ? `<div class="small">Phone: ${esc(ct.phone)}</div>` : ""}
            </div>`).join("") : '<div class="muted small">No contact details were publicly listed on the pages we read.</div>'}
        </div>
        <div><h2>Evidence from their website (${l.evidence.length})</h2>
          ${l.evidence.length ? l.evidence.map((e) => `
            <div class="item">
              <div class="small"><span class="pill accent">${esc(e.category)}</span> ${link(e.source_url, e.source_url)}</div>
              <div class="excerpt">${esc(e.excerpt)}</div>
            </div>`).join("") : '<div class="muted small">No pages from the company’s own domain are stored yet.</div>'}
        </div>
        ${l.explanation ? `<div><h2>AI assessment</h2><div class="muted small">${esc(l.explanation)}</div></div>` : ""}`;
    } catch (err) {
      $("#drawer-title").textContent = "Error";
      body.innerHTML = errorBox(err);
    }
  }
  function closeDrawer() {
    $("#drawer").classList.remove("open");
    $("#drawer").setAttribute("aria-hidden", "true");
    $("#scrim").classList.remove("open");
  }

  // ---------- campaigns ----------
  async function renderCampaigns() {
    const campaigns = await api("/api/campaigns");
    $("#top-actions").innerHTML = '<a class="btn primary" href="#campaign-new">+ New campaign</a>';
    const rows = campaigns.map((c) => {
      const target = Math.max(1, c.target_lead_count || 1);
      const pct = Math.min(100, Math.round(((c.qualified_leads_count || 0) / target) * 100));
      const running = c.status === "RUNNING";
      const paused = c.status === "PAUSED";
      return `
        <div class="card" style="display:grid;gap:12px">
          <div style="display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap">
            <div><div style="font-weight:750;font-size:16px">${esc(c.name)}</div>
              <div class="muted small">Campaign #${c.id} · target ${num(c.target_lead_count)} leads · min score ${c.min_score}</div></div>
            <span class="pill ${running ? "accent" : c.status === "COMPLETED" ? "ok" : paused ? "warn" : ""}">${esc(c.status)}</span>
          </div>
          <div class="progress-row"><div class="bar"><span style="width:${pct}%"></span></div>
            <div class="small"><b>${num(c.qualified_leads_count)}</b> / ${num(c.target_lead_count)} qualified</div></div>
          <div class="muted small">${num(c.companies_discovered)} discovered · ${num(c.companies_researched)} researched · ${num(c.rejected_count)} rejected · ${num(c.review_count)} for review</div>
          ${c.completion_reason ? `<div class="muted small">${esc(c.completion_reason)}</div>` : ""}
          <div class="row-actions">
            <button class="btn sm primary" data-act="run" data-id="${c.id}" ${running ? "disabled" : ""}>▶ Run</button>
            <button class="btn sm" data-act="pause" data-id="${c.id}" ${running ? "" : "disabled"}>❚❚ Pause</button>
            <button class="btn sm" data-act="resume" data-id="${c.id}" ${paused ? "" : "disabled"}>↻ Resume</button>
            <button class="btn sm danger" data-act="cancel" data-id="${c.id}" ${running || paused ? "" : "disabled"}>■ Cancel</button>
            <button class="btn sm good" data-act="drafts" data-id="${c.id}">✎ Generate drafts</button>
          </div>
        </div>`;
    });

    setView(`
      <div class="grid" style="gap:14px">${rows.join("") || '<div class="empty"><div class="big">⟳</div><div style="font-weight:700;color:var(--text)">No campaigns yet</div><div>Create one below to start discovering verified companies.</div></div>'}</div>
      <div class="card" id="campaign-new" style="margin-top:20px">
        <h2>New campaign</h2>
        <form id="new-campaign" class="form-grid">
          <label class="field">Name<input name="name" required minlength="2" maxlength="120" placeholder="e.g. Chennai SaaS, Q1"></label>
          <label class="field">Target leads<input name="target_lead_count" type="number" min="1" max="200" value="10"></label>
          <label class="field">Countries (comma)<input name="countries" value="IN,SG"></label>
          <label class="field">Min score<input name="min_score" type="number" min="0" max="100" value="60"></label>
          <label class="field">Max discovery attempts<input name="max_discovery_attempts" type="number" min="1" max="100" value="15"></label>
          <label class="field">Require contact<select name="require_contact"><option value="false">No</option><option value="true">Yes</option></select></label>
          <div><button class="btn primary" type="submit">Create campaign</button></div>
        </form>
        <p class="muted small" style="margin-bottom:0">Runs are local and free: discovery uses DuckDuckGo, scoring uses your Ollama model. Pace runs to avoid rate limits.</p>
      </div>`);

    $("#new-campaign").addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      const payload = {
        name: fd.get("name").trim(),
        target_lead_count: Number(fd.get("target_lead_count")),
        countries: String(fd.get("countries")).split(",").map((s) => s.trim().toUpperCase()).filter(Boolean),
        min_score: Number(fd.get("min_score")),
        max_discovery_attempts: Number(fd.get("max_discovery_attempts")),
        require_contact: fd.get("require_contact") === "true",
      };
      try {
        await api("/api/campaigns", { method: "POST", body: payload });
        toast("Campaign created");
        renderCampaigns();
      } catch (err) { toast(err.message, "err"); }
    });

    view.querySelectorAll("[data-act]").forEach((btn) => btn.addEventListener("click", async () => {
      const id = btn.dataset.id;
      const act = btn.dataset.act;
      btn.disabled = true;
      try {
        if (act === "drafts") {
          const r = await api(`/api/campaigns/${id}/generate-emails`, { method: "POST" });
          const made = (r.results || []).filter((x) => x.status === "GENERATED").length;
          toast(`${made} new draft(s) created · review them under Outreach`);
        } else {
          await api(`/api/campaigns/${id}/${act}`, { method: "POST" });
          toast(`Campaign ${act} requested`);
        }
        renderCampaigns();
      } catch (err) { toast(err.message, "err"); btn.disabled = false; }
    }));

    if (campaigns.some((c) => c.status === "RUNNING")) {
      state.timer = setInterval(() => {
        if (state.route && state.route.name === "campaigns") renderCampaigns().catch(() => {});
      }, 5000);
    }
  }

  // ---------- outreach ----------
  async function renderOutreach() {
    const [drafts, gmail, summary, campaigns] = await Promise.all([
      api("/api/drafts?status=PENDING_APPROVAL&limit=100"),
      api("/api/gmail/status"),
      api("/api/leads/summary"),
      api("/api/campaigns"),
    ]);
    const approved = await api("/api/drafts?status=APPROVED&limit=200");
    const auto = await api("/api/outreach/auto-status");
    const connected = gmail && gmail.status === "CONNECTED";
    const sendTarget = campaigns.find((c) => approved.some((d) => d.campaign_id === c.id));
    $("#top-actions").innerHTML = `
      <button class="btn" id="gmail-btn">${connected ? "Gmail connected · disconnect" : "Connect Gmail"}</button>
      <button class="btn primary" id="send-btn" ${approved.length && sendTarget ? "" : "disabled"}>Send ${approved.length} approved</button>`;

    const cards = drafts.map((d) => `
      <div class="card draft" data-draft="${d.id}">
        <div style="display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap">
          <div><div style="font-weight:700">${esc(d.company_name)}</div>
          <div class="muted small">To ${esc(d.recipient_name || "—")} ${d.recipient_role ? "· " + esc(d.recipient_role) : ""} · <span class="mono">${esc(d.recipient_email)}</span></div></div>
          <span class="pill warn">${esc(d.campaign_name || "Campaign " + d.campaign_id)}</span>
        </div>
        <div><b>${esc(d.subject)}</b></div>
        <div class="draft-body">${esc(d.body)}</div>
        <div class="row-actions">
          <button class="btn sm good" data-do="approve" data-id="${d.id}">✓ Approve</button>
          <button class="btn sm danger" data-do="reject" data-id="${d.id}">✕ Reject</button>
        </div>
      </div>`).join("");

    setView(`
      <div class="grid kpis" style="margin-bottom:16px">
        <div class="card kpi warn"><div class="label">Pending approval</div><div class="value">${drafts.length}</div><div class="hint">Review before anything is sent</div></div>
        <div class="card kpi good"><div class="label">Approved, not sent</div><div class="value">${approved.length}</div><div class="hint">Ready for the next send</div></div>
        <div class="card kpi"><div class="label">Sent total</div><div class="value">${num(summary.pipeline.emails_sent)}</div><div class="hint">${num(summary.pipeline.replies)} replies</div></div>
      </div>
      <div class="card" style="margin-bottom:16px;display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap">
        <div>
          <div style="font-weight:700">Auto-send ${auto.enabled ? '<span class="pill ok">on</span>' : '<span class="pill">off</span>'}</div>
          <div class="muted small">${auto.enabled
            ? (auto.postal_address_set ? "Approves only strictly VERIFIED drafts that have an opt-out line, then sends within your daily limit (" + num(auto.daily_send_limit) + ")." : "Blocked: set SENDER_POSTAL_ADDRESS in .env.")
            : "Off by default. Set AUTO_SEND_ENABLED=true in .env to enable. Until then, every email needs your approval."}</div>
        </div>
        <button class="btn" id="auto-run" ${auto.enabled ? "" : "disabled"}>Run auto cycle now</button>
      </div>
      <div class="notice" style="margin-bottom:16px">Every email is drafted for a human to approve. Sending uses your Gmail account and respects the suppression list and daily limit.</div>
      ${cards ? `<div class="grid" style="gap:14px">${cards}</div>`
        : '<div class="empty"><div class="big">✉</div><div style="font-weight:700;color:var(--text)">No drafts waiting for approval</div><div>Generate drafts from a campaign on the Campaigns page.</div></div>'}`);

    view.querySelectorAll("[data-do]").forEach((btn) => btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        await api(`/api/email-drafts/${btn.dataset.id}/${btn.dataset.do}`, { method: "POST" });
        toast(btn.dataset.do === "approve" ? "Approved" : "Rejected");
        renderOutreach();
      } catch (err) { toast(err.message, "err"); btn.disabled = false; }
    }));

    $("#gmail-btn").addEventListener("click", async () => {
      try {
        await api(connected ? "/api/gmail/disconnect" : "/api/gmail/connect", { method: "POST" });
        toast(connected ? "Gmail disconnected" : "Gmail connected");
        renderOutreach();
      } catch (err) { toast(err.message, "err"); }
    });

    const autoBtn = $("#auto-run");
    if (autoBtn) autoBtn.addEventListener("click", async () => {
      autoBtn.disabled = true;
      try {
        const r = await api("/api/outreach/auto-run", { method: "POST" });
        toast(`Auto cycle: approved ${r.approved ?? 0}, sent ${r.sent ?? 0}${r.reason ? " · " + r.reason : ""}`, r.failed ? "err" : "ok");
        renderOutreach();
      } catch (err) { toast(err.message, "err"); autoBtn.disabled = false; }
    });

    const sendBtn = $("#send-btn");
    if (sendBtn) sendBtn.addEventListener("click", async () => {
      if (!confirm(`Send ${approved.length} approved email(s) now?`)) return;
      sendBtn.disabled = true;
      try {
        const r = await api(`/api/campaigns/${sendTarget.id}/send-approved`, { method: "POST" });
        toast(`Sent ${r.sent ?? 0} · failed ${r.failed ?? 0}${r.reason ? " · " + r.reason : ""}`, r.failed ? "err" : "ok");
        renderOutreach();
      } catch (err) { toast(err.message, "err"); sendBtn.disabled = false; }
    });
  }

  function debounce(fn, ms) {
    let t;
    return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
  }

  // ---------- boot ----------
  $("#drawer-close").addEventListener("click", closeDrawer);
  $("#scrim").addEventListener("click", closeDrawer);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });
  window.addEventListener("hashchange", () => {
    if (location.hash === "#campaign-new") return;
    route();
  });
  document.addEventListener("click", (e) => {
    const card = e.target.closest("[data-lead]");
    if (card) openLead(Number(card.dataset.lead));
  });
  document.addEventListener("keydown", (e) => {
    const card = e.target.closest && e.target.closest("[data-lead]");
    if (card && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); openLead(Number(card.dataset.lead)); }
  });
  pingApi();
  setInterval(pingApi, 30000);
  route();
})();
