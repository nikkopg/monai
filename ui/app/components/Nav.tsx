"use client";

import { useEffect, useId, useRef, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { tokens } from "../styles";
import { useVisiblePoll } from "../lib/useVisiblePoll";
import {
  badgeText,
  isPendingCount,
  navInboxLabel,
  parsePendingCount,
} from "../lib/inbox";
import { readSetup, type Setup } from "../lib/setup";

const SIDEBAR_COLLAPSED_KEY = "monai.sidebarCollapsed";
// The server layout reads this cookie so the first render already has the
// saved width; a collapse that lands after hydration shifts the whole page (F003).
export const SIDEBAR_COOKIE = "monai_sidebar";

function writeSidebarCookie(collapsed: boolean) {
  document.cookie = `${SIDEBAR_COOKIE}=${collapsed ? "1" : "0"}; path=/; max-age=31536000; samesite=lax`;
}

// ---------------------------------------------------------------------------
// Nav — left sidebar rendered once from ui/app/layout.tsx (inside the app
// panel). Client component (needs usePathname for active-link detection); the
// surrounding layout.tsx stays a server component.
//
// v1.1 "paper" redesign: was a sticky top bar, now the mockup's 236px sidebar
// with serif wordmark, icon+label nav items, a dark active pill, and a
// local-first status footer card. Nav order matches the mockup (Overview first).
//
// At 560px and below CSS hides the sidebar and shows the floating pill dock
// (261115-s37): 5 icon links plus a More menu that holds Settings.
//
// Phase 46: the signed-in name (one GET /api/auth/me on mount) and Sign out,
// a plain form POST to /auth/logout so it works with JavaScript off.
// ---------------------------------------------------------------------------

const NAV_LINKS = [
  { href: "/overview", label: "Overview", icon: "cashflow" },
  { href: "/records", label: "Records", icon: "records" },
  { href: "/inbox", label: "Inbox", icon: "inbox" },
  { href: "/chat", label: "Chat", icon: "chat" },
  { href: "/investments", label: "Investments", icon: "investments" },
  { href: "/settings", label: "Settings", icon: "settings" },
] as const;

// Shown while setup is unfinished. Not in NAV_LINKS: the dock builds its five icons from that list.
const FINISH_SETUP = { href: "/welcome", label: "Finish setup", icon: "flag" } as const;

type IconName = (typeof NAV_LINKS)[number]["icon"] | "flag" | "more" | "signout";

// Inline stroke icons — geometry lifted from the mockup's icon() paths.
function Icon({ name }: { name: IconName }) {
  const common = {
    width: 20,
    height: 20,
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    strokeWidth: 1.7,
    strokeLinecap: "round" as const,
    strokeLinejoin: "round" as const,
  };
  switch (name) {
    case "cashflow":
      return (
        <svg {...common}>
          <path d="M3 3v18h18" />
          <path d="M7 14l3-3 3 3 5-6" />
        </svg>
      );
    case "records":
      return (
        <svg {...common}>
          <path d="M4 6h16M4 12h10M4 18h13" />
        </svg>
      );
    case "inbox":
      return (
        <svg {...common}>
          <path d="M4 13l2-8h12l2 8" />
          <path d="M4 13v6h16v-6" />
          <path d="M4 13h5l1 2h4l1-2h5" />
        </svg>
      );
    case "chat":
      return (
        <svg {...common}>
          <path d="M21 12a8 8 0 0 1-11.5 7.2L4 20l1-4.3A8 8 0 1 1 21 12z" />
        </svg>
      );
    case "investments":
      return (
        <svg {...common}>
          <path d="M3 17l5-5 3 3 8-8" />
          <path d="M15 7h5v5" />
        </svg>
      );
    case "settings":
      return (
        <svg {...common}>
          <circle cx="12" cy="12" r="3" />
          <path d="M19.4 15a1.6 1.6 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.6 1.6 0 0 0-2.7 1.1V21a2 2 0 1 1-4 0v-.1a1.6 1.6 0 0 0-2.7-1.1l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1A1.6 1.6 0 0 0 4.6 15H4.5a2 2 0 1 1 0-4h.1a1.6 1.6 0 0 0 1.1-2.7l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1A1.6 1.6 0 0 0 11 4.6V4.5a2 2 0 1 1 4 0v.1a1.6 1.6 0 0 0 2.7 1.1l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.6 1.6 0 0 0-1.1 2.7z" />
        </svg>
      );
    case "flag":
      return (
        <svg {...common}>
          <path d="M5 21V4h13l-3 4 3 4H5" />
        </svg>
      );
    case "more":
      return (
        <svg {...common}>
          <circle cx="5" cy="12" r="1.4" />
          <circle cx="12" cy="12" r="1.4" />
          <circle cx="19" cy="12" r="1.4" />
        </svg>
      );
    case "signout":
      return (
        <svg {...common}>
          <path d="M10 4H5v16h5" />
          <path d="M14 8l4 4-4 4" />
          <path d="M18 12H9" />
        </svg>
      );
  }
}

function sidebarStyle(collapsed: boolean, animate: boolean): React.CSSProperties {
  return {
    width: collapsed ? 68 : 236,
    flexShrink: 0,
    background: tokens.color.sidebar,
    borderRight: `1px solid ${tokens.color.border2}`,
    padding: collapsed ? "26px 10px" : "26px 18px",
    display: "flex",
    flexDirection: "column",
    alignItems: collapsed ? "center" : "stretch",
    // Animate only a toggle, never the first paint (F003).
    transition: animate ? "width .2s ease, padding .2s ease" : "none",
  };
}

const brand: React.CSSProperties = {
  fontFamily: tokens.font.serif,
  fontSize: 30,
  letterSpacing: "-.5px",
  lineHeight: 1,
};

const menuLabel: React.CSSProperties = {
  fontSize: 11,
  letterSpacing: ".12em",
  textTransform: "uppercase",
  color: tokens.color.muted2,
  padding: "0 10px 10px",
};

// Phone dock item: 48x48 round, light circle with an ink icon when active.
function dockItemStyle(active: boolean): React.CSSProperties {
  return {
    position: "relative",
    display: "grid",
    placeItems: "center",
    width: 48,
    height: 48,
    padding: 0,
    border: "none",
    borderRadius: tokens.radius.pill,
    textDecoration: "none",
    cursor: "pointer",
    color: active ? tokens.color.ink : tokens.color.inkTextMuted,
    background: active ? tokens.color.inkText : "transparent",
  };
}

const dockMenuRow: React.CSSProperties = {
  display: "flex",
  alignItems: "center",
  gap: 10,
  minHeight: 44,
  padding: "10px 12px",
  borderRadius: tokens.radius.sm,
  color: tokens.color.ink,
  fontSize: 14,
  textDecoration: "none",
};

// Floating pill dock for phones (261115-s37). The More menu copies RowMenu's
// behaviour (focus first item, outside mousedown, capture-phase Escape, Tab
// closes) but opens upward, has an icon trigger and holds a Link.
function PhoneDock({
  pathname,
  isActive,
  inboxLabel,
  badge,
  name,
  setupOpen,
}: {
  pathname: string;
  isActive: (href: string) => boolean;
  inboxLabel: string;
  badge: string | null;
  name: string;
  setupOpen: boolean;
}) {
  const uid = useId();
  const [moreOpen, setMoreOpen] = useState(false);
  const wrapRef = useRef<HTMLSpanElement>(null);
  const btnRef = useRef<HTMLButtonElement>(null);
  const btnId = `${uid}-more`;
  const menuId = `${uid}-menu`;
  const settings = NAV_LINKS.find((l) => l.href === "/settings")!;

  useEffect(() => {
    if (!moreOpen) return;
    wrapRef.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
    const onDown = (e: MouseEvent) => {
      if (!wrapRef.current?.contains(e.target as Node)) setMoreOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopPropagation();
      setMoreOpen(false);
      btnRef.current?.focus();
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey, true);
    };
  }, [moreOpen]);

  // Close the menu when the route changes.
  useEffect(() => {
    setMoreOpen(false);
  }, [pathname]);

  return (
    <nav
      className="app-dock"
      aria-label="Main"
      style={{
        position: "fixed",
        left: "50%",
        transform: "translateX(-50%)",
        bottom: "calc(20px + env(safe-area-inset-bottom))",
        // above page content, below RowMenu/scrim 10, drawer 20 and modals 100
        zIndex: 5,
        gap: 2,
        padding: 6,
        background: tokens.color.ink,
        borderRadius: tokens.radius.pill,
        boxShadow: "0 8px 24px rgba(35,32,27,.25)",
      }}
    >
      {NAV_LINKS.filter((l) => l.href !== "/settings").map(({ href, label, icon }) => {
        const active = isActive(href);
        return (
          <Link
            key={href}
            href={href}
            className="dock-item"
            style={dockItemStyle(active)}
            aria-label={icon === "inbox" ? inboxLabel : label}
            aria-current={active ? "page" : undefined}
          >
            <span aria-hidden style={{ display: "inline-flex", width: 20, height: 20 }}>
              <Icon name={icon} />
            </span>
            {icon === "inbox" && badge !== null && (
              <span
                aria-hidden
                className="dock-badge"
                style={{
                  position: "absolute",
                  top: 3,
                  right: 3,
                  minWidth: 18,
                  height: 18,
                  padding: "0 5px",
                  borderRadius: tokens.radius.pill,
                  fontSize: 11,
                  fontWeight: 700,
                  lineHeight: "16px",
                  textAlign: "center",
                  fontVariantNumeric: "tabular-nums",
                  boxSizing: "border-box",
                  background: tokens.color.tintWarm,
                  color: tokens.color.ink,
                  border: `1px solid ${tokens.color.border2}`,
                }}
              >
                {badge}
              </span>
            )}
          </Link>
        );
      })}
      <span ref={wrapRef} style={{ position: "relative", display: "flex" }}>
        <button
          ref={btnRef}
          type="button"
          id={btnId}
          className="dock-item"
          style={dockItemStyle(moreOpen || isActive("/settings"))}
          aria-label="More"
          aria-haspopup="menu"
          aria-expanded={moreOpen}
          aria-controls={moreOpen ? menuId : undefined}
          onClick={() => setMoreOpen((o) => !o)}
        >
          <span aria-hidden style={{ display: "inline-flex", width: 20, height: 20 }}>
            <Icon name="more" />
          </span>
        </button>
        {moreOpen && (
          <div
            role="menu"
            id={menuId}
            aria-labelledby={btnId}
            style={{
              position: "absolute",
              right: 0,
              bottom: "calc(100% + 10px)",
              minWidth: 168,
              padding: 6,
              background: tokens.color.card,
              border: `1px solid ${tokens.color.border}`,
              borderRadius: tokens.radius.md,
              boxShadow: "0 8px 24px rgba(35,32,27,.15)",
            }}
            onKeyDown={(e) => {
              if (e.key === "Tab") {
                setMoreOpen(false);
                return;
              }
              if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
              e.preventDefault();
              const els = Array.from(e.currentTarget.querySelectorAll<HTMLElement>('[role="menuitem"]'));
              const i = els.indexOf(document.activeElement as HTMLElement);
              const step = e.key === "ArrowDown" ? 1 : -1;
              els[(i + step + els.length) % els.length]?.focus();
            }}
          >
            {name && (
              <div
                role="none"
                style={{
                  padding: "6px 12px 8px",
                  fontSize: 12,
                  lineHeight: 1.45,
                  color: tokens.color.muted3,
                  overflowWrap: "anywhere",
                  display: "-webkit-box",
                  WebkitLineClamp: 2,
                  WebkitBoxOrient: "vertical",
                  overflow: "hidden",
                }}
              >
                Signed in as {name}
              </div>
            )}
            {setupOpen && (
              <Link href={FINISH_SETUP.href} role="menuitem" tabIndex={-1} className="dock-menu-item" style={dockMenuRow}>
                <span aria-hidden style={{ display: "inline-flex", width: 20, height: 20 }}>
                  <Icon name={FINISH_SETUP.icon} />
                </span>
                {FINISH_SETUP.label}
              </Link>
            )}
            <Link
              href={settings.href}
              role="menuitem"
              tabIndex={-1}
              className="dock-menu-item"
              aria-current={isActive(settings.href) ? "page" : undefined}
              style={dockMenuRow}
            >
              <span aria-hidden style={{ display: "inline-flex", width: 20, height: 20 }}>
                <Icon name={settings.icon} />
              </span>
              {settings.label}
            </Link>
            <form method="post" action="/auth/logout" role="none" style={{ margin: 0 }}>
              <button type="submit" role="menuitem" tabIndex={-1} className="dock-menu-item" style={dockMenuRow}>
                <span aria-hidden style={{ display: "inline-flex", width: 20, height: 20 }}>
                  <Icon name="signout" />
                </span>
                Sign out
              </button>
            </form>
          </div>
        )}
      </span>
    </nav>
  );
}

export default function Nav({ initialCollapsed = false }: { initialCollapsed?: boolean }) {
  const pathname = usePathname();
  const [collapsed, setCollapsed] = useState(initialCollapsed);
  const [animate, setAnimate] = useState(false);
  // Pending Inbox count: null until the first valid count arrives.
  const [pending, setPending] = useState<number | null>(null);
  const [inboxOffline, setInboxOffline] = useState(false);
  // Display name, else username; "" while loading or when /me fails.
  const [name, setName] = useState("");
  // Null until /me answers, and when it gives no setup state: no entry then (D-07).
  const [setup, setSetup] = useState<Setup | null>(null);
  const setupOpen = !!setup && !setup.done;

  useEffect(() => {
    let live = true;
    fetch("/api/auth/me", { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        const n = typeof d?.display_name === "string" && d.display_name ? d.display_name : d?.username;
        if (!live) return;
        setName(typeof n === "string" ? n : "");
        setSetup(readSetup(d));
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, []);

  const poll = useVisiblePoll<number>({
    url: "/api/proposals/counts",
    intervalMs: 30_000,
    parse: parsePendingCount,
    onData: (n) => setPending(n),
  });
  const offline = poll.offline || inboxOffline;

  // The Inbox page pushes fresher state through window events; anything that
  // is not a valid count is ignored (T-33-08).
  useEffect(() => {
    const onCount = (e: Event) => {
      const detail = (e as CustomEvent).detail;
      if (isPendingCount(detail)) setPending(detail as number);
    };
    const onOff = () => setInboxOffline(true);
    const onOn = () => setInboxOffline(false);
    window.addEventListener("monai:inbox-count", onCount);
    window.addEventListener("monai:inbox-offline", onOff);
    window.addEventListener("monai:inbox-online", onOn);
    return () => {
      window.removeEventListener("monai:inbox-count", onCount);
      window.removeEventListener("monai:inbox-offline", onOff);
      window.removeEventListener("monai:inbox-online", onOn);
    };
  }, []);

  // Finishing or putting off setup says so through a window event (lib/setup.ts).
  useEffect(() => {
    const onSetup = (e: Event) => {
      const next = readSetup({ setup: (e as CustomEvent).detail });
      if (next) setSetup(next);
    };
    window.addEventListener("monai:setup", onSetup);
    return () => window.removeEventListener("monai:setup", onSetup);
  }, []);

  // One-time move from localStorage: a browser that saved its choice before the
  // cookie existed gets it applied once and copied into the cookie.
  useEffect(() => {
    if (document.cookie.split("; ").some((c) => c.startsWith(SIDEBAR_COOKIE + "="))) return;
    try {
      const saved = localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === "true";
      setCollapsed(saved);
      writeSidebarCookie(saved);
    } catch {
      // ignore (e.g. storage disabled)
    }
  }, []);

  function toggleCollapsed() {
    const next = !collapsed;
    setAnimate(true);
    setCollapsed(next);
    writeSidebarCookie(next);
    try {
      localStorage.setItem(SIDEBAR_COLLAPSED_KEY, String(next));
    } catch {
      // ignore (e.g. storage disabled)
    }
  }

  function isActive(href: string) {
    return pathname === href || pathname.startsWith(href + "/");
  }

  return (
    <>
    <aside className="app-sidebar" style={sidebarStyle(collapsed, animate)}>
      <div
        className="brand-word"
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: collapsed ? "center" : "space-between",
          gap: 8,
          padding: collapsed ? "0 0 26px" : "0 10px 26px",
        }}
      >
        {!collapsed && (
          <div style={{ display: "flex", alignItems: "baseline", gap: 8 }}>
            <span style={brand}>monai</span>
            <span
              style={{
                width: 6,
                height: 6,
                borderRadius: "50%",
                background: tokens.color.green,
                marginBottom: 4,
              }}
            />
          </div>
        )}
        <button
          type="button"
          onClick={toggleCollapsed}
          aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          style={{
            display: "inline-flex",
            alignItems: "center",
            justifyContent: "center",
            width: 24,
            height: 24,
            padding: 0,
            border: "none",
            background: "transparent",
            color: tokens.color.muted3,
            cursor: "pointer",
          }}
        >
          <svg
            width={16}
            height={16}
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth={1.7}
            strokeLinecap="round"
            strokeLinejoin="round"
            style={{
              transform: collapsed ? "rotate(180deg)" : undefined,
              transition: "transform .2s ease",
            }}
          >
            <path d="M15 18l-6-6 6-6" />
          </svg>
        </button>
      </div>

      {!collapsed && (
        <div className="menu-label" style={menuLabel}>Menu</div>
      )}

      <nav style={{ display: "flex", flexDirection: "column", gap: 4 }}>
        {[...NAV_LINKS, ...(setupOpen ? [FINISH_SETUP] : [])].map(({ href, label, icon }) => {
          const active = isActive(href);
          const itemStyle: React.CSSProperties = {
            display: "flex",
            alignItems: "center",
            justifyContent: collapsed ? "center" : "flex-start",
            gap: collapsed ? 0 : 12,
            padding: collapsed ? "11px" : "11px 12px",
            borderRadius: tokens.radius.md,
            fontSize: 14,
            fontWeight: active ? 600 : 500,
            textDecoration: "none",
            color: active ? tokens.color.inkText : tokens.color.muted3,
            background: active ? tokens.color.ink : "transparent",
            transition: "background .2s ease, color .2s ease",
            ...(icon === "inbox" ? { position: "relative" as const } : {}),
          };
          const badge = icon === "inbox" ? badgeText(pending, offline) : null;
          return (
            <Link
              key={href}
              href={href}
              className="nav-item"
              style={itemStyle}
              aria-label={
                icon === "inbox" ? navInboxLabel(pending, offline) : label
              }
              title={collapsed ? label : undefined}
            >
              <span
                style={{ display: "inline-flex", width: 20, height: 20 }}
                aria-hidden
              >
                <Icon name={icon} />
              </span>
              {!collapsed && <span className="nav-label">{label}</span>}
              {badge !== null && (
                <span
                  aria-hidden
                  className="nav-badge"
                  style={{
                    borderRadius: tokens.radius.pill,
                    minWidth: 20,
                    height: 20,
                    padding: "0 8px",
                    fontSize: 12,
                    fontWeight: 600,
                    lineHeight: "20px",
                    textAlign: "center",
                    fontVariantNumeric: "tabular-nums",
                    boxSizing: "border-box",
                    background: tokens.color.tintWarm,
                    color: tokens.color.ink,
                    border: `1px solid ${tokens.color.border2}`,
                    ...(collapsed
                      ? { position: "absolute", top: 4, right: 4 }
                      : { marginLeft: "auto" }),
                  }}
                >
                  {badge}
                </span>
              )}
            </Link>
          );
        })}
      </nav>

      <div style={{ marginTop: "auto", display: "flex", flexDirection: "column", gap: 10 }}>
      <form
        method="post"
        action="/auth/logout"
        style={{ margin: 0, display: "flex", alignItems: "center", justifyContent: "center", gap: 8, padding: collapsed ? 0 : "0 10px" }}
      >
        {collapsed ? (
          <button
            type="submit"
            aria-label="Sign out"
            title="Sign out"
            style={{
              display: "inline-flex",
              alignItems: "center",
              justifyContent: "center",
              width: 44,
              height: 44,
              padding: 0,
              border: "none",
              borderRadius: tokens.radius.md,
              background: "transparent",
              color: tokens.color.muted3,
            }}
          >
            <span aria-hidden style={{ display: "inline-flex", width: 20, height: 20 }}>
              <Icon name="signout" />
            </span>
          </button>
        ) : (
          <>
            <span
              className="nav-identity-name"
              title={name || undefined}
              style={{
                flex: 1,
                minWidth: 0,
                fontSize: 12,
                fontWeight: 600,
                lineHeight: 1.45,
                whiteSpace: "nowrap",
                overflow: "hidden",
                textOverflow: "ellipsis",
              }}
            >
              {name}
            </span>
            <button
              type="submit"
              className="nav-signout tap44"
              style={{
                padding: 0,
                border: "none",
                background: "transparent",
                fontSize: 12,
                fontWeight: 400,
                lineHeight: 1.45,
                color: tokens.color.muted3,
              }}
            >
              Sign out
            </button>
          </>
        )}
      </form>
      {!collapsed && (
        <div
          className="footer-card"
          style={{
            padding: 14,
            background: tokens.color.footerCard,
            border: `1px solid ${tokens.color.border2}`,
            borderRadius: tokens.radius.md,
          }}
        >
          <div style={{ fontSize: 13, fontWeight: 600, marginBottom: 3 }}>
            Local-first
          </div>
          <div
            style={{
              fontSize: 12,
              color: tokens.color.muted,
              lineHeight: 1.45,
            }}
          >
            Your data stays on this machine.
          </div>
        </div>
      )}
      </div>
    </aside>
    <PhoneDock
      pathname={pathname}
      isActive={isActive}
      inboxLabel={navInboxLabel(pending, offline)}
      badge={badgeText(pending, offline)}
      name={name}
      setupOpen={setupOpen}
    />
    </>
  );
}
