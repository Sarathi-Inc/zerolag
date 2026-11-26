"use client";

// Every signed-in page sits in this shell: the sidebar (a drawer on phones), the colour-mode toggle,
// the toasts, and the one approvals list the app reads, shared with pages through useApprovals().

import {
  Activity,
  Bot,
  BookOpen,
  Brain,
  Hammer,
  Inbox,
  LogOut,
  Menu,
  Monitor,
  Moon,
  Plug,
  Sun,
  X,
  type LucideIcon,
} from "lucide-react";
import { usePathname } from "next/navigation";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useSession } from "@/app/session";
import type { ApprovalItem } from "@/lib/api";
import { applyTheme, nextTheme, readTheme, writeTheme, type Theme } from "@/lib/theme";
import { AgentMark } from "./AgentMark";
import { cls } from "./cls";
import { ToastProvider } from "./Toast";

type Approvals = { items: ApprovalItem[] | null; refresh: () => void };
const ApprovalsContext = createContext<Approvals>({ items: null, refresh: () => {} });

/** The approvals waiting on the signed-in person, or null while loading or if it failed. */
export function useApprovals(): ApprovalItem[] | null {
  return useContext(ApprovalsContext).items;
}

/** Reloads the approvals list (after approving or rejecting), so the badge stays true. */
export function useRefreshApprovals(): () => void {
  return useContext(ApprovalsContext).refresh;
}

const NAV: { href: string; label: string; icon: LucideIcon; match: (path: string) => boolean }[] = [
  { href: "/", label: "Agents", icon: Bot, match: (p) => p === "/" || p.startsWith("/agents") },
  { href: "/builder", label: "Build", icon: Hammer, match: (p) => p.startsWith("/builder") },
  { href: "/runs", label: "Runs", icon: Activity, match: (p) => p.startsWith("/runs") },
  { href: "/approvals", label: "Approvals", icon: Inbox, match: (p) => p.startsWith("/approvals") },
  { href: "/connections", label: "Connections", icon: Plug, match: (p) => p.startsWith("/connections") },
  { href: "/knowledge", label: "Knowledge", icon: BookOpen, match: (p) => p.startsWith("/knowledge") },
  { href: "/memories", label: "Memory", icon: Brain, match: (p) => p.startsWith("/memories") },
];

const THEME_LABEL: Record<Theme, { label: string; icon: LucideIcon }> = {
  light: { label: "Use light mode", icon: Sun },
  dark: { label: "Use dark mode", icon: Moon },
  system: { label: "Match the system", icon: Monitor },
};

export function AppShell({ children, wide = false }: { children: ReactNode; wide?: boolean }) {
  const { api } = useSession();
  const [items, setItems] = useState<ApprovalItem[] | null>(null);
  const refresh = useCallback(() => {
    api
      .get<{ approvals: ApprovalItem[] }>("/v1/approvals")
      .then((r) => setItems(r.approvals))
      .catch(() => setItems(null)); // no badge, and pages say nothing about waiting
  }, [api]);
  useEffect(refresh, [refresh]);

  const drawer = useRef<HTMLDialogElement>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const openMenu = () => {
    drawer.current?.showModal();
    setMenuOpen(true);
  };
  const closeMenu = () => {
    drawer.current?.close();
  };
  // The drawer exists only on phones: if the screen grows past 767 px while it's open (a phone
  // turned to landscape), close it, or the page stays inert behind an invisible modal.
  useEffect(() => {
    const phone = window.matchMedia("(max-width: 767px)");
    const onChange = () => {
      if (!phone.matches && drawer.current?.open) drawer.current.close();
    };
    phone.addEventListener("change", onChange);
    return () => phone.removeEventListener("change", onChange);
  }, []);

  return (
    <ApprovalsContext.Provider value={{ items, refresh }}>
      <ToastProvider>
        <a className="skip" href="#main">
          Skip to content
        </a>
        <div className="shell">
          <aside className="sidebar" aria-label="Main">
            <Sidebar waiting={items?.length ?? 0} />
          </aside>
          <header className="topbar">
            <button type="button" className="btn btn-quiet topbar-menu" onClick={openMenu} aria-expanded={menuOpen} aria-label="Open the menu">
              <Menu size={20} aria-hidden="true" />
            </button>
            <a href="/" className="brand">
              <AgentMark id="agent-builder" size={20} />
              Agent Builder
            </a>
            <span className="topbar-end" />
          </header>
          <dialog
            ref={drawer}
            className="drawer"
            aria-label="Menu"
            onClose={() => setMenuOpen(false)}
            onClick={(e) => {
              if (e.target === e.currentTarget) closeMenu();
            }}
          >
            <div className="drawer-inner">
              <button type="button" className="btn btn-quiet drawer-close" onClick={closeMenu} aria-label="Close the menu">
                <X size={20} aria-hidden="true" />
              </button>
              <Sidebar waiting={items?.length ?? 0} />
            </div>
          </dialog>
          <main id="main" className={cls("page", wide && "page-wide")} tabIndex={-1}>
            {children}
          </main>
        </div>
      </ToastProvider>
    </ApprovalsContext.Provider>
  );
}

function Sidebar({ waiting }: { waiting: number }) {
  const { user, me, signOut } = useSession();
  const path = usePathname() ?? "/";
  const name = user.profile.name ?? user.profile.preferred_username ?? me.principal_id;
  return (
    <div className="side">
      <a href="/" className="brand">
        <AgentMark id="agent-builder" size={28} />
        Agent Builder
      </a>
      <nav className="nav">
        <ul>
          {NAV.map(({ href, label, icon: Icon, match }) => {
            const current = match(path);
            return (
              <li key={href}>
                <a href={href} className="nav-item" aria-current={current ? "page" : undefined}>
                  <Icon size={18} strokeWidth={1.75} aria-hidden="true" />
                  <span>{label}</span>
                  {label === "Approvals" && waiting > 0 && (
                    <span className="nav-count">
                      {waiting}
                      <span className="sr-only"> waiting</span>
                    </span>
                  )}
                </a>
              </li>
            );
          })}
        </ul>
      </nav>
      <div className="side-foot">
        <div className="who">
          <span className="who-name">{name}</span>
          <span className="who-roles" title="Your roles in this tenant">
            {me.roles.join(", ") || "No roles"}
          </span>
        </div>
        <ThemeToggle />
        <button type="button" className="nav-item" onClick={() => signOut()}>
          <LogOut size={18} strokeWidth={1.75} aria-hidden="true" />
          <span>Sign out</span>
        </button>
      </div>
    </div>
  );
}

function ThemeToggle() {
  const [theme, setTheme] = useState<Theme>("system");
  useEffect(() => {
    try {
      setTheme(readTheme(localStorage));
    } catch {
      setTheme("system"); // no storage at all
    }
  }, []);
  const next = nextTheme(theme);
  const { label, icon: Icon } = THEME_LABEL[next];
  return (
    <button
      type="button"
      className="nav-item"
      onClick={() => {
        setTheme(next);
        applyTheme(document.documentElement, next);
        try {
          writeTheme(localStorage, next);
        } catch {
          // no storage: this page view only
        }
      }}
    >
      <Icon size={18} strokeWidth={1.75} aria-hidden="true" />
      <span>{label}</span>
    </button>
  );
}
