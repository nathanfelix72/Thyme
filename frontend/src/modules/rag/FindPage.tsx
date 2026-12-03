import { useEffect, useState } from "react";
import type { FormEvent, SetStateAction } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../../auth/AuthContext";
import { apiFetch } from "../../lib/api";
import { AuthGate } from "./AuthGate";
import { errorDetail, previewText } from "./helpers";
import { IngredientTypeahead, useIngredientOptions } from "./IngredientTypeahead";
import { KeywordBadges } from "./KeywordBadges";
import { pantryStatus } from "./pantryStatus";
import { RecipeDrawer } from "./RecipeDrawer";
import { RecipeImage } from "./RecipeImage";
import { RatingBadge } from "./RecipeMarks";
import { useRecipeMarks } from "./useRecipeMarks";
import type { Recipe, SearchHit } from "./types";

type TurnCitation = { number: number; title: string; sourceDoc: string | null; sourceUrl: string | null; pageStart: number | null; pageEnd: number | null };
type Turn = { id: number; role: "user" | "assistant"; text: string; hits?: SearchHit[]; citations?: TurnCitation[] };
type PantryItem = { id: string; name: string; quantity: string | null; category: string | null };
type FindConversation = { id: string; title: string; updatedAt: number; turns: Turn[] };
type FindHistory = { conversations: FindConversation[]; activeId: string };

function newConversation(): FindConversation {
  return { id: typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`, title: "New chat", updatedAt: Date.now(), turns: [] };
}

function loadHistory(key: string): FindHistory {
  try {
    const parsed = JSON.parse(localStorage.getItem(key) || "null") as FindHistory | null;
    if (parsed && Array.isArray(parsed.conversations)) {
      const conversations = parsed.conversations.filter((item) => item && typeof item.id === "string" && Array.isArray(item.turns));
      if (conversations.length) return { conversations, activeId: conversations.some((item) => item.id === parsed.activeId) ? parsed.activeId : conversations[0].id };
    }
  } catch { /* Ignore malformed or unavailable browser history. */ }
  const initial = newConversation();
  return { conversations: [initial], activeId: initial.id };
}

function historyDate(value: number) {
  return new Date(value).toLocaleDateString([], { month: "short", day: "numeric" });
}

function safeSourceUrl(value: string | null) {
  try {
    const url = new URL(value || "");
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : undefined;
  } catch { return undefined; }
}

export function FindPage() {
  const { userId } = useAuth();
  const marks = useRecipeMarks();
  const storageKey = `thyme.find.conversations.${userId || "local"}`;
  const [history, setHistory] = useState<FindHistory>(() => loadHistory(storageKey));
  const { conversations, activeId } = history;
  const activeConversation = conversations.find((item) => item.id === activeId) || conversations[0];
  const turns = activeConversation?.turns || [];
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [advanced, setAdvanced] = useState(false);
  const [includeIngredients, setIncludeIngredients] = useState<string[]>([]);
  const [excludeIngredients, setExcludeIngredients] = useState<string[]>([]);
  const [pantryItems, setPantryItems] = useState<PantryItem[]>([]);
  const [requirePantryMatch, setRequirePantryMatch] = useState(false);
  const [pantryOnly, setPantryOnly] = useState(false);
  const [pantryMissingMax, setPantryMissingMax] = useState(0);
  const ingredientOptions = useIngredientOptions();
  const [maxTime, setMaxTime] = useState("");
  const [difficulty, setDifficulty] = useState("");
  const [cuisine, setCuisine] = useState("");
  const [web, setWeb] = useState(false);
  const [selected, setSelected] = useState<Recipe | null>(null);
  const [selectedOwner, setSelectedOwner] = useState<"me" | "shared">("me");
  const [makingMine, setMakingMine] = useState(false);
  const [startInEdit, setStartInEdit] = useState(false);
  // Id of a copy made via "Make it my own" this session: its edits are saved for real.
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    try { localStorage.setItem(storageKey, JSON.stringify(history)); }
    catch { /* Keep Find usable when browser storage is unavailable. */ }
  }, [history, storageKey]);

  useEffect(() => {
    apiFetch("/api/pantry")
      .then(async (response) => {
        if (!response.ok) return;
        const data = await response.json();
        setPantryItems(data.items || []);
      })
      .catch(() => {
        // Pantry filtering is optional; Find still works if it cannot load.
      });
  }, [userId]);

  function setTurns(action: SetStateAction<Turn[]>) {
    setHistory((previous) => ({
      ...previous,
      conversations: previous.conversations.map((conversation) => {
        if (conversation.id !== previous.activeId) return conversation;
        const nextTurns = typeof action === "function" ? action(conversation.turns) : action;
        const firstPrompt = nextTurns.find((turn) => turn.role === "user")?.text.trim();
        const title = conversation.title !== "New chat" || !firstPrompt ? conversation.title : firstPrompt.length > 42 ? `${firstPrompt.slice(0, 39)}…` : firstPrompt;
        return { ...conversation, turns: nextTurns, title, updatedAt: Date.now() };
      }).sort((left, right) => right.updatedAt - left.updatedAt),
    }));
  }

  function startNewChat() {
    if (busy) return;
    const conversation = newConversation();
    setHistory((previous) => ({ conversations: [conversation, ...previous.conversations], activeId: conversation.id }));
    setMessage(""); setError(""); setSelected(null);
  }

  function selectConversation(id: string) {
    if (busy || id === activeId) return;
    setHistory((previous) => ({ ...previous, activeId: id }));
    setMessage(""); setError(""); setSelected(null);
  }

  async function onMakeMine(recipe: Recipe) {
    setMakingMine(true);
    setError("");
    try {
      const res = await apiFetch(`/api/recipes/shared/${encodeURIComponent(recipe.recipe_id)}/make-my-own`, { method: "POST" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not copy that recipe"));
      setSelectedOwner("me");
      setStartInEdit(true);
      setCopiedId((data as Recipe).recipe_id);
      setSelected(data as Recipe);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not copy that recipe");
    } finally {
      setMakingMine(false);
    }
  }

  async function onSend(event: FormEvent) {
    event.preventDefault();
    const prompt = message.trim();
    if (!prompt || busy) return;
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
          history: turns.slice(-12).map(({ role, text }) => ({ role, content: text.slice(0, 12000) })),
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
          setPantryItems(pantryData.items || []);
        }
      }
      setTurns((prev) => [...prev, {
        id: Date.now() + 1,
        role: "assistant",
        text: (data.answer || "Here are the closest matches I found.") + pantryNote,
        hits,
        citations,
      }]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't find recipes");
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthGate eyebrow="Find" title="What sounds good?">
      <div className="find-workspace">
        <aside className="find-history-sidebar" aria-label="Find chat history">
          <div className="find-history-top">
            <p className="eyebrow">Find</p>
            <h2>Chat history</h2>
            <button type="button" className="find-new-chat" onClick={startNewChat}>＋ New chat</button>
          </div>
          <nav className="find-history-list" aria-label="Conversations">
            {conversations.map((conversation) => <button type="button" key={conversation.id} className={`find-history-item${conversation.id === activeId ? " is-active" : ""}`} onClick={() => selectConversation(conversation.id)} aria-current={conversation.id === activeId ? "page" : undefined}>
              <span>{conversation.title}</span>
              <small>{conversation.turns.length ? historyDate(conversation.updatedAt) : "Start a conversation"}</small>
            </button>)}
          </nav>
        </aside>
      <section className="page-panel find-page">
        <div className="find-heading">
          <div>
            <p className="eyebrow">Your recipe companion</p>
            <h1>What sounds good?</h1>
            <p className="lede">Tell Thyme what you’re in the mood for. It filters recipes first, then helps pick the best fit.</p>
          </div>
          <Link to="/upload" className="text-btn find-import-link">＋ Add recipes</Link>
        </div>

        <div className="chat-thread" aria-live="polite">
          {turns.length === 0 ? (
            <div className="chat-welcome">
              <span className="chat-sprig" aria-hidden="true">✳</span>
              <p><strong>Hi, I’m Thyme.</strong> What should we make?</p>
              <div className="prompt-suggestions">
                {["Something cozy with lentils", "A quick dinner with chicken", "A fresh vegetarian lunch"].map((suggestion) => (
                  <button key={suggestion} type="button" onClick={() => setMessage(suggestion)}>{suggestion}</button>
                ))}
              </div>
            </div>
          ) : turns.map((turn) => (
            <article key={turn.id} className={`chat-turn chat-turn-${turn.role}`}>
              <div className="chat-bubble">{turn.text}</div>
              {turn.citations?.length ? <ol className="chat-citations" aria-label="Sources used in this answer">
                {turn.citations.map((citation) => {
                  const sourceUrl = safeSourceUrl(citation.sourceUrl);
                  const page = citation.pageStart ? citation.pageEnd && citation.pageEnd !== citation.pageStart ? `, pp. ${citation.pageStart}–${citation.pageEnd}` : `, p. ${citation.pageStart}` : "";
                  return <li key={`${citation.number}-${citation.title}`}>
                    <span className="chat-citation-number">[{citation.number}]</span>
                    <span>{citation.sourceDoc ? `${citation.sourceDoc}${page}` : citation.title}</span>
                    {sourceUrl ? <a href={sourceUrl} target="_blank" rel="noopener noreferrer">Original source ↗</a> : null}
                  </li>;
                })}
              </ol> : null}
              {turn.hits?.length ? (
                <div className="chat-recommendations">
                  <p className="recommendation-label">A few good matches</p>
                  {turn.hits.map((hit) => (
                    <button type="button" className="recommendation-card" key={hit.recipe.recipe_id} onClick={() => { setSelectedOwner(hit.recipe_owner ?? "me"); setStartInEdit(false); setSelected(hit.recipe); }}>
                      <RecipeImage recipe={hit.recipe} variant="thumb" />
                      <span className="recommendation-text">
                      <span className="recipe-card-top"><strong>{hit.recipe.title}</strong><span className="source-badge source-local">{hit.origin === "web" ? "Web" : hit.recipe_owner === "shared" ? "Thyme library" : "Your library"}</span><RatingBadge rating={marks.ratingOf(hit.recipe.recipe_id, hit.recipe_owner ?? "me")} /></span>
                      <span className="recipe-meta">{hit.recipe.total_time_minutes ? `${hit.recipe.total_time_minutes} min` : "Time varies"}{hit.recipe.cuisine ? ` · ${hit.recipe.cuisine}` : ""}</span>
                      <KeywordBadges keywords={hit.recipe.ingredient_keywords} />
                      {hit.pantry_missing != null ? (
                        <span className={`pantry-status ${hit.pantry_missing.length ? "is-missing" : "is-complete"}`}>
                          {pantryStatus(hit.pantry_missing)}
                        </span>
                      ) : null}
                      {hit.pantry_matches?.length ? (
                        <span className="pantry-match-note">Uses your pantry: {hit.pantry_matches.join(", ")}</span>
                      ) : null}
                      <span className="recipe-preview">{previewText(hit.recipe)}</span>
                      <span className="recipe-reason">{hit.reason}</span>
                      </span>
                    </button>
                  ))}
                </div>
              ) : null}
            </article>
          ))}
          {busy ? <div className="chat-thinking"><span className="thinking-dot" /> Filtering recipes and choosing a match…</div> : null}
          {error ? <p className="chat-error" role="alert">{error}</p> : null}
        </div>

        <form className="chat-composer" onSubmit={onSend}>
          <textarea value={message} onChange={(e) => setMessage(e.target.value)} placeholder="e.g. I have chickpeas and 30 minutes…" rows={2} disabled={busy} aria-label="Describe what you want to cook" />
          <div className="composer-toolbar">
            <div className="composer-toolbar-left">
              <button type="button" className={`advanced-toggle${advanced ? " is-open" : ""}`} onClick={() => setAdvanced((v) => !v)} aria-expanded={advanced}>⚙ Advanced filters <span>{advanced ? "−" : "+"}</span></button>
              <label className="check-row web-search-toggle"><input type="checkbox" checked={web} onChange={(e) => setWeb(e.target.checked)} disabled={busy} /> Search the web</label>
            </div>
            <button type="submit" className="send-recipe-btn" disabled={busy || !message.trim()}>{busy ? "Finding…" : "Find recipes　↗"}</button>
          </div>
          {advanced ? (
            <div className="advanced-filters">
              <p className="panel-hint">Use these when something must be included or left out.</p>
              <div className="pantry-filter-panel">
                <div className="pantry-filter-actions">
                  <label className="check-row">
                    <input
                      type="checkbox"
                      checked={requirePantryMatch}
                      onChange={(event) => setRequirePantryMatch(event.target.checked)}
                      disabled={busy || pantryItems.length === 0}
                    />
                    Only show recipes using at least one pantry ingredient
                  </label>
                  <Link to="/pantry" className="text-btn">Manage pantry →</Link>
                </div>
                <label className="check-row">
                  <input
                    type="checkbox"
                    checked={pantryOnly && pantryItems.length > 0}
                    onChange={(event) => setPantryOnly(event.target.checked)}
                    disabled={busy || pantryItems.length === 0}
                  />
                  Only recipes I can make with my pantry
                </label>
                {pantryOnly && pantryItems.length > 0 ? (
                  <label className="pantry-missing-row">
                    Missing up to
                    <select value={pantryMissingMax} onChange={(event) => setPantryMissingMax(Number(event.target.value))} disabled={busy}>
                      <option value={0}>0 items</option>
                      <option value={1}>1 item</option>
                      <option value={2}>2 items</option>
                    </select>
                    <span className="field-hint">Salt, pepper, water, oil, butter, sugar, flour and optional ingredients never count.</span>
                  </label>
                ) : null}
                <p className="panel-hint">
                  {pantryItems.length
                    ? `Using ${pantryItems.length} pantry item${pantryItems.length === 1 ? "" : "s"}: ${pantryItems.slice(0, 6).map((item) => item.name).join(", ")}${pantryItems.length > 6 ? "…" : ""}. Pantry matches also help rank results.`
                    : <>Your pantry is empty — nothing to match yet. <Link to="/pantry">Add what you have on the Pantry page</Link> to use these filters.</>}
                </p>
              </div>
              <label>Must include<IngredientTypeahead options={ingredientOptions} selected={includeIngredients} onChange={setIncludeIngredients} placeholder="Find an ingredient…" disabled={busy} strictSelection valueMode="id" /></label>
              <label>Exclude<IngredientTypeahead options={ingredientOptions} selected={excludeIngredients} onChange={setExcludeIngredients} placeholder="Find an ingredient…" disabled={busy} strictSelection valueMode="id" /></label>
              <div className="filter-row">
                <label>Ready within<input type="number" min={1} value={maxTime} onChange={(e) => setMaxTime(e.target.value)} placeholder="Any time" disabled={busy} /></label>
                <label>Difficulty<select value={difficulty} onChange={(e) => setDifficulty(e.target.value)} disabled={busy}><option value="">Any</option><option value="easy">Easy</option><option value="medium">Medium</option><option value="hard">Hard</option></select></label>
              </div>
              <label>Cuisine<input value={cuisine} onChange={(e) => setCuisine(e.target.value)} placeholder="Any cuisine" disabled={busy} /></label>
            </div>
          ) : null}
        </form>
        <p className="find-footnote">Recommendations are based on recipes that match your filters.</p>
      </section>
      </div>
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
    </AuthGate>
  );
}
