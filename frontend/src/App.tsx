import { FileSearch, FileText, GitCompare, LayoutDashboard, Menu, MessageSquareText, Settings as Cog, ShieldCheck, X } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, NavLink, Route, Routes, useLocation } from "react-router-dom";
import { Empty } from "./components/ui";
import { useApi } from "./lib/api";
import type { AppSettings } from "./lib/types";
import Assistant from "./pages/Assistant";
import Changes from "./pages/Changes";
import Compliance from "./pages/Compliance";
import DashboardPage from "./pages/Dashboard";
import Explorer from "./pages/Explorer";
import Reports from "./pages/Reports";
import SettingsPage from "./pages/Settings";

const NAV = [
  { to: "/", label: "Executive dashboard", icon: LayoutDashboard },
  { to: "/explorer", label: "Regulatory explorer", icon: FileSearch },
  { to: "/assistant", label: "AI assistant", icon: MessageSquareText },
  { to: "/changes", label: "Change intelligence", icon: GitCompare },
  { to: "/compliance", label: "Compliance analysis", icon: ShieldCheck },
  { to: "/reports", label: "Reports", icon: FileText },
  { to: "/settings", label: "Settings", icon: Cog },
];

export default function App() {
  const [open, setOpen] = useState(false);
  const { pathname } = useLocation();
  const settings = useApi<AppSettings>("/settings");
  useEffect(() => {
    setOpen(false);
    window.scrollTo(0, 0);
  }, [pathname]);
  const demo = settings.data?.llm.provider === "demo";

  return (
    <div className="min-h-screen lg:pl-60">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:z-50 focus:bg-white focus:p-3">
        Skip to content
      </a>
      <div className="sticky top-0 z-30 flex items-center justify-between bg-navy px-4 py-3 text-white lg:hidden">
        <Brand />
        <button onClick={() => setOpen(!open)} aria-expanded={open} aria-label={open ? "Close menu" : "Open menu"} className="cursor-pointer p-1">
          {open ? <X size={22} /> : <Menu size={22} />}
        </button>
      </div>
      <nav
        aria-label="Main"
        className={`${open ? "flex" : "hidden"} fixed inset-x-0 top-13 bottom-0 z-30 flex-col bg-navy text-white lg:inset-y-0 lg:right-auto lg:left-0 lg:flex lg:w-60`}
      >
        <div className="hidden px-5 pt-6 pb-7 lg:block">
          <Brand />
        </div>
        <ul className="flex-1 space-y-0.5 px-3 pt-3 lg:pt-0">
          {NAV.map(({ to, label, icon: Icon }) => (
            <li key={to}>
              <NavLink
                to={to}
                end={to === "/"}
                className={({ isActive }) =>
                  `flex items-center gap-3 rounded-md px-3 py-2.5 text-sm lg:py-2 ${isActive ? "bg-navy-soft font-medium text-white" : "text-[#b9c7dc] hover:bg-navy-soft/60 hover:text-white"}`
                }
              >
                <Icon size={17} aria-hidden /> {label}
              </NavLink>
            </li>
          ))}
        </ul>
        {settings.data && (
          <Link to="/settings" className="m-3 rounded-md border border-navy-soft px-3 py-2.5 text-xs text-[#b9c7dc] hover:bg-navy-soft/60">
            <span className="block font-medium text-white">{demo ? "Demo mode: no LLM" : settings.data.llm.label}</span>
            {demo ? "Answers quote the regulations verbatim." : "Answers are AI-generated and verified."}
          </Link>
        )}
      </nav>
      <main id="main" className="mx-auto max-w-6xl px-4 py-6 sm:px-8 sm:py-8">
        <Routes>
          <Route path="/" element={<DashboardPage />} />
          <Route path="/explorer" element={<Explorer />} />
          <Route path="/assistant" element={<Assistant />} />
          <Route path="/changes" element={<Changes />} />
          <Route path="/compliance" element={<Compliance />} />
          <Route path="/reports" element={<Reports />} />
          <Route path="/settings" element={<SettingsPage onSaved={settings.reload} />} />
          <Route path="*" element={<Empty title="Page not found"><Link className="text-brand underline" to="/">Go to the dashboard</Link></Empty>} />
        </Routes>
        <footer className="mt-10 border-t border-line pt-4 text-xs text-muted">
          Research and decision support only. Not legal advice, not a compliance certification, and not affiliated with the
          Reserve Bank of India.
        </footer>
      </main>
    </div>
  );
}

function Brand() {
  return (
    <span className="flex items-center gap-2.5 text-lg font-semibold tracking-tight">
      <img src="/favicon.svg" alt="" className="size-7 rounded ring-1 ring-white/25" />
      ReguLens AI
    </span>
  );
}
