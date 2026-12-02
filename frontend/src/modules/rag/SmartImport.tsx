import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { apiFetch } from "../../lib/api";
import { errorDetail } from "./helpers";

const ACCEPT = ".zip,.docx,.xlsx,.csv,.pdf,.txt,.md";
const MAX_UPLOAD_BYTES = 50 * 1024 * 1024;

type Item = {
  id: string;
  title: string;
  source_file: string;
  tags: string[];
  folder_tags: string[];
  ingredient_count: number;
  warnings: string[];
  selected: boolean;
  duplicate_kind: "import" | "library" | null;
  duplicate_of: string | null;
  committed: boolean;
};
type Problem = { path: string; reason: string };
type Job = {
  job_id: string;
  status: "running" | "done" | "cancelled" | "error";
  percent: number;
  files_total: number;
  files_done: number;
  current_file: string | null;
  eta_seconds: number | null;
  events: { n: number; message?: string }[];
  next_after: number;
  items: Item[];
  skipped: Problem[];
  failed: Problem[];
  error: string | null;
};
type Edit = { selected: boolean; title: string; tags: string };
type Phase = "pick" | "running" | "review" | "done";
type DriveStatus = {
  configured: boolean;
  connected: boolean;
  email: string | null;
  mode: "own" | "shared" | null;
  needs_reconnect: boolean;
  can_revoke: boolean;
};
type Summary = {
  imported: { id: string; title: string }[];
  failed: { id: string; title: string; reason: string }[];
  not_selected: number;
  skipped: Problem[];
};

function formatEta(seconds: number | null): string | null {
  if (seconds === null) return null;
  if (seconds < 45) return "less than a minute left";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `about ${minutes} min left`;
  return `about ${Math.floor(minutes / 60)} h ${minutes % 60} min left`;
}

/** Bring in many files or a whole zip; review everything before anything is saved. */
export function SmartImport({ onBack, notice }: { onBack: () => void; notice?: string }) {
  const [phase, setPhase] = useState<Phase>("pick");
  const [files, setFiles] = useState<File[]>([]);
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState("");
  const [job, setJob] = useState<Job | null>(null);
  const [lastMessage, setLastMessage] = useState("");
  const [edits, setEdits] = useState<Record<string, Edit>>({});
  const [open, setOpen] = useState<Record<string, string | null>>({});
  const [busy, setBusy] = useState(false);
  const [summary, setSummary] = useState<Summary | null>(null);
  const [drive, setDrive] = useState<DriveStatus | null>(null);
  const [driveLink, setDriveLink] = useState("");
  const [driveBusy, setDriveBusy] = useState(false);
  const [driveMessage, setDriveMessage] = useState(notice ?? "");
  const jobId = useRef<string | null>(null);
  const cursor = useRef(-1);

  useEffect(() => {
    apiFetch("/api/drive/status")
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => setDrive(data as DriveStatus | null))
      .catch(() => setDrive(null));
  }, []);

  function beginJob(id: string) {
    jobId.current = id;
    cursor.current = -1;
    setLastMessage("");
    setJob(null);
    setPhase("running");
  }

  async function connectDrive() {
    setDriveBusy(true);
    setError("");
    try {
      const res = await apiFetch("/api/drive/auth-url");
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not start Google sign-in"));
      window.location.href = data.url as string; // Google sends us back to /upload
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not start Google sign-in");
      setDriveBusy(false);
    }
  }

  async function disconnectDrive() {
    setDriveBusy(true);
    try {
      const res = await apiFetch("/api/drive/connection", { method: "DELETE" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not disconnect Google Drive"));
      setDriveMessage(data.message as string);
      const status = await apiFetch("/api/drive/status");
      setDrive(status.ok ? ((await status.json()) as DriveStatus) : null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not disconnect Google Drive");
    } finally {
      setDriveBusy(false);
    }
  }

  async function readDriveFolder(event: React.FormEvent) {
    event.preventDefault();
    setDriveBusy(true);
    setError("");
    try {
      const res = await apiFetch("/api/drive/import", {
        method: "POST",
        body: JSON.stringify({ link: driveLink }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not read that Drive link"));
      beginJob(data.job_id as string);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not read that Drive link");
    } finally {
      setDriveBusy(false);
    }
  }

  function addFiles(list: FileList | null) {
    if (!list) return;
    setFiles((prev) => [...prev, ...Array.from(list)]);
    setError("");
  }

  async function start() {
    const total = files.reduce((sum, f) => sum + f.size, 0);
    if (total > MAX_UPLOAD_BYTES) {
      setError("Those files add up to more than 50 MB. Split them into smaller zips.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const form = new FormData();
      files.forEach((f) => form.append("files", f));
      const res = await apiFetch("/api/recipes/smart-import", { method: "POST", body: form });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not start the import"));
      beginJob(data.job_id as string);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not start the import");
    } finally {
      setBusy(false);
    }
  }

  const poll = useCallback(async () => {
    if (!jobId.current) return null;
    const res = await apiFetch(`/api/recipes/smart-import/${jobId.current}?after=${cursor.current}`);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(errorDetail(data, "Lost track of the import"));
    const next = data as Job;
    cursor.current = next.next_after;
    const last = [...next.events].reverse().find((e) => e.message);
    if (last?.message) setLastMessage(last.message);
    setJob(next);
    return next;
  }, []);

  useEffect(() => {
    if (phase !== "running") return;
    let stopped = false;
    const tick = async () => {
      try {
        const next = await poll();
        if (stopped || !next) return;
        if (next.status === "running") {
          timer = window.setTimeout(tick, 1000);
          return;
        }
        if (next.status === "error") throw new Error(next.error || "The import failed");
        setEdits(
          Object.fromEntries(
            next.items.map((i) => [i.id, { selected: i.selected, title: i.title, tags: i.tags.join(", ") }]),
          ),
        );
        setPhase("review");
      } catch (err) {
        if (!stopped) {
          setError(err instanceof Error ? err.message : "The import failed");
          setPhase("pick");
        }
      }
    };
    let timer = window.setTimeout(tick, 0);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [phase, poll]);

  async function cancel() {
    if (!jobId.current) return;
    await apiFetch(`/api/recipes/smart-import/${jobId.current}`, { method: "DELETE" }).catch(() => undefined);
    setLastMessage("Stopping after the current file…");
  }

  async function togglePreview(id: string) {
    if (open[id] !== undefined) {
      setOpen((prev) => {
        const next = { ...prev };
        delete next[id];
        return next;
      });
      return;
    }
    setOpen((prev) => ({ ...prev, [id]: null }));
    const res = await apiFetch(`/api/recipes/smart-import/${jobId.current}/items/${id}`);
    const data = await res.json().catch(() => ({}));
    setOpen((prev) => ({ ...prev, [id]: res.ok ? (data.raw_text as string) : "Could not load the text." }));
  }

  const items = job?.items ?? [];
  const chosen = items.filter((i) => edits[i.id]?.selected && !i.committed);

  function setAll(pick: (item: Item) => boolean) {
    setEdits((prev) => Object.fromEntries(items.map((i) => [i.id, { ...prev[i.id], selected: pick(i) }])));
  }

  async function commit() {
    setBusy(true);
    setError("");
    try {
      const res = await apiFetch(`/api/recipes/smart-import/${jobId.current}/commit`, {
        method: "POST",
        body: JSON.stringify({
          items: chosen.map((i) => ({
            id: i.id,
            title: edits[i.id].title,
            tags: edits[i.id].tags.split(",").map((t) => t.trim()).filter(Boolean),
          })),
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not import the selected recipes"));
      setSummary(data as Summary);
      setPhase("done");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not import the selected recipes");
    } finally {
      setBusy(false);
    }
  }

  function reset() {
    jobId.current = null;
    setFiles([]);
    setJob(null);
    setEdits({});
    setOpen({});
    setSummary(null);
    setError("");
    setPhase("pick");
  }

  const eta = formatEta(job?.eta_seconds ?? null);

  return (
    <div className="import-step-panel smart-import">
      {phase === "pick" ? (
        <>
          <h2>Smart import</h2>
          <p>Bring in many recipes at once. You'll review everything before anything is saved.</p>
          <div className="smart-sources">
          <div
            className={`smart-dropzone${dragging ? " is-dragging" : ""}`}
            onDragOver={(e) => {
              e.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDragging(false);
              addFiles(e.dataTransfer.files);
            }}
          >
            <p>
              <strong>Drop files here</strong> or
            </p>
            <label className="smart-browse">
              Choose files
              <input type="file" multiple accept={ACCEPT} onChange={(e) => { addFiles(e.target.files); e.target.value = ""; }} />
            </label>
            <p className="field-hint">.zip · .docx · .xlsx · .csv · .pdf · .txt · .md</p>
          </div>
          <section className="smart-drive" aria-label="Import from Google Drive">
            <h3>From Google Drive</h3>
            {drive === null ? (
              <p className="field-hint">Checking Google Drive…</p>
            ) : !drive.configured ? (
              <p className="field-hint">
                Google isn't set up for this app yet. Follow the one-time Google setup on the{" "}
                <Link to="/plan#google-setup">Plan page</Link> (it includes the Drive steps).
              </p>
            ) : !drive.connected ? (
              <>
                <p className="field-hint">
                  Read a folder straight from Drive, including folders shared with you. Thyme only reads files;
                  it never changes anything in Drive.
                </p>
                {drive.needs_reconnect ? (
                  <p className="inline-notice kind-error">Your Google Drive connection expired. Please reconnect.</p>
                ) : null}
                <div className="settings-actions">
                  <button type="button" disabled={driveBusy} onClick={() => void connectDrive()}>
                    {driveBusy ? "Opening Google…" : drive.needs_reconnect ? "Reconnect Google Drive" : "Connect Google Drive"}
                  </button>
                </div>
              </>
            ) : (
              <form className="settings-form" onSubmit={(e) => void readDriveFolder(e)}>
                <p className="setup-connected">✓ Drive connected{drive.email ? ` as ${drive.email}` : ""}</p>
                <label>
                  Drive folder or file link
                  <input
                    value={driveLink}
                    onChange={(e) => setDriveLink(e.target.value)}
                    placeholder="https://drive.google.com/drive/folders/…"
                    required
                  />
                </label>
                <p className="field-hint">
                  In Drive, open the folder → Share → Copy link. Subfolders become tags.
                </p>
                <div className="settings-actions">
                  <button type="submit" disabled={driveBusy || !driveLink.trim()}>
                    {driveBusy ? "Reading…" : "Read folder"}
                  </button>
                  <button type="button" className="text-btn" disabled={driveBusy} onClick={() => void disconnectDrive()}>
                    Disconnect Drive
                  </button>
                </div>
              </form>
            )}
            {driveMessage ? <p className="settings-status" role="status">{driveMessage}</p> : null}
          </section>
          </div>
          <p className="field-hint">
            Prefer a download? Right-click a Drive folder → Download, then drop the .zip here.
          </p>
          {files.length ? (
            <ul className="smart-file-list">
              {files.map((f, i) => (
                <li key={`${f.name}-${i}`}>
                  <span>{f.name}</span>
                  <span className="field-hint">{(f.size / 1024).toFixed(0)} KB</span>
                  <button type="button" className="text-btn" onClick={() => setFiles(files.filter((_, j) => j !== i))}>
                    Remove
                  </button>
                </li>
              ))}
            </ul>
          ) : null}
          {error ? <p className="inline-notice kind-error" role="alert">{error}</p> : null}
          <div className="settings-actions">
            <button type="button" disabled={!files.length || busy} onClick={() => void start()}>
              {busy ? "Uploading…" : `Read ${files.length || ""} file${files.length === 1 ? "" : "s"}`}
            </button>
            <button type="button" className="text-btn" onClick={onBack}>
              Back
            </button>
          </div>
        </>
      ) : null}

      {phase === "running" ? (
        <>
          <h2>Reading your recipes…</h2>
          <progress className="smart-progress" max={100} value={job?.percent ?? 0} aria-label="Import progress" />
          <p role="status" aria-live="polite">
            File {Math.min((job?.files_done ?? 0) + 1, job?.files_total ?? 1)} of {job?.files_total ?? "…"}
            {eta ? ` · ${eta}` : ""}
          </p>
          {job?.current_file ? <p className="field-hint">Now reading {job.current_file}</p> : null}
          {lastMessage ? <p className="field-hint">{lastMessage}</p> : null}
          <div className="settings-actions">
            <button type="button" className="text-btn" onClick={() => void cancel()}>
              Stop
            </button>
          </div>
        </>
      ) : null}

      {phase === "review" && job ? (
        <>
          <h2>Review before saving</h2>
          <p>
            Found {items.length} recipe{items.length === 1 ? "" : "s"}
            {job.status === "cancelled" ? " (stopped early)" : ""}. Nothing is saved until you press import.
          </p>
          <div className="smart-toolbar">
            <button type="button" className="text-btn" onClick={() => setAll(() => true)}>Select all</button>
            <button type="button" className="text-btn" onClick={() => setAll(() => false)}>Select none</button>
            <button type="button" className="text-btn" onClick={() => setAll((i) => i.selected)}>Recommended</button>
          </div>
          <ul className="smart-review-list">
            {items.map((item) => {
              const edit = edits[item.id];
              if (!edit) return null;
              return (
                <li key={item.id} className={`smart-review-item${edit.selected ? "" : " is-skipped"}`}>
                  <div className="smart-review-row">
                    <input
                      type="checkbox"
                      checked={edit.selected}
                      aria-label={`Import ${edit.title}`}
                      onChange={(e) => setEdits({ ...edits, [item.id]: { ...edit, selected: e.target.checked } })}
                    />
                    <div className="smart-review-fields">
                      <input
                        className="smart-title"
                        value={edit.title}
                        aria-label="Title"
                        onChange={(e) => setEdits({ ...edits, [item.id]: { ...edit, title: e.target.value } })}
                      />
                      <input
                        value={edit.tags}
                        aria-label="Tags (comma-separated)"
                        placeholder="tags, comma-separated"
                        onChange={(e) => setEdits({ ...edits, [item.id]: { ...edit, tags: e.target.value } })}
                      />
                      <p className="field-hint">
                        {item.source_file} · {item.ingredient_count} ingredient{item.ingredient_count === 1 ? "" : "s"}
                      </p>
                      <div className="smart-chips">
                        {item.duplicate_kind ? (
                          <span className="smart-chip is-dup">
                            {item.duplicate_kind === "library"
                              ? `already in your library: ${item.duplicate_of}`
                              : `possible duplicate of ${item.duplicate_of}`}
                          </span>
                        ) : null}
                        {item.warnings.map((w) => (
                          <span key={w} className="smart-chip">{w}</span>
                        ))}
                      </div>
                    </div>
                    <button type="button" className="text-btn" aria-expanded={open[item.id] !== undefined} onClick={() => void togglePreview(item.id)}>
                      {open[item.id] !== undefined ? "Hide text" : "Preview"}
                    </button>
                  </div>
                  {open[item.id] !== undefined ? (
                    <pre className="smart-preview">{open[item.id] ?? "Loading…"}</pre>
                  ) : null}
                </li>
              );
            })}
          </ul>
          {job.skipped.length || job.failed.length ? (
            <details className="smart-problems">
              <summary>{job.skipped.length + job.failed.length} file(s) won't be imported</summary>
              <ul>
                {[...job.skipped, ...job.failed].map((p) => (
                  <li key={`${p.path}-${p.reason}`}>{p.path} — {p.reason}</li>
                ))}
              </ul>
            </details>
          ) : null}
          {error ? <p className="inline-notice kind-error" role="alert">{error}</p> : null}
          <div className="settings-actions">
            <button type="button" disabled={!chosen.length || busy} onClick={() => void commit()}>
              {busy ? "Importing…" : `Import ${chosen.length} selected`}
            </button>
            <button type="button" className="text-btn" onClick={reset}>Start over</button>
          </div>
        </>
      ) : null}

      {phase === "done" && summary ? (
        <>
          <h2>Import finished</h2>
          <p role="status">
            <strong>{summary.imported.length}</strong> imported · <strong>{summary.not_selected}</strong> left out ·{" "}
            <strong>{summary.failed.length}</strong> failed · <strong>{summary.skipped.length}</strong> files skipped
          </p>
          {summary.failed.length ? (
            <>
              <h3>Couldn't save</h3>
              <ul>
                {summary.failed.map((f) => (
                  <li key={f.id}>{f.title} — {f.reason}</li>
                ))}
              </ul>
            </>
          ) : null}
          {summary.skipped.length ? (
            <details className="smart-problems">
              <summary>Skipped files</summary>
              <ul>
                {summary.skipped.map((p) => (
                  <li key={`${p.path}-${p.reason}`}>{p.path} — {p.reason}</li>
                ))}
              </ul>
            </details>
          ) : null}
          <div className="settings-actions">
            <Link to="/library" className="primary-link-btn">Open your library</Link>
            <button type="button" className="text-btn" onClick={reset}>Import more</button>
          </div>
        </>
      ) : null}
    </div>
  );
}
