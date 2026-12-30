import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ArrowRight, Clock3 } from "lucide-react";
import { login, me, pending, Problem, send } from "../api/client";
import { announce, destination } from "../app/session";
import { Logo } from "../components/Brand";
import {
  displayError,
  Field,
  PasswordPair,
  passwordError,
  useSubmission,
} from "../components/Forms";
import { Button } from "../components/ui/Button";

export function usernameError(value: string) {
  const v = value.trim().toLowerCase();
  return !/^[a-z][a-z0-9_.-]{2,31}$/.test(v) ||
    [
      "owner",
      "ownio",
      "root",
      "admin",
      "system",
      "support",
      "api",
      "null",
    ].includes(v)
    ? "Choose a non-reserved username of 3–32 characters, starting with a letter."
    : "";
}
export function Access({ register }: { register: boolean }) {
  const navigate = useNavigate(),
    [params] = useSearchParams(),
    task = useSubmission();
  const enter = () => {
    announce();
    navigate(destination(params.get("next")), { replace: true });
  };
  return (
    <section className="auth">
      <div className="stamp">
        <Logo compact />
      </div>
      <h1>{register ? "Request access" : "Welcome back"}</h1>
      <p>
        {register
          ? "Create an account for owner approval."
          : "Sign in to your developer console."}
      </p>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          const form = event.currentTarget;
          void task.run(async (signal) => {
            const d = Object.fromEntries(new FormData(form)) as Record<
              string,
              string
            >;
            const invalid =
              register &&
              (displayError(d.display_name) ||
                usernameError(d.username) ||
                passwordError(d.password, d.confirmation));
            try {
              if (invalid) throw new Problem(400, invalid);
              if (register) {
                await send("register", pending, d, signal);
                navigate("/pending", { replace: true });
              } else {
                const result = await send("login", login, d, signal);
                if (result.purpose === "recovery") {
                  announce();
                  navigate("/recovery", { replace: true });
                } else enter();
              }
            } catch (e) {
              if (signal.aborted) return;
              if (e instanceof Problem && (!e.status || e.status >= 500)) {
                if (!register) {
                  try {
                    await send("me", me, {}, signal);
                    enter();
                    return;
                  } catch {
                    /* Continue without assuming success. */
                  }
                }
                throw new Problem(
                  0,
                  register
                    ? "Registration could not be confirmed. Check with the owner before submitting again."
                    : "Sign-in could not be confirmed. Refresh to check your session.",
                );
              }
              throw e;
            } finally {
              for (const el of form.querySelectorAll<HTMLInputElement>(
                "input[data-secret]",
              ))
                el.value = "";
            }
          });
        }}
      >
        {register && (
          <Field
            label="Display name"
            name="display_name"
            autoComplete="name"
            maxLength={64}
          />
        )}
        <Field
          label="Username"
          name="username"
          autoComplete="username"
          autoCapitalize="none"
          spellCheck={false}
          hint={
            register
              ? "3–32 characters. Start with a letter. Use letters, numbers, dots, underscores or hyphens."
              : undefined
          }
        />
        {register ? (
          <PasswordPair />
        ) : (
          <Field
            label="Password"
            name="password"
            type="password"
            autoComplete="current-password"
          />
        )}
        {task.notice}
        <Button disabled={task.locked}>
          {task.busy ? "Please wait…" : register ? "Submit request" : "Sign in"}
          <ArrowRight />
        </Button>
      </form>
      <p>
        {register ? "Already approved?" : "New to Ownio?"}{" "}
        <Link to={register ? "/login" : "/register"}>
          {register ? "Sign in" : "Request access"}
        </Link>
      </p>
    </section>
  );
}
export function Pending() {
  return (
    <section className="auth">
      <Clock3 size={38} />
      <h1>Approval pending</h1>
      <p>
        Your request has been submitted. The owner must approve your account
        before you can sign in.
      </p>
      <Button asChild>
        <Link to="/login">
          Return to sign in <ArrowRight />
        </Link>
      </Button>
    </section>
  );
}
