import { ThymeMark } from "./ThymeMark";
import { NavIcon } from "./NavIcon";
import { Toaster } from "../modules/rag/Toaster";
import type { NavIconName } from "./NavIcon";
import { useEffect, useState } from "react";
import { Link, NavLink, Outlet } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { apiFetch, PROFILE_UPDATED_EVENT } from "../lib/api";
import { watchSystemTheme } from "../lib/theme";
import { CART_CHANGED_EVENT } from "../modules/cart/cartEvents";

const STORAGE_KEY = "thyme-sidebar-collapsed";

const mainLinks: { to: string; label: string; icon: NavIconName }[] = [
  { to: "/plan", label: "Plan", icon: "plan" },
  { to: "/explore", label: "Explore", icon: "explore" },
  { to: "/library", label: "Library", icon: "library" },
  { to: "/shop", label: "Shop", icon: "shop" },
  { to: "/cart", label: "Cart", icon: "cart" },
  { to: "/pantry", label: "My pantry", icon: "pantry" },
  { to: "/budget", label: "Budget", icon: "budget" },
];

export function Layout() {
  const { ready, signedIn, email, isAdmin, signOut } = useAuth();
  const [displayName, setDisplayName] = useState<string | null>(null);
  const [cartCount, setCartCount] = useState(0);
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return localStorage.getItem(STORAGE_KEY) === "1";
    } catch {
      return false;
    }
  });

  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, collapsed ? "1" : "0");
    } catch {
      /* ignore */
    }
  }, [collapsed]);

  const iconSize = collapsed ? 28 : 26;

  useEffect(() => watchSystemTheme(), []);

  useEffect(() => {
    function onProfileUpdated(event: Event) {
      const detail = (event as CustomEvent<{ displayName: string | null }>).detail;
      setDisplayName(detail.displayName);
    }
    window.addEventListener(PROFILE_UPDATED_EVENT, onProfileUpdated);
    return () => window.removeEventListener(PROFILE_UPDATED_EVENT, onProfileUpdated);
  }, []);

  useEffect(() => {
    if (!ready || !signedIn) {
      setDisplayName(null);
      return;
    }
    let cancelled = false;
    apiFetch("/api/settings")
      .then(async (res) => {
        if (!res.ok) return;
        const data = await res.json();
        if (!cancelled) setDisplayName(data.display_name || null);
      })
      .catch(() => {
        /* ignore */
      });
    return () => {
      cancelled = true;
    };
  }, [ready, signedIn]);

  useEffect(() => {
    // The count is only shown in the signed-in nav.
    if (!ready || !signedIn) return;
    let cancelled = false;
    function loadCount() {
      apiFetch("/api/cart")
        .then(async (res) => {
          if (!res.ok) return;
          const data = await res.json();
          if (!cancelled) setCartCount((data.items || []).length);
        })
        .catch(() => {
          /* ignore */
        });
    }
    loadCount();
    window.addEventListener(CART_CHANGED_EVENT, loadCount);
    return () => {
      cancelled = true;
      window.removeEventListener(CART_CHANGED_EVENT, loadCount);
    };
  }, [ready, signedIn]);

  if (!ready || !signedIn) {
    return (
      <div className="public-shell">
        <div className="atmosphere" aria-hidden="true" />
        <header className="public-header">
          <NavLink to="/" className="brand" end>
            <ThymeMark />
            <span className="brand-name">Thyme</span>
          </NavLink>
          <nav className="public-header__actions" aria-label="Account">
            <Link className="public-header__login" to="/login">Log in</Link>
            <Link className="public-btn" to="/login?mode=signup">Sign up</Link>
          </nav>
        </header>
        <main className="public-content">
          <Outlet />
        </main>
        <footer className="public-footer">Thyme · Plan · cook · enjoy</footer>
      </div>
    );
  }

  return (
    <div className={`shell${collapsed ? " sidebar-collapsed" : ""}`}>
      <div className="atmosphere" aria-hidden="true" />
      <aside className="sidebar" aria-label="Primary">
        <div className="sidebar-top">
          <NavLink to="/plan" className="brand">
            <ThymeMark />
            <span className="brand-name">Thyme</span>
          </NavLink>
          <button
            type="button"
            className="sidebar-toggle"
            onClick={() => setCollapsed((c) => !c)}
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            aria-expanded={!collapsed}
            title={collapsed ? "Expand" : "Collapse"}
          >
            {collapsed ? "»" : "«"}
          </button>
        </div>

        <nav className="sidebar-nav">
          {mainLinks.map((link) => (
            <NavLink
              key={link.to}
              to={link.to}
              className={({ isActive }) =>
                isActive ? "sidebar-link is-active" : "sidebar-link"
              }
              title={link.label}
            >
              <span className="sidebar-icon" aria-hidden="true">
                <NavIcon name={link.icon} size={iconSize} />
              </span>
              <span className="sidebar-label">
                {link.to === "/cart" && cartCount ? `${link.label} (${cartCount})` : link.label}
              </span>
            </NavLink>
          ))}
          {isAdmin ? (
            <NavLink
              to="/admin"
              className={({ isActive }) =>
                isActive ? "sidebar-link is-active" : "sidebar-link"
              }
              title="Admin"
            >
              <span className="sidebar-icon" aria-hidden="true">
                <NavIcon name="admin" size={iconSize} />
              </span>
              <span className="sidebar-label">Admin</span>
            </NavLink>
          ) : null}
        </nav>

        <div className="sidebar-foot">
          {ready && signedIn ? (
            <>
              <NavLink
                to="/profile"
                className={({ isActive }) =>
                  isActive ? "sidebar-link is-active" : "sidebar-link"
                }
                title={email || undefined}
              >
                <span className="sidebar-icon" aria-hidden="true">
                  <svg
                    width="14"
                    height="14"
                    viewBox="0 0 24 24"
                    fill="currentColor"
                  >
                    <circle cx="12" cy="8" r="4" />
                    <path d="M4 20c0-4.4 3.6-8 8-8s8 3.6 8 8z" />
                  </svg>
                </span>
                <span className="sidebar-label">
                  {displayName || email || "Signed in"}
                </span>
              </NavLink>
              <button
                type="button"
                className="sidebar-link sidebar-btn"
                onClick={() => void signOut()}
                title="Log out"
              >
                <span className="sidebar-icon" aria-hidden="true">
                  →
                </span>
                <span className="sidebar-label">Log out</span>
              </button>
            </>
          ) : (
            <NavLink
              to="/login"
              className={({ isActive }) =>
                isActive ? "sidebar-link is-active" : "sidebar-link"
              }
              title="Log in"
            >
              <span className="sidebar-icon" aria-hidden="true">
                →
              </span>
              <span className="sidebar-label">Log in</span>
            </NavLink>
          )}
        </div>
      </aside>

      <main className="content">
        <Outlet />
      </main>
      <Toaster />
    </div>
  );
}
