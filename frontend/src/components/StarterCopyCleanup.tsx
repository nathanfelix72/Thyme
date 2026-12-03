import { useState } from "react";
import { apiFetch } from "../lib/api";
import { errorDetail } from "../modules/rag/helpers";

type Report = {
  removable: number;
  kept_edited: number;
  kept_rated: number;
  sample_titles: string[];
};

/** "Remove my copied starter recipes": shows what would happen, then asks before deleting. */
export function StarterCopyCleanup() {
  const [report, setReport] = useState<Report | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  async function check() {
    setBusy(true);
    setMessage(null);
    try {
      const res = await apiFetch("/api/recipes/starter-copies");
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not check your library"));
      setReport(data as Report);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Could not check your library");
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!report) return;
    setBusy(true);
    try {
      const res = await apiFetch("/api/recipes/starter-copies/remove", {
        method: "POST",
        body: JSON.stringify({ confirm: true, expected_count: report.removable }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not remove the copies"));
      setMessage(`Removed ${data.removed} copied starter recipe${data.removed === 1 ? "" : "s"}.`);
      setReport(null);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Could not remove the copies");
      setReport(null); // counts may be stale; make the user re-check
    } finally {
      setBusy(false);
    }
  }

  const kept = report ? report.kept_edited + report.kept_rated : 0;

  return (
    <div className="stub-box" style={{ marginTop: "1.25rem" }}>
      <p className="stub-label">Starter recipes</p>
      <p>
        The starter collection now lives in the shared <strong>Thyme library</strong> (Library →
        Thyme library), so it no longer needs a copy in your own library. If you imported your own
        copy earlier, you can remove it here. Recipes you edited, rated or added notes to are always
        kept.
      </p>

      {report ? (
        report.removable === 0 ? (
          <p>
            Nothing to remove.
            {kept ? ` ${kept} copied recipe${kept === 1 ? " is" : "s are"} staying because you edited or rated ${kept === 1 ? "it" : "them"}.` : ""}
          </p>
        ) : (
          <div role="group" aria-label="Confirm removal">
            <p>
              <strong>
                {report.removable} unedited, unrated cop{report.removable === 1 ? "y" : "ies"}
              </strong>{" "}
              will be removed from your library
              {kept ? `; ${kept} you edited or rated will stay` : ""}.
            </p>
            {report.sample_titles.length ? (
              <ul className="starter-cleanup-list">
                {report.sample_titles.map((t) => (
                  <li key={t}>{t}</li>
                ))}
                {report.removable > report.sample_titles.length ? (
                  <li>…and {report.removable - report.sample_titles.length} more</li>
                ) : null}
              </ul>
            ) : null}
            <div className="settings-actions">
              <button type="button" className="danger" disabled={busy} onClick={() => void remove()}>
                {busy ? "Removing…" : `Remove ${report.removable} cop${report.removable === 1 ? "y" : "ies"}`}
              </button>
              <button type="button" className="text-btn" disabled={busy} onClick={() => setReport(null)}>
                Cancel
              </button>
            </div>
          </div>
        )
      ) : (
        <div className="settings-actions">
          <button type="button" disabled={busy} onClick={() => void check()}>
            {busy ? "Checking…" : "Remove my copied starter recipes"}
          </button>
        </div>
      )}
      {message ? <p className="settings-status">{message}</p> : null}
    </div>
  );
}
