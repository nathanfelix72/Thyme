import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { apiFetch } from "../../lib/api";
import { ACCEPT, MAX_URLS, classifyInput, describeInput, summarizeFiles } from "./detectInput.ts";
import type { Override } from "./detectInput.ts";
import { errorDetail } from "./helpers";
import { RecipeDrawer } from "./RecipeDrawer";
import { RecipeImage } from "./RecipeImage";
import type { Recipe } from "./types";

const MAX_UPLOAD_BYTES = 50 * 1024 * 1024;
const PENDING_KEY = "thyme.addrecipes.pending"; // the text box, kept across the Google sign-in round trip
const ENDPOINT = "/api/recipes/smart-import";

type Item = {
  id: string;
  title: string;
  source_file: string;
  tags: string[];
  folder_tags: string[];
  ingredient_count: number;
  image_url: string | null;
  source_kind: "file" | "url" | "text";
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
type Edit = { selected: boolean; title: string; tags: string; useImage: boolean };
type Phase = "pick" | "running" | "review" | "done";
type DriveStatus = { configured: boolean; connected: boolean; email: string | null; needs_reconnect: boolean };
type Imported = { id: string; title: string; recipe_id: string; needs_check: number };
type Summary = {
  imported: Imported[];
  failed: { id: string; title: string; reason: string }[];
  not_selected: number;
  skipped: Problem[];
};
type Opened = { recipe: Recipe; edit: boolean; nonce: number };

const OVERRIDE_LABELS: Record<Exclude<Override, "">, string> = {
  web: "Website link(s)",
  drive: "Google Drive link(s)",
  text: "Pasted recipe text",
};

function formatEta(seconds: number | null): string | null {
  if (seconds === null) return null;
  if (seconds < 45) return "less than a minute left";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `about ${minutes} min left`;
  return `about ${Math.floor(minutes / 60)} h ${minutes % 60} min left`;
}

/**
 * The one place to add recipes: drop files, paste links, or paste a recipe. Whatever it is, it runs as
 * ONE import job and lands on the same review screen; nothing is saved until "Import N selected".
 */
export function AddRecipes({ googleReturn, googleDetail }: { googleReturn?: string | null; googleDetail?: string | null }) {
  // Coming back from Google (Connect Google Drive): restore what was typed.
  const [restored] = useState<{ text: string; override: Override; hadFiles: boolean } | null>(() => {
    if (!googleReturn) return null;
    try {
      const raw = sessionStorage.getItem(PENDING_KEY);
      sessionStorage.removeItem(PENDING_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch {
      return null;
    }
  });

  const [phase, setPhase] = useState<Phase>("pick");
  const [files, setFiles] = useState<File[]>([]);
  const [text, setText] = useState(restored?.text ?? "");
  const [override, setOverride] = useState<Override>(restored?.override ?? "");
  const [changing, setChanging] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState(() =>
    googleReturn === "connected"
      ? restored?.hadFiles
        ? "Google Drive connected. Add your files again, then press the button."
        : "Google Drive connected."
      : googleReturn === "error"
        ? `Google Drive connection failed${googleDetail ? ` (${googleDetail})` : ""}. You can try again.`
        : "",
  );
  const [job, setJob] = useState<Job | null>(null);
  const [lastMessage, setLastMessage] = useState("");
  const [edits, setEdits] = useState<Record<string, Edit>>({});
  const [preview, setPreview] = useState<Record<string, string | null>>({});
  const [busy, setBusy] = useState(false);
  const [summary, setSummary] = useState<Summary | null>(null);
  const [drive, setDrive] = useState<DriveStatus | null>(null);
  const [driveAsk, setDriveAsk] = useState(""); // set when the server says "connect Drive first"
  const [driveBusy, setDriveBusy] = useState(false);
  const [opened, setOpened] = useState<Opened | null>(null);
  const jobId = useRef<string | null>(null);
  const cursor = useRef(-1);
  const nonce = useRef(0);
  const autoStarted = useRef(false);

  const detection = useMemo(() => classifyInput(text, override), [text, override]);
  const detected = describeInput(files, detection);
  const fileSummary = useMemo(() => summarizeFiles(files), [files]);
  const hasDriveLinks = detection.drive.length > 0;
  const driveUsable = Boolean(drive?.configured);
  const needDriveConnect = hasDriveLinks && (driveAsk !== "" || (drive !== null && drive.configured && !drive.connected));
  const nothingToAdd = files.length === 0 && detection.kind === "empty";

  // Drive status is only fetched once Drive links are actually present.
  useEffect(() => {
    if (!hasDriveLinks || drive !== null) return;
    apiFetch("/api/drive/status")
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => setDrive(data as DriveStatus | null))
      .catch(() => setDrive(null));
  }, [hasDriveLinks, drive]);

  function addFiles(list: FileList | null) {
    if (!list) return;
    setFiles((prev) => [...prev, ...Array.from(list)]);
    setError("");
  }

  function beginJob(id: string) {
    jobId.current = id;
    cursor.current = -1;
    setLastMessage("");
    setJob(null);
    setPhase("running");
  }

  const start = useCallback(async () => {
    const total = files.reduce((sum, f) => sum + f.size, 0);
    if (total > MAX_UPLOAD_BYTES) {
      setError("Those files add up to more than 50 MB. Split them into smaller zips.");
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const form = new FormData();
      files.forEach((f) => form.append("files", f));
      form.append("text", text);
      if (override) form.append("input_kind", override);
      const res = await apiFetch(ENDPOINT, { method: "POST", body: form });
      const data = await res.json().catch(() => ({}));
      if (res.status === 403 && data.code === "drive_not_connected") {
        setDriveAsk(String(data.detail || "Connect Google Drive to import from this link."));
        setDrive(null); // re-check the connection so the right button shows
        return;
      }
      if (!res.ok) throw new Error(errorDetail(data, "Could not start the import"));
      setDriveAsk("");
      beginJob(data.job_id as string);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not start the import");
    } finally {
      setBusy(false);
    }
  }, [files, text, override]);

  // After the Google round trip, carry on with what was typed (files can't survive a redirect).
  useEffect(() => {
    if (autoStarted.current) return;
    autoStarted.current = true;
    if (googleReturn === "connected" && restored?.text.trim() && !restored.hadFiles) void start();
  }, [googleReturn, restored, start]);

  async function connectDrive() {
    setDriveBusy(true);
    setError("");
    try {
      sessionStorage.setItem(PENDING_KEY, JSON.stringify({ text, override, hadFiles: files.length > 0 }));
      const res = await apiFetch("/api/drive/auth-url");
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not start Google sign-in"));
      window.location.href = data.url as string; // Google sends us back to /upload
    } catch (err) {
      sessionStorage.removeItem(PENDING_KEY);
      setError(err instanceof Error ? err.message : "Could not start Google sign-in");
      setDriveBusy(false);
    }
  }

  const poll = useCallback(async () => {
    if (!jobId.current) return null;
    const res = await apiFetch(`${ENDPOINT}/${jobId.current}?after=${cursor.current}`);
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
    let timer = 0;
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
            next.items.map((i) => [i.id, { selected: i.selected, title: i.title, tags: i.tags.join(", "), useImage: true }]),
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
    timer = window.setTimeout(tick, 0);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [phase, poll]);

  async function cancel() {
    if (!jobId.current) return;
    await apiFetch(`${ENDPOINT}/${jobId.current}`, { method: "DELETE" }).catch(() => undefined);
    setLastMessage("Stopping after the current item…");
  }

  async function togglePreview(id: string) {
    if (preview[id] !== undefined) {
      setPreview((prev) => {
        const next = { ...prev };
        delete next[id];
        return next;
      });
      return;
    }
    setPreview((prev) => ({ ...prev, [id]: null }));
    const res = await apiFetch(`${ENDPOINT}/${jobId.current}/items/${id}`);
    const data = await res.json().catch(() => ({}));
    setPreview((prev) => ({ ...prev, [id]: res.ok ? (data.raw_text as string) : "Could not load the text." }));
  }

  const items = job?.items ?? [];
  const chosen = items.filter((i) => edits[i.id]?.selected && !i.committed);

  function setAll(pick: (item: Item) => boolean) {
    setEdits((prev) => Object.fromEntries(items.map((i) => [i.id, { ...prev[i.id], selected: pick(i) }])));
  }

  async function openRecipe(recipeId: string, edit: boolean) {
    setError("");
    try {
      const res = await apiFetch(`/api/recipes/${encodeURIComponent(recipeId)}`);
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not open that recipe"));
      nonce.current += 1;
      setOpened({ recipe: data as Recipe, edit, nonce: nonce.current });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not open that recipe");
    }
  }

  async function commit() {
    setBusy(true);
    setError("");
    try {
      const res = await apiFetch(`${ENDPOINT}/${jobId.current}/commit`, {
        method: "POST",
        body: JSON.stringify({
          items: chosen.map((i) => ({
            id: i.id,
            title: edits[i.id].title,
            tags: edits[i.id].tags.split(",").map((t) => t.trim()).filter(Boolean),
            use_image: edits[i.id].useImage,
          })),
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not import the selected recipes"));
      const result = data as Summary;
      setSummary(result);
      setPhase("done");
      // Exactly one recipe saved: open it straight in the editor (the last step of the old wizard).
      if (result.imported.length === 1) void openRecipe(result.imported[0].recipe_id, true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not import the selected recipes");
    } finally {
      setBusy(false);
    }
  }

  function reset() {
    jobId.current = null;
    setFiles([]);
    setText("");
    setOverride("");
    setChanging(false);
    setJob(null);
    setEdits({});
    setPreview({});
    setSummary(null);
    setOpened(null);
    setError("");
    setNotice("");
    setPhase("pick");
  }

  const eta = formatEta(job?.eta_seconds ?? null);
  const notImported = [...(job?.skipped ?? []), ...(job?.failed ?? [])];

  return (
    <div className="import-step-panel smart-import add-recipes">
      {phase === "pick" ? (
        <>
          <h2>Add recipes</h2>
          <p>
            Drop files, paste a link, or paste a recipe. You'll review everything before anything is saved.
          </p>
          <div className="add-input-grid">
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
                <input
                  type="file"
                  multiple
                  accept={ACCEPT}
                  onChange={(e) => {
                    addFiles(e.target.files);
                    e.target.value = "";
                  }}
                />
              </label>
              <p className="field-hint">PDF · Word · Excel · CSV · text · JSON · zip · photos</p>
            </div>
            <label className="add-textbox">
              <span>Paste a link, several links, or a recipe</span>
              <textarea
                value={text}
                rows={7}
                onChange={(e) => {
                  setText(e.target.value);
                  setDriveAsk("");
                }}
                placeholder={"https://… (one link per line)\n\nor paste the recipe itself"}
                spellCheck={false}
              />
            </label>
          </div>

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

          {detected ? (
            <div className="add-detected" role="status" aria-live="polite">
              <strong>{detected}</strong>
              {text.trim() ? (
                <>
                  {" · "}
                  <button type="button" className="text-btn" aria-expanded={changing} onClick={() => setChanging((v) => !v)}>
                    Not right? Change
                  </button>
                </>
              ) : null}
            </div>
          ) : null}
          {changing && text.trim() ? (
            <label className="add-override">
              Treat the text above as
              <select value={override} onChange={(e) => setOverride(e.target.value as Override)}>
                <option value="">Automatic</option>
                {(Object.keys(OVERRIDE_LABELS) as Exclude<Override, "">[]).map((key) => (
                  <option key={key} value={key}>
                    {OVERRIDE_LABELS[key]}
                  </option>
                ))}
              </select>
            </label>
          ) : null}

          {detection.web.length > MAX_URLS ? (
            <p className="inline-notice kind-error" role="alert">
              That's {detection.web.length} links; the limit is {MAX_URLS} per import.
            </p>
          ) : null}
          {detection.social.length ? (
            <p className="inline-notice kind-info">
              Links from Instagram, TikTok, YouTube, Facebook and Pinterest can't be imported yet. Try the recipe's own
              website instead.
            </p>
          ) : null}
          {fileSummary.photos ? (
            <p className="field-hint">Reading photos is coming soon. Photos you add will be listed but not imported yet.</p>
          ) : null}
          {fileSummary.unsupported.length ? (
            <p className="field-hint">Not supported (will be skipped): {fileSummary.unsupported.join(", ")}</p>
          ) : null}

          {hasDriveLinks && drive && !driveUsable ? (
            <p className="inline-notice kind-info">
              Google isn't set up for this app yet, so Drive links can't be read. Follow the one-time Google setup on the{" "}
              <Link to="/plan#google-setup">Plan page</Link> (it includes the Drive steps).
            </p>
          ) : needDriveConnect ? (
            <div className="add-connect">
              <p>
                {driveAsk || (drive?.needs_reconnect ? "Your Google Drive connection expired. Please reconnect." : "Connect Google Drive to read this link.")}{" "}
                Thyme only reads files; it never changes anything in Drive.
              </p>
              <div className="settings-actions">
                <button type="button" disabled={driveBusy} onClick={() => void connectDrive()}>
                  {driveBusy ? "Opening Google…" : drive?.needs_reconnect ? "Reconnect Google Drive" : "Connect Google Drive"}
                </button>
              </div>
              <p className="field-hint">You'll come back here and the import will continue.</p>
            </div>
          ) : null}

          {notice ? <p className="settings-status" role="status">{notice}</p> : null}
          {error ? <p className="inline-notice kind-error" role="alert">{error}</p> : null}
          <div className="settings-actions">
            <button
              type="button"
              disabled={nothingToAdd || busy || needDriveConnect || detection.web.length > MAX_URLS}
              onClick={() => void start()}
            >
              {busy ? "Starting…" : "Read recipes"}
            </button>
          </div>
          <p className="field-hint add-tips">
            Importing a Google Drive folder? Paste its link above, or right-click it in Drive → Download and drop the .zip here.
          </p>
        </>
      ) : null}

      {phase === "running" ? (
        <>
          <h2>Reading your recipes…</h2>
          <progress className="smart-progress" max={100} value={job?.percent ?? 0} aria-label="Import progress" />
          <p role="status" aria-live="polite">
            Item {Math.min((job?.files_done ?? 0) + 1, job?.files_total ?? 1)} of {job?.files_total ?? "…"}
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
          {items.length ? (
            <div className="smart-toolbar">
              <button type="button" className="text-btn" onClick={() => setAll(() => true)}>Select all</button>
              <button type="button" className="text-btn" onClick={() => setAll(() => false)}>Select none</button>
              <button type="button" className="text-btn" onClick={() => setAll((i) => i.selected)}>Recommended</button>
            </div>
          ) : null}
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
                      <p className="field-hint smart-source">
                        {item.source_file} · {item.ingredient_count} ingredient{item.ingredient_count === 1 ? "" : "s"}
                      </p>
                      {item.image_url ? (
                        <div className="smart-review-image">
                          <RecipeImage recipe={{ title: item.title, image: item.image_url, thumb: item.image_url }} variant="thumb" />
                          <label className="check-row">
                            <input
                              type="checkbox"
                              checked={edit.useImage}
                              onChange={(e) => setEdits({ ...edits, [item.id]: { ...edit, useImage: e.target.checked } })}
                            />
                            Use this image
                            <span className="field-hint">Linked from the source; it isn't copied.</span>
                          </label>
                        </div>
                      ) : null}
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
                    <button type="button" className="text-btn" aria-expanded={preview[item.id] !== undefined} onClick={() => void togglePreview(item.id)}>
                      {preview[item.id] !== undefined ? "Hide text" : "Preview"}
                    </button>
                  </div>
                  {preview[item.id] !== undefined ? <pre className="smart-preview">{preview[item.id] ?? "Loading…"}</pre> : null}
                </li>
              );
            })}
          </ul>
          {notImported.length ? (
            <details className="smart-problems" open={items.length === 0}>
              <summary>{notImported.length} item(s) won't be imported</summary>
              <ul>
                {notImported.map((p) => (
                  <li key={`${p.path}-${p.reason}`}>{p.path} — {p.reason}</li>
                ))}
              </ul>
            </details>
          ) : null}
          {error ? <p className="inline-notice kind-error" role="alert">{error}</p> : null}
          <div className="settings-actions">
            {items.length ? (
              <button type="button" disabled={!chosen.length || busy} onClick={() => void commit()}>
                {busy ? "Importing…" : `Import ${chosen.length} selected`}
              </button>
            ) : null}
            <button type="button" className="text-btn" onClick={reset}>{items.length ? "Start over" : "Back"}</button>
          </div>
        </>
      ) : null}

      {phase === "done" && summary ? (
        <>
          <h2>Import finished</h2>
          <p role="status">
            <strong>{summary.imported.length}</strong> imported · <strong>{summary.not_selected}</strong> left out ·{" "}
            <strong>{summary.failed.length}</strong> failed · <strong>{summary.skipped.length}</strong> not imported
          </p>
          {summary.imported.length ? (
            <>
              <h3>Added to your library</h3>
              <ul className="add-imported-list">
                {summary.imported.map((r) => (
                  <li key={r.id}>
                    <span className="add-imported-title">{r.title}</span>
                    {r.needs_check > 0 ? (
                      <span className="field-hint">
                        {r.needs_check} ingredient line{r.needs_check === 1 ? "" : "s"} to check
                      </span>
                    ) : null}
                    <span className="add-imported-actions">
                      <button type="button" className="text-btn" onClick={() => void openRecipe(r.recipe_id, false)}>
                        Open
                      </button>
                      {r.needs_check > 0 ? (
                        <button type="button" className="text-btn" onClick={() => void openRecipe(r.recipe_id, true)}>
                          Fix now
                        </button>
                      ) : null}
                    </span>
                  </li>
                ))}
              </ul>
            </>
          ) : null}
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
              <summary>Not imported</summary>
              <ul>
                {summary.skipped.map((p) => (
                  <li key={`${p.path}-${p.reason}`}>{p.path} — {p.reason}</li>
                ))}
              </ul>
            </details>
          ) : null}
          {error ? <p className="inline-notice kind-error" role="alert">{error}</p> : null}
          <div className="settings-actions">
            <Link to="/library" className="primary-link-btn">Open your library</Link>
            <button type="button" className="text-btn" onClick={reset}>Add more</button>
          </div>
        </>
      ) : null}

      {opened ? (
        <RecipeDrawer
          key={opened.nonce}
          recipe={opened.recipe}
          onClose={() => setOpened(null)}
          persistEdits
          marksEnabled
          startInEdit={opened.edit}
          onUpdated={(next) => setOpened((o) => (o ? { ...o, recipe: next } : o))}
        />
      ) : null}
    </div>
  );
}
