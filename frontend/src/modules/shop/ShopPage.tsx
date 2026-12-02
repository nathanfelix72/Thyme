import { useState } from "react";
import { WeeklyAd } from "./WeeklyAd";
import "./shop.css";

type Tab = "ad";

const tabs: { id: Tab; label: string }[] = [
  { id: "ad", label: "Weekly Ad" },
];

export function ShopPage() {
  const [tab, setTab] = useState<Tab>("ad");

  return (
    <section className="page-panel shop-page">
      <div className="page-header-row">
        <div>
          <p className="eyebrow">Shop</p>
          <h1>This week’s deals</h1>
          <p className="lede">
            Your store’s weekly ad.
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
        <WeeklyAd />
      </div>
    </section>
  );
}
