import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import ReactMarkdown from "react-markdown";
import { Link } from "react-router-dom";
import { useAuth } from "../../auth/AuthContext";
import { apiFetch } from "../../lib/api";
import { errorDetail } from "../rag/helpers";
import { IngredientTypeahead, useIngredientOptions } from "../rag/IngredientTypeahead";
import { pantryStatus } from "../rag/pantryStatus";
import { RecipeDrawer } from "../rag/RecipeDrawer";
import { RatingBadge } from "../rag/RecipeMarks";
import { useRecipeMarks } from "../rag/useRecipeMarks";
import type { Recipe, SearchHit } from "../rag/types";
import { ExploreRecipeCard } from "./ExploreRecipeCard";
import { SUGGESTIONS, chatHistory } from "./exploreView";
import "./explore.css";

type TurnCitation = { number: number; title: string; sourceDoc: string | null; sourceUrl: string | null; pageStart: number | null; pageEnd: number | null };
type Turn = { id: number; role: "user" | "assistant"; text: string; hits?: SearchHit[]; citations?: TurnCitation[] };
type PantryItem = { id: string; name: string; kind?: string | null };

function safeSourceUrl(value: string | null) {
  try {
    const url = new URL(value || "");
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : undefined;
  } catch { return undefined; }
}

const STORAGE_KEY = "askthyme.conversation";
const PREVIOUS_STORAGE_KEY = "askthyme.previousConversation";
// After this long with no new turn, the conversation is archived and cleared so
// context doesn't grow forever — "Resume previous conversation" brings it back.
const IDLE_TIMEOUT_MS = 2 * 60 * 1000;

function readTurns(key: string): Turn[] {
  try {
    const saved = localStorage.getItem(key);
    return saved ? JSON.parse(saved) : [];
  } catch {
    return [];
  }
}

/**
 * "Ask Thyme": the recipe chat. Same search and refinement as the old Find page (same backend call, same filters,
 * same allergen hiding, the earlier turns sent as context), restyled. The conversation is kept in localStorage
 * so it survives a reload; "New search" clears it and starts fresh. Going quiet for a while archives it the
 * same way (see IDLE_TIMEOUT_MS below), and "Resume previous conversation" brings it back.
 */
export function AskThyme() {
  const { userId } = useAuth();
  const marks = useRecipeMarks();
  const [turns, setTurns] = useState<Turn[]>(() => readTurns(STORAGE_KEY));
  const [previousTurns, setPreviousTurns] = useState<Turn[]>(() => readTurns(PREVIOUS_STORAGE_KEY));
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [moreFilters, setMoreFilters] = useState(false);
  const [includeIngredients, setIncludeIngredients] = useState<string[]>([]);
  const [excludeIngredients, setExcludeIngredients] = useState<string[]>([]);
  const [pantryItems, setPantryItems] = useState<PantryItem[]>([]);
  const [requirePantryMatch, setRequirePantryMatch] = useState(false);
  const [pantryOnly, setPantryOnly] = useState(false);
  const [pantryMissingMax, setPantryMissingMax] = useState(0);
  const [maxTime, setMaxTime] = useState("");
  const [difficulty, setDifficulty] = useState("");
  const [cuisine, setCuisine] = useState("");
  const [web, setWeb] = useState(true);
  const [selected, setSelected] = useState<Recipe | null>(null);
  const [selectedOwner, setSelectedOwner] = useState<"me" | "shared">("me");
  const [makingMine, setMakingMine] = useState(false);
  const [startInEdit, setStartInEdit] = useState(false);
  // Id of a copy made via "Make it my own" this session: its edits are saved for real.
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const ingredientOptions = useIngredientOptions();
  const threadRef = useRef<HTMLDivElement>(null);
  const composerRef = useRef<HTMLFormElement>(null);
  const generation = useRef(0);  // bumped by "New search", so an answer still on its way doesn't land in the fresh thread

  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(turns));
    } catch {
      // localStorage might be full or disabled
    }
  }, [turns]);

  // Idle timeout: no new turn for IDLE_TIMEOUT_MS archives the conversation and clears it.
  useEffect(() => {
    if (turns.length === 0) return;
    const timer = setTimeout(() => {
      setPreviousTurns(turns);
      try {
        localStorage.setItem(PREVIOUS_STORAGE_KEY, JSON.stringify(turns));
      } catch {
        // localStorage might be full or disabled
      }
      setTurns([]);
    }, IDLE_TIMEOUT_MS);
    return () => clearTimeout(timer);
  }, [turns]);

  function resumePrevious() {
    setTurns(previousTurns);
  }

  useEffect(() => {
    apiFetch("/api/pantry")
      .then(async (response) => {
        if (!response.ok) return;
        const data = await response.json();
        setPantryItems(((data.items || []) as PantryItem[]).filter((item) => item.kind !== "leftover"));
      })
      .catch(() => {
        // Pantry filtering is optional; Explore still works if it cannot load.
      });
  }, [userId]);

  // Newest message in view, and the message box too.
  useEffect(() => {
    const thread = threadRef.current;
    if (thread) thread.scrollTop = thread.scrollHeight;
    if (turns.length > 0 || busy) composerRef.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [turns, busy]);

  function newSearch() {
    generation.current += 1;
    setTurns([]); setMessage(""); setError(""); setSelected(null); setBusy(false);
  }

  async function onMakeMine(recipe: Recipe) {
    setMakingMine(true);
    setError("");
    try {
      const res = await apiFetch(`/api/recipes/shared/${encodeURIComponent(recipe.recipe_id)}/make-my-own`, { method: "POST" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not copy that recipe"));
      setSelectedOwner("me");
      setStartInEdit(false);
      setCopiedId((data as Recipe).recipe_id);
      setSelected(data as Recipe);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not copy that recipe");
    } finally {
      setMakingMine(false);
    }
  }

  async function send(text: string) {
    const prompt = text.trim();
    if (!prompt || busy) return;
    const mine = generation.current;
    setBusy(true);
    setError("");
    setMessage("");
    const userTurn: Turn = { id: Date.now(), role: "user", text: prompt };
    setTurns((prev) => [...prev, userTurn]);
    try {
      const res = await apiFetch("/api/rag/recommend", {
        method: "POST",
        body: JSON.stringify({
          message: prompt,
          limit: 4,
          filters: {
            include_ingredient_ids: includeIngredients,
            exclude_ingredient_ids: excludeIngredients,
            require_pantry_match: requirePantryMatch,
            pantry_only: pantryOnly,
            pantry_missing_max: pantryMissingMax,
            max_time_minutes: maxTime ? Number(maxTime) : null,
            difficulty: difficulty || null,
            cuisine: cuisine.trim() || null,
            query: prompt,
            include_library: true,
            include_web: web,
            limit: 8,
          },
          history: chatHistory(turns),  // the earlier turns, so "make it vegetarian" refines the last answer
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(errorDetail(data, "Couldn't find recipes"));
      const pantryNote = Array.isArray(data.pantry_updates) && data.pantry_updates.length
        ? `\n\nPantry updated: ${data.pantry_updates.map((item: { operation: string; name: string }) => `${item.operation} ${item.name}`).join(", ")}.`
        : "";
      const hits = (data.matches || []) as SearchHit[];
      const citations: TurnCitation[] = hits.flatMap((hit, index) => {
        const recipe = hit.recipe;
        if (!recipe.source_doc && !recipe.source_url) return [];
        return [{
          number: index + 1,
          title: recipe.title,
          sourceDoc: recipe.source_doc,
          sourceUrl: recipe.source_url,
          pageStart: recipe.source_page_start ?? null,
          pageEnd: recipe.source_page_end ?? null,
        }];
      });
      if (data.pantry_updates?.length) {
        const pantryResponse = await apiFetch("/api/pantry");
        if (pantryResponse.ok) {
          const pantryData = await pantryResponse.json();
          setPantryItems(((pantryData.items || []) as PantryItem[]).filter((item) => item.kind !== "leftover"));
        }
      }
      if (mine !== generation.current) return;  // "New search" was pressed while this was on its way
      setTurns((prev) => [...prev, {
        id: Date.now() + 1,
        role: "assistant",
        text: (data.answer || "Here are the closest matches I found.") + pantryNote,
        hits,
        citations,
      }]);
    } catch (err) {
      if (mine === generation.current) setError(err instanceof Error ? err.message : "Couldn't find recipes");
    } finally {
      if (mine === generation.current) setBusy(false);
    }
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    void send(message);
  }

  const noPantry = pantryItems.length === 0;
  return (
    <section className="budget-card explore-card explore-ask" aria-label="Ask Thyme">
      <div className="budget-card__head explore-ask-head">
        <h2>Ask Thyme</h2>
        <div className="explore-ask-head-actions">
          {turns.length === 0 && previousTurns.length > 0 ? (
            <button type="button" className="budget-btn budget-btn--quiet" onClick={resumePrevious}>
              ↻ Resume previous conversation
            </button>
          ) : null}
          <button type="button" className="budget-btn budget-btn--quiet" onClick={newSearch} disabled={turns.length === 0 && !busy && !message}>↺ New search</button>
        </div>
      </div>
      <p className="explore-card__sub">Search your library and the Thyme library in plain words</p>

      <div className="explore-thread" ref={threadRef} aria-live="polite">
        {turns.length === 0 && !busy ? (
          <p className="explore-thread-empty">Tell me what you have or what you're craving</p>
        ) : null}
        {turns.map((turn) => (
          <article key={turn.id} className={`explore-turn explore-turn-${turn.role}`}>
            <div className={`explore-bubble${turn.role === "assistant" ? " explore-bubble-markdown" : ""}`}>
              {turn.role === "assistant" ? <ReactMarkdown>{turn.text}</ReactMarkdown> : turn.text}
            </div>
            {turn.citations?.length ? (
              <ol className="chat-citations" aria-label="Sources used in this answer">
                {turn.citations.map((citation) => {
                  const sourceUrl = safeSourceUrl(citation.sourceUrl);
                  const page = citation.pageStart ? citation.pageEnd && citation.pageEnd !== citation.pageStart ? `, pp. ${citation.pageStart}–${citation.pageEnd}` : `, p. ${citation.pageStart}` : "";
                  return (
                    <li key={`${citation.number}-${citation.title}`}>
                      <span className="chat-citation-number">[{citation.number}]</span>
                      <span>{citation.sourceDoc ? `${citation.sourceDoc}${page}` : citation.title}</span>
                      {sourceUrl ? <a href={sourceUrl} target="_blank" rel="noopener noreferrer">Original source ↗</a> : null}
                    </li>
                  );
                })}
              </ol>
            ) : null}
            {turn.hits?.length ? (
              <div className="explore-results">
                {turn.hits.map((hit) => (
                  <ExploreRecipeCard key={hit.recipe.recipe_id} recipe={hit.recipe} reason={hit.reason}
                    bookmarkOwner={hit.origin === "web" ? undefined : hit.recipe_owner ?? "me"}
                    source={hit.origin === "web" ? "Web" : hit.recipe_owner === "shared" ? "Thyme library" : "Your library"}
                    onOpen={() => { setSelectedOwner(hit.recipe_owner ?? "me"); setStartInEdit(false); setSelected(hit.recipe); }}
                    meta={<>
                      <span>{hit.recipe.total_time_minutes ? `${hit.recipe.total_time_minutes} min` : "Time varies"}{hit.recipe.cuisine ? ` · ${hit.recipe.cuisine}` : ""}</span>
                      <RatingBadge rating={marks.ratingOf(hit.recipe.recipe_id, hit.recipe_owner ?? "me")} />
                      {hit.pantry_missing != null ? (
                        <span className={`pantry-status ${hit.pantry_missing.length ? "is-missing" : "is-complete"}`}>
                          {hit.pantry_missing.length ? pantryStatus(hit.pantry_missing) : `✓ ${pantryStatus([])}`}
                        </span>
                      ) : null}
                      {hit.pantry_matches?.length ? <span className="pantry-match-note">Uses your pantry: {hit.pantry_matches.join(", ")}</span> : null}
                    </>} />
                ))}
              </div>
            ) : null}
          </article>
        ))}
        {busy ? <div className="chat-thinking"><span className="thinking-dot" /> Filtering recipes and choosing a match…</div> : null}
        {error ? <p className="chat-error" role="alert">{error}</p> : null}
      </div>

      <div className="explore-ask-row">
        <span className="explore-ask-label">Try</span>
        <div className="explore-suggestions" aria-label="Suggestions">
          {SUGGESTIONS.map((suggestion) => (
            <button key={suggestion} type="button" disabled={busy} onClick={() => void send(suggestion)}>{suggestion}</button>
          ))}
        </div>
      </div>

      <form className="explore-composer" ref={composerRef} onSubmit={onSubmit}>
        <textarea
          value={message}
          onChange={(e) => setMessage(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send(message); } }}
          placeholder="Tell me what you have or what you're craving"
          rows={2}
          disabled={busy}
          aria-label="Tell me what you have or what you're craving"
        />
        <button type="submit" className="budget-btn explore-send" disabled={busy || !message.trim()}>{busy ? "Finding…" : "Send"}</button>
      </form>
      <div className="explore-ask-row">
        <span className="explore-ask-label">Filters</span>
        <div className="explore-filters" role="group" aria-label="Filters">
          <label className={`explore-chip${pantryOnly && !noPantry ? " is-on" : ""}${noPantry ? " is-disabled" : ""}`}>
            <input type="checkbox" checked={pantryOnly && !noPantry} onChange={(e) => setPantryOnly(e.target.checked)} disabled={busy || noPantry} />
            Only what's in my pantry
          </label>
          {pantryOnly && !noPantry ? (
            <label className="explore-chip">
              Missing up to
              <select value={pantryMissingMax} onChange={(e) => setPantryMissingMax(Number(e.target.value))} disabled={busy} aria-label="Missing ingredients allowed">
                <option value={0}>0 items</option>
                <option value={1}>1 item</option>
                <option value={2}>2 items</option>
              </select>
            </label>
          ) : null}
          <label className="explore-chip">
            Ready within
            <input type="number" min={1} value={maxTime} onChange={(e) => setMaxTime(e.target.value)} placeholder="any" disabled={busy} aria-label="Ready within minutes" />
            min
          </label>
          <label className="explore-chip">
            <select value={difficulty} onChange={(e) => setDifficulty(e.target.value)} disabled={busy} aria-label="Difficulty">
              <option value="">Any difficulty</option>
              <option value="easy">Easy</option>
              <option value="medium">Medium</option>
              <option value="hard">Hard</option>
            </select>
          </label>
          <label className="explore-chip">
            <input value={cuisine} onChange={(e) => setCuisine(e.target.value)} placeholder="Any cuisine" disabled={busy} aria-label="Cuisine" />
          </label>
          <label className={`explore-chip${web ? " is-on" : ""}`}>
            <input type="checkbox" checked={web} onChange={(e) => setWeb(e.target.checked)} disabled={busy} />
            Search the web
          </label>
          <button type="button" className={`explore-chip explore-chip-button${moreFilters ? " is-on" : ""}`} onClick={() => setMoreFilters((v) => !v)} aria-expanded={moreFilters}>
            More filters {moreFilters ? "−" : "+"}
          </button>
        </div>
      </div>
      {noPantry ? <p className="explore-hint">Your pantry is empty, so there's nothing to match yet. <Link to="/pantry">Add what you have</Link> to use the pantry filter.</p> : null}
      {moreFilters ? (
        <div className="explore-more-filters">
          <label className="check-row">
            <input type="checkbox" checked={requirePantryMatch} onChange={(e) => setRequirePantryMatch(e.target.checked)} disabled={busy || noPantry} />
            Only recipes using at least one pantry ingredient
          </label>
          <label>Must include<IngredientTypeahead options={ingredientOptions} selected={includeIngredients} onChange={setIncludeIngredients} placeholder="Find an ingredient…" disabled={busy} strictSelection valueMode="id" /></label>
          <label>Exclude<IngredientTypeahead options={ingredientOptions} selected={excludeIngredients} onChange={setExcludeIngredients} placeholder="Find an ingredient…" disabled={busy} strictSelection valueMode="id" /></label>
          <p className="explore-hint">Salt, pepper, water, oil, butter, sugar, flour and optional ingredients never count as missing.</p>
        </div>
      ) : null}

      <RecipeDrawer
        recipe={selected}
        onClose={() => setSelected(null)}
        marksEnabled
        marksOwner={selectedOwner}
        readOnly={selectedOwner === "shared"}
        makingMine={makingMine}
        startInEdit={startInEdit}
        persistEdits={Boolean(selected && selected.recipe_id === copiedId)}
        onUpdated={(next) => setSelected(next)}
        onMakeMine={(recipe) => void onMakeMine(recipe)}
      />
    </section>
  );
}
