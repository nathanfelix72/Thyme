import { NavIcon } from "../components/NavIcon";
import { Link, Navigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";

export function Home() {
  const { signedIn } = useAuth();

  if (signedIn) return <Navigate to="/explore" replace />;

  return (
      <section className="public-home">
        <div className="public-hero">
          <div className="public-hero-copy">
            <p className="eyebrow">A calmer way to eat well</p>
            <h1>Make room for the good stuff.</h1>
            <p className="public-lede">
              Thyme brings recipes, meal planning, groceries, and your food
              budget together, so getting dinner on the table feels a little
              easier.
            </p>
            <Link className="public-cta" to="/login">
              Sign up / Log in <span aria-hidden="true">→</span>
            </Link>
            <p className="public-cta-note">Your next good meal starts here.</p>
          </div>
          <div className="public-hero-art" aria-hidden="true">
            <div className="hero-orbit hero-orbit-one" />
            <div className="hero-orbit hero-orbit-two" />
            <div className="hero-plate">
              <span className="hero-leaf leaf-one" />
              <span className="hero-leaf leaf-two" />
              <span className="hero-leaf leaf-three" />
              <span className="hero-tomato" />
              <span className="hero-carrot" />
              <span className="hero-herb"><NavIcon name="sprig" size={56} /></span>
            </div>
            <span className="hero-note hero-note-top">A week that works for you</span>
            <span className="hero-note hero-note-bottom">Plan · cook · enjoy</span>
          </div>
        </div>

        <div className="public-how">
          <div className="public-how-heading">
            <p className="eyebrow">Less juggling, more enjoying</p>
            <h2>From “what’s for dinner?” to all taken care of.</h2>
          </div>
          <div className="public-steps">
            <article className="public-step">
              <span>01</span>
              <h3>Explore recipes</h3>
              <p>Discover and search recipes, from your library and Thyme’s, and keep the ones you love.</p>
            </article>
            <article className="public-step">
              <span>02</span>
              <h3>Make a plan that fits</h3>
              <p>Turn busy days and good intentions into a flexible meal plan.</p>
            </article>
            <article className="public-step">
              <span>03</span>
              <h3>Shop with a little more ease</h3>
              <p>Gather what you need and keep an eye on your grocery budget.</p>
            </article>
          </div>
        </div>
      </section>
  );
}
