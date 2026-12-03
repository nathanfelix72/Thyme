import { useState } from "react";
import type { FormEvent } from "react";
import { apiFetch } from "../../lib/api";

export type GoogleAppStatus = {
  configured: boolean;
  connected: boolean;
  email: string | null;
  redirect_uri: string;
  can_configure: boolean;
};

/** One-time Google OAuth client guide + credentials form.
 *  Shared by the Plan page (#google-setup) and the /setup wizard's Calendar step. */
export function GoogleSetupGuide({
  id,
  redirectUri,
  configured,
  busy = false,
  hideHeading = false,
  onBusyChange,
  onSaved,
  onError,
  onCancel,
}: {
  id?: string;
  redirectUri: string;
  configured: boolean;
  busy?: boolean;
  hideHeading?: boolean;
  onBusyChange?: (busy: boolean) => void;
  onSaved: (status: GoogleAppStatus) => void;
  onError: (message: string | null) => void;
  /** Shown only once Google is already configured. */
  onCancel?: () => void;
}) {
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [copied, setCopied] = useState(false);

  async function onSave(event: FormEvent) {
    event.preventDefault();
    onBusyChange?.(true);
    onError(null);
    try {
      const res = await apiFetch("/api/calendar/google/app-credentials", {
        method: "PUT",
        body: JSON.stringify({
          client_id: clientId.trim(),
          client_secret: clientSecret.trim(),
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Could not save credentials");
      setClientSecret("");
      onSaved(data as GoogleAppStatus);
    } catch (err) {
      onError(err instanceof Error ? err.message : "Save failed");
    } finally {
      onBusyChange?.(false);
    }
  }

  async function copyRedirectUri() {
    try {
      await navigator.clipboard.writeText(redirectUri);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      onError("Could not copy — select the redirect URI and copy manually.");
    }
  }

  return (
    <div className="plan-setup" id={id}>
      {!hideHeading && <h2>One-time Google setup</h2>}
      <p>
        Google requires a free OAuth client for this app (same idea as
        Cognito). Do this once; after that everyone just clicks{" "}
        <strong>Connect Google Calendar</strong> and signs in with Gmail.
      </p>
      <ol className="plan-setup-steps">
        <li>
          Open{" "}
          <a
            href="https://console.cloud.google.com/apis/credentials"
            target="_blank"
            rel="noreferrer"
          >
            Google Cloud → Credentials
          </a>{" "}
          (create a project if prompted).
        </li>
        <li>
          Enable the{" "}
          <a
            href="https://console.cloud.google.com/apis/library/calendar-json.googleapis.com"
            target="_blank"
            rel="noreferrer"
          >
            Google Calendar API
          </a>
          .
        </li>
        <li>
          Configure the OAuth consent screen (External). Add your Gmail as
          a test user while the app is in testing.
        </li>
        <li>
          <em>Optional — only to import recipes from Google Drive:</em> also enable the{" "}
          <a
            href="https://console.cloud.google.com/apis/library/drive.googleapis.com"
            target="_blank"
            rel="noreferrer"
          >
            Google Drive API
          </a>{" "}
          in the same project, and on the consent screen's <strong>Data Access</strong> (Scopes) page add{" "}
          <code>https://www.googleapis.com/auth/drive.readonly</code>. While the app is in Testing, only the test
          users you added can use it.
        </li>
        <li>
          Create credentials → <strong>OAuth client ID</strong> → type{" "}
          <strong>Web application</strong>. Under Authorized redirect
          URIs, paste exactly:
          <div className="plan-redirect-row">
            <code className="plan-redirect-uri">{redirectUri}</code>
            <button
              type="button"
              className="text-btn"
              onClick={() => void copyRedirectUri()}
            >
              {copied ? "Copied" : "Copy"}
            </button>
          </div>
        </li>
        <li>Paste the Client ID and Client secret below, then Save.</li>
      </ol>

      <form className="settings-form" onSubmit={onSave}>
        <label>
          Client ID
          <input
            value={clientId}
            onChange={(e) => setClientId(e.target.value)}
            autoComplete="off"
            required
            placeholder="….apps.googleusercontent.com"
          />
        </label>
        <label>
          Client secret
          <input
            type="password"
            value={clientSecret}
            onChange={(e) => setClientSecret(e.target.value)}
            autoComplete="off"
            required
            placeholder="GOCSPX-…"
          />
        </label>
        <div className="settings-actions">
          <button type="submit" disabled={busy}>
            Save Google app setup
          </button>
          {configured && onCancel && (
            <button
              type="button"
              className="text-btn"
              disabled={busy}
              onClick={onCancel}
            >
              Cancel
            </button>
          )}
        </div>
      </form>
    </div>
  );
}
