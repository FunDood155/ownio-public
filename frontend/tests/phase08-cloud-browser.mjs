/* global Headers, Response, URL, document, fetch, AbortController, TextDecoder, console */
// Disposable TLS simulation. All listeners are loopback. Test-only DNS and CA.
import assert from "node:assert/strict";
import process from "node:process";
import { createServer as tlsServer, request as tlsRequest } from "node:https";
import { Readable } from "node:stream";
import { request, createServer as httpServer } from "node:http";
import { connect } from "node:net";
import { readFileSync, existsSync, statSync } from "node:fs";
import { resolve, extname } from "node:path";
import { createHash, X509Certificate } from "node:crypto";
import { chromium } from "@playwright/test";
import bridge from "../api/bridge.js";
const web = "https://ownio-test.vercel.app", ingress = "https://fixture.tailnet.ts.net:8443";
const cert = readFileSync(process.env.FIXTURE_CERT), key = readFileSync(process.env.FIXTURE_KEY);
const pin = createHash("sha256").update(new X509Certificate(cert).publicKey.export({type:"spki", format:"der"})).digest("base64");
function localFetch(url, options = {}) {
  assert(url.startsWith(ingress + "/"));
  // Route to a loopback IP but preserve the real Host and verify the specific
  // fixture certificate using NODE_EXTRA_CA_CERTS. No production TLS override.
  return new Promise((resolve,reject)=>{
    const req = tlsRequest({hostname:"127.0.0.1",port:8443,servername:"fixture.tailnet.ts.net",
      path:url.slice(ingress.length),method:options.method??"GET",
      headers:{...options.headers,Host:"fixture.tailnet.ts.net:8443"},signal:options.signal},res=>{
      const headers=new Headers();
      for (let i=0;i<res.rawHeaders.length;i+=2) headers.append(res.rawHeaders[i],res.rawHeaders[i+1]);
      resolve(new Response(res.statusCode===204?null:Readable.toWeb(res),{status:res.statusCode,headers}));
    });
    req.on("error",reject);
    req.end(options.body);
  });
}
globalThis.fetch = localFetch; // only Node's BFF outbound DNS is simulated
const allowed = ["origin", "sec-fetch-site", "x-ownio-csrf", "x-ownio-server", "cookie",
  "content-type", "content-length", "authorization", "x-ownio-bff", "x-ownio-ticket",
  "access-control-request-method", "access-control-request-headers"];
let offline = false, directRequests = 0;
const proxy = tlsServer({cert,key}, (req,res) => {
  if (offline) { res.writeHead(503); res.end(); return; }
  if (req.headers.host !== "fixture.tailnet.ts.net:8443") { res.writeHead(421); res.end(); return; }
  assert(!req.headers.cookie?.includes("fixture_vercel_protection"));
  if (req.url === "/public/playground" && req.method === "POST") {
    assert(!req.headers.cookie && !req.headers.authorization && !req.headers["x-ownio-bff"]);
    directRequests++;
  }
  const headers = {host:req.headers.host, "x-forwarded-proto":"https", "x-ownio-proxy":process.env.FIXTURE_PROXY};
  for (const name of allowed) if (req.headers[name] !== undefined) headers[name] = req.headers[name];
  const upstream = request({host:"127.0.0.1",port:18000,path:req.url,method:req.method,headers}, reply => {
    if (req.url.startsWith("/account/")) console.log("Proxy HTTP",req.url,reply.statusCode);
    res.writeHead(reply.statusCode,reply.headers);
    reply.pipe(res);
  });
  upstream.on("error",()=>{ if (!res.headersSent) res.writeHead(503); res.end(); });
  res.on("close",()=>upstream.destroy());
  req.pipe(upstream);
});
const dir = resolve("dist-cloud");
const frontend = tlsServer({cert,key}, (req,res) => {
  if (req.url.startsWith("/account/") || req.url.startsWith("/public/")) { void bridge(req,res); return; }
  if (req.headers.host !== "ownio-test.vercel.app") {res.writeHead(421);res.end();return;}
  const path = resolve(dir, "."+req.url.split("?")[0]);
  const file = path.startsWith(dir+"/") && existsSync(path) && statSync(path).isFile() ? path : dir+"/index.html";
  const type = {".html":"text/html",".js":"text/javascript",".css":"text/css",".svg":"image/svg+xml",".woff2":"font/woff2"}[extname(file)] ?? "application/octet-stream";
  res.writeHead(200, {"Content-Type":type,"Content-Security-Policy":"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self' "+ingress+"; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"});
  res.end(readFileSync(file));
});
// Explicit isolated CONNECT resolver: no public DNS or external traffic.
const resolver = httpServer((req,res)=>{res.writeHead(403);res.end();});
resolver.on("connect",(req,client,head)=>{
  const port = {"ownio-test.vercel.app:443":9443,"fixture.tailnet.ts.net:8443":8443}[req.url];
  if (!port) {client.end("HTTP/1.1 403 Forbidden\r\n\r\n");return;}
  const target = connect(port,"127.0.0.1",()=>{
    client.write("HTTP/1.1 200 Connection Established\r\n\r\n");
    if (head.length) target.write(head);
    client.pipe(target);target.pipe(client);
  });
  target.on("error",()=>client.destroy());
  client.on("error",()=>target.destroy());
  client.on("close",()=>target.destroy());
});
await Promise.all([new Promise(r=>proxy.listen(8443,"127.0.0.1",r)),new Promise(r=>frontend.listen(9443,"127.0.0.1",r)),new Promise(r=>resolver.listen(9445,"127.0.0.1",r))]);
let browser;
try {
  let password = "";
  for await (const chunk of process.stdin) password += chunk;
  browser = await chromium.launch({executablePath:process.env.OWNIO_CHROMIUM,args:[
    "--no-sandbox","--disable-dev-shm-usage","--proxy-server=http://127.0.0.1:9445",
    "--ignore-certificate-errors-spki-list="+pin]});
  const context = await browser.newContext();
  await context.addCookies([{name:"fixture_vercel_protection",value:"synthetic",domain:"ownio-test.vercel.app",path:"/",secure:true,httpOnly:true}]);
  const page = await context.newPage();
  page.on("pageerror", e=>console.log("Browser error:",e.name));
  page.on("response", r=>{if(r.url().startsWith(web+"/account/")) console.log("Account HTTP",new URL(r.url()).pathname,r.status());});
  assert((await page.goto(web+"/")).ok());
  assert((await page.goto(web+"/login")).ok());
  try { await page.locator("#username").fill("clouddeveloper",{timeout:12000}); }
  catch(e) { console.log("Login diagnostic: expected form unavailable"); throw e; }
  await page.locator("#password").fill(password);
  await page.getByRole("button",{name:"Sign in",exact:true}).click();
  await page.waitForURL(web+"/console/");
  const post = (op,body={},csrf="1")=>page.evaluate(async ([op,body,csrf])=>{
    const r=await fetch("/account/browser/"+op,{method:"POST",headers:{"Content-Type":"application/json","X-Ownio-CSRF":csrf},body:JSON.stringify(body)});
    return {status:r.status,data:await r.json().catch(()=>null)};
  },[op,body,csrf]);
  const me=await post("me");
  assert.equal(me.status,200);
  assert.equal(me.data.username,"clouddeveloper");
  const cookie=(await context.cookies(web+"/account/browser/me")).find(x=>x.name==="ownio_console");
  assert(cookie?.secure && cookie.httpOnly && cookie.sameSite==="Strict" && cookie.domain==="ownio-test.vercel.app");
  assert.equal(await page.evaluate(()=>document.cookie.includes("ownio_console")),false);
  assert.equal((await post("me",{},"0")).status,403);
  assert.equal((await post("accounts")).status,404);
  assert.equal((await post("register",{username:"cloudpending",display_name:"Pending",password,confirmation:password})).status,200);
  const pending=await browser.newContext();
  const pp=await pending.newPage();
  await pp.goto(web+"/login");
  const denied=await pp.evaluate(async password=>(await fetch("/account/browser/login",{method:"POST",headers:{"Content-Type":"application/json","X-Ownio-CSRF":"1"},body:JSON.stringify({username:"cloudpending",password})})).status,password);
  assert.equal(denied,401);
  await pending.close();
  await page.goto(web+"/console/playground");
  await page.getByLabel("Model",{exact:true}).selectOption("qwen3.5-2b");
  await page.getByLabel("Message",{exact:true}).fill("Synthetic browser prompt");
  await page.getByRole("button",{name:"Send",exact:true}).click();
  await page.getByText("synthetic",{exact:true}).first().waitFor({timeout:30000});
  await page.getByText(/9 charged tokens · measured/).first().waitFor({timeout:30000});
  assert.equal(directRequests,1);
  const k=await post("key-create",{label:"Cloud synthetic",days:1});
  assert.equal(k.status,200);
  const auth={Authorization:"Bearer "+k.data.secret};
  const models=await localFetch(ingress+"/v1/models",{headers:auth});
  assert.equal(models.status,200);
  const payload={model:"qwen3.5-2b",messages:[{role:"user",content:"Synthetic API"}],max_tokens:32};
  const emit=stream=>localFetch(ingress+"/v1/chat/completions",{method:"POST",headers:{...auth,"Content-Type":"application/json"},body:JSON.stringify({...payload,stream})});
  const nonstream=await emit(false);
  assert.equal(nonstream.status,200);assert.equal((await nonstream.json()).choices[0].message.content,"synthetic");
  const streamed=await emit(true);assert.equal(streamed.status,200);assert((await streamed.text()).includes("[DONE]"));
  assert.equal((await localFetch(ingress+"/v1/status",{headers:auth})).status,403);
  assert.equal((await localFetch(ingress+"/account/browser/me",{method:"POST",headers:{"Content-Type":"application/json",Origin:web,"X-Ownio-CSRF":"1"},body:"{}"})).status,403);
  assert.equal((await post("key-revoke",{id:k.data.id})).status,200);
  assert.equal((await localFetch(ingress+"/v1/models",{headers:auth})).status,401);
  assert.equal((await post("requests")).status,200);
  assert.equal((await post("analytics",{period:"7d"})).status,200);
  // Real owner session through the public BFF proof cannot cross the
  // public server-side boundary, even with a forged UI route or owner key.
  const ownerHeaders = {"X-Ownio-BFF":process.env.OWNIO_BFF_SECRET,Origin:web,
    "X-Ownio-CSRF":"1","Content-Type":"application/json"};
  const ownerLogin=await localFetch(ingress+"/account/browser/login",{method:"POST",headers:ownerHeaders,
    body:JSON.stringify({username:"ow",password})});
  assert.equal(ownerLogin.status,200);
  const ownerCookie=ownerLogin.headers.getSetCookie()[0].split(";")[0];
  await ownerLogin.arrayBuffer();
  const ownerSession={...ownerHeaders,Cookie:ownerCookie};
  for (const op of ["accounts","distributed-snapshot","operation-submit","audit","global-history","recover-owner"]) {
    const rejected=await localFetch(ingress+"/account/browser/"+op,{method:"POST",headers:ownerSession,body:"{}"});
    assert.equal(rejected.status,403);await rejected.arrayBuffer();
  }
  const feedAbort=new AbortController();
  const ownerFeed=await localFetch(ingress+"/account/browser/events",{method:"POST",headers:ownerSession,body:"{}",signal:feedAbort.signal});
  assert.equal(ownerFeed.status,200);
  const feedReader=ownerFeed.body.getReader();
  let frame="";
  while (!frame.includes("\n\n")) {
    const part=await feedReader.read();
    assert(!part.done);
    frame+=new TextDecoder().decode(part.value);
  }
  const data=JSON.parse(frame.split("\n").find(x=>x.startsWith("data: ")).slice(6));
  assert(data.fleet.every(x=>x.own===true) && data.audit===null && data.global_requests===null
    && data.analytics===null && data.operations.length===0 && data.incidents.length===0);
  feedAbort.abort();await feedReader.cancel().catch(()=>{});
  const ownerKeyResponse=await localFetch(ingress+"/account/browser/key-create",{method:"POST",headers:ownerSession,
    body:JSON.stringify({label:"Owner public gate",days:1})});
  assert.equal(ownerKeyResponse.status,200);
  const ownerKey=await ownerKeyResponse.json();
  const forbidden=await localFetch(ingress+"/v1/status",{headers:{Authorization:"Bearer "+ownerKey.secret}});
  assert.equal(forbidden.status,403);await forbidden.arrayBuffer();
  const revoke=await localFetch(ingress+"/account/browser/key-revoke",{method:"POST",headers:ownerSession,body:JSON.stringify({id:ownerKey.id})});
  assert.equal(revoke.status,200);await revoke.arrayBuffer();
  const ownerLogout=await localFetch(ingress+"/account/browser/logout",{method:"POST",headers:ownerSession,body:"{}"});
  assert.equal(ownerLogout.status,200);await ownerLogout.arrayBuffer();
  const staleBody=JSON.stringify({...payload,stream:false});
  const stale=await post("playground-ticket",{sha256:createHash("sha256").update(staleBody).digest("hex")});
  assert.equal(stale.status,200);
  assert.equal((await post("logout")).status,200);
  assert.equal((await post("me")).status,401);
  const staleCall=await localFetch(ingress+"/public/playground",{method:"POST",headers:{
    Origin:web,"Content-Type":"application/json","X-Ownio-Ticket":stale.data.ticket},body:staleBody});
  assert.equal(staleCall.status,401);await staleCall.arrayBuffer();
  offline=true;
  assert((await page.goto(web+"/")).ok());
  assert.equal((await post("me")).status,503);
  console.log("PASS real Chromium, two TLS origins, actual Node BFF and V7 login/pending, CSRF, cookie, Playground SSE, API JSON/SSE and revocation, scoped reports, real owner denial, scoped owner feed, logout, offline site");
} finally {
  await browser?.close();
  proxy.closeAllConnections();frontend.closeAllConnections();resolver.closeAllConnections();
  await Promise.all([new Promise(r=>proxy.close(r)),new Promise(r=>frontend.close(r)),new Promise(r=>resolver.close(r))]);
}
