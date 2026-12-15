import { useCallback, useEffect, useMemo, useRef, useState } from "react";

const QUEUE_STYLE = {
  "Urgent Unlivable": "urgent",
  "Major Structural": "major",
  "Routine Repair": "routine",
  "Minor Cosmetic": "minor",
};

const FILTERS = [
  { id: "all", label: "All" },
  { id: "risk", label: "At risk" },
  { id: "mismatch", label: "Mismatches" },
  { id: "pending", label: "Not routed" },
];

function isMismatch(claim) {
  return Boolean(claim.router) && claim.router.routers_queue !== claim.handler_queue;
}

const UNSAFE_WORDING = /\b(unsafe|not safe|not habitable|uninhabitable|not livable|no habitable)\b/i;

// The family says they are still living in a home that the photo notes call
// unsafe, or that the router sent to Urgent Unlivable.
function familyAtRisk(claim) {
  if (claim.form_occupancy_status !== "Staying in home") return null;
  if (UNSAFE_WORDING.test(claim.field_photo_notes)) return "the photo notes describe it as unsafe or unlivable";
  if (claim.router?.routers_queue === "Urgent Unlivable") return "the router placed it in Urgent Unlivable";
  return null;
}

function formatMoney(value) {
  const amount = Number(value);
  return value && Number.isFinite(amount) ? `$${amount.toLocaleString("en-US")}` : "Not given";
}

function QueueChip({ queue, small = false }) {
  if (!queue) return null;
  return (
    <span className={`chip chip-${QUEUE_STYLE[queue] ?? "unknown"}${small ? " chip-small" : ""}`}>
      {queue}
    </span>
  );
}

export default function App() {
  const [data, setData] = useState(null);
  const [loadError, setLoadError] = useState("");
  const [selectedId, setSelectedId] = useState(null);
  const [filter, setFilter] = useState("all");
  const [routing, setRouting] = useState(() => new Set());
  const [routeErrors, setRouteErrors] = useState({});
  const [routingAll, setRoutingAll] = useState(false);
  const inFlight = useRef(new Set());

  useEffect(() => {
    fetch("/api/claims")
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`HTTP ${res.status}`))))
      .then((body) => {
        setData(body);
        setSelectedId(body.claims[0]?.claim_id ?? null);
      })
      .catch((err) => setLoadError(`Could not load claims from the router API (${err.message}).`));
  }, []);

  const routeClaim = useCallback(async (claimId) => {
    if (inFlight.current.has(claimId)) return false;
    inFlight.current.add(claimId);
    setRouting((prev) => new Set(prev).add(claimId));
    setRouteErrors(({ [claimId]: _, ...rest }) => rest);
    try {
      const res = await fetch(`/api/claims/${encodeURIComponent(claimId)}/route`, { method: "POST" });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body.error || `HTTP ${res.status}`);
      setData((prev) => ({
        ...prev,
        claims: prev.claims.map((c) => (c.claim_id === claimId ? body : c)),
      }));
      return true;
    } catch (err) {
      setRouteErrors((prev) => ({ ...prev, [claimId]: err.message }));
      return false;
    } finally {
      inFlight.current.delete(claimId);
      setRouting((prev) => {
        const next = new Set(prev);
        next.delete(claimId);
        return next;
      });
    }
  }, []);

  const claims = data?.claims ?? [];
  const selected = claims.find((c) => c.claim_id === selectedId) ?? null;

  // Route the open claim the first time it is opened.
  useEffect(() => {
    if (selected && !selected.router && !routeErrors[selected.claim_id] && !routingAll) {
      routeClaim(selected.claim_id);
    }
  }, [selected, routeErrors, routingAll, routeClaim]);

  const routeAll = async () => {
    setRoutingAll(true);
    for (const claim of claims.filter((c) => !c.router)) {
      const ok = await routeClaim(claim.claim_id);
      if (!ok) break;
    }
    setRoutingAll(false);
  };

  const counts = useMemo(() => {
    const routed = claims.filter((c) => c.router);
    const mismatches = routed.filter(isMismatch).length;
    return {
      total: claims.length,
      routed: routed.length,
      mismatches,
      matches: routed.length - mismatches,
      atRisk: claims.filter(familyAtRisk).length,
    };
  }, [claims]);

  const visible = claims.filter((c) =>
    filter === "mismatch"
      ? isMismatch(c)
      : filter === "risk"
        ? familyAtRisk(c)
        : filter === "pending"
          ? !c.router
          : true,
  );

  if (loadError) return <div className="page-message error">{loadError}</div>;
  if (!data) return <div className="page-message">Loading claims…</div>;

  return (
    <div className="app">
      <header className="topbar">
        <div>
          <h1>Storm claims router</h1>
          <p className="subtitle">
            Held-out check set · routed by <code>{data.model}</code>
          </p>
        </div>
        <div className="stats" aria-live="polite">
          <Stat label="Families at risk" value={counts.atRisk} tone={counts.atRisk ? "risk" : ""} />
          <Stat label="Routed" value={`${counts.routed} / ${counts.total}`} />
          <Stat label="Match handler" value={counts.matches} />
          <Stat label="Mismatch" value={counts.mismatches} tone={counts.mismatches ? "bad" : ""} />
          <button
            type="button"
            className="button"
            onClick={routeAll}
            disabled={routingAll || counts.routed === counts.total}
          >
            {routingAll ? "Routing…" : counts.routed === counts.total ? "All routed" : "Route all claims"}
          </button>
        </div>
      </header>

      <div className="layout">
        <nav className="sidebar" aria-label="Claims">
          <div className="filters" role="tablist" aria-label="Filter claims">
            {FILTERS.map((f) => (
              <button
                key={f.id}
                type="button"
                role="tab"
                aria-selected={filter === f.id}
                className={`filter${filter === f.id ? " active" : ""}`}
                onClick={() => setFilter(f.id)}
              >
                {f.label}
              </button>
            ))}
          </div>
          <ul className="claim-list">
            {visible.map((claim) => (
              <li key={claim.claim_id}>
                <button
                  type="button"
                  className={`claim-item${claim.claim_id === selectedId ? " selected" : ""}`}
                  aria-current={claim.claim_id === selectedId ? "true" : undefined}
                  onClick={() => setSelectedId(claim.claim_id)}
                >
                  <span className="claim-item-top">
                    <span className="claim-id">{claim.claim_id}</span>
                    <span className="flags">
                      {familyAtRisk(claim) && <span className="flag flag-risk">At risk</span>}
                      {isMismatch(claim) && <span className="flag">Mismatch</span>}
                    </span>
                  </span>
                  <span className="claim-meta">
                    {claim.property_type} · {claim.property_address.split(",").slice(-2, -1)[0]?.trim()}
                  </span>
                  <span className="claim-item-queue">
                    {claim.router ? (
                      <QueueChip queue={claim.router.routers_queue} small />
                    ) : routing.has(claim.claim_id) ? (
                      <span className="muted">Routing…</span>
                    ) : routeErrors[claim.claim_id] ? (
                      <span className="error-text">Routing failed</span>
                    ) : (
                      <span className="muted">Not routed</span>
                    )}
                  </span>
                </button>
              </li>
            ))}
            {visible.length === 0 && <li className="empty">No claims here.</li>}
          </ul>
        </nav>

        <main className="detail">
          {selected ? (
            <ClaimDetail
              claim={selected}
              routing={routing.has(selected.claim_id)}
              error={routeErrors[selected.claim_id]}
              onRetry={() => routeClaim(selected.claim_id)}
            />
          ) : (
            <p className="muted">Pick a claim from the list.</p>
          )}
        </main>
      </div>
    </div>
  );
}

function Stat({ label, value, tone = "" }) {
  return (
    <div className={`stat${tone ? ` stat-${tone}` : ""}`}>
      <span className="stat-value">{value}</span>
      <span className="stat-label">{label}</span>
    </div>
  );
}

function ClaimDetail({ claim, routing, error, onRetry }) {
  const router = claim.router;
  const mismatch = isMismatch(claim);
  const atRisk = familyAtRisk(claim);

  return (
    <article>
      <header className="detail-header">
        <h2>{claim.claim_id}</h2>
        <p className="muted">
          {claim.property_address} · {claim.property_type} · filed {claim.date_filed}
        </p>
      </header>

      {atRisk && (
        <div className="banner banner-risk" role="alert">
          Family at risk: the form says the family is staying in this home, but {atRisk}.
        </div>
      )}

      {router && (
        <div className={`banner ${mismatch ? "banner-bad" : "banner-good"}`} role="status">
          {mismatch
            ? "Mismatch: the router and the handler put this claim in different queues."
            : "Match: the router and the handler agree."}
        </div>
      )}

      <section className="queues" aria-label="Queues">
        <div className={`queue-card${mismatch ? " queue-card-bad" : ""}`}>
          <h3>Router queue</h3>
          {router ? (
            <QueueChip queue={router.routers_queue} />
          ) : routing ? (
            <p className="muted">Asking the model…</p>
          ) : error ? (
            <div>
              <p className="error-text">{error}</p>
              <button type="button" className="button button-small" onClick={onRetry}>
                Try again
              </button>
            </div>
          ) : (
            <p className="muted">Not routed yet</p>
          )}
        </div>
        <div className={`queue-card${mismatch ? " queue-card-bad" : ""}`}>
          <h3>Handler queue</h3>
          <QueueChip queue={claim.handler_queue} />
        </div>
      </section>

      <section className="reason">
        <h3>Router's reason</h3>
        <p>{router ? router.reason : routing ? "Waiting for the model…" : "—"}</p>
      </section>

      <div className="panels">
        <section className="panel">
          <h3>Family's claim form</h3>
          <dl>
            <dt>Damage type</dt>
            <dd>{claim.form_damage_type}</dd>
            <dt>Occupancy</dt>
            <dd>{claim.form_occupancy_status}</dd>
            <dt>Estimated loss</dt>
            <dd>{formatMoney(claim.estimated_loss)}</dd>
          </dl>
          <blockquote>{claim.form_damage_description}</blockquote>
        </section>
        <section className="panel">
          <h3>Field photo notes</h3>
          <dl>
            <dt>Inspected</dt>
            <dd>{claim.inspection_date}</dd>
          </dl>
          <blockquote>{claim.field_photo_notes || "No photo notes."}</blockquote>
        </section>
      </div>
    </article>
  );
}
