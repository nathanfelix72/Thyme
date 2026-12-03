import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { ChooseRecipes } from "./ChooseRecipes";
import { RecipesOnSale } from "./RecipesOnSale";
import { WeeklyAd } from "./WeeklyAd";
import "./shop.css";

type Tab = "ad" | "recipes" | "choose";

const tabs: { id: Tab; label: string }[] = [
  { id: "ad", label: "Weekly Ad" },
  { id: "recipes", label: "Recipes on sale" },
  { id: "choose", label: "Choose recipes" },
];

function isTab(value: string | null): value is Tab {
  return tabs.some((t) => t.id === value);
}

export function ShopPage() {
  // ?tab=recipes opens a tab directly (the order dialog links there).
  const [params] = useSearchParams();
  const asked = params.get("tab");
  const [tab, setTab] = useState<Tab>(isTab(asked) ? asked : "ad");

  return (
    <section className="page-panel shop-page">
      <div className="page-header-row">
        <div>
          <p className="eyebrow">Shop</p>
          <h1>This week’s deals</h1>
          <p className="lede">
            Your store’s weekly ad, and the recipes it saves you money on.
          </p>
        </div>
      </div>

      <div className="settings-tabs shop-tabs" role="tablist" aria-label="Shop">
        {tabs.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            id={`shop-tab-${t.id}`}
            aria-selected={tab === t.id}
            aria-controls="shop-panel"
            className={tab === t.id ? "settings-tab is-active" : "settings-tab"}
            onClick={() => setTab(t.id)}
          >
            {t.label}
          </button>
        ))}
      </div>

      <div id="shop-panel" role="tabpanel" aria-labelledby={`shop-tab-${tab}`}>
        {tab === "ad" ? (
          <WeeklyAd />
        ) : tab === "recipes" ? (
          <RecipesOnSale />
        ) : (
          <ChooseRecipes />
        )}
      </div>
    </section>
  );
}
