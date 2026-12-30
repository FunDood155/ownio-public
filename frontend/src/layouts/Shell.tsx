import { createContext, useContext, useState, type ReactNode } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";
import * as Dialog from "@radix-ui/react-dialog";
import {
  Boxes,
  Server,
  Gauge,
  SlidersHorizontal,
  Bell,
  Package,
  ChartNoAxesCombined,
  ListOrdered,
  KeyRound,
  MessagesSquare,
  LayoutDashboard,
  LogOut,
  Menu,
  Moon,
  Settings,
  Sun,
  X,
  Users,
  Shield,
  ArrowLeft,
} from "lucide-react";
import {
  adminPages,
  adminVisible,
  administrator,
  contributor,
  contributorPages,
} from "../management/contracts";
import { cloudMode, privateOrigin } from "../cloud-mode";
import { LiveProvider } from "../management/live";
import { CriticalIncident } from "../management/Account";
import { useSession, securityIdentity } from "../app/session";
import { Button } from "../components/ui/Button";
import { Brand } from "../components/Brand";
const Theme = createContext({ light: false, toggle: () => {} });
export const useTheme = () => useContext(Theme);
export function Appearance({ children }: { children: ReactNode }) {
  const [light, set] = useState(
    document.documentElement.dataset.theme === "porcelain",
  );
  function toggle() {
    const next = light ? "graphite" : "porcelain";
    document.documentElement.dataset.theme = next;
    set(!light);
    try {
      localStorage.setItem("ownio.theme", next);
    } catch {
      /* memory only */
    }
  }
  return <Theme.Provider value={{ light, toggle }}>{children}</Theme.Provider>;
}
export function ThemeButton() {
  const { light, toggle } = useTheme(),
    label = "Switch to " + (light ? "Graphite" : "Porcelain");
  return (
    <Button variant="icon" title={label} aria-label={label} onClick={toggle}>
      {light ? <Moon /> : <Sun />}
    </Button>
  );
}
function Drawer({
  children,
  masked = false,
}: {
  children: ReactNode;
  masked?: boolean;
}) {
  const [open, setOpen] = useState(false);
  return (
    <Dialog.Root open={open && !masked} onOpenChange={setOpen}>
      <Dialog.Trigger asChild>
        <Button variant="icon" aria-label="Open navigation">
          <Menu />
        </Button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="veil" />
        <Dialog.Content
          onClick={(e) => {
            if ((e.target as Element).closest("a")) setOpen(false);
          }}
          className="drawer"
          aria-describedby={undefined}
        >
          <div className="row">
            <Dialog.Title>Navigation</Dialog.Title>
            <Dialog.Close asChild>
              <Button variant="icon" aria-label="Close navigation">
                <X />
              </Button>
            </Dialog.Close>
          </div>
          {children}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
function PublicLinks() {
  return (
    <>
      <Link to="/models">Models</Link>
      <Link to="/#api">API overview</Link>
      <Link to="/about">About</Link>
    </>
  );
}
export function Public() {
  return (
    <div className="public">
      <header>
        <div className="wrap row">
          <Brand />
          <nav className="desktop">
            <PublicLinks />
          </nav>
          <div className="tools">
            <ThemeButton />
            <Link className="signin" to="/login">
              Sign in
            </Link>
            <Button asChild className="desktop">
              <Link to="/register">Request access</Link>
            </Button>
            <div className="mobile">
              <Drawer>
                <nav>
                  <PublicLinks />
                  <Link to="/register">Request access</Link>
                </nav>
              </Drawer>
            </div>
          </div>
        </div>
      </header>
      <main tabIndex={-1} id="main" className="wrap">
        <Outlet />
      </main>
      <footer>
        <div className="wrap row">
          <Brand />
          <nav>
            <Link to="/about">About</Link>
            <Link to="/privacy">Privacy</Link>
            <Link to="/terms">Terms</Link>
          </nav>
        </div>
      </footer>
    </div>
  );
}
function AdminNavigation() {
  const { user } = useSession();
  const { pathname } = useLocation();
  const groups = [
    {
      name: "Users & access",
      icon: Users,
      paths: ["users", "contributors", "administrators", "quotas"],
    },
    {
      name: "Infrastructure",
      icon: Server,
      paths: ["infrastructure", "enrollments", "catalog", "private"],
    },
    {
      name: "Analytics & records",
      icon: ChartNoAxesCombined,
      paths: ["analytics", "requests", "audit"],
    },
  ];
  const permitted = adminPages.filter((p) => adminVisible(user, p));
  return (
    <>
      <NavLink end to="/admin/">
        <LayoutDashboard aria-hidden="true" />
        Dashboard
      </NavLink>
      {groups.map(({ name, icon: Icon, paths }) => {
        const children = paths.flatMap((path) =>
          permitted.filter((p) => p.path === path),
        );
        if (!children.length) return null;
        const active = children.some(
          (p) => pathname.replace(/\/$/, "") === "/admin/" + p.path,
        );
        return (
          <details
            className="admin-nav-group"
            key={name + String(active)}
            open={active || undefined}
          >
            <summary>
              <Icon aria-hidden="true" />
              <span>{name}</span>
            </summary>
            <div>
              {children.map((p) => (
                <NavLink key={p.path} to={"/admin/" + p.path}>
                  {p.path === "quotas"
                    ? "Quota exceptions"
                    : p.path === "infrastructure"
                      ? "Shared fleet"
                      : p.label}
                </NavLink>
              ))}
            </div>
          </details>
        );
      })}
      {permitted.some((p) => p.path === "platform") && (
        <NavLink to="/admin/platform">
          <Shield aria-hidden="true" />
          Platform controls
        </NavLink>
      )}
      <NavLink to="/console/">
        <ArrowLeft aria-hidden="true" />
        Developer console
      </NavLink>
    </>
  );
}
function Side({ admin = false }: { admin?: boolean }) {
  const { user, logout } = useSession();
  return (
    <>
      <nav>
        {admin ? (
          <AdminNavigation />
        ) : (
          <>
            <NavLink end to="/console/">
              <LayoutDashboard />
              Overview
            </NavLink>
            <NavLink to="/console/playground">
              <MessagesSquare />
              Playground
            </NavLink>
            <NavLink to="/console/models">
              <Boxes />
              Models
            </NavLink>
            <NavLink to="/console/keys">
              <KeyRound />
              API keys
            </NavLink>
            <NavLink to="/console/analytics">
              <ChartNoAxesCombined />
              Analytics
            </NavLink>
            <NavLink to="/console/history">
              <ListOrdered />
              Requests
            </NavLink>
            <NavLink to="/console/settings">
              <Settings />
              Settings
            </NavLink>
            {contributor(user) ? (
              cloudMode ? (
                <a href={privateOrigin + "/console/"}>
                  Private contributor management (Tailscale)
                </a>
              ) : (
                contributorPages.map((p) => {
                  const Icon = {
                    servers: Server,
                    "model-management": Package,
                    performance: Gauge,
                    "server-settings": SlidersHorizontal,
                  }[p.path];
                  return (
                    <NavLink key={p.path} to={"/console/" + p.path}>
                      <Icon aria-hidden="true" />
                      {p.label}
                    </NavLink>
                  );
                })
              )
            ) : (
              <NavLink to="/console/contributor">Become a contributor</NavLink>
            )}
            {user.is_contributor && user.role !== "owner" && (
              <NavLink to="/console/contributor">Contribution status</NavLink>
            )}
            {!cloudMode && (
              <NavLink to="/console/notifications">
                <Bell aria-hidden="true" />
                Notifications
              </NavLink>
            )}
            {administrator(user) &&
              (cloudMode ? (
                <a href={privateOrigin + "/admin/"}>
                  Private administration (Tailscale)
                </a>
              ) : (
                <NavLink to="/admin/">Administration</NavLink>
              ))}
          </>
        )}
      </nav>
      <div className="identity">
        <div className="flex items-center gap-3">
          <span className="avatar">
            {Array.from(user.display_name)[0].toUpperCase()}
          </span>
          <div className="min-w-0">
            <strong className="block truncate">{user.display_name}</strong>
            <small className="capitalize">{user.role}</small>
          </div>
        </div>
        <Button variant="ghost" onClick={logout}>
          <LogOut />
          Sign out
        </Button>
      </div>
    </>
  );
}
export function Console({ admin = false }: { admin?: boolean }) {
  const { user, masked } = useSession();
  return (
    <LiveProvider key={securityIdentity(user)}>
      <div className="console">
        <aside className="desktop">
          <Brand />
          <Side admin={admin} />
        </aside>
        <div className="mobile bar">
          <Brand compact />
          <ThemeButton />
          <Drawer masked={masked}>
            <Side admin={admin} />
          </Drawer>
        </div>
        <main tabIndex={-1} id="main">
          <Outlet />
          {!cloudMode && <CriticalIncident />}
        </main>
      </div>
    </LiveProvider>
  );
}
