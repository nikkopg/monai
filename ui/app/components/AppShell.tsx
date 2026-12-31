"use client";

import { usePathname } from "next/navigation";
import { useEffect } from "react";
import Nav from "./Nav";
import { initHideAmounts } from "./HideAmounts";
import { tokens } from "../styles";
import { safeNext } from "../lib/session";

const bare = (path: string) => path === "/login" || path.startsWith("/reset/") || path.startsWith("/invite/");

// A 401 from /api/* while the session has ended sends the browser once, by full
// navigation, to sign-in with the current page kept. Installed at module load
// (not in an effect): child effects run first, so Nav's /api/auth/me would beat
// it. The response always passes through unchanged, so existing 401 branches
// keep their copy.
function installSessionGuard() {
  const w = window as Window & { __monaiSessionGuard?: boolean };
  if (w.__monaiSessionGuard) return; // hot reload re-runs this module
  w.__monaiSessionGuard = true;
  const orig = window.fetch.bind(window);
  let fired = false;
  // Sign out ends the session before this page has gone: its late 401s must not turn that into
  // "session ended". A page brought back by Back is guarded again.
  window.addEventListener("submit", (e) => {
    if ((e.target as Element).getAttribute("action") === "/auth/logout") fired = true;
  });
  window.addEventListener("pageshow", (e) => {
    if (e.persisted) fired = false;
  });
  window.fetch = async (input, init) => {
    const res = await orig(input, init);
    if (res.status !== 401 || fired || bare(location.pathname)) return res;
    const url = new URL(input instanceof Request ? input.url : String(input), location.href);
    if (url.origin !== location.origin || !url.pathname.startsWith("/api/")) return res;
    // Approve and reject answer 401 when the proxy withholds the approver key, and
    // chat has its own 401 copy: only /api/auth/me saying 401 means the session ended.
    const ended =
      url.pathname === "/api/auth/me" ||
      (await orig("/api/auth/me", { cache: "no-store" }).then((r) => r.status === 401, () => false));
    if (ended && !fired) {
      fired = true;
      location.assign("/login?expired=1&next=" + encodeURIComponent(safeNext(location.pathname + location.search)));
    }
    return res;
  };
}
if (typeof window !== "undefined") installSessionGuard();

// The centered app frame + panel + sidebar, moved out of layout.tsx so /login,
// /reset/ and /invite/ can render without it (and without Nav's /api polling). usePathname also
// covers client-side navigation, which a root layout cannot see.
export default function AppShell({
  children,
  sidebarCollapsed = false,
}: {
  children: React.ReactNode;
  sidebarCollapsed?: boolean;
}) {
  const pathname = usePathname();
  const isBare = bare(pathname);
  // The user's saved hide-amounts choice goes onto <html> before any page data arrives; bare pages have no session to ask.
  useEffect(() => {
    if (!isBare) void initHideAmounts();
  }, [isBare]);
  // /welcome drops the frame but is not bare(): it still needs the ended-session guard and hide-amounts setup.
  if (isBare || pathname === "/welcome") return <>{children}</>;
  return (
    <>
      {/* Centered app frame — mockup shell geometry */}
      <div
        className="app-frame"
        style={{
          minHeight: "100vh",
          display: "flex",
          justifyContent: "center",
          alignItems: "flex-start",
          padding: 28,
          boxSizing: "border-box",
        }}
      >
        <div
          className="app-panel"
          style={{
            width: 1240,
            maxWidth: "100%",
            minHeight: "calc(100vh - 56px)",
            display: "flex",
            background: tokens.color.panel,
            border: `1px solid ${tokens.color.border2}`,
            borderRadius: tokens.radius.xl,
            // clip, not hidden: hidden makes this a scroll container and stops the chat
            // composer's `position: sticky` from pinning to the window (D-22a).
            overflow: "clip",
            boxShadow: tokens.shadow.panel,
          }}
        >
          <Nav initialCollapsed={sidebarCollapsed} />
          <main style={{ flex: 1, minWidth: 0, overflowX: "clip" }}>
            {children}
          </main>
        </div>
      </div>
    </>
  );
}
