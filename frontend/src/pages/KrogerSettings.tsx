import { SettingsTabs } from "../components/SettingsTabs";
import { KrogerSettings as KrogerConnection } from "../modules/shop/KrogerSettings";

export function KrogerSettings() {
  return (
    <section className="page-panel">
      <SettingsTabs active="kroger" />
      <p className="eyebrow">Account</p>
      <h1>Kroger connection</h1>
      <p className="lede">Choose your store and connect Kroger for price checks and shopping.</p>
      <KrogerConnection />
    </section>
  );
}
