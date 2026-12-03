import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../../auth/AuthContext";
import { apiFetch, PROFILE_UPDATED_EVENT } from "../../lib/api";
import { AuthGate } from "../rag/AuthGate";
import { AskThyme } from "./AskThyme";
import { LeftoversStrip } from "./LeftoversStrip";
import { ThisWeekCard } from "./ThisWeekCard";
import { SavedForLater } from "./SavedForLater";
import { YouMightLike } from "./YouMightLike";
import { clearOldFindChats, greeting } from "./exploreView";
import "./explore.css";

/**
 * Explore: the signed-in home page. A greeting with this week's plan, leftovers to use up, picks you might
 * like, and the Ask Thyme chat (which keeps nothing: the conversation lives in the page).
 */
export function ExplorePage() {
  const { ready, signedIn } = useAuth();
  const [displayName, setDisplayName] = useState<string | null>(null);

  // The old Find page saved its chats in this browser; they're gone from the app now, so don't leave them lying around.
  useEffect(() => {
    try { clearOldFindChats(localStorage); } catch { /* storage unavailable: nothing to clear */ }
  }, []);

  useEffect(() => {
    if (!ready || !signedIn) return;
    let cancelled = false;
    apiFetch("/api/settings")
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => { if (!cancelled && data) setDisplayName(data.display_name || null); })
      .catch(() => undefined);
    function onProfile(event: Event) {
      setDisplayName((event as CustomEvent<{ displayName: string | null }>).detail.displayName);
    }
    window.addEventListener(PROFILE_UPDATED_EVENT, onProfile);
    return () => { cancelled = true; window.removeEventListener(PROFILE_UPDATED_EVENT, onProfile); };
  }, [ready, signedIn]);

  return (
    <AuthGate eyebrow="Explore" title="What sounds good tonight?">
      <div className="explore-page">
        <header className="explore-head">
          <div>
            <p className="eyebrow">Explore</p>
            <h1>{greeting(displayName)}</h1>
            <p className="lede">Find something to cook tonight.</p>
            <Link to="/upload" className="text-btn explore-import-link">＋ Add recipes</Link>
          </div>
          <ThisWeekCard />
        </header>
        <LeftoversStrip />
        <SavedForLater />
        <YouMightLike />
        <AskThyme />
      </div>
    </AuthGate>
  );
}
