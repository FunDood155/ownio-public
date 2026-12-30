/* global URL, AbortController, fetch, setTimeout, clearTimeout */
// Server-only short account bridge. No inference here; never forward a caller URL.
import { Readable } from "node:stream";
import { pipeline } from "node:stream/promises";
import process from "node:process";
import { Buffer } from "node:buffer";

const ops = new Set("register login logout me profile password delete delete-authenticated recovery-status recover keys key-create key-rename key-revoke usage request requests analytics export catalog apply my-application events playground-ticket".split(" "));
const label = "[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?";
const webPattern = new RegExp("^https://" + label + "\\.vercel\\.app$");
const ingressPattern = new RegExp("^https://" + label + "\\." + label + "\\.ts\\.net:8443$");
const headers = ["origin", "sec-fetch-site", "x-ownio-csrf", "x-ownio-server", "cookie", "content-type"];
const responseHeaders = ["content-type", "content-disposition", "retry-after", "x-request-id",
  "x-ownio-as-of", "x-ownio-start", "x-ownio-end", "x-ownio-partial", "www-authenticate"];

function problem(res, status) {
  if (res.headersSent) { res.destroy(); return; }
  res.statusCode = status;
  res.removeHeader("Set-Cookie");
  res.setHeader("Cache-Control", "no-store");
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify({error: {code: status === 503 ? "service_unavailable" : "origin_denied"}}));
}

export function config(env) {
  const web = env.OWNIO_WEB_ORIGIN, ingress = env.OWNIO_INGRESS_ORIGIN, secret = env.OWNIO_BFF_SECRET;
  if (!webPattern.test(web ?? "") || !ingressPattern.test(ingress ?? "") ||
      new URL(web).origin !== web || new URL(ingress).origin !== ingress ||
      !/^[a-f0-9]{64}$/.test(secret ?? "")) throw Error("Public bridge not configured");
  return {web, ingress, secret};
}

export default async function handler(req, res) {
  let settings;
  try { settings = config(process.env); }
  catch { return problem(res, 503); }

  // Static, literal Vercel rewrites preserve the incoming URL without a
  // dynamic segment becoming a synthetic query parameter. Accept only the
  // original public route; never trust a query, route-match header or alias.
  const path = req.url ?? "";
  const match = /^\/account\/browser\/([a-z-]+)$/.exec(path);
  const catalog = path === "/public/catalog";
  const op = match?.[1];
  if ((!catalog && !ops.has(op)) || req.method !== (catalog ? "GET" : "POST"))
    return problem(res, 404);
  const h = req.headers;
  if (h.host !== settings.web.slice(8) || h.authorization || h["x-ownio-ticket"] ||
      h["x-ownio-bff"] || h["x-ownio-proxy"] ||
      (!catalog && (h.origin !== settings.web || h["x-ownio-csrf"] !== "1" ||
       (h["sec-fetch-site"] !== undefined && h["sec-fetch-site"] !== "same-origin") ||
       h["content-type"]?.split(";")[0] !== "application/json")) ||
      (catalog && h.origin && h.origin !== settings.web))
    return problem(res, 403);
  const raw = req.rawHeaders ?? [];
  for (const name of ["host", ...headers, "authorization", "x-ownio-proxy", "x-ownio-bff"]) {
    if (raw.filter((v, i) => i % 2 === 0 && v.toLowerCase() === name).length > 1)
      return problem(res, 403);
  }
  req.setTimeout?.(10000, () => req.destroy());
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), op === "events" ? 55000 : 25000);
  const close = () => controller.abort();
  res.once("close", close);
  try {
    const outbound = {"X-Ownio-BFF": settings.secret, "Accept-Encoding": "identity"};
    if (!catalog) for (const name of headers) {
      if (name === "cookie" && typeof h.cookie === "string") {
        // Do not send Vercel protection, analytics or unrelated site cookies.
        const own = h.cookie.split(";").map(v=>v.trim()).filter(v=>v.split("=")[0].trim()==="ownio_console");
        if (own.length > 1 || (own.length === 1 && !/^ownio_console=ownio_browser_[A-Za-z0-9_-]{43}$/.test(own[0])))
          return problem(res, 403);
        if (own.length) outbound.cookie = own[0];
      } else if (typeof h[name] === "string") outbound[name] = h[name];
    }
    let body;
    if (!catalog) {
      const chunks = [];
      let size = 0;
      for await (const chunk of req) {
        if ((size += chunk.length) > 8192) return problem(res, 413);
        chunks.push(chunk);
      }
      body = Buffer.concat(chunks);
    }
    const upstream = await fetch(settings.ingress + (catalog ? "/public/catalog" : "/account/browser/" + op), {
      method: req.method, headers: outbound, body, signal: controller.signal,
      redirect: "error", cache: "no-store",
    });
    res.statusCode = upstream.status;
    res.setHeader("Cache-Control", "no-store");
    res.setHeader("X-Content-Type-Options", "nosniff");
    for (const name of responseHeaders) {
      const value = upstream.headers.get(name);
      if (value !== null) res.setHeader(name, value);
    }
    const cookies = upstream.headers.getSetCookie();
    if (cookies.length) {
      if (!["login", "logout", "delete", "delete-authenticated", "recover"].includes(op) ||
          cookies.length !== 1 || !/^ownio_console=/.test(cookies[0]) ||
          /;\s*domain\s*=/i.test(cookies[0]) ||
          !/;\s*Path=\/account\/browser(?:;|$)/i.test(cookies[0]) ||
          !/;\s*HttpOnly(?:;|$)/i.test(cookies[0]) ||
          !/;\s*Secure(?:;|$)/i.test(cookies[0]) ||
          !/;\s*SameSite=strict(?:;|$)/i.test(cookies[0])) {
        throw Error("Unexpected cookie");
      }
      res.setHeader("Set-Cookie", cookies);
    }
    if (upstream.body) await pipeline(Readable.fromWeb(upstream.body), res, {signal: controller.signal});
    else res.end();
  } catch {
    if (!res.destroyed) problem(res, 503);
  } finally {
    clearTimeout(timeout);
    res.off("close", close);
    controller.abort();
  }
}
