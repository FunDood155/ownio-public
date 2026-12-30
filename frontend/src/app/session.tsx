import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { flushSync } from "react-dom";
import { Logo } from "../components/Brand";
import { QueryClient, useQueryClient } from "@tanstack/react-query";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { me, ok, Problem, send, type User } from "../api/client";
import {
  recovery,
  adminPages,
  contributorPages,
} from "../management/contracts";
import { Button } from "../components/ui/Button";

export const client = new QueryClient({
  defaultOptions: {
    queries: {
      networkMode: "always",
      retry: false,
      refetchOnWindowFocus: false,
      refetchOnReconnect: false,
      staleTime: 15000,
      gcTime: 60000,
    },
    mutations: { retry: false, networkMode: "always" },
  },
});
export function destination(value: string | null) {
  if (
    value &&
    [
      "/admin",
      "/admin/",
      "/console/contributor",
      "/console/notifications",
      ...adminPages.map((p) => "/admin/" + p.path),
      ...contributorPages.map((p) => "/console/" + p.path),
    ].includes(value)
  )
    return value;
  if (
    value === "/console/analytics" ||
    value === "/console/history" ||
    value === "/console/keys" ||
    value === "/console/docs" ||
    value === "/console/settings" ||
    value === "/console/models" ||
    value === "/console/playground"
  )
    return value;
  return value &&
    /^\/console\/playground\?model=[a-zA-Z0-9_.-]{1,128}$/.test(value)
    ? value
    : "/console/";
}
const changes =
  typeof BroadcastChannel === "undefined"
    ? null
    : new BroadcastChannel("ownio.access");
export function announce() {
  changes?.postMessage("changed");
}
type Session = {
  masked: boolean;
  user: User;
  logout: () => void;
  expire: () => void;
  refreshIdentity: () => void;
  update: (u: User) => void;
};
const Context = createContext<Session | null>(null);
export function useSession() {
  const s = useContext(Context);
  if (!s) throw Error("Session required");
  return s;
}
// The server projection is the authority. Display name / creation date are
// presentation metadata, while role and permission changes fence all page state.
export function securityIdentity(user: User) {
  return JSON.stringify([
    user.id,
    user.username,
    user.status,
    user.role,
    user.is_admin,
    user.is_contributor,
    [...(user.permissions ?? [])].sort(),
  ]);
}
function pendingLogout() {
  try {
    return sessionStorage.getItem("ownio.logout") === "pending";
  } catch {
    return false;
  }
}
export function Boundary({
  children,
  guest = false,
}: {
  children: ReactNode;
  guest?: boolean;
}) {
  const cache = useQueryClient(),
    location = useLocation(),
    navigate = useNavigate();
  const [user, setUser] = useState<User | null>();
  const [issue, setIssue] = useState("");
  const [checking, setChecking] = useState(false);
  const [leaving, setLeaving] = useState(pendingLogout);
  const request = useRef<AbortController | null>(null);
  const verified = useRef<User | null>(null);
  const held = useRef(false);
  const closing = useRef(false);
  const focus = useRef<HTMLElement | null>(null);
  const [masked, mask] = useState(false);
  // Keep the actual view mounted for warm, same-identity validation only.
  // A hard boundary invalidates requests, cache and the protected subtree.
  const abort = useCallback(() => {
    request.current?.abort();
    request.current = null;
    setChecking(false);
  }, []);
  const reset = useCallback(() => {
    abort();
    verified.current = null;
    held.current = false;
    focus.current = null;
    void cache.cancelQueries();
    cache.clear();
    mask(false);
    setUser(undefined);
    setIssue("");
  }, [abort, cache]);
  const expire = useCallback(() => {
    reset();
    setUser(null);
  }, [reset]);
  const hold = useCallback(() => {
    if (!held.current) {
      focus.current =
        document.activeElement instanceof HTMLElement
          ? document.activeElement
          : null;
    }
    held.current = true;
    mask(true);
  }, []);
  const resolve = useCallback(
    async (retain = false) => {
      if (request.current) return; // one validation per visible interval
      if (!retain || !verified.current) reset();
      else hold();
      setIssue("");
      const controller = (request.current = new AbortController());
      setChecking(true);
      const { signal } = controller;
      const valid = () => !signal.aborted && request.current === controller;
      try {
        const current = await send("me", me, {}, signal);
        if (!valid()) return;
        const before = verified.current;
        if (before && securityIdentity(before) !== securityIdentity(current)) {
          // Do not publish prior-account data or continue prior-role operations.
          void cache.cancelQueries();
          cache.clear();
          focus.current = null;
        }
        verified.current = current;
        held.current = false;
        setUser(current);
        mask(false);
        // Restore keyboard focus without moving the preserved scroll position.
        const target = focus.current;
        focus.current = null;
        if (target)
          requestAnimationFrame(() => {
            if (
              !held.current &&
              verified.current &&
              securityIdentity(verified.current) ===
                securityIdentity(current) &&
              target.isConnected
            )
              target.focus({ preventScroll: true });
          });
      } catch (e) {
        if (!valid()) return;
        if (e instanceof Problem && e.status === 401) {
          // Remove protected state before checking the separate recovery route.
          reset();
          const recoveryRequest = (request.current = new AbortController());
          setChecking(true);
          try {
            await send("recovery-status", recovery, {}, recoveryRequest.signal);
            if (!recoveryRequest.signal.aborted)
              navigate("/recovery", { replace: true });
          } catch {
            if (!recoveryRequest.signal.aborted) expire();
          } finally {
            if (request.current === recoveryRequest) {
              request.current = null;
              setChecking(false);
            }
          }
        } else {
          setIssue(
            e instanceof Problem
              ? e.message
              : "Your session could not be checked. Central may be unavailable.",
          );
        }
      } finally {
        if (request.current === controller) {
          request.current = null;
          setChecking(false);
        }
      }
    },
    [reset, hold, expire, navigate, cache],
  );
  const refreshIdentity = useCallback(() => {
    // Explicit identity-change signals are not routine focus events.
    reset();
    void resolve();
  }, [reset, resolve]);
  const update = useCallback(
    (current: User) => {
      if (
        !verified.current ||
        securityIdentity(verified.current) !== securityIdentity(current)
      ) {
        refreshIdentity();
        return;
      }
      verified.current = current;
      setUser(current);
    },
    [refreshIdentity],
  );
  const logout = useCallback(async () => {
    reset();
    setLeaving(true);
    try {
      sessionStorage.setItem("ownio.logout", "pending");
    } catch {
      /* memory only */
    }
    changes?.postMessage("closing");
    try {
      await send("logout", ok);
    } catch (e) {
      if (!(e instanceof Problem && e.status === 401)) {
        setIssue(
          "Sign-out is unconfirmed. Close other tabs and retry when Central is reachable.",
        );
        return;
      }
    }
    try {
      sessionStorage.removeItem("ownio.logout");
    } catch {
      /* unavailable */
    }
    announce();
    setLeaving(false);
    navigate("/login", { replace: true });
  }, [navigate, reset]);
  useEffect(() => {
    if (leaving) return;
    // Management routes retain their existing hard-reset policy. This task
    // changes developer views; management dialogs and feeds are not redesigned.
    const warm =
      !guest &&
      [
        "/console",
        "/console/",
        "/console/playground",
        "/console/models",
        "/console/keys",
        "/console/docs",
        "/console/analytics",
        "/console/history",
        "/console/settings",
      ].includes(location.pathname);
    const visible = () => document.visibilityState === "visible";
    let focusCheck = false;
    let frozen = false;
    let pageAway = false;
    const verify = () => {
      if (closing.current || frozen || pageAway || (!guest && !visible()))
        return;
      // A concurrent check already covers this return. Consume the focus
      // signal only when verification is possible, not on a hidden event.
      focusCheck = false;
      if (!request.current) void resolve(warm && !!verified.current);
    };
    const conceal = () => {
      if (closing.current) return;
      // Abort the previous check even if its network response arrives late.
      abort();
      if (warm && verified.current) hold();
      else reset();
    };
    const changed = (event: MessageEvent) => {
      if (event.data === "closing") {
        closing.current = true;
        reset();
        setIssue(
          "Sign-out started in another tab. Check the session again if it did not finish.",
        );
      } else {
        closing.current = false;
        reset();
        verify();
      }
    };
    const restore = (e: PageTransitionEvent) => {
      if (e.persisted) {
        pageAway = false;
        frozen = false;
        // BFCache restoration requires a fresh identity and no retained secrets.
        reset();
        if (closing.current)
          setIssue(
            "Sign-out started in another tab. Check the session again if it did not finish.",
          );
        else verify();
      }
    };
    const pagehide = () => {
      pageAway = true;
      flushSync(reset);
    };
    const visibility = () => {
      if (!visible()) flushSync(conceal);
      else if (held.current || !verified.current) verify();
    };
    // A visible side-by-side window is still visible when it loses focus.
    // Remember the return check without masking or aborting current work.
    // Only real lifecycle/authority uncertainty may conceal on departure.
    const blur = () => {
      if (warm && visible()) focusCheck = true;
    };
    const focusReturn = () => {
      if (focusCheck || held.current || !verified.current) verify();
    };
    const freeze = () => {
      frozen = true;
      flushSync(conceal);
    };
    const resume = () => {
      frozen = false;
      if (held.current || !verified.current) verify();
    };
    const reconnect = () => {
      if (warm && (held.current || !verified.current)) verify();
    };
    verify();
    changes?.addEventListener("message", changed);
    window.addEventListener("pageshow", restore);
    window.addEventListener("pagehide", pagehide);
    if (!guest) {
      document.addEventListener("visibilitychange", visibility);
      window.addEventListener("blur", blur);
      window.addEventListener("focus", focusReturn);
      document.addEventListener("freeze", freeze);
      document.addEventListener("resume", resume);
      window.addEventListener("online", reconnect);
    }
    return () => {
      abort();
      void cache.cancelQueries();
      cache.clear();
      changes?.removeEventListener("message", changed);
      window.removeEventListener("pageshow", restore);
      window.removeEventListener("pagehide", pagehide);
      document.removeEventListener("visibilitychange", visibility);
      window.removeEventListener("blur", blur);
      window.removeEventListener("focus", focusReturn);
      document.removeEventListener("freeze", freeze);
      document.removeEventListener("resume", resume);
      window.removeEventListener("online", reconnect);
    };
  }, [abort, cache, guest, leaving, reset, resolve, hold, location.pathname]);
  if ((issue && !(masked && user)) || leaving || user === undefined)
    return (
      <div className="center" role="status">
        <p>
          {issue ||
            (leaving
              ? "Signing out…"
              : checking
                ? "Checking session…"
                : "Session verification pending.")}
        </p>
        {issue && (
          <Button
            onClick={
              leaving
                ? logout
                : () => {
                    closing.current = false;
                    void resolve();
                  }
            }
          >
            {leaving ? "Retry sign out" : "Try again"}
          </Button>
        )}
      </div>
    );
  if (guest)
    return user ? (
      <Navigate
        replace
        to={destination(new URLSearchParams(location.search).get("next"))}
      />
    ) : (
      children
    );
  if (!user)
    return (
      <Navigate
        replace
        to={
          "/login?next=" +
          encodeURIComponent(destination(location.pathname + location.search))
        }
      />
    );
  return (
    <Context.Provider
      value={{
        masked,
        user,
        expire,
        refreshIdentity,
        logout,
        update,
      }}
    >
      <div
        className="session-content"
        data-masked={masked ? "true" : undefined}
        inert={masked}
        aria-hidden={masked || undefined}
        key={securityIdentity(user)}
      >
        {children}
      </div>
      {masked && (
        <div className="session-shield">
          <div className="session-shield-side">
            <Logo />
          </div>
          <div className="session-shield-main">
            <div className="session-check panel" role="status">
              {checking && (
                <span className="session-check-dot" aria-hidden="true" />
              )}
              <div>
                <strong>
                  {issue
                    ? "Session verification unavailable"
                    : checking
                      ? "Checking session…"
                      : "Workspace paused"}
                </strong>
                <p>
                  {issue ||
                    (checking
                      ? "Your workspace will resume after verification."
                      : "Your session will be checked when the page resumes.")}
                </p>
                {issue && (
                  <Button onClick={() => void resolve(true)}>Try again</Button>
                )}
              </div>
            </div>
          </div>
        </div>
      )}
    </Context.Provider>
  );
}
