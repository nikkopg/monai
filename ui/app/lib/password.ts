/**
 * The new-password rule (Phase 46), shared by the reset route, its form island
 * and Settings' Password card. Wording matches the backend's ValueError
 * (backend/users.py check_new_password).
 */
export const PASSWORD_ERRORS = {
  short: "Use at least 10 characters.",
  long: "Use 256 characters or fewer.",
  mismatch: "The two passwords don't match.",
} as const;
export type PasswordProblem = keyof typeof PASSWORD_ERRORS;

/** 10 to 256 characters counted in code points, like Python's len(); then the two must match. */
export function passwordProblem(pw: string, confirm: string): PasswordProblem | null {
  const n = Array.from(pw).length;
  if (n < 10) return "short";
  if (n > 256) return "long";
  return pw === confirm ? null : "mismatch";
}
