import { Navigate, Route, Routes } from "react-router-dom";
import { Layout } from "./components/Layout";
import { BudgetPage } from "./modules/budget/BudgetPage";
import { CartPage } from "./modules/cart/CartPage";
import { CalendarPage } from "./modules/calendar/CalendarPage";
import { ExplorePage } from "./modules/explore/ExplorePage";
import { LibraryPage } from "./modules/rag/LibraryPage";
import { UploadPage } from "./modules/rag/UploadPage";
import { ShopPage } from "./modules/shop/ShopPage";
import { PantryPage } from "./modules/pantry/PantryPage";
import { Admin } from "./pages/Admin";
import { AiSettings } from "./pages/AiSettings";
import { Home } from "./pages/Home";
import { KrogerSettings } from "./pages/KrogerSettings";
import { Login } from "./pages/Login";
import { Profile } from "./pages/Profile";
import { Setup } from "./pages/Setup";

export default function App() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route path="/" element={<Home />} />
        <Route path="/explore" element={<ExplorePage />} />
        <Route path="/find" element={<Navigate to="/explore" replace />} />
        <Route path="/search" element={<Navigate to="/explore" replace />} />
        <Route path="/understand" element={<Navigate to="/explore" replace />} />
        <Route path="/library" element={<LibraryPage />} />
        <Route path="/upload" element={<UploadPage />} />
        <Route path="/plan" element={<CalendarPage />} />
        <Route path="/calendar-integrations" element={<Navigate to="/plan" replace />} />
        <Route path="/shop" element={<ShopPage />} />
        <Route path="/cart" element={<CartPage />} />
        <Route path="/pantry" element={<PantryPage />} />
        <Route path="/budget" element={<BudgetPage />} />
        <Route path="/ai-settings" element={<AiSettings />} />
        <Route path="/kroger-settings" element={<KrogerSettings />} />
        <Route path="/profile" element={<Profile />} />
        <Route path="/settings" element={<Navigate to="/ai-settings" replace />} />
        <Route path="/setup" element={<Setup />} />
        <Route path="/login" element={<Login />} />
        <Route path="/admin" element={<Admin />} />
      </Route>
    </Routes>
  );
}
