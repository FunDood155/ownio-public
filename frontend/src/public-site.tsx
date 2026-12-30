import { createRoot } from "react-dom/client";
import { BrowserRouter, Link, Route, Routes } from "react-router-dom";
import { Appearance, ThemeButton } from "./layouts/Shell";
import { Brand } from "./components/Brand";
import { Button } from "./components/ui/Button";
import { Home, Article } from "./features/Website";
import { tailnetOrigin } from "./public-origin";
import "./styles/theme.css";

const origin = tailnetOrigin(import.meta.env.VITE_OWNIO_CONSOLE_ORIGIN);

// Deliberately no session provider, authentication routes, private data,
// live catalog requests, or API proxy. Operational links open Central itself.
createRoot(document.getElementById("root")!).render(
  <Appearance>
    <BrowserRouter>
      <a className="skip" href="#main">Skip to content</a>
      <div className="public">
        <header>
          <div className="wrap row">
            <Brand />
            <nav className="desktop"><a href={origin + "/models"}>Models</a><Link to="/about">About</Link></nav>
            <div className="tools">
              <ThemeButton />
              <Button asChild><a href={origin + "/login"}>Sign in</a></Button>
            </div>
          </div>
        </header>
        <main id="main" className="wrap">
          <Routes>
            <Route path="/" element={<Home consoleOrigin={origin} />} />
            {(["about", "privacy", "terms"] as const).map(page => <Route key={page} path={page} element={<Article page={page} publicSite />} />)}
            <Route path="*" element={<p>Page not available here. <a href={origin}>Open Ownio on your private network.</a></p>} />
          </Routes>
        </main>
        <footer><div className="wrap row"><Brand /><nav><Link to="/about">About</Link><Link to="/privacy">Privacy</Link><Link to="/terms">Terms</Link></nav></div></footer>
      </div>
    </BrowserRouter>
  </Appearance>,
);
