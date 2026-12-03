import { SettingsTabs } from "../components/SettingsTabs";
import { KrogerSettings as KrogerConnection } from "../modules/shop/KrogerSettings";

export function KrogerSettings() {
  return (
    <section className="home">
      <SettingsTabs active="kroger" />
      <p className="eyebrow">Account setup</p>
      <h1>Kroger connection</h1>
      <p className="lede">
        Choose your Kroger-family store and connect your Kroger account. Recipe
        price checks and shopping both use this store.
      </p>
      <KrogerConnection />
    </section>
  );
}
