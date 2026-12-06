"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";

import { useAuth } from "@/lib/auth/AuthContext";

type NavItem = {
  label: string;
  href: string;
  enabled: boolean;
};

const DRIVER_OPERATIONAL_VIEW_PERMISSION = "driver:operational_view";

// Phase 10A: Operations Inbox is now functional. Phase 10B: Dispatch
// Board is now functional too. Overview remains a visible,
// explicitly-labeled placeholder, never a fake empty page that implies
// completeness.
const BASE_NAV_ITEMS: NavItem[] = [
  { label: "Overview", href: "/app", enabled: false },
  { label: "Loads", href: "/app/loads", enabled: true },
  { label: "Inbox", href: "/app/inbox", enabled: true },
  { label: "Dispatch", href: "/app/dispatch", enabled: true },
];

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { currentUser, role, signOut, hasPermission } = useAuth();

  // Phase 10D-5A: OWNER_OPERATOR_WORKSPACE_VISIBLE (plan Sec2.14) -
  // purely cosmetic nav visibility, not an authorization boundary (the
  // underlying /api/v1/drivers endpoint enforces its own permission
  // regardless). Omitted entirely rather than shown disabled when off,
  // since this isn't "not yet built" - it's deliberately hidden by flag.
  const navItems = currentUser?.owner_operator_workspace_visible && hasPermission(DRIVER_OPERATIONAL_VIEW_PERMISSION)
    ? [...BASE_NAV_ITEMS, { label: "Drivers", href: "/app/drivers", enabled: true }]
    : BASE_NAV_ITEMS;

  function handleSignOut() {
    signOut();
    router.replace("/login");
  }

  return (
    <div className="app-shell">
      <aside className="app-shell__sidebar">
        <div className="app-shell__brand">CaliTrans TMS</div>
        <nav aria-label="Main navigation">
          <ul>
            {navItems.map((item) => (
              <li key={item.href}>
                {item.enabled ? (
                  <Link href={item.href} className={pathname?.startsWith(item.href) ? "active" : undefined}>
                    {item.label}
                  </Link>
                ) : (
                  <span className="nav-disabled" title="Coming in a later phase">
                    {item.label}
                    <em> (Phase 10A+)</em>
                  </span>
                )}
              </li>
            ))}
          </ul>
        </nav>
      </aside>

      <div className="app-shell__main">
        <header className="app-shell__topbar">
          <span className="app-shell__environment-note">
            Web client - Loads, Inbox, and Dispatch are live here; remaining workflows are migrating off Streamlit
          </span>
          <div className="app-shell__user">
            {currentUser && (
              <span>
                {currentUser.display_name} <em>({role})</em>
              </span>
            )}
            <button type="button" onClick={handleSignOut}>
              Sign Out
            </button>
          </div>
        </header>
        <main className="app-shell__content">{children}</main>
      </div>
    </div>
  );
}
