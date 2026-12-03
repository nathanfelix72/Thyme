import { useState } from "react";
import type { FormEvent } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import {
  autoSignIn,
  confirmSignIn,
  confirmSignUp,
  resendSignUpCode,
  signIn,
  signUp,
} from "aws-amplify/auth";
import { useAuth } from "../auth/AuthContext";
import { cognitoConfigured } from "../lib/amplify";

type Mode = "signin" | "signup" | "confirm" | "newpassword";

export function Login() {
  const { refresh, signedIn } = useAuth();
  const navigate = useNavigate();
  // The landing page's "Sign up" arrives with ?mode=signup.
  const { search } = useLocation();
  const asked: Mode = new URLSearchParams(search).get("mode") === "signup" ? "signup" : "signin";
  const [mode, setMode] = useState<Mode>(asked);
  const [seen, setSeen] = useState(search);
  if (seen !== search) {
    setSeen(search);
    setMode(asked);
  }
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [code, setCode] = useState("");
  const [status, setStatus] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (!cognitoConfigured) {
    return (
      <section className="account-page">
        <div className="account-card account-card-message">
          <p className="eyebrow">Account</p>
          <h1>Login is not available yet</h1>
          <p className="account-copy">Cognito is not configured in this build.</p>
        </div>
      </section>
    );
  }

  if (signedIn) {
    return (
      <section className="account-page">
        <div className="account-card account-card-message">
          <p className="eyebrow">You’re all set</p>
          <h1>You are signed in</h1>
          <p className="account-copy"><Link to="/ai-settings">Go to AI settings</Link></p>
        </div>
      </section>
    );
  }

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setStatus(null);
    try {
      if (mode === "signin") {
        const result = await signIn({ username: email.trim(), password });
        if (result.nextStep.signInStep === "CONFIRM_SIGN_IN_WITH_NEW_PASSWORD_REQUIRED") {
          setMode("newpassword");
          setStatus("Enter a new password to finish setting up your admin account.");
          return;
        }
        if (result.nextStep.signInStep === "DONE") {
          await refresh();
          navigate("/plan");
          return;
        }
        setStatus(`Extra step required: ${result.nextStep.signInStep}`);
        return;
      }
      if (mode === "newpassword") {
        await confirmSignIn({ challengeResponse: newPassword });
        await refresh();
        navigate("/plan");
        return;
      }
      if (mode === "signup") {
        await signUp({
          username: email.trim(),
          password,
          options: {
            userAttributes: { email: email.trim() },
            // Lets us sign the new user in after they confirm their email,
            // without keeping the password around.
            autoSignIn: true,
          },
        });
        setMode("confirm");
        setStatus("Check your email for a confirmation code.");
        return;
      }
      const confirmed = await confirmSignUp({
        username: email.trim(),
        confirmationCode: code.trim(),
      });
      if (confirmed.nextStep.signUpStep === "COMPLETE_AUTO_SIGN_IN") {
        try {
          const signedInResult = await autoSignIn();
          if (signedInResult.nextStep.signInStep === "DONE") {
            await refresh();
            navigate("/setup");
            return;
          }
        } catch {
          // Auto sign-in only works in the same page session as sign-up;
          // fall through to the manual sign-in prompt below.
        }
      }
      setMode("signin");
      setStatus("Confirmed — you can sign in now.");
    } catch (err) {
      setStatus(err instanceof Error ? err.message : "Auth failed");
    } finally {
      setBusy(false);
    }
  }

  async function onResend() {
    setBusy(true);
    setStatus(null);
    try {
      await resendSignUpCode({ username: email.trim() });
      setStatus("Code resent.");
    } catch (err) {
      setStatus(err instanceof Error ? err.message : "Resend failed");
    } finally {
      setBusy(false);
    }
  }

  const title =
    mode === "signup"
      ? "Sign up"
      : mode === "confirm"
        ? "Confirm"
        : mode === "newpassword"
          ? "Set new password"
          : "Log in";

  const description =
    mode === "signup"
      ? "Create an account to start planning meals that fit your week."
      : mode === "confirm"
        ? "Enter the confirmation code we sent to your email."
        : mode === "newpassword"
          ? "Choose a new password to finish setting up your account. Invited admins can enter their temporary password here."
          : "Welcome back. Sign in to pick up where you left off.";

  return (
    <section className="account-page">
      <div className="account-card">
        <aside className="account-aside">
          <span className="account-aside-kicker">A little more ease, every day</span>
          <div className="account-aside-illustration" aria-hidden="true">
            <span className="account-sprig sprig-a" />
            <span className="account-sprig sprig-b" />
            <span className="account-sprig sprig-c" />
            <span className="account-sun" />
          </div>
          <h2>Good food.<br />Fewer loose ends.</h2>
          <p>Keep the recipes, plans, and little details of your week in one welcoming place.</p>
          <div className="account-aside-footer"><span /> Recipes · Plans · Groceries</div>
        </aside>

        <div className="account-main">
          <p className="eyebrow">Your Thyme account</p>
          <h1>{title}</h1>
          <p className="account-copy">{description}</p>

          {mode === "signin" || mode === "signup" ? (
            <div className="account-tabs" role="tablist" aria-label="Account action">
              <button
                type="button"
                role="tab"
                aria-selected={mode === "signin"}
                className={mode === "signin" ? "is-active" : ""}
                onClick={() => {
                  setMode("signin");
                  setStatus(null);
                }}
              >
                Log in
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={mode === "signup"}
                className={mode === "signup" ? "is-active" : ""}
                onClick={() => {
                  setMode("signup");
                  setStatus(null);
                }}
              >
                Sign up
              </button>
            </div>
          ) : null}

          <form className="settings-form account-form" onSubmit={onSubmit}>
            {mode !== "newpassword" ? (
              <label>
                Email
                <input
                  type="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  required
                  autoComplete="username"
                />
              </label>
            ) : null}

            {mode === "signin" || mode === "signup" ? (
              <label>
                Password
                <span className="password-control">
                  <input
                    type={showPassword ? "text" : "password"}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    required
                    minLength={8}
                    autoComplete={mode === "signin" ? "current-password" : "new-password"}
                  />
                  <button
                    type="button"
                    className="password-visibility"
                    onClick={() => setShowPassword((visible) => !visible)}
                    aria-label={showPassword ? "Hide password" : "Show password"}
                    aria-pressed={showPassword}
                    title={showPassword ? "Hide password" : "Show password"}
                  >
                    {showPassword ? (
                      <svg viewBox="0 0 24 24" aria-hidden="true">
                        <path d="M3 3l18 18M10.6 10.7a2 2 0 002.7 2.7M9.9 5.2A10.8 10.8 0 0112 5c5.2 0 8.5 4.2 9.5 6-.4.8-1.4 2.1-3 3.4M6.2 6.3C3.9 7.8 2.8 10 2.5 11c1 1.8 4.3 6 9.5 6 1 0 2-.2 2.8-.5" />
                      </svg>
                    ) : (
                      <svg viewBox="0 0 24 24" aria-hidden="true">
                        <path d="M2.5 12S5.8 6 12 6s9.5 6 9.5 6-3.3 6-9.5 6-9.5-6-9.5-6z" />
                        <circle cx="12" cy="12" r="2.5" />
                      </svg>
                    )}
                  </button>
                </span>
              </label>
            ) : null}

            {mode === "newpassword" ? (
              <label>
                New password
                <span className="password-control">
                  <input
                    type={showPassword ? "text" : "password"}
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                    required
                    minLength={8}
                    autoComplete="new-password"
                  />
                  <button
                    type="button"
                    className="password-visibility"
                    onClick={() => setShowPassword((visible) => !visible)}
                    aria-label={showPassword ? "Hide password" : "Show password"}
                    aria-pressed={showPassword}
                    title={showPassword ? "Hide password" : "Show password"}
                  >
                    {showPassword ? (
                      <svg viewBox="0 0 24 24" aria-hidden="true">
                        <path d="M3 3l18 18M10.6 10.7a2 2 0 002.7 2.7M9.9 5.2A10.8 10.8 0 0112 5c5.2 0 8.5 4.2 9.5 6-.4.8-1.4 2.1-3 3.4M6.2 6.3C3.9 7.8 2.8 10 2.5 11c1 1.8 4.3 6 9.5 6 1 0 2-.2 2.8-.5" />
                      </svg>
                    ) : (
                      <svg viewBox="0 0 24 24" aria-hidden="true">
                        <path d="M2.5 12S5.8 6 12 6s9.5 6 9.5 6-3.3 6-9.5 6-9.5-6-9.5-6z" />
                        <circle cx="12" cy="12" r="2.5" />
                      </svg>
                    )}
                  </button>
                </span>
              </label>
            ) : null}

            {mode === "confirm" ? (
              <label>
                Confirmation code
                <input
                  value={code}
                  onChange={(e) => setCode(e.target.value)}
                  required
                  autoComplete="one-time-code"
                />
              </label>
            ) : null}

            <div className="settings-actions account-actions">
              <button type="submit" disabled={busy}>
                {busy
                  ? "Please wait…"
                  : mode === "signin"
                    ? "Log in"
                    : mode === "signup"
                      ? "Create account"
                      : mode === "newpassword"
                        ? "Save password"
                        : "Confirm email"}
                {!busy && mode !== "confirm" && mode !== "newpassword" ? (
                  <span aria-hidden="true">→</span>
                ) : null}
              </button>
              {mode === "confirm" ? (
                <button
                  type="button"
                  className="account-resend"
                  disabled={busy}
                  onClick={onResend}
                >
                  Resend code
                </button>
              ) : null}
            </div>
          </form>
          {status ? (
            <p className="account-status" role="status">
              {status}
            </p>
          ) : null}
          {mode === "signup" ? (
            <p className="account-email-note">
              We’ll send a confirmation code to your email to finish creating your account.
            </p>
          ) : null}
          <p className="account-privacy">Your account details stay private and secure.</p>
          <p className="account-admin-note">
            Invited admins: use the temporary password from email, then choose a new one.
          </p>
        </div>
      </div>
    </section>
  );
}
