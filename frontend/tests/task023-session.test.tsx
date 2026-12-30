import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  render,
  act,
  cleanup,
  screen,
  waitFor,
  fireEvent,
} from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { useEffect, useState } from "react";
import { afterEach, expect, test, vi } from "vitest";
import { Boundary, useSession, securityIdentity } from "../src/app/session";
const identity = {
  id: "8d5f00e1-51cf-43f6-9fea-07e21541d6d1",
  username: "test.dev",
  display_name: "Fixture User",
  role: "developer" as const,
  status: "active" as const,
  permissions: ["a", "b"],
};
function visibility(state: DocumentVisibilityState) {
  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    value: state,
  });
  document.dispatchEvent(new Event("visibilitychange"));
}
function defer<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}
function setup(path = "/console/") {
  let mounts = 0;
  const cache = new QueryClient();
  function Probe() {
    const [value, set] = useState("");
    const { user, masked } = useSession();
    useEffect(() => {
      mounts++;
    }, []);
    return (
      <>
        <p>{user.display_name}</p>
        <input
          aria-label="draft"
          value={value}
          onChange={(e) => set(e.target.value)}
        />
        <button disabled={masked}>Protected mutation</button>
        <details>
          <summary>Expand</summary>Content
        </details>
      </>
    );
  }
  const fetch = vi.fn(async (): Promise<Response> => Response.json(identity));
  vi.stubGlobal("fetch", fetch);
  visibility("visible");
  const view = render(
    <MemoryRouter initialEntries={[path]}>
      <QueryClientProvider client={cache}>
        <Routes>
          <Route path="/login" element={<p>Fixture sign-in</p>} />
          <Route path="/recovery" element={<p>Fixture recovery</p>} />
          <Route
            path="*"
            element={
              <Boundary>
                <Probe />
              </Boundary>
            }
          />
        </Routes>
      </QueryClientProvider>
    </MemoryRouter>,
  );
  return { cache, fetch, view, mounts: () => mounts };
}
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  Reflect.deleteProperty(document, "visibilityState");
});
test.each([
  "/console/",
  "/console/playground",
  "/console/keys",
  "/console/models",
  "/console/analytics",
  "/console/history",
  "/console/settings",
  "/console/docs",
])(
  "same-identity warm return keeps state/cache mounted and inert until validation: %s",
  async (path) => {
    const { cache, fetch, view, mounts } = setup(path);
    await screen.findByText(identity.display_name);
    const draft = screen.getByLabelText("draft") as HTMLInputElement;
    fireEvent.change(draft, { target: { value: "Synthetic draft" } });
    const details = view.container.querySelector("details")!;
    details.open = true;
    cache.setQueryData(["sentinel"], "cached");
    const check = defer<Response>();
    fetch.mockImplementationOnce(() => check.promise);
    act(() => visibility("hidden"));
    expect(
      view.container.querySelector(".session-content")?.hasAttribute("inert"),
    ).toBe(true);
    expect(
      view.container
        .querySelector(".session-content")
        ?.getAttribute("aria-hidden"),
    ).toBe("true");
    expect(
      screen.queryByRole("button", { name: "Protected mutation" }),
    ).toBeNull();
    act(() => {
      visibility("visible");
      visibility("visible");
      window.dispatchEvent(new Event("focus"));
    });
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(mounts()).toBe(1);
    expect(cache.getQueryData(["sentinel"])).toBe("cached");
    const start = performance.now();
    await act(async () => {
      await new Promise((r) => setTimeout(r, 100));
      check.resolve(Response.json({ ...identity, permissions: ["b", "a"] }));
    });
    await waitFor(() =>
      expect(
        view.container.querySelector(".session-content")?.hasAttribute("inert"),
      ).toBe(false),
    );
    expect(screen.getByLabelText("draft")).toBe(draft);
    expect(draft.value).toBe("Synthetic draft");
    expect(details.open).toBe(true);
    expect(mounts()).toBe(1);
    expect(cache.getQueryData(["sentinel"])).toBe("cached");
    expect(performance.now() - start).toBeGreaterThanOrEqual(100);
  },
);
test.each([
  { role: "admin", is_admin: true },
  { permissions: ["new"] },
  { id: "f0fd0df7-c6bb-4b71-9361-ff322e3264df", display_name: "Other Fixture" },
])("security identity change clears mounted data/cache: %j", async (change) => {
  const { cache, fetch, mounts } = setup();
  await screen.findByText(identity.display_name);
  fireEvent.change(screen.getByLabelText("draft"), {
    target: { value: "private draft" },
  });
  cache.setQueryData(["sentinel"], "old");
  fetch.mockResolvedValueOnce(Response.json({ ...identity, ...change }));
  act(() => {
    visibility("hidden");
    visibility("visible");
  });
  await waitFor(() => expect(mounts()).toBe(2));
  expect(cache.getQueryData(["sentinel"])).toBeUndefined();
  expect((screen.getByLabelText("draft") as HTMLInputElement).value).toBe("");
});
test("transport failure remains masked; explicit successful retry restores state", async () => {
  const { fetch, view, mounts } = setup();
  await screen.findByText(identity.display_name);
  fireEvent.change(screen.getByLabelText("draft"), {
    target: { value: "preserve" },
  });
  fetch.mockRejectedValueOnce(Error("offline"));
  act(() => {
    visibility("hidden");
    visibility("visible");
  });
  await screen.findByText("Session verification unavailable");
  expect(
    view.container.querySelector(".session-content")?.hasAttribute("inert"),
  ).toBe(true);
  fireEvent.click(screen.getByText("Try again"));
  await waitFor(() =>
    expect(
      view.container.querySelector(".session-content")?.hasAttribute("inert"),
    ).toBe(false),
  );
  expect(mounts()).toBe(1);
  expect((screen.getByLabelText("draft") as HTMLInputElement).value).toBe(
    "preserve",
  );
});
test("late response from interrupted check cannot reveal old identity", async () => {
  const { fetch, view, mounts } = setup();
  await screen.findByText(identity.display_name);
  const check = defer<Response>(),
    newer = defer<Response>();
  fetch
    .mockImplementationOnce(() => check.promise)
    .mockImplementationOnce(() => newer.promise);
  act(() => {
    visibility("hidden");
    visibility("visible");
    visibility("hidden");
    visibility("visible");
  });
  await act(async () => {
    check.resolve(Response.json({ ...identity, display_name: "Stale result" }));
  });
  expect(
    view.container.querySelector(".session-content")?.hasAttribute("inert"),
  ).toBe(true);
  expect(screen.queryByText("Stale result")).toBeNull();
  await act(async () => {
    newer.resolve(Response.json(identity));
  });
  expect(mounts()).toBe(1);
  expect(
    view.container.querySelector(".session-content")?.hasAttribute("inert"),
  ).toBe(false);
});
test("401 removes old state before recovery verification", async () => {
  const { cache, fetch } = setup();
  await screen.findByText(identity.display_name);
  cache.setQueryData(["sentinel"], "old");
  const recovery = defer<Response>();
  fetch
    .mockResolvedValueOnce(Response.json({}, { status: 401 }))
    .mockImplementationOnce(() => recovery.promise);
  act(() => {
    visibility("hidden");
    visibility("visible");
  });
  await waitFor(() =>
    expect(screen.queryByText(identity.display_name)).toBeNull(),
  );
  expect(cache.getQueryData(["sentinel"])).toBeUndefined();
  await act(async () => {
    recovery.resolve(Response.json({}, { status: 401 }));
  });
});
test("BFCache pagehide discards all state; restore requires verification", async () => {
  const { cache, fetch, mounts } = setup();
  await screen.findByText(identity.display_name);
  cache.setQueryData(["sentinel"], "old");
  act(() =>
    window.dispatchEvent(
      new PageTransitionEvent("pagehide", { persisted: true }),
    ),
  );
  expect(screen.queryByText(identity.display_name)).toBeNull();
  expect(cache.getQueryData(["sentinel"])).toBeUndefined();
  const check = defer<Response>();
  fetch.mockImplementationOnce(() => check.promise);
  act(() =>
    window.dispatchEvent(
      new PageTransitionEvent("pageshow", { persisted: true }),
    ),
  );
  expect(screen.queryByText(identity.display_name)).toBeNull();
  await act(async () => {
    check.resolve(Response.json(identity));
  });
  await screen.findByText(identity.display_name);
  expect(mounts()).toBe(2);
});
test("authorization signature ignores permission order, not security fields", () => {
  expect(securityIdentity(identity)).toBe(
    securityIdentity({ ...identity, permissions: ["b", "a"] }),
  );
  expect(securityIdentity(identity)).not.toBe(
    securityIdentity({ ...identity, is_contributor: true }),
  );
});

test("visible blur keeps the workspace readable; focus return verifies once", async () => {
  const { cache, fetch, view, mounts } = setup();
  await screen.findByText(identity.display_name);
  const draft = screen.getByLabelText("draft") as HTMLInputElement;
  fireEvent.change(draft, { target: { value: "Visible draft" } });
  cache.setQueryData(["sentinel"], "cached");
  act(() => {
    window.dispatchEvent(new Event("blur"));
    window.dispatchEvent(new Event("blur"));
  });
  expect(view.container.querySelector(".session-shield")).toBeNull();
  expect(draft.value).toBe("Visible draft");
  expect(fetch).toHaveBeenCalledTimes(1);
  const check = defer<Response>();
  fetch.mockImplementationOnce(() => check.promise);
  act(() => {
    window.dispatchEvent(new Event("focus"));
    window.dispatchEvent(new Event("focus"));
    visibility("visible");
  });
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(
    view.container.querySelector(".session-content")?.hasAttribute("inert"),
  ).toBe(true);
  await act(async () => check.resolve(Response.json(identity)));
  expect(view.container.querySelector(".session-shield")).toBeNull();
  expect(screen.getByLabelText("draft")).toBe(draft);
  expect(mounts()).toBe(1);
  expect(cache.getQueryData(["sentinel"])).toBe("cached");
});

test("visible blur during warm verification does not abort or strand it", async () => {
  const { fetch, view, mounts } = setup();
  await screen.findByText(identity.display_name);
  const check = defer<Response>();
  fetch.mockImplementationOnce(() => check.promise);
  act(() => {
    window.dispatchEvent(new Event("blur"));
    window.dispatchEvent(new Event("focus"));
  });
  const signal = (fetch.mock.calls[1] as unknown as [string, RequestInit])[1]
    .signal!;
  act(() => {
    window.dispatchEvent(new Event("blur"));
    window.dispatchEvent(new Event("focus"));
  });
  expect(signal.aborted).toBe(false);
  expect(fetch).toHaveBeenCalledTimes(2);
  // The result must resume even while still visibly unfocused.
  act(() => window.dispatchEvent(new Event("blur")));
  await act(async () => check.resolve(Response.json(identity)));
  expect(view.container.querySelector(".session-shield")).toBeNull();
  expect(mounts()).toBe(1);
});

test("blur/hidden/focus/visible ordering fails closed and deduplicates", async () => {
  const { fetch, view } = setup();
  await screen.findByText(identity.display_name);
  const check = defer<Response>();
  fetch.mockImplementationOnce(() => check.promise);
  act(() => {
    window.dispatchEvent(new Event("blur"));
    visibility("hidden");
    window.dispatchEvent(new Event("focus"));
  });
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(screen.getByText("Workspace paused")).toBeTruthy();
  expect(
    view.container.querySelector(".session-content")?.hasAttribute("inert"),
  ).toBe(true);
  act(() => {
    visibility("visible");
    window.dispatchEvent(new Event("focus"));
    visibility("visible");
  });
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(screen.getByText("Checking session…")).toBeTruthy();
  await act(async () => check.resolve(Response.json(identity)));
  expect(view.container.querySelector(".session-shield")).toBeNull();
});

test("freeze and resume require fresh verification even without visibility event", async () => {
  const { fetch, view, mounts } = setup();
  await screen.findByText(identity.display_name);
  const check = defer<Response>();
  fetch.mockImplementationOnce(() => check.promise);
  act(() => {
    document.dispatchEvent(new Event("freeze"));
    window.dispatchEvent(new Event("focus"));
  });
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(
    view.container.querySelector(".session-content")?.hasAttribute("inert"),
  ).toBe(true);
  act(() => {
    document.dispatchEvent(new Event("resume"));
    window.dispatchEvent(new Event("focus"));
  });
  expect(fetch).toHaveBeenCalledTimes(2);
  await act(async () => check.resolve(Response.json(identity)));
  expect(view.container.querySelector(".session-shield")).toBeNull();
  expect(mounts()).toBe(1);
});

test("focus return rechecks permission loss and clears old state", async () => {
  const { cache, fetch, mounts } = setup();
  await screen.findByText(identity.display_name);
  cache.setQueryData(["sentinel"], "old");
  fireEvent.change(screen.getByLabelText("draft"), {
    target: { value: "Old draft" },
  });
  fetch.mockResolvedValueOnce(Response.json({ ...identity, permissions: [] }));
  act(() => {
    window.dispatchEvent(new Event("blur"));
    window.dispatchEvent(new Event("focus"));
  });
  await waitFor(() => expect(mounts()).toBe(2));
  expect(cache.getQueryData(["sentinel"])).toBeUndefined();
  expect((screen.getByLabelText("draft") as HTMLInputElement).value).toBe("");
});

test("visible focus revalidation failure stays masked until reconnect", async () => {
  const { fetch, view, mounts } = setup();
  await screen.findByText(identity.display_name);
  fetch.mockRejectedValueOnce(Error("offline"));
  act(() => {
    window.dispatchEvent(new Event("blur"));
    window.dispatchEvent(new Event("focus"));
  });
  await screen.findByText("Session verification unavailable");
  expect(
    view.container.querySelector(".session-content")?.hasAttribute("inert"),
  ).toBe(true);
  act(() => window.dispatchEvent(new Event("online")));
  await waitFor(() =>
    expect(view.container.querySelector(".session-shield")).toBeNull(),
  );
  expect(mounts()).toBe(1);
});

test("management still discards state on genuine hidden transition", async () => {
  const { cache, fetch, view, mounts } = setup("/admin/");
  await screen.findByText(identity.display_name);
  cache.setQueryData(["sentinel"], "old");
  act(() => visibility("hidden"));
  expect(view.container.querySelector(".session-content")).toBeNull();
  expect(cache.getQueryData(["sentinel"])).toBeUndefined();
  const check = defer<Response>();
  fetch.mockImplementationOnce(() => check.promise);
  act(() => visibility("visible"));
  expect(view.container.querySelector(".session-content")).toBeNull();
  await act(async () => check.resolve(Response.json(identity)));
  await screen.findByText(identity.display_name);
  expect(mounts()).toBe(2);
});

test("visible blur cannot interrupt initial verification", async () => {
  const { fetch, view } = setup();
  const signal = (fetch.mock.calls[0] as unknown as [string, RequestInit])[1]
    .signal!;
  act(() => {
    window.dispatchEvent(new Event("blur"));
    window.dispatchEvent(new Event("focus"));
  });
  expect(signal.aborted).toBe(false);
  expect(fetch).toHaveBeenCalledTimes(1);
  await screen.findByText(identity.display_name);
  expect(view.container.querySelector(".session-shield")).toBeNull();
});

test("expired session on focus return removes old protected state", async () => {
  const { cache, fetch, view } = setup();
  await screen.findByText(identity.display_name);
  cache.setQueryData(["sentinel"], "private");
  const recovery = defer<Response>();
  fetch
    .mockResolvedValueOnce(Response.json({}, { status: 401 }))
    .mockImplementationOnce(() => recovery.promise);
  act(() => {
    window.dispatchEvent(new Event("blur"));
    window.dispatchEvent(new Event("focus"));
  });
  await waitFor(() =>
    expect(view.container.querySelector(".session-content")).toBeNull(),
  );
  expect(cache.getQueryData(["sentinel"])).toBeUndefined();
  await act(async () => recovery.resolve(Response.json({}, { status: 401 })));
  await screen.findByText("Fixture sign-in");
  expect(view.container.querySelector(".session-content")).toBeNull();
});

test("genuine hiding supersedes a focus check and fences its late response", async () => {
  const { fetch, view, mounts } = setup();
  await screen.findByText(identity.display_name);
  const old = defer<Response>(),
    next = defer<Response>();
  fetch
    .mockImplementationOnce(() => old.promise)
    .mockImplementationOnce(() => next.promise);
  act(() => {
    window.dispatchEvent(new Event("blur"));
    window.dispatchEvent(new Event("focus"));
  });
  const signal = (fetch.mock.calls[1] as unknown as [string, RequestInit])[1]
    .signal!;
  act(() => {
    visibility("hidden");
    window.dispatchEvent(new Event("blur"));
    window.dispatchEvent(new Event("focus"));
  });
  expect(signal.aborted).toBe(true);
  expect(fetch).toHaveBeenCalledTimes(2);
  act(() => {
    visibility("visible");
    window.dispatchEvent(new Event("focus"));
  });
  expect(fetch).toHaveBeenCalledTimes(3);
  await act(async () =>
    old.resolve(Response.json({ ...identity, display_name: "Stale focus" })),
  );
  expect(screen.queryByText("Stale focus")).toBeNull();
  expect(
    view.container.querySelector(".session-content")?.hasAttribute("inert"),
  ).toBe(true);
  await act(async () => next.resolve(Response.json(identity)));
  expect(view.container.querySelector(".session-shield")).toBeNull();
  expect(mounts()).toBe(1);
});
