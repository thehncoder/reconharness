"use strict";

// Safe DOM builder — never injects untrusted server strings via innerHTML (prevents stored XSS).
function el(tag, attrs, children) {
  const node = document.createElement(tag);
  if (attrs) {
    Object.entries(attrs).forEach(([k, v]) => {
      if (k === "className") node.className = v;
      else if (k === "text") node.textContent = v;
      else if (k === "onClick") node.addEventListener("click", v);
      else node.setAttribute(k, v);
    });
  }
  if (children) {
    children.forEach((child) => {
      if (child !== null && child !== undefined) node.appendChild(child);
    });
  }
  return node;
}

function fmtINR(val) {
  const num = Number(val || 0);
  return "₹" + num.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

let selectedInvoiceId = null;

function showBanner(msg, kind = "info") {
  const banner = document.getElementById("status-banner");
  banner.textContent = msg;
  banner.className = "banner " + (kind === "error" ? "error" : kind === "ok" ? "ok" : "");
}

function badgeClassForReview(status) {
  if (status === "AUTO_CLEARED" || status === "APPROVED_WITH_OVERRIDE") return "badge-ok";
  if (status === "REJECTED") return "badge-risk";
  if (status === "HOLD_DISPUTE") return "badge-warn";
  return "badge-neutral";
}

function badgeClassForITC(status) {
  if (status === "ELIGIBLE") return "badge-ok";
  if (status === "BLOCKED_COMPLIANCE") return "badge-risk";
  if (status === "HOLD_PENDING_2B") return "badge-warn";
  return "badge-neutral";
}

async function fetchJSON(url, options) {
  const resp = await fetch(url, options);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `Request failed (${resp.status})`);
  }
  return data;
}

async function refreshSummary() {
  const data = await fetchJSON("/api/summary");
  document.getElementById("kpi-total").textContent = String(data.total_invoices);
  document.getElementById("kpi-split").textContent = `${data.matched_count} matched · ${data.exception_count} exceptions`;
  document.getElementById("kpi-rate").textContent = `${data.auto_match_rate_pct}%`;
  document.getElementById("kpi-value").textContent = fmtINR(data.total_invoice_value);
  document.getElementById("kpi-tax").textContent = `GST: ${fmtINR(data.total_gst_tax)}`;
  document.getElementById("kpi-risk").textContent = fmtINR(data.amount_at_risk);
  document.getElementById("kpi-itc").textContent = fmtINR(data.itc_at_risk);

  const badge = document.getElementById("audit-badge");
  if (data.audit_chain && data.audit_chain.valid) {
    badge.textContent = `Audit: VALID (${data.audit_chain.checked_events})`;
    badge.className = "badge badge-ok";
  } else {
    badge.textContent = "Audit: COMPROMISED";
    badge.className = "badge badge-risk";
  }

  const bars = document.getElementById("exception-bars");
  bars.replaceChildren();
  const entries = Object.entries(data.by_exception_code || {});
  if (!entries.length) {
    bars.appendChild(el("p", { className: "muted", text: "No exceptions recorded. Click 'Load Demo (120 Invoices)' to populate." }));
    return;
  }
  const maxVal = Math.max(...entries.map(([, c]) => c), 1);
  entries.forEach(([code, count]) => {
    const fill = el("div", { className: "bar-fill" });
    fill.style.width = `${Math.round((count / maxVal) * 100)}%`;
    const item = el(
      "div",
      {
        className: "bar-item",
        onClick: () => {
          document.getElementById("filter-match").value = "EXCEPTION";
          document.getElementById("filter-code").value = code;
          refreshResults();
        },
      },
      [
        el("div", { className: "bar-meta" }, [el("span", { text: code }), el("span", { text: String(count) })]),
        el("div", { className: "bar-track" }, [fill]),
      ]
    );
    bars.appendChild(item);
  });
}

async function refreshResults() {
  const params = new URLSearchParams();
  const search = document.getElementById("filter-search").value.trim();
  const match = document.getElementById("filter-match").value;
  const code = document.getElementById("filter-code").value;
  const review = document.getElementById("filter-review").value;
  if (search) params.set("search", search);
  if (match) params.set("match_status", match);
  if (code) params.set("exception_code", code);
  if (review) params.set("review_status", review);

  const rows = await fetchJSON("/api/results?" + params.toString());
  const tbody = document.getElementById("results-tbody");
  tbody.replaceChildren();
  if (!rows.length) {
    tbody.appendChild(
      el("tr", {}, [el("td", { colspan: "7", className: "muted", text: "No invoices match the current filter." })])
    );
    return;
  }

  rows.forEach((r) => {
    const codesWrap = el("td");
    if (r.exception_codes.length === 0) {
      codesWrap.appendChild(el("span", { className: "badge badge-ok", text: "MATCHED" }));
    } else {
      r.exception_codes.forEach((c) => {
        codesWrap.appendChild(el("span", { className: "badge badge-risk", text: c }));
      });
    }

    const tr = el(
      "tr",
      {
        className: r.invoice_id === selectedInvoiceId ? "selected" : "",
        onClick: () => selectInvoice(r.invoice_id),
      },
      [
        el("td", {}, [
          el("div", { className: "mono", text: r.invoice_id }),
          el("div", { className: "muted", text: r.invoice_number }),
        ]),
        el("td", {}, [
          el("div", { text: r.vendor_name }),
          el("div", { className: "mono muted", text: r.vendor_gstin }),
        ]),
        codesWrap,
        el("td", { className: "num", text: Number(r.invoice_total).toLocaleString("en-IN", { minimumFractionDigits: 2 }) }),
        el("td", { className: "num", text: Number(r.amount_at_risk).toLocaleString("en-IN", { minimumFractionDigits: 2 }) }),
        el("td", {}, [el("span", { className: "badge " + badgeClassForITC(r.itc_status), text: r.itc_status })]),
        el("td", {}, [el("span", { className: "badge " + badgeClassForReview(r.review_status), text: r.review_status })]),
      ]
    );
    tbody.appendChild(tr);
  });
}

async function refreshAudit() {
  const data = await fetchJSON("/api/audit?limit=40");
  const head = document.getElementById("audit-head");
  head.textContent = data.verification.valid
    ? `CHAIN VALID · Head: ${(data.verification.head_hash || "").slice(0, 20)}…`
    : `TAMPER DETECTED AT ID ${data.verification.broken_at_id}`;
  const tbody = document.getElementById("audit-tbody");
  tbody.replaceChildren();
  data.events.forEach((e) => {
    tbody.appendChild(
      el("tr", {}, [
        el("td", { className: "mono", text: String(e.id) }),
        el("td", { className: "mono", text: e.timestamp }),
        el("td", { text: e.event_type }),
        el("td", { className: "mono", text: e.entity_id }),
        el("td", { text: e.actor }),
        el("td", { className: "mono", text: e.record_hash.slice(0, 28) + "…" }),
      ])
    );
  });
}

function kvCard(label, value) {
  return el("div", { className: "kv" }, [
    el("div", { className: "k", text: label }),
    el("div", { className: "v", text: value === null || value === undefined || value === "" ? "—" : String(value) }),
  ]);
}

function renderExplanationBox(exp) {
  const children = [
    el("div", {}, [
      el("strong", { text: "Bounded AI Harness Output " }),
      el("span", { className: "badge badge-neutral", text: `provider: ${exp.provider}` }),
      el("span", { className: "badge badge-ok", text: `ledger_mutation: ${exp.ledger_mutation_allowed}` }),
    ]),
  ];
  if (exp.fallback_used && exp.fallback_reason) {
    children.push(el("div", { className: "muted", text: `Fallback active: ${exp.fallback_reason}` }));
  }
  if (exp.security_warnings && exp.security_warnings.length) {
    exp.security_warnings.forEach((w) => children.push(el("div", { className: "sec-alert", text: w })));
  }
  children.push(el("pre", { text: `Summary: ${exp.summary}` }));
  children.push(el("pre", { text: `Recommended Action: ${exp.recommended_action}` }));
  children.push(el("pre", { text: `Proposed Journal: ${exp.proposed_journal_note}` }));
  children.push(el("pre", { text: `\n--- Vendor Email Draft ---\n${exp.vendor_email_draft}` }));
  return el("div", { className: "box" }, children);
}

async function selectInvoice(invoiceId) {
  selectedInvoiceId = invoiceId;
  const panel = document.getElementById("detail-panel");
  const data = await fetchJSON(`/api/results/${encodeURIComponent(invoiceId)}`);
  const r = data.result;
  const exp = data.explanation;

  panel.replaceChildren();
  panel.appendChild(el("h2", { text: `${r.invoice_id} · ${r.invoice_number}` }));
  panel.appendChild(
    el("div", { className: "detail-grid" }, [
      kvCard("Vendor", r.vendor_name),
      kvCard("Vendor GSTIN", r.vendor_gstin),
      kvCard("PO Price vs Invoice", `${r.po_unit_price ?? "MISSING"} → ${r.inv_unit_price}`),
      kvCard("GRN Qty vs Billed", `${r.grn_accepted_qty ?? "MISSING"} → ${r.inv_billed_qty}`),
      kvCard("Invoice Total / Tax", `${fmtINR(r.invoice_total)} / ${fmtINR(r.invoice_tax)}`),
      kvCard("GSTR-2B Taxable / Tax", r.gstr2b_taxable ? `${fmtINR(r.gstr2b_taxable)} / ${fmtINR(r.gstr2b_tax)}` : "NOT IN GSTR-2B"),
      kvCard("Amount at Risk", fmtINR(r.amount_at_risk)),
      kvCard("ITC at Risk", fmtINR(r.itc_at_risk)),
    ])
  );

  if (r.discrepancies.length) {
    const ul = el("ul", { className: "disc-list" });
    r.discrepancies.forEach((d) => {
      ul.appendChild(
        el("li", { className: "disc-item" }, [
          el("strong", { text: `${d.code} (${d.severity}): ` }),
          el("span", { text: d.message }),
        ])
      );
    });
    panel.appendChild(ul);
  } else {
    panel.appendChild(el("div", { className: "banner ok", text: "Clean 3-way PO + GRN + GST + GSTR-2B match." }));
  }

  const explainBtn = el("button", {
    className: "btn btn-outline",
    type: "button",
    text: exp ? "Regenerate AI Explanation" : "Generate AI Explanation (Read-Only)",
    onClick: async () => {
      explainBtn.disabled = true;
      try {
        await fetchJSON(`/api/results/${encodeURIComponent(r.invoice_id)}/explain`, { method: "POST" });
        await selectInvoice(r.invoice_id);
        await refreshAudit();
      } catch (err) {
        showBanner(err.message, "error");
      }
    },
  });
  panel.appendChild(explainBtn);
  if (exp) panel.appendChild(renderExplanationBox(exp));

  if (r.review_status === "PENDING_REVIEW" || r.review_status === "HOLD_DISPUTE") {
    const reviewerInput = el("input", { type: "text", placeholder: "Reviewer name (e.g., Priya S.)", value: "AP Controller" });
    const reasonInput = el("textarea", { rows: "2", placeholder: "Mandatory decision reason (min 5 chars)…" });
    const noteInput = el("input", { type: "text", placeholder: "Optional adjustment/journal note" });

    const submitDecision = async (action) => {
      try {
        await fetchJSON(`/api/results/${encodeURIComponent(r.invoice_id)}/decision`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            action,
            reviewer: reviewerInput.value.trim(),
            reason: reasonInput.value.trim(),
            adjustment_note: noteInput.value.trim() || null,
          }),
        });
        showBanner(`Recorded ${action} for ${r.invoice_id} in hash-chained audit log.`, "ok");
        await Promise.all([refreshSummary(), refreshResults(), refreshAudit(), selectInvoice(r.invoice_id)]);
      } catch (err) {
        showBanner(err.message, "error");
      }
    };

    const actions = [
      el("button", { className: "btn btn-primary", type: "button", text: "Approve Override", onClick: () => submitDecision("APPROVED_WITH_OVERRIDE") }),
      el("button", { className: "btn btn-danger", type: "button", text: "Reject", onClick: () => submitDecision("REJECTED") }),
    ];
    if (r.review_status === "PENDING_REVIEW") {
      actions.splice(1, 0, el("button", { className: "btn btn-warn", type: "button", text: "Hold Dispute", onClick: () => submitDecision("HOLD_DISPUTE") }));
    }

    panel.appendChild(
      el("div", { className: "decision-form" }, [
        el("strong", { text: "Maker-Checker Decision" }),
        reviewerInput,
        reasonInput,
        noteInput,
        el("div", { className: "decision-actions" }, actions),
      ])
    );
  } else if (r.reviewer) {
    panel.appendChild(
      el("div", { className: "box" }, [
        el("strong", { text: `Final Decision: ${r.review_status}` }),
        el("pre", { text: `By ${r.reviewer} at ${r.reviewed_at}\nReason: ${r.review_note || ""}` }),
      ])
    );
  }

  // Highlight active row without re-fetching
  document.querySelectorAll("#results-tbody tr").forEach((tr) => tr.classList.remove("selected"));
  refreshResults();
}

async function init() {
  document.getElementById("btn-load-demo").addEventListener("click", async () => {
    try {
      const res = await fetchJSON("/api/demo/load", { method: "POST" });
      showBanner(
        `Loaded ${res.summary.total_invoices} invoices · Exact match vs ground truth: ${res.evaluation.exact_match_rate_pct}% (F1: ${res.evaluation.micro_f1}).`,
        "ok"
      );
      selectedInvoiceId = null;
      await Promise.all([refreshSummary(), refreshResults(), refreshAudit()]);
    } catch (err) {
      showBanner(err.message, "error");
    }
  });

  document.getElementById("btn-verify-audit").addEventListener("click", async () => {
    try {
      const v = await fetchJSON("/api/audit/verify");
      if (v.valid) showBanner(`SHA-256 audit chain verified across ${v.checked_events} event(s).`, "ok");
      else showBanner(`AUDIT TAMPER DETECTED at event #${v.broken_at_id}: ${v.reason}`, "error");
      await refreshSummary();
    } catch (err) {
      showBanner(err.message, "error");
    }
  });

  ["filter-search", "filter-match", "filter-code", "filter-review"].forEach((id) => {
    document.getElementById(id).addEventListener("input", () => refreshResults());
    document.getElementById(id).addEventListener("change", () => refreshResults());
  });

  try {
    await Promise.all([refreshSummary(), refreshResults(), refreshAudit()]);
  } catch (err) {
    showBanner(err.message, "error");
  }
}

document.addEventListener("DOMContentLoaded", init);
