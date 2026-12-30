import { useEffect, useRef, useState, type ComponentProps } from "react";
import { Eye, EyeOff } from "lucide-react";
import { Button } from "./ui/Button";
import { Problem } from "../api/client";
export function Field({
  label,
  name,
  type = "text",
  hint,
  ...props
}: ComponentProps<"input"> & { label: string; name: string; hint?: string }) {
  const [show, set] = useState(false);
  return (
    <div className="field">
      <label htmlFor={name}>{label}</label>
      <div className="relative">
        <input
          data-secret={type === "password" ? "yes" : undefined}
          id={name}
          name={name}
          type={show ? "text" : type}
          required
          maxLength={128}
          aria-describedby={hint ? name + "-hint" : undefined}
          {...props}
        />
        {type === "password" && (
          <Button
            type="button"
            variant="icon"
            aria-label={(show ? "Hide " : "Show ") + label.toLowerCase()}
            aria-pressed={show}
            onClick={() => set(!show)}
          >
            {show ? <EyeOff /> : <Eye />}
          </Button>
        )}
      </div>
      {hint && <small id={name + "-hint"}>{hint}</small>}
    </div>
  );
}
export const displayError = (v: string) =>
  !v.trim() ||
  Array.from(v.trim()).length > 64 ||
  /[^\p{L}\p{M}\p{N}\p{P}\p{S} ]/u.test(v)
    ? "Enter a display name of 1–64 printable characters."
    : "";
export function passwordError(p: string, c: string, owner = false) {
  if (p !== c) return "The passwords must match.";
  if (
    Array.from(p).length < (owner ? 13 : 14) ||
    Array.from(p).length > 128 ||
    new Set(p).size < 6 ||
    p.trim() !== p ||
    /[^\p{L}\p{M}\p{N}\p{P}\p{S} ]/u.test(p)
  )
    return "Check password length, spacing and distinct characters.";
  if (
    ["password123456", "1234567890123456", "qwertyuiop123456"].includes(
      p.toLowerCase(),
    )
  )
    return "Choose a less common password.";
  return "";
}
export function PasswordPair({ owner = false }: { owner?: boolean }) {
  return (
    <>
      <Field
        type="password"
        name="password"
        label="New password"
        autoComplete="new-password"
        hint={`${owner ? 13 : 14}–128 characters, at least 6 distinct. No leading or trailing spaces.`}
      />
      <Field
        type="password"
        name="confirmation"
        label="Confirm password"
        autoComplete="new-password"
      />
    </>
  );
}
export function useSubmission() {
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [wait, setWait] = useState(0);
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);
  useEffect(() => {
    if (wait) {
      const t = setTimeout(() => setWait((n) => n - 1), 1000);
      return () => clearTimeout(t);
    }
  }, [wait]);
  async function run(action: (signal: AbortSignal) => Promise<void>) {
    if (active.current || wait) return;
    const req = (active.current = new AbortController());
    setBusy(true);
    setError("");
    try {
      await action(req.signal);
    } catch (e) {
      if (!req.signal.aborted) {
        setError(
          e instanceof Problem
            ? e.message
            : "The result is uncertain. Verify before retrying.",
        );
        if (e instanceof Problem) setWait(e.wait);
      }
    } finally {
      active.current = null;
      setBusy(false);
    }
  }
  return {
    run,
    busy,
    locked: busy || wait > 0,
    notice: error ? (
      <p role="alert">
        {error} {wait > 0 && "Try again in " + wait + "s."}
      </p>
    ) : null,
  };
}
