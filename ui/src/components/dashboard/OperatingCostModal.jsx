import { useState } from "react";
import { addOperatingCost, updateOperatingCost } from "../../api.js";

const CATEGORIES = [
  ["hosting", "Hosting"], ["api", "API"], ["domain", "Domain"],
  ["subscription", "Subscription"], ["backup", "Backup"],
];
const CYCLES = [
  ["monthly", "Monthly"], ["yearly", "Yearly"], ["one_time", "One-time"], ["usage", "Usage-based"],
];
const HAND_SOURCES = [["manual", "Entered by hand"], ["estimate", "Estimate"]];

function amountLabel(source) {
  if (source === "estimate_plaid") return "Price per connected institution (USD a month)";
  if (source === "auto_anthropic") return "Amount to use until the admin key is set (USD)";
  return "Amount (USD, leave empty if unknown)";
}

function initialForm(cost) {
  return {
    service: cost?.service ?? "",
    project: cost?.project ?? "",
    category: cost?.category ?? "subscription",
    cycle: cost?.cycle ?? "monthly",
    amount: cost?.amount ?? "",
    start_date: cost?.start_date ?? "",
    end_date: cost?.end_date ?? "",
    renewal_date: cost?.renewal_date ?? "",
    source: cost?.source ?? "manual",
    notes: cost?.notes ?? "",
  };
}

// Add / edit dialog. Owns its form state; the parent only controls visibility.
// `cost` is the row being edited, or null to add one.
export default function OperatingCostModal({ open, cost, projects, onClose, onSaved }) {
  const [form, setForm] = useState(() => initialForm(cost));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);

  if (!open) return null;

  const set = (key) => (e) => setForm(f => ({ ...f, [key]: e.target.value }));
  const fixedSource = !HAND_SOURCES.some(([value]) => value === form.source);

  async function handleSubmit(e) {
    e.preventDefault();
    setSaving(true);
    setError(null);
    const body = {
      service: form.service.trim(),
      project: form.project.trim(),
      category: form.category,
      cycle: form.cycle,
      amount: form.amount === "" ? null : Number(form.amount),
      end_date: form.end_date || null,
      renewal_date: form.renewal_date || null,
      source: form.source,
      notes: form.notes.trim() || null,
    };
    try {
      // An empty "Starts" is left out: the server defaults it on create and keeps it on edit.
      if (form.start_date) body.start_date = form.start_date;
      if (cost) {
        await updateOperatingCost(cost.id, body);
      } else {
        await addOperatingCost(body);
      }
      onSaved();
    } catch (err) {
      setError(err.message || "Could not save");
      setSaving(false);
    }
  }

  return (
    <div style={{
      position: "fixed", inset: 0, background: "rgba(0,0,0,0.7)",
      display: "flex", alignItems: "flex-start", justifyContent: "center",
      zIndex: 1000, padding: "40px 16px", overflowY: "auto",
    }} onClick={e => e.target === e.currentTarget && onClose()}>
      <form role="dialog" aria-modal="true" aria-label={cost ? "Edit cost" : "Add cost"} onSubmit={handleSubmit}
        style={{
          background: "var(--bg2)", border: "1px solid var(--border)", borderRadius: 14,
          width: "100%", maxWidth: 520, padding: 24,
        }}>
        <div className="flex-between" style={{ marginBottom: 18 }}>
          <div style={{ fontWeight: 700, fontSize: 18 }}>{cost ? "Edit cost" : "Add a cost"}</div>
          <button type="button" onClick={onClose} aria-label="Close"
            style={{ background: "none", border: "none", color: "var(--text2)", fontSize: 22, cursor: "pointer" }}>
            ✕
          </button>
        </div>

        <div className="form-group">
          <label className="form-label" htmlFor="oc-service">Service</label>
          <input id="oc-service" className="form-input" required maxLength={120}
            value={form.service} onChange={set("service")} />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor="oc-project">Project</label>
          <input id="oc-project" className="form-input" required maxLength={80} list="oc-projects"
            value={form.project} onChange={set("project")} />
          <datalist id="oc-projects">
            {projects.map(p => <option key={p} value={p} />)}
          </datalist>
        </div>

        <div className="flex-between gap-12" style={{ alignItems: "flex-start" }}>
          <div className="form-group" style={{ flex: 1 }}>
            <label className="form-label" htmlFor="oc-category">Category</label>
            <select id="oc-category" className="form-select" value={form.category} onChange={set("category")}>
              {CATEGORIES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </div>
          <div className="form-group" style={{ flex: 1 }}>
            <label className="form-label" htmlFor="oc-cycle">Billing cycle</label>
            <select id="oc-cycle" className="form-select" value={form.cycle} onChange={set("cycle")}>
              {CYCLES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </div>
        </div>

        <div className="form-group">
          <label className="form-label" htmlFor="oc-amount">{amountLabel(form.source)}</label>
          <input id="oc-amount" className="form-input" type="number" min="0" step="0.01"
            value={form.amount} onChange={set("amount")} />
        </div>

        <div className="flex-between gap-12" style={{ alignItems: "flex-start", flexWrap: "wrap" }}>
          <div className="form-group" style={{ flex: "1 1 140px" }}>
            <label className="form-label" htmlFor="oc-start">Starts</label>
            <input id="oc-start" className="form-input" type="date" value={form.start_date} onChange={set("start_date")} />
          </div>
          <div className="form-group" style={{ flex: "1 1 140px" }}>
            <label className="form-label" htmlFor="oc-end">Ends (optional)</label>
            <input id="oc-end" className="form-input" type="date" value={form.end_date} onChange={set("end_date")} />
          </div>
          <div className="form-group" style={{ flex: "1 1 140px" }}>
            <label className="form-label" htmlFor="oc-renewal">Next renewal</label>
            <input id="oc-renewal" className="form-input" type="date" value={form.renewal_date} onChange={set("renewal_date")} />
          </div>
        </div>

        {!fixedSource && (
          <div className="form-group">
            <label className="form-label" htmlFor="oc-source">Where the number comes from</label>
            <select id="oc-source" className="form-select" value={form.source} onChange={set("source")}>
              {HAND_SOURCES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </div>
        )}

        <div className="form-group">
          <label className="form-label" htmlFor="oc-notes">Notes</label>
          <textarea id="oc-notes" className="form-input" rows={2} maxLength={500}
            value={form.notes} onChange={set("notes")} />
        </div>

        {error && <div role="alert" style={{ color: "var(--red)", fontSize: 13, marginBottom: 12 }}>{error}</div>}

        <div className="flex-center gap-8" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={saving}>
            {saving ? "Saving…" : "Save"}
          </button>
        </div>
      </form>
    </div>
  );
}
