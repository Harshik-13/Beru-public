import type { ReactNode } from "react";
import { NavLink } from "react-router-dom";
import {
  BookOpen,
  Calculator,
  LayoutDashboard,
  Settings,
  Sparkles,
} from "lucide-react";

const NAV_ITEMS = [
  { to: "/dashboard", label: "Dashboard", icon: LayoutDashboard },
  { to: "/subjects", label: "Subjects", icon: BookOpen },
  { to: "/calculator", label: "Calculator", icon: Calculator },
  { to: "/assistant", label: "Assistant", icon: Sparkles },
  { to: "/settings", label: "Settings", icon: Settings },
];

export function AppShell({
  title,
  headerRight,
  children,
}: {
  title?: string;
  headerRight?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="min-h-screen bg-surface text-on-surface md:flex">
      {/* Desktop Left Sidebar */}
      <aside className="hidden md:flex md:w-56 md:shrink-0 md:flex-col md:border-r md:border-outline-variant md:bg-surface-container-low md:px-3 md:py-5">
        <div className="mb-6 flex items-center gap-2 px-3">
          <span className="font-display text-2xl tracking-tight text-on-surface">
            Beru
          </span>
          <span className="rounded-[4px] bg-surface-variant px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-primary">
            Alpha
          </span>
        </div>
        <nav className="flex flex-1 flex-col gap-1" aria-label="Primary">
          {NAV_ITEMS.map(({ to, label, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              className={({ isActive }) =>
                `flex items-center gap-3 rounded-[8px] px-3 py-2 text-sm font-medium transition-colors duration-100 ${
                  isActive
                    ? "bg-surface-variant text-primary font-semibold"
                    : "text-on-surface-variant hover:bg-surface-container"
                }`
              }
            >
              <Icon className="h-4 w-4 shrink-0" />
              <span>{label}</span>
            </NavLink>
          ))}
        </nav>
        <p className="px-3 pt-4 text-xs text-on-surface-variant">
          Attendance V1 · VNR VJIET
        </p>
      </aside>

      {/* Main Column */}
      <div className="flex min-h-screen flex-1 flex-col">
        {/* Top Bar */}
        <header className="sticky top-0 z-20 flex h-14 items-center justify-between border-b border-outline-variant bg-surface px-4 md:px-6">
          <div className="flex items-center gap-2">
            <span className="font-display text-xl tracking-tight text-on-surface md:hidden">
              Beru
            </span>
            <span className="rounded-[4px] bg-surface-variant px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-primary md:hidden">
              Alpha
            </span>
            {title && (
              <h1 className="hidden font-display text-xl text-on-surface md:block">
                {title}
              </h1>
            )}
          </div>
          <div className="flex items-center gap-2">{headerRight}</div>
        </header>

        {/* Scrollable Content */}
        <main className="mx-auto w-full max-w-3xl flex-1 px-4 pt-4 pb-24 md:px-6 md:pb-10">
          {children}
        </main>

        {/* Mobile Bottom Navigation */}
        <nav
          aria-label="Mobile navigation"
          className="fixed right-0 bottom-0 left-0 z-30 flex h-16 items-center justify-around border-t border-outline-variant bg-surface px-1 md:hidden"
        >
          {NAV_ITEMS.map(({ to, label, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              className={({ isActive }) =>
                `flex flex-1 flex-col items-center justify-center gap-1 py-1 text-[11px] font-medium transition-colors duration-100 ${
                  isActive ? "text-primary font-semibold" : "text-on-surface-variant"
                }`
              }
            >
              <Icon className="h-5 w-5" />
              <span>{label}</span>
            </NavLink>
          ))}
        </nav>
      </div>
    </div>
  );
}
