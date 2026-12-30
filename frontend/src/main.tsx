import { useLayoutEffect, lazy, Suspense } from "react";
import { createRoot } from "react-dom/client";
import { QueryClientProvider } from "@tanstack/react-query";
import {
  createBrowserRouter,
  RouterProvider,
  Outlet,
  useLocation,
} from "react-router-dom";
import { cloudMode, privateOrigin } from "./cloud-mode";
import { Appearance, Public, Console } from "./layouts/Shell";
import { Boundary, client, useSession } from "./app/session";
import { Home, Article } from "./features/Website";
import { Access, Pending } from "./features/Access";
import { Administration } from "./management/Admin";
import { Contributor } from "./management/Contributor";
import { Contribution, Notifications, Recovery } from "./management/Account";
import "./styles/management.css";
import { Settings } from "./features/Settings";
import "./styles/theme.css";
import "./styles/play.css";
const Playground = lazy(() => import("./play/Playground"));
const Models = lazy(() => import("./features/Models"));

import "./styles/keys.css";
import "./styles/reports.css";
const Reports = lazy(() => import("./reports/Reports"));
const Keys = lazy(() => import("./keys/Keys"));
const Guide = lazy(() => import("./keys/Guide"));
const Overview = lazy(() => import("./features/Overview"));
function Frame() {
  const { pathname, hash, key } = useLocation();
  useLayoutEffect(() => {
    const title = pathname.startsWith("/console")
      ? pathname.endsWith("/history")
        ? "Request history"
        : pathname.endsWith("/keys")
          ? "API keys"
          : pathname.endsWith("/docs")
            ? "Integration guide"
            : pathname.includes("settings")
              ? "Settings"
              : pathname.split("/")[2] || "Overview"
      : pathname.slice(1) || "Self-hosted inference";
    document.title = title[0].toUpperCase() + title.slice(1) + " · Ownio";
    const anchor = document.getElementById(hash.slice(1));
    if (anchor) {
      anchor.focus();
      anchor.scrollIntoView();
    } else if (key !== "default") {
      window.scrollTo(0, 0);
      document.getElementById("route")?.focus({ preventScroll: true });
    }
  }, [pathname, hash, key]);
  return (
    <>
      <a className="skip" href="#main">
        Skip to content
      </a>
      <div id="route" tabIndex={-1} key={pathname + hash}>
        <Outlet />
      </div>
    </>
  );
}
function PrivateArea() {
  const {user} = useSession();
  if (!(user.role === "owner" || user.is_admin || user.is_contributor)) return <main className="center"><h1>Access denied</h1><a href="/console/">Developer console</a></main>;
  return <main className="center"><h1>Private management</h1>
    <p>This area requires an authorized device on Ownio's private Tailnet.</p>
    <a href={privateOrigin}>Open private Ownio</a> · <a href="/console/">Developer console</a>
  </main>;
}
const router = createBrowserRouter([
  {
    element: <Frame />,
    errorElement: (
      <main className="center">
        This page could not load. <a href="/">Return home</a>
      </main>
    ),
    children: [
      {
        element: <Public />,
        children: [
          { index: true, element: <Home /> },
          {
            path: "models",
            element: (
              <Suspense fallback="Loading models…">
                <Models />
              </Suspense>
            ),
          },
          ...(["about", "privacy", "terms"] as const).map((page) => ({
            path: page,
            element: <Article page={page} />,
          })),
          { path: "pending", element: <Pending /> },
          { path: "recovery", element: <Recovery /> },
          ...["login", "register"].map((path) => ({
            path,
            element: (
              <Boundary guest>
                <Access register={path === "register"} />
              </Boundary>
            ),
          })),
        ],
      },
      {
        path: "console",
        element: (
          <Boundary>
            <Console />
          </Boundary>
        ),
        children: [
          {
            index: true,
            element: (
              <Suspense fallback={<p>Loading overview…</p>}>
                <Overview />
              </Suspense>
            ),
          },
          {
            path: "models",
            element: (
              <Suspense fallback="Loading models…">
                <Models privateView />
              </Suspense>
            ),
          },
          {
            path: "playground",
            element: (
              <Suspense fallback="Loading Playground…">
                <Playground />
              </Suspense>
            ),
          },
          {
            path: "keys",
            element: (
              <Suspense fallback="Loading keys…">
                <Keys />
              </Suspense>
            ),
          },
          {
            path: "docs",
            element: (
              <Suspense fallback="Loading guide…">
                <Guide />
              </Suspense>
            ),
          },
          ...["analytics", "history"].map((path) => ({
            path,
            element: (
              <Suspense fallback="Loading report…">
                <Reports history={path === "history"} />
              </Suspense>
            ),
          })),
          { path: "settings", element: <Settings /> },
          { path: "contributor", element: <Contribution /> },
          { path: "notifications", element: cloudMode ? <PrivateArea /> : <Notifications /> },
          { path: ":tool", element: cloudMode ? <PrivateArea /> : <Contributor /> },
        ],
      },
      {
        path: "admin",
        element: (
          <Boundary>
            {cloudMode ? <PrivateArea /> : <Console admin />}
          </Boundary>
        ),
        children: [
          { index: true, element: cloudMode ? <PrivateArea /> : <Administration /> },
          { path: ":page", element: cloudMode ? <PrivateArea /> : <Administration /> },
        ],
      },
    ],
  },
]);
createRoot(document.getElementById("root")!).render(
  <Appearance>
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </Appearance>,
);
