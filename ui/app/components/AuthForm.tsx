"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { PASSWORD_ERRORS, passwordProblem, type PasswordProblem } from "../lib/password";
import { btn, input, label, notice, tokens } from "../styles";

const t = tokens.color;
// The .auth-input class sets the 16px text (no iOS zoom on focus); the inline size would win over it.
const { fontSize: _fs, ...field } = input;

const ERRORS = {
  error: "That username or password didn't match. Try again.",
  slow: "That username or password didn't match. After several wrong tries, sign-in slows down. Wait a few seconds and try again.",
  down: "monai couldn't reach its server. Try again in a minute.",
} as const;
const NOTICES = {
  expired: "Your session ended. Sign in again to pick up where you left off.",
  out: "You're signed out.",
} as const;

const RESET_DOWN = "monai couldn't reach its server. Your link still works. Try again in a minute.";
export type ResetError = PasswordProblem | "down";
export type InviteError = PasswordProblem | "taken" | "name" | "display" | "down";
const INVITE_ERRORS = {
  ...PASSWORD_ERRORS,
  taken: "That username is taken. Choose another.",
  name: "Use 3 to 32 letters, numbers, dots, dashes or underscores.",
  display: "Use 64 characters or fewer, with no tabs or line breaks.",
  down: "monai couldn't reach its server. Your invite still works. Try again in a minute.",
} as const;

type LoginProps = {
  kind: "login";
  next: string;
  u: string;
  error: keyof typeof ERRORS | null;
  notice: keyof typeof NOTICES | null;
};
type ResetProps = { kind: "reset"; token: string; username: string; error: ResetError | null };
// error is the raw ?e= value: anything unknown shows no error.
type InviteProps = { kind: "invite"; token: string; error: string; username: string; displayName: string };

// Plain HTML forms (they post with JavaScript off); the island only adds the pending state and, on reset, the mirror check.
export default function AuthForm(props: LoginProps | ResetProps | InviteProps) {
  if (props.kind === "invite") return <InviteForm {...props} />;
  return props.kind === "reset" ? <ResetForm {...props} /> : <LoginForm {...props} />;
}

function usePending() {
  const [pending, setPending] = useState(false);
  // A back-forward cache restore must not leave a dead button.
  useEffect(() => {
    const onShow = (e: PageTransitionEvent) => {
      if (e.persisted) setPending(false);
    };
    window.addEventListener("pageshow", onShow);
    return () => window.removeEventListener("pageshow", onShow);
  }, []);
  return [pending, setPending] as const;
}

const fieldLabel = { ...label, color: t.muted3, marginBottom: 8 };
const errText = { fontSize: 12, lineHeight: 1.45, color: t.terracottaText };
const shell = { background: t.card, border: `1px solid ${t.border}`, borderRadius: tokens.radius.lg };
const formStyle = { display: "flex", flexDirection: "column", gap: 16 } as const;
const submitStyle = (pending: boolean) => ({ ...btn, width: "100%", minHeight: 44, lineHeight: 1.5, ...(pending ? { opacity: 0.6, cursor: "wait" } : {}) });

function LoginForm({ next, u, error, notice: note }: LoginProps) {
  const [pending, setPending] = usePending();
  const [slowNote, setSlowNote] = useState(false);

  useEffect(() => {
    if (!pending) {
      setSlowNote(false);
      return;
    }
    const id = setTimeout(() => setSlowNote(true), 3000);
    return () => clearTimeout(id);
  }, [pending]);

  const onSubmit = (e: FormEvent<HTMLFormElement>) => {
    if (pending) e.preventDefault();
    else setPending(true);
  };

  const invalid = error ? { "aria-invalid": true, "aria-describedby": "login-err" } : {};
  const fieldStyle = error ? { ...field, borderColor: t.terracotta } : field;

  return (
    <div className="auth-inner" style={shell}>
      <form method="post" action="/auth/login" onSubmit={onSubmit} style={formStyle}>
        <input type="hidden" name="next" value={next} />
        {note && (
          <div role="status" style={{ ...notice, color: t.text }}>
            {NOTICES[note]}
          </div>
        )}
        {error && (
          <div id="login-err" role="alert" style={errText}>
            {ERRORS[error]}
          </div>
        )}
        <div>
          <label htmlFor="login-username" style={fieldLabel}>
            Username
          </label>
          <input
            id="login-username"
            name="username"
            type="text"
            autoComplete="username"
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            defaultValue={u}
            autoFocus={!u}
            className="auth-input"
            style={fieldStyle}
            {...invalid}
          />
        </div>
        <div>
          <label htmlFor="login-password" style={fieldLabel}>
            Password
          </label>
          <input
            id="login-password"
            name="password"
            type="password"
            autoComplete="current-password"
            autoFocus={!!u}
            className="auth-input"
            style={fieldStyle}
            {...invalid}
          />
        </div>
        <div>
          <label style={{ display: "flex", alignItems: "center", gap: 8, minHeight: 44, fontSize: 14, lineHeight: 1.5, color: t.text, cursor: "pointer" }}>
            <input id="login-remember" type="checkbox" name="remember" style={{ accentColor: t.green, width: 16, height: 16, margin: 0 }} />
            Keep me signed in for 30 days
          </label>
          <div style={{ fontSize: 12, lineHeight: 1.45, color: t.muted3 }}>Otherwise you are signed out after 12 hours.</div>
        </div>
        <button
          type="submit"
          className="login-submit tap44"
          aria-disabled={pending || undefined}
          style={submitStyle(pending)}
        >
          {pending ? "Signing in…" : "Sign in"}
        </button>
        {slowNote && (
          <div role="status" style={{ fontSize: 12, lineHeight: 1.45, color: t.muted3 }}>
            Still working. Repeated wrong tries are slowed down on purpose.
          </div>
        )}
      </form>
    </div>
  );
}

function ResetForm({ token, username, error }: ResetProps) {
  const [pending, setPending] = usePending();
  const [problem, setProblem] = useState<PasswordProblem | null>(error === "down" ? null : error);
  const newRef = useRef<HTMLInputElement>(null);
  const confirmRef = useRef<HTMLInputElement>(null);

  const onSubmit = (e: FormEvent<HTMLFormElement>) => {
    if (pending) return e.preventDefault();
    const p = passwordProblem(newRef.current?.value ?? "", confirmRef.current?.value ?? "");
    setProblem(p);
    if (!p) return setPending(true);
    e.preventDefault();
    (p === "mismatch" ? confirmRef : newRef).current?.focus();
  };

  const onNew = problem === "short" || problem === "long";
  const onConfirm = problem === "mismatch";
  const bad = (on: boolean, errId: string, base?: string) =>
    on
      ? { "aria-invalid": true, "aria-describedby": [base, errId].filter(Boolean).join(" "), style: { ...field, borderColor: t.terracotta } }
      : { "aria-describedby": base, style: field };

  return (
    <div className="auth-inner" style={shell}>
      <form method="post" action="/auth/reset" onSubmit={onSubmit} style={formStyle}>
        <input type="hidden" name="token" value={token} />
        {error === "down" && (
          <div role="alert" style={errText}>
            {RESET_DOWN}
          </div>
        )}
        <div>
          <label htmlFor="reset-username" style={fieldLabel}>
            Username
          </label>
          <input id="reset-username" name="username" type="text" autoComplete="username" readOnly value={username} className="auth-input" style={{ ...field, color: t.muted3 }} />
        </div>
        <div>
          <label htmlFor="reset-new" style={fieldLabel}>
            New password
          </label>
          <input id="reset-new" ref={newRef} name="password" type="password" autoComplete="new-password" autoFocus={!onConfirm} className="auth-input" {...bad(onNew, "reset-new-err", "reset-new-help")} />
          <div id="reset-new-help" style={{ ...errText, color: t.muted3, marginTop: 4 }}>
            At least 10 characters. Any characters are fine.
          </div>
          {onNew && (
            <div id="reset-new-err" role="alert" style={{ ...errText, marginTop: 4 }}>
              {problem && PASSWORD_ERRORS[problem]}
            </div>
          )}
        </div>
        <div>
          <label htmlFor="reset-confirm" style={fieldLabel}>
            Confirm new password
          </label>
          <input id="reset-confirm" ref={confirmRef} name="confirm" type="password" autoComplete="new-password" autoFocus={onConfirm} className="auth-input" {...bad(onConfirm, "reset-confirm-err")} />
          {onConfirm && (
            <div id="reset-confirm-err" role="alert" style={{ ...errText, marginTop: 4 }}>
              {PASSWORD_ERRORS.mismatch}
            </div>
          )}
        </div>
        <button type="submit" className="login-submit tap44" aria-disabled={pending || undefined} style={submitStyle(pending)}>
          {pending ? "Saving…" : "Set password"}
        </button>
      </form>
    </div>
  );
}

function InviteForm({ token, error, username, displayName }: InviteProps) {
  const [pending, setPending] = usePending();
  const [problem, setProblem] = useState<InviteError | null>(error in INVITE_ERRORS ? (error as InviteError) : null);
  const newRef = useRef<HTMLInputElement>(null);
  const confirmRef = useRef<HTMLInputElement>(null);

  const onSubmit = (e: FormEvent<HTMLFormElement>) => {
    if (pending) return e.preventDefault();
    const p = passwordProblem(newRef.current?.value ?? "", confirmRef.current?.value ?? "");
    setProblem(p);
    if (!p) return setPending(true);
    e.preventDefault();
    (p === "mismatch" ? confirmRef : newRef).current?.focus();
  };

  // Which field the current problem belongs to; the first invalid field takes focus.
  const at = (f: "user" | "display" | "new" | "confirm") =>
    problem !== null &&
    problem !== "down" &&
    ({ taken: "user", name: "user", display: "display", short: "new", long: "new", mismatch: "confirm" } as const)[problem] === f;
  const focusOn = problem === "mismatch" ? "confirm" : problem === "display" ? "display" : problem === "short" || problem === "long" ? "new" : "user";

  const bad = (f: "user" | "display" | "new" | "confirm", errId: string, base?: string) =>
    at(f)
      ? { "aria-invalid": true, "aria-describedby": [base, errId].filter(Boolean).join(" "), style: { ...field, borderColor: t.terracotta } }
      : { "aria-describedby": base, style: field };
  const err = (f: "user" | "display" | "new" | "confirm", id: string) =>
    at(f) && (
      <div id={id} role="alert" style={{ ...errText, marginTop: 4 }}>
        {INVITE_ERRORS[problem as keyof typeof INVITE_ERRORS]}
      </div>
    );
  const help = { ...errText, color: t.muted3, marginTop: 4 };

  return (
    <div className="auth-inner" style={shell}>
      <form method="post" action="/auth/invite" onSubmit={onSubmit} style={formStyle}>
        <input type="hidden" name="token" value={token} />
        {problem === "down" && (
          <div role="alert" style={errText}>
            {INVITE_ERRORS.down}
          </div>
        )}
        <div>
          <label htmlFor="invite-username" style={fieldLabel}>
            Username
          </label>
          <input
            id="invite-username"
            name="username"
            type="text"
            autoComplete="username"
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            defaultValue={username}
            autoFocus={focusOn === "user"}
            className="auth-input"
            {...bad("user", "invite-username-err", "invite-username-help")}
          />
          <div id="invite-username-help" style={help}>
            3 to 32 letters, numbers, dots, dashes or underscores. Capital letters don&apos;t matter.
          </div>
          {err("user", "invite-username-err")}
        </div>
        <div>
          <label htmlFor="invite-display" style={fieldLabel}>
            Display name
          </label>
          <input
            id="invite-display"
            name="display_name"
            type="text"
            autoComplete="name"
            defaultValue={displayName}
            autoFocus={focusOn === "display"}
            className="auth-input"
            {...bad("display", "invite-display-err", "invite-display-help")}
          />
          <div id="invite-display-help" style={help}>
            Optional. If you leave it empty, your username is used.
          </div>
          {err("display", "invite-display-err")}
        </div>
        <div>
          <label htmlFor="invite-new" style={fieldLabel}>
            Password
          </label>
          <input
            id="invite-new"
            ref={newRef}
            name="password"
            type="password"
            autoComplete="new-password"
            autoFocus={focusOn === "new"}
            className="auth-input"
            {...bad("new", "invite-new-err", "invite-new-help")}
          />
          <div id="invite-new-help" style={help}>
            At least 10 characters. Any characters are fine.
          </div>
          {err("new", "invite-new-err")}
        </div>
        <div>
          <label htmlFor="invite-confirm" style={fieldLabel}>
            Confirm password
          </label>
          <input
            id="invite-confirm"
            ref={confirmRef}
            name="confirm"
            type="password"
            autoComplete="new-password"
            autoFocus={focusOn === "confirm"}
            className="auth-input"
            {...bad("confirm", "invite-confirm-err")}
          />
          {err("confirm", "invite-confirm-err")}
        </div>
        <button type="submit" className="login-submit tap44" aria-disabled={pending || undefined} style={submitStyle(pending)}>
          {pending ? "Creating…" : "Create account"}
        </button>
      </form>
    </div>
  );
}
