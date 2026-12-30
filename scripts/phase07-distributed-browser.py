"""Real Chromium SSE contract against the already isolated WSS/HTTP fixture."""
import asyncio
import os
import socket
import time

import uvicorn
from playwright.sync_api import sync_playwright

ORIGIN = "http://127.0.0.1:8000"

# The test client deliberately follows the published contract: first snapshot,
# top-level replacement updates, no replay, clear on reset/EOF, no bearer token.
CLIENT = r"""
() => {
  window.ownioTest = {
    data: null, kinds: [], status: 0, error: null, ctrl: null, task: null,
    async post(op, body) {
      const r = await fetch('/account/browser/' + op, {
        method:'POST', credentials:'same-origin',
        headers:{'Content-Type':'application/json','X-Ownio-CSRF':'1'},
        body:JSON.stringify(body)
      });
      return r.status;
    },
    async stop() {
      if (this.ctrl) this.ctrl.abort();
      if (this.task) await this.task;
      this.data = null;
    },
    start() {
      if (this.ctrl) this.ctrl.abort();
      this.data = null; this.kinds = []; this.error = null; this.status = 0;
      const ctrl = new AbortController();
      this.ctrl = ctrl;
      this.task = (async () => {
        let reader;
        try {
          const r = await fetch('/account/browser/events', {
            method:'POST', credentials:'same-origin', signal:ctrl.signal,
            headers:{'Content-Type':'application/json','X-Ownio-CSRF':'1'},
            body:'{}'
          });
          this.status = r.status;
          if (!r.ok) return;
          if (!(r.headers.get('content-type') || '').startsWith('text/event-stream')
              || r.headers.get('cache-control') !== 'no-store') throw Error('headers');
          reader = r.body.getReader();
          const decoder = new TextDecoder();
          let buffer = '';
          for (;;) {
            const {done, value} = await reader.read();
            if (done) break;
            buffer += decoder.decode(value,{stream:true});
            if (buffer.length > 1048576) throw Error('buffer budget');
            let end;
            while ((end = buffer.indexOf('\n\n')) >= 0) {
              const event = buffer.slice(0,end); buffer = buffer.slice(end+2);
              if (event.startsWith(':')) continue;
              const parts = event.split('\n');
              const kind = parts[0].slice(7);
              const payload = JSON.parse(parts[1].slice(6));
              if (kind === 'snapshot') this.data = payload;
              else if (kind === 'update' && this.data) Object.assign(this.data,payload);
              else if (kind === 'reset') this.data = null;
              else throw Error('event order');
              this.kinds.push(kind);
              if (this.kinds.length > 64) this.kinds.shift();
            }
          }
        } catch(e) {
          if (e.name !== 'AbortError') this.error = e.name;
        } finally {
          if (reader) await reader.cancel().catch(() => {});
          this.data = null;
        }
      })();
    }
  };
}
"""


def exercise(app, hub, post, password, owner, person, admin_id, sid, op_id):
    # Existing cookie/CSRF contract requires exact loopback port 8000.
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 8000))
        sock.listen()
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", host="127.0.0.1",
            port=8000, access_log=False, log_level="critical", proxy_headers=False))
        serving = asyncio.run_coroutine_threadsafe(server.serve(sockets=[sock]), hub.loop)
        try:
            for _ in range(200):
                if server.started: break
                if serving.done(): serving.result()
                time.sleep(.05)
            assert server.started
            permissions = ["servers.view_shared","servers.monitor_shared","audit.view"]
            post("admin",owner,id=admin_id,enabled=True,permissions=permissions)
            with sync_playwright() as playwright:
                browser=playwright.chromium.launch(executable_path=os.environ["OWNIO_CHROMIUM"],
                    args=["--no-sandbox","--disable-dev-shm-usage"])
                try:
                    print("Chromium SSE executable version:", browser.version)
                    context=browser.new_context()
                    page=context.new_page()
                    unexpected=[]
                    page.on("request", lambda r: unexpected.append("unexpected_transport")
                            if not r.url.startswith(ORIGIN + "/") or r.headers.get("authorization") else None)
                    assert page.goto(ORIGIN+"/public/catalog").ok
                    page.evaluate(CLIENT)
                    def login(name):
                        assert page.evaluate("""async ([username,password]) => ownioTest.post('login',{username,password})""",
                                             [name,password])==200
                    def start():
                        page.evaluate("() => ownioTest.start()")
                        page.wait_for_function("() => ownioTest.data !== null",timeout=15000)
                        assert page.evaluate("() => ownioTest.kinds[0]")== "snapshot"
                        assert page.evaluate("() => ownioTest.status")==200
                    def data():
                        return page.evaluate("() => ownioTest.data")
                    def stop():
                        page.evaluate("() => ownioTest.stop()")
                    def sight():
                        return next((x for x in data()["fleet"] if x["id"]==sid),None)

                    login("developer1"); start()
                    assert sight() and sight()["sharing_mode"]=="shared" and "inventory" in sight()
                    assert not data()["operations"] and data()["audit"] is not None
                    stop()
                    # Disconnected updates aren't replayed; current flags
                    # arrive in a new initial snapshot when reconnecting.
                    post("maintenance",owner,confirmed=True,registration=False)
                    start()
                    assert data()["maintenance"]["registration"] is False
                    prior_audit = max((x["id"] for x in data()["audit"]),default=0)
                    post("maintenance",owner,confirmed=True,registration=True)
                    page.wait_for_function("() => ownioTest.data?.maintenance.registration === true && ownioTest.kinds.includes('update')",timeout=12000)
                    assert any(x["action"]=="maintenance.change" and x["id"]>prior_audit for x in data()["audit"])
                    # Permission downgrade may cause a reset or replacement;
                    # in either case the former monitoring/audit scope is gone.
                    post("admin",owner,id=admin_id,enabled=True,permissions=["servers.view_shared"])
                    page.wait_for_function("""() => ownioTest.data === null ||
                       (ownioTest.data.audit === null && ownioTest.data.fleet.every(s => !('inventory' in s)))""",timeout=15000)
                    stop(); login("developer1"); start()
                    assert sight() and "inventory" not in sight() and data()["audit"] is None
                    # A formerly shared server becomes private while subscribed.
                    post("server-preference",person,server=sid,mode="private",desired="enabled",local_opt_in=True)
                    page.wait_for_function("""id => ownioTest.data === null ||
                         !ownioTest.data.fleet.some(s => s.id===id)""",arg=sid,timeout=15000)
                    stop(); start()
                    assert sight() is None and not data()["operations"]
                    assert page.evaluate("() => ownioTest.post('logout',{})")==200
                    page.wait_for_function("() => ownioTest.kinds.includes('reset') && ownioTest.data === null",timeout=15000)
                    stop()
                    page.evaluate("() => ownioTest.start()")
                    page.wait_for_function("() => ownioTest.status===401",timeout=12000)
                    stop()
                    # Same browser context switches identities only after the
                    # previous stream was aborted/reset. No cache carryover.
                    login("ow"); start()
                    private=sight()
                    assert private and private["sharing_mode"]=="private"
                    assert not ({"resources","inventory","capacity","runtime_status","idle","assigned"} & private.keys())
                    assert not data()["operations"]
                    assert page.evaluate("() => ownioTest.post('logout',{})")==200
                    page.wait_for_function("() => ownioTest.data===null",timeout=12000)
                    stop(); login("contributor1"); start()
                    assert sight() and any(x["id"]==op_id for x in data()["operations"])
                    assert page.evaluate("() => ownioTest.error") is None
                    assert not unexpected
                    assert page.evaluate("() => ownioTest.post('logout',{})")==200
                    page.wait_for_function("() => ownioTest.data===null",timeout=12000)
                    stop()
                    context.close()
                finally:
                    browser.close()
            print("PASS real Chromium cookie/CSRF SSE, update, reconnect snapshot, permission downgrade, shared-to-private scope, logout and account switch")
        finally:
            server.should_exit=True
            serving.result(12)
            post("admin",owner,id=admin_id,enabled=False,permissions=[])
            post("server-preference",person,server=sid,mode="shared",desired="enabled",local_opt_in=True)
