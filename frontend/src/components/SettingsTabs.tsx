import { Link } from "react-router-dom";

type SettingsTab = "system" | "preferences" | "ai" | "calendar";

const tabs: { id: SettingsTab; label: string; to: string }[] = [
  { id: "system", label: "System", to: "/profile?tab=system" },
  { id: "preferences", label: "Preferences", to: "/profile?tab=preferences" },
  { id: "ai", label: "AI", to: "/ai-settings" },
  { id: "calendar", label: "Calendar integrations", to: "/calendar-integrations" },
];

export function SettingsTabs({ active }: { active: SettingsTab }) {
  return (
    <nav className="settings-tabs" aria-label="Settings sections">
      {tabs.map((tab) => (
        <Link
          key={tab.id}
          to={tab.to}
          className={active === tab.id ? "settings-tab is-active" : "settings-tab"}
          aria-current={active === tab.id ? "page" : undefined}
        >
          {tab.label}
        </Link>
      ))}
    </nav>
  );
}
