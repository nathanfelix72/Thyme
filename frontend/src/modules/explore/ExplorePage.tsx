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
import "../budget/budget.css"; // the cards, rows and buttons Budget and My pantry use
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
      <div className="page-panel budget-page explore-page">
        <header className="explore-head">
          <p className="eyebrow">Explore</p>
          <div className="explore-head__row">
            <h1>{greeting(displayName)}</h1>
            <div className="explore-head__actions">
              <Link to="/upload" className="budget-btn budget-btn--quiet">＋ Add recipes</Link>
            </div>
          </div>
          <p>Find something to cook tonight.</p>
        </header>
        <ThisWeekCard />
        <div className="explore-pair">
          <LeftoversStrip />
          <SavedForLater />
        </div>
        <YouMightLike />
        <AskThyme />
      </div>
    </AuthGate>
  );
}
