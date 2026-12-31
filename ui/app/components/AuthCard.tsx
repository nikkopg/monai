import type { ReactNode } from "react";
import { tokens } from "../styles";

const t = tokens.color;

// Shared shell for /login and /reset/[token] (server component): lockup, heading,
// subline, the form, then the Local-first note. Sizes live in the .auth-* classes.
export default function AuthCard({ title, subline, children }: { title: string; subline?: string; children: ReactNode }) {
  return (
    <div className="auth-page">
      <div
        className="auth-card"
        style={{ background: t.panel, border: `1px solid ${t.border2}`, borderRadius: tokens.radius.xl, boxShadow: tokens.shadow.panel }}
      >
        <div style={{ display: "flex", alignItems: "baseline", gap: 8, marginBottom: 32 }}>
          <span style={{ fontFamily: tokens.font.serif, fontSize: 30, letterSpacing: "-0.5px", lineHeight: 1 }}>monai</span>
          <span style={{ width: 6, height: 6, borderRadius: "50%", background: t.green }} />
        </div>
        <h1 style={{ fontFamily: tokens.font.serif, fontWeight: 400, fontSize: 40, lineHeight: 1.1, letterSpacing: "-0.5px", margin: "0 0 8px" }}>
          {title}
        </h1>
        {subline && <p style={{ fontSize: 14, color: t.muted3, lineHeight: 1.5, margin: "0 0 24px" }}>{subline}</p>}
        {children}
        <div style={{ marginTop: 16, padding: "8px 16px", background: t.footerCard, border: `1px solid ${t.border2}`, borderRadius: tokens.radius.md }}>
          <b style={{ display: "block", fontSize: 12, fontWeight: 600, color: t.text, lineHeight: 1.45 }}>Local-first</b>
          <span style={{ fontSize: 12, color: t.muted3, lineHeight: 1.45 }}>Your data stays on this machine.</span>
        </div>
      </div>
    </div>
  );
}
