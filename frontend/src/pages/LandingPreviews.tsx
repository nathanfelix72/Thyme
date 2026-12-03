// The landing page's four previews: static sample content wearing the app's own classes. Nothing here is live.
import { RecipeImage } from "../modules/rag/RecipeImage";
import "../modules/budget/budget.css";
import "../modules/plan/plan.css";
import "../modules/plan/week.css";
import "../modules/explore/explore.css";

const DAYS = [
  { day: "Mon", date: 9, meal: "Veggie soup", time: "35 min", tag: null },
  { day: "Tue", date: 10, meal: "Slow cooker chicken", time: "15 min prep", tag: "Busy night" },
  { day: "Wed", date: 11, meal: "Pesto pasta", time: "25 min", tag: null },
];

export function PlanPreview() {
  return (
    <ul className="plan-page landing-days">
      {DAYS.map((d) => (
        <li key={d.day} className="day-card is-solid">
          <p className="day-card__date"><span>{d.day} <strong>{d.date}</strong></span></p>
          <span className="day-meal__pic" aria-hidden="true"><RecipeImage recipe={{ title: d.meal }} variant="thumb" /></span>
          <strong className="landing-days__meal">{d.meal}</strong>
          <span className="day-meal__meta">{d.time}</span>
          {d.tag ? <span className="plan-tag is-busy">{d.tag}</span> : null}
        </li>
      ))}
    </ul>
  );
}

export function ChatPreview() {
  return (
    <div className="landing-chat">
      <div className="explore-turn explore-turn-user"><div className="explore-bubble">chicken and rice, 30 minutes</div></div>
      <div className="explore-turn explore-turn-assistant"><div className="explore-bubble">Here are 3. One uses only what’s in your pantry.</div></div>
    </div>
  );
}

export function BudgetPreview() {
  return (
    <div className="landing-budget">
      <p className="budget-hero__number">$24 left</p>
      <div className="budget-bar" role="img" aria-label="Spent $48, in cart $18, still to buy $30, left $24">
        <span className="is-spent" style={{ width: "40%" }} />
        <span className="is-cart" style={{ width: "15%" }} />
        <span className="is-buy" style={{ width: "25%" }} />
      </div>
      <p className="budget-muted">of your $120 budget this week</p>
    </div>
  );
}

const ROWS = [
  { name: "Chicken thighs", price: "$10.47", sale: true },
  { name: "Ricotta", price: "$3.49", sale: true },
  { name: "Romaine hearts", price: "$3.99", sale: false },
];

export function ShopPreview() {
  return (
    <ul className="budget-rows">
      {ROWS.map((row) => (
        <li key={row.name} className="budget-line">
          <span>{row.name}{row.sale ? <span className="budget-badge sale">Sale</span> : null}</span>
          <span className="budget-price">{row.price}</span>
        </li>
      ))}
    </ul>
  );
}
