import { NavIcon } from "../components/NavIcon";
import type { NavIconName } from "../components/NavIcon";
import type { ReactElement } from "react";
import { Link, Navigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { StickerIcon } from "../modules/rag/Placeholders";
import type { PlaceholderKind } from "../modules/rag/Placeholders";
import { BudgetPreview, ChatPreview, PlanPreview, ShopPreview } from "./LandingPreviews";
import "./home.css";

/** Where each sticker sits is in home.css (.landing-sticker--1 to --8); phones show the first four. */
const STICKERS: PlaceholderKind[] = ["soup", "salad", "bread", "pasta", "poultry", "veg", "rice", "meat"];

const FEATURES: { icon: NavIconName; title: string; text: string; preview: () => ReactElement }[] = [
  { icon: "plan", title: "Plan around your week", text: "Busy nights get a slow cooker or quick meal, and nothing goes on your calendar until you say so.", preview: PlanPreview },
  { icon: "explore", title: "Ask Thyme", text: "Say what you have or what you’re craving, in your own words.", preview: ChatPreview },
  { icon: "budget", title: "Stay on budget", text: "See the week’s cost before you shop.", preview: BudgetPreview },
  { icon: "shop", title: "Shop with ease", text: "Sale items first, and send it all to your Kroger cart.", preview: ShopPreview },
];

const SIGN_UP = "/login?mode=signup";

export function Home() {
  const { signedIn } = useAuth();

  if (signedIn) return <Navigate to="/plan" replace />;

  return (
    <div className="budget-page landing">
      <section className="landing-hero" aria-labelledby="landing-title">
        <div className="landing-stickers" aria-hidden="true">
          {STICKERS.map((kind, i) => (
            <span key={kind} className={`landing-sticker landing-sticker--${i + 1}`}><StickerIcon kind={kind} /></span>
          ))}
        </div>
        <div className="landing-hero__text">
          <p className="eyebrow">A calmer way to eat well</p>
          <h1 id="landing-title">Make room for the good stuff.</h1>
          <p className="landing-lede">
            Thyme brings recipes, meal planning, groceries, and your food budget together, so getting dinner on the
            table feels a little easier.
          </p>
          <div className="landing-actions">
            <Link className="public-btn" to={SIGN_UP}>Get started free</Link>
            <Link className="public-btn public-btn--ghost" to="/login">Log in</Link>
          </div>
        </div>
      </section>

      <section aria-labelledby="landing-how">
        <div className="landing-heading">
          <p className="eyebrow">Less juggling, more enjoying</p>
          <h2 id="landing-how">From “what’s for dinner?” to all taken care of.</h2>
        </div>
        <ul className="landing-features">
          {FEATURES.map(({ icon, title, text, preview: Preview }) => (
            <li key={title} className="budget-card landing-feature">
              <div className="landing-feature__title">
                <span aria-hidden="true"><NavIcon name={icon} size={32} /></span>
                <h3>{title}</h3>
              </div>
              <p>{text}</p>
              <div className="landing-preview" aria-label={`${title}: example`} role="group">
                <Preview />
              </div>
            </li>
          ))}
        </ul>
      </section>

      <section className="landing-banner" aria-labelledby="landing-next">
        <h2 id="landing-next">Your next good meal starts here.</h2>
        <p>Plan this week in about a minute.</p>
        <Link className="public-btn public-btn--citrus" to={SIGN_UP}>Get started free</Link>
      </section>
    </div>
  );
}
