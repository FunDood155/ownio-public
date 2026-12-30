import { DeleteAccount } from "../management/Account";
import Privacy from "../reports/Privacy";
import { useState } from "react";
import { Check, Sun, Moon } from "lucide-react";
import { useSession, announce } from "../app/session";
import { me, ok, Problem, send } from "../api/client";
import { useTheme } from "../layouts/Shell";
import {
  displayError,
  Field,
  PasswordPair,
  passwordError,
  useSubmission,
} from "../components/Forms";
import { Button } from "../components/ui/Button";
function Edit({
  password,
  close,
}: {
  password: boolean;
  close: (message: string) => void;
}) {
  const { user, update, expire } = useSession(),
    task = useSubmission();
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        const form = e.currentTarget;
        void task.run(async (signal) => {
          const d = Object.fromEntries(new FormData(form)) as Record<
            string,
            string
          >;
          const error = password
            ? passwordError(d.password, d.confirmation, user.role === "owner")
            : displayError(d.display_name);
          if (error) {
            if (password) form.reset();
            throw new Problem(400, error);
          }
          try {
            await send(password ? "password" : "profile", ok, d, signal);
            if (!password)
              update({ ...user, display_name: d.display_name.trim() });
            announce();
            close(
              password
                ? "Password changed. Other sessions have been signed out."
                : "Display name saved.",
            );
          } catch (e) {
            if (signal.aborted) return;
            if (e instanceof Problem) {
              if (e.status === 401) {
                expire();
                return;
              }
              if (!e.status || e.status >= 500) {
                const actual = await send("me", me, {}, signal).catch((err) => {
                  if (err instanceof Problem && err.status === 401) expire();
                  throw err;
                });
                if (actual.id !== user.id) {
                  expire();
                  return;
                }
                update(actual);
                if (
                  !password &&
                  actual.display_name === d.display_name.trim()
                ) {
                  close("Display name confirmed.");
                  return;
                }
                throw new Problem(
                  0,
                  password
                    ? "Change unconfirmed. Verify your password at the next sign-in before retrying."
                    : "Change unconfirmed. Check your profile before retrying.",
                );
              }
            }
            throw e;
          } finally {
            if (password) form.reset();
          }
        });
      }}
    >
      {password ? (
        <>
          <Field
            name="current"
            label="Current password"
            type="password"
            autoComplete="current-password"
          />
          <PasswordPair owner={user.role === "owner"} />
        </>
      ) : (
        <Field
          name="display_name"
          defaultValue={user.display_name}
          maxLength={64}
          label="Display name"
          autoComplete="name"
        />
      )}
      {task.notice}
      <div className="tools">
        <Button disabled={task.locked}>
          {task.busy ? "Saving…" : "Save changes"}
        </Button>
        <Button
          type="button"
          variant="outline"
          disabled={task.busy}
          onClick={() => close("")}
        >
          Cancel
        </Button>
      </div>
    </form>
  );
}
export function Settings() {
  const { user, masked } = useSession(),
    { light, toggle } = useTheme();
  const [editing, set] = useState(""),
    [msg, notify] = useState("");
  function close(s: string) {
    set("");
    notify(s);
  }
  function edit(s: string) {
    notify("");
    set(s);
  }
  return (
    <div className="settings">
      <h1>Settings</h1>
      <p role="status">{msg}</p>
      <section>
        <h2>Account</h2>
        {editing === "name" ? (
          <Edit close={close} password={false} />
        ) : (
          <div className="row account-name">
            <div>
              <small>Display name</small>
              <strong>{user.display_name}</strong>
            </div>
            <Button
              variant="outline"
              disabled={!!editing}
              onClick={() => edit("name")}
            >
              Edit
            </Button>
          </div>
        )}
        <dl>
          {[
            ["Username", user.username],
            ["Role", user.role],
            [
              "Joined (UTC)",
              user.created
                ? new Date(user.created).toISOString().slice(0, 10)
                : "Unavailable",
            ],
          ].map(([k, v]) => (
            <div className="row" key={k}>
              <dt>{k}</dt>
              <dd className={k === "Role" ? "capitalize" : ""}>{v}</dd>
            </div>
          ))}
        </dl>
      </section>
      <section>
        <h2>Appearance</h2>
        <p>Choose the theme for this browser.</p>
        <div className="themes">
          {["Graphite", "Porcelain"].map((name, i) => (
            <button
              key={name}
              className={"theme " + name}
              aria-pressed={light === !!i}
              onClick={() => {
                if (light !== !!i) toggle();
              }}
            >
              <span className="mini">
                <i />
                <i />
                <i />
              </span>
              <span className="tools">
                {i ? <Sun /> : <Moon />}
                {name}
                {light === !!i && <Check className="ml-auto" />}
              </span>
            </button>
          ))}
        </div>
      </section>
      <section>
        <Privacy />
      </section>
      {user.role === "owner" ? (
        <section>
          <h2>Password</h2>
          <p>
            Owner password changes use the offline Owner recovery procedure.
          </p>
        </section>
      ) : (
        <section>
          <h2>Password</h2>
          <p>
            Changing your password signs out other sessions. This session and
            your API keys stay active.
          </p>
          {editing === "password" ? (
            !masked && <Edit close={close} password />
          ) : (
            <Button
              variant="outline"
              disabled={!!editing}
              onClick={() => edit("password")}
            >
              Change password
            </Button>
          )}
        </section>
      )}
      <DeleteAccount />
    </div>
  );
}
