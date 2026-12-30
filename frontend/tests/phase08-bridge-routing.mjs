/* global Response, URL */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createServer, request } from "node:http";
import process from "node:process";
import bridge from "../api/bridge.js";

const web = "https://ownio-test.vercel.app", ingress = "https://fixture.tailnet.ts.net:8443";
const secret = "a".repeat(64);
Object.assign(process.env, {
  OWNIO_WEB_ORIGIN: web, OWNIO_INGRESS_ORIGIN: ingress, OWNIO_BFF_SECRET: secret,
});
const config = JSON.parse(readFileSync(new URL("../../deploy/vercel-full.json.example", import.meta.url)));
const paths = config.rewrites.filter(r => r.destination === "/api/bridge").map(r => r.source);
const source = readFileSync(new URL("../api/bridge.js", import.meta.url), "utf8");
const ops = /new Set\("([^"]+)"/.exec(source)[1].split(" ");
assert.deepEqual(paths, ["/public/catalog", ...ops.map(op => "/account/browser/" + op)]);
assert.deepEqual(Object.keys(config.functions), ["api/bridge.js"]);
assert(paths.every(path => !/[?:*()]/.test(path)));

const calls = [];
const ownCookie = "ownio_console=ownio_browser_" + "x".repeat(43);
const setCookie = ownCookie + "; Path=/account/browser; HttpOnly; Secure; SameSite=strict";
let upstreamCookie;
globalThis.fetch = async (url, options) => {
  calls.push({url, ...options});
  return new Response(JSON.stringify({ok:true}), {
    status: 200, headers: {
      "Content-Type":"application/json",
      ...(upstreamCookie ? {"Set-Cookie": upstreamCookie} : {}),
    },
  });
};

const server = createServer((req,res) => { void bridge(req,res); });
await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
const headers = {Host:web.slice(8), Origin:web, "X-Ownio-CSRF":"1",
  "Sec-Fetch-Site":"same-origin", "Content-Type":"application/json"};
const send = (path, method="POST", extra={}, body="{}") => new Promise((resolve,reject)=>{
  const req=request({hostname:"127.0.0.1",port:server.address().port,path,method,
    headers:{...headers,...extra}},res=>{
    res.resume(); res.on("end",()=>resolve({status:res.statusCode, headers:res.headers}));});
  req.on("error",reject);
  req.end(method === "POST" ? body : undefined);
});
try {
  // A literal, non-parameterized rewrite uses the original request URL.
  // All 25 routes forward only their own fixed upstream path and method.
  for (const path of paths) {
    const method=path==="/public/catalog"?"GET":"POST";
    const result=await send(path,method,{Cookie:"vercel_protection=synthetic; "+ownCookie});
    assert.equal(result.status,200,path);
    const call=calls.at(-1);
    assert.equal(call.url,ingress+path);
    assert.equal(call.method,method);
    assert.equal(call.headers["X-Ownio-BFF"],secret);
    assert.equal(call.headers.cookie,method==="POST"?ownCookie:undefined);
    assert.equal(result.headers["cache-control"],"no-store");
  }
  const rejected = [
    ["/public/catalog?op=public-catalog","GET"], ["/public/catalog?x=1","GET"],
    ["/account/browser/me?op=me","POST"], ["/account/browser/me?op=login","POST"],
    ["/account/browser/me?op=me&op=me","POST"], ["/account/browser/me?","POST"],
    ["/api/bridge/public-catalog","GET"], ["/api/bridge/[op]?op=public-catalog","GET"],
    ["/api/bridge","POST"], ["/api/bridge?op=me","POST"],
    ["/api/bridge/me","POST"], ["/account/browser/accounts","POST"],
    ["/account/browser/operation-submit","POST"], ["/account/browser/me/","POST"],
    ["/account/browser/%6de","POST"], ["/account/browser/x/../me","POST"],
    ["/v1/chat/completions","POST"], ["/public/playground","POST"],
    ["/health","GET"], ["/account/browser/me","GET"], ["/public/catalog","POST"],
  ];
  for (const [path,method] of rejected) {
    const before=calls.length;
    assert.equal((await send(path,method,{"X-Matched-Path":"/account/browser/me","X-Now-Route-Matches":"op=me"})).status,404,path);
    assert.equal(calls.length,before,path);
  }
  for (const invalid of [
    {Host:"other.vercel.app"}, {Origin:"https://other.vercel.app"},
    {"X-Ownio-CSRF":"0"}, {"Sec-Fetch-Site":"cross-site"}, {Authorization:"Bearer synthetic"},
    {"X-Ownio-Ticket":"synthetic"}, {"X-Ownio-BFF":"synthetic"}, {"X-Ownio-Proxy":"synthetic"},
    {"Content-Type":"text/plain"}, {Cookie:ownCookie+"; "+ownCookie},
  ]) {
    const before=calls.length;
    assert.equal((await send("/account/browser/me","POST",invalid)).status,403);
    assert.equal(calls.length,before);
  }
  const before=calls.length;
  assert.equal((await send("/account/browser/me","POST",{},"x".repeat(8193))).status,413);
  assert.equal(calls.length,before);
  upstreamCookie=setCookie;
  assert.deepEqual((await send("/account/browser/login")).headers["set-cookie"],[setCookie]);
  assert.equal((await send("/account/browser/me")).status,503);
  upstreamCookie=setCookie+"; Domain=other.vercel.app";
  assert.equal((await send("/account/browser/login")).status,503);
  process.env.OWNIO_BFF_SECRET="invalid";
  assert.equal((await send("/public/catalog","GET")).status,503);
  process.stdout.write("PASS static route allowlist (25), exact targets, 21 malformed/private/method denials, ten auth/header denials, body cap, secure cookie and fail-closed config\n");
} finally {
  server.closeAllConnections();
  await new Promise(resolve=>server.close(resolve));
}
