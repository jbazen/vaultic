import { useState, useEffect, useRef, useCallback, useMemo } from "react";
import { getOperatingCosts, deleteOperatingCost } from "../../api.js";
import OperatingCostModal from "./OperatingCostModal.jsx";

const money = (n) => n.toLocaleString("en-US", { style: "currency", currency: "USD" });
const CATEGORY_LABELS = { hosting: "Hosting", api: "API", domain: "Domain", subscription: "Subscription", backup: "Backup" };
const CYCLE_LABELS = { monthly: "a month", yearly: "a year", one_time: "one-time", usage: "usage-based" };
const UPCOMING_LABELS = { renewal: "renews", ends: "ends", starts: "starts" };

function sourceLabel(row, anthropic) {
  if (row.source === "auto_anthropic") {
    return anthropic.configured && anthropic.this_month != null ? "Pulled automatically" : "Entered by hand";
  }
  if (row.source === "estimate_plaid") return "Estimate (from connected banks)";
  return row.source === "estimate" ? "Estimate" : "Entered by hand";
}

function Chip({ children, color = "var(--yellow)" }) {
  return (
    <span className="badge" style={{ color, border: `1px solid ${color}`, whiteSpace: "nowrap" }}>{children}</span>
  );
}

function AmountCell({ row, plaid }) {
  if (row.display_amount == null) return <Chip>Needs amount</Chip>;
  if (row.source === "estimate_plaid") {
    return <>{plaid.items} × {money(row.amount)} <span style={{ color: "var(--text2)" }}>per bank</span></>;
  }
  return <>{money(row.display_amount)} <span style={{ color: "var(--text2)" }}>{CYCLE_LABELS[row.cycle]}</span></>;
}

function PerMonthCell({ row }) {
  if (row.status === "ended") return <Chip color="var(--text2)">Ended {row.end_date}</Chip>;
  if (row.status === "scheduled") return <Chip color="var(--text2)">Starts {row.start_date}</Chip>;
  if (row.status === "one_time") return <Chip color="var(--text2)">One-time, not in total</Chip>;
  if (row.monthly_amount == null) return <span style={{ color: "var(--text2)" }}>—</span>;
  return money(row.monthly_amount);
}

// Last month vs this month for a usage-based row. The Anthropic row compares a
// projection of this month (month so far scaled by days elapsed) with last month.
function UsageTrend({ row, anthropic }) {
  const note = { fontSize: 11, color: "var(--text2)" };
  if (row.source === "auto_anthropic") {
    const { this_month: thisMonth, last_month: lastMonth, projected, spike, fetched_at: fetchedAt } = anthropic;
    return (
      <div style={note}>
        {lastMonth == null && thisMonth == null ? "No history yet" : (
          <>
            Last month {lastMonth != null ? money(lastMonth) : "—"}
            {" · "}this month so far {thisMonth != null ? money(thisMonth) : "—"}
            {projected != null && <> · on pace for {money(projected)}</>}
          </>
        )}
        {spike && (
          <div style={{ color: "var(--yellow)", fontWeight: 600 }}>
            ▲ Spike: on pace for {Math.round((projected / lastMonth - 1) * 100)}% more than last month
          </div>
        )}
        {anthropic.configured && <div>{fetchedAt ? `Last pulled ${fetchedAt.slice(0, 10)}` : "Not pulled yet"}</div>}
      </div>
    );
  }
  if (row.cycle !== "usage") return null;
  const { usage_this_month: now, usage_last_month: last, figure_month: figureMonth } = row;
  const stale = figureMonth && (
    <div style={{ color: "var(--yellow)", fontWeight: 600 }}>
      ⚠ {last != null ? "Last month's figure" : `Figure from ${figureMonth}`}: enter this month's amount (still counted in the total)
    </div>
  );
  if (now == null && last == null) return <div style={note}>No history yet{stale}</div>;
  return (
    <div style={note}>
      Last month {last != null ? money(last) : "—"} · this month {now != null ? money(now) : "—"}
      {stale}
    </div>
  );
}

// Self-contained Dashboard section (#183): fetches its own data.
export default function OperatingCostsPanel() {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [modal, setModal] = useState(null);          // null | { cost: row | null }
  const [confirmId, setConfirmId] = useState(null);
  const [hidden, setHidden] = useState(false);       // the panel is for the owner (admin) only
  const mountedRef = useRef(true);

  const load = useCallback(async () => {
    try {
      const result = await getOperatingCosts();
      if (!mountedRef.current) return;
      setData(result);
      setError(null);
    } catch (e) {
      if (!mountedRef.current) return;
      if (e.status === 403) setHidden(true);
      else setError(e.message || "Could not load operating costs");
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;   // Reset on remount (StrictMode re-runs effects)
    load();
    return () => { mountedRef.current = false; };
  }, [load]);

  const groups = useMemo(() => {
    const byProject = new Map();
    for (const row of data?.rows ?? []) {
      if (!byProject.has(row.project)) byProject.set(row.project, []);
      byProject.get(row.project).push(row);
    }
    return [...byProject.entries()].map(([project, rows]) => ({
      project,
      rows,
      subtotal: rows.reduce((sum, r) => sum + (r.status === "active" ? r.monthly_amount : 0), 0),
    }));
  }, [data]);

  async function handleDelete(id) {
    setConfirmId(null);
    try {
      await deleteOperatingCost(id);
      await load();
    } catch (e) {
      if (mountedRef.current) setError(e.message || "Could not delete");
    }
  }

  async function handleSaved() {
    setModal(null);
    await load();
  }

  if (hidden) return null;

  if (!data) {
    return (
      <div className="card" style={{ marginTop: 20 }}>
        <div className="card-title">Monthly operating costs</div>
        {error
          ? <div role="alert" style={{ color: "var(--red)", fontSize: 13 }}>{error}</div>
          : <div style={{ color: "var(--text2)", fontSize: 13 }}>Loading…</div>}
      </div>
    );
  }

  const { anthropic, plaid } = data;

  return (
    <div className="card" id="operating-costs" style={{ marginTop: 20 }}>
      <div className="flex-between flex-wrap gap-12" style={{ marginBottom: 14, alignItems: "flex-start" }}>
        <div>
          <div className="card-title" style={{ marginBottom: 4 }}>Monthly operating costs</div>
          <div style={{ fontSize: 28, fontWeight: 700 }} data-testid="oc-total">{money(data.total_monthly)}</div>
          <div style={{ fontSize: 13, color: "var(--text2)" }}>
            a month across all projects
            {data.unknown_count > 0 && (
              <> · <span style={{ color: "var(--yellow)" }}>
                {data.unknown_count} {data.unknown_count === 1 ? "item needs" : "items need"} your amount
              </span></>
            )}
          </div>
        </div>
        <button className="btn btn-primary" onClick={() => setModal({ cost: null })}>+ Add cost</button>
      </div>

      {error && <div role="alert" style={{ color: "var(--red)", fontSize: 13, marginBottom: 12 }}>{error}</div>}

      {!anthropic.configured && (
        <div className="status-banner warn" role="status">
          Anthropic costs aren't pulled automatically yet: ANTHROPIC_ADMIN_API_KEY is missing on the server.
          Until it is set, the Anthropic row uses the amount you enter.
        </div>
      )}

      {anthropic.configured && anthropic.stale && (
        <div className="status-banner warn" role="status">
          The Anthropic feed has no data for this month or hasn't updated in over 2 days
          ({anthropic.fetched_at ? `last pulled ${anthropic.fetched_at.slice(0, 10)}` : "never pulled"}).
          Check the admin key and the server log.
        </div>
      )}

      {data.upcoming.length > 0 && (
        <div style={{ marginBottom: 16 }}>
          <div className="section-label">Upcoming in the next 30 days</div>
          <ul style={{ margin: "6px 0 0", paddingLeft: 18, fontSize: 13 }}>
            {data.upcoming.map(u => (
              <li key={`${u.id}-${u.kind}`}>
                <strong>{u.service}</strong> {UPCOMING_LABELS[u.kind]} {u.date}
                <span style={{ color: "var(--text2)" }}> ({u.project})</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      <div style={{ overflowX: "auto" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
          <caption style={{ position: "absolute", left: -9999 }}>Operating costs by project</caption>
          <thead>
            <tr className="table-header-row">
              <th scope="col" className="th-cell" style={{ textAlign: "left" }}>Service</th>
              <th scope="col" className="th-cell" style={{ textAlign: "left" }}>Project</th>
              <th scope="col" className="th-cell" style={{ textAlign: "left" }}>Category</th>
              <th scope="col" className="th-cell right">Amount</th>
              <th scope="col" className="th-cell right">Per month</th>
              <th scope="col" className="th-cell" style={{ textAlign: "left" }}>Source</th>
              <th scope="col" className="th-cell right">Actions</th>
            </tr>
          </thead>
          {groups.map(group => (
            <tbody key={group.project}>
              <tr className="tr-row" style={{ background: "var(--bg3)" }}>
                <th scope="rowgroup" colSpan={4} className="td-cell bold" style={{ textAlign: "left" }}>{group.project}</th>
                <td className="td-cell right bold">{money(group.subtotal)}</td>
                <td colSpan={2} />
              </tr>
              {group.rows.map(row => (
                <tr key={row.id} className="tr-row" style={{ opacity: row.status === "ended" ? 0.6 : 1 }}>
                  <td className="td-cell">
                    <div>{row.service}</div>
                    {row.notes && <div style={{ fontSize: 11, color: "var(--text2)", maxWidth: 320 }}>{row.notes}</div>}
                    {row.next_renewal && row.status !== "ended" && (
                      <div style={{ fontSize: 11, color: "var(--text2)" }}>Renews {row.next_renewal}</div>
                    )}
                    <UsageTrend row={row} anthropic={anthropic} />
                  </td>
                  <td className="td-cell dim">{row.project}</td>
                  <td className="td-cell dim">{CATEGORY_LABELS[row.category]}</td>
                  <td className="td-cell right"><AmountCell row={row} plaid={plaid} /></td>
                  <td className="td-cell right"><PerMonthCell row={row} /></td>
                  <td className="td-cell dim">{sourceLabel(row, anthropic)}</td>
                  <td className="td-cell right" style={{ whiteSpace: "nowrap" }}>
                    {confirmId === row.id ? (
                      <>
                        <button className="btn btn-danger" onClick={() => handleDelete(row.id)}
                          aria-label={`Confirm delete ${row.service}`}>Delete?</button>{" "}
                        <button className="btn btn-secondary" onClick={() => setConfirmId(null)}>Keep</button>
                      </>
                    ) : (
                      <>
                        <button className="btn btn-secondary" onClick={() => setModal({ cost: row })}
                          aria-label={`Edit ${row.service}`}>Edit</button>{" "}
                        <button className="btn btn-secondary" onClick={() => setConfirmId(row.id)}
                          aria-label={`Delete ${row.service}`}>Delete</button>
                      </>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          ))}
        </table>
      </div>

      {modal && (
        <OperatingCostModal key={modal.cost?.id ?? "new"} open cost={modal.cost}
          projects={groups.map(g => g.project)} onClose={() => setModal(null)} onSaved={handleSaved} />
      )}
    </div>
  );
}
