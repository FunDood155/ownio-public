"""Task 019 actual built UI against the disposable Task 018 TLS/WSS fixture.

Called by the distributed and focused console checks after exact V7 setup. No real
services or hardware. Separate browser contexts use synthetic credentials.
"""
import asyncio
import os
import re
import socket
import time

import uvicorn
from playwright.sync_api import sync_playwright, expect

ORIGIN = "http://127.0.0.1:8000"


def exercise(app, hub, post, password, owner, person, admin_id, sid, deletion_id):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 8000)); sock.listen()
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", host="127.0.0.1", port=8000,
            access_log=False, log_level="critical", proxy_headers=False))
        serving = asyncio.run_coroutine_threadsafe(server.serve(sockets=[sock]), hub.loop)
        try:
            for _ in range(200):
                if server.started: break
                if serving.done(): serving.result()
                time.sleep(.05)
            assert server.started
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(executable_path=os.environ["OWNIO_CHROMIUM"],
                    args=["--no-sandbox", "--disable-dev-shm-usage"])
                errors = []
                authenticated_streams = {}
                def open_page(name, path="/console/"):
                    context = browser.new_context()
                    page = context.new_page()
                    authenticated_streams[page] = []
                    page.on("response", lambda r: authenticated_streams[page].append(r.status)
                        if r.url == ORIGIN+"/account/browser/events"
                        and r.request.method == "POST"
                        and "text/event-stream" in r.headers.get("content-type", "") else None)
                    page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
                    page.on("request", lambda r: errors.append("unexpected transport") if not r.url.startswith(ORIGIN+"/") or r.headers.get("authorization") else None)
                    assert page.goto(ORIGIN+path).ok
                    page.wait_for_url("**/login?*")
                    page.locator("#username").fill(name)
                    page.locator("#password").fill(password)
                    page.get_by_role("button", name="Sign in", exact=True).click()
                    page.wait_for_url(ORIGIN+path)
                    return context, page
                def live(page):
                    # The compact status is live only after an account-matched,
                    # validated snapshot. Require the real successful SSE POST as
                    # well as the accessible state; a label alone cannot pass.
                    status = page.get_by_role("status").filter(has_text="Live snapshots")
                    expect(status).to_be_visible(timeout=20000)
                    expect(status.get_by_text("Online", exact=True)).to_be_visible()
                    assert 200 in authenticated_streams[page]
                    assert post_browser(page,"distributed-snapshot",{}) == 200
                def exact_machine(page, card_class, ident, details):
                    card = page.locator(card_class).filter(has=page.locator("code").filter(has_text=re.compile("^"+re.escape(ident)+"$")))
                    expect(card).to_have_count(1)
                    card.get_by_text(details, exact=True).click()
                    expect(card.get_by_text(ident, exact=True)).to_be_visible()
                    return card
                def request_rows(page, items):
                    table = page.get_by_role("table").filter(has=page.get_by_role("columnheader",name="Measured tokens",exact=True))
                    expect(table.locator("tbody tr")).to_have_count(len(items))
                    for index,item in enumerate(items):
                        row=table.locator("tbody tr").nth(index)
                        expect(row.locator('[title="'+item["id"]+'"]')).to_be_visible()
                        expect(row.get_by_role("cell").nth(3)).to_have_text(f'{item["measured_tokens"]:,}' if item["measured_tokens"] is not None else "Unavailable")
                        expect(row.get_by_role("cell").nth(4)).to_have_text(f'{item["charged"]:,}')
                def post_browser(page, op, body):
                    return page.evaluate("""async ([op,body])=>{const r=await fetch('/account/browser/'+op,{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-Ownio-CSRF':'1'},body:JSON.stringify(body)}); return r.status;}""",[op,body])
                try:
                    post("register",username="applicationui",display_name="Application UI",password=password,confirmation=password)
                    applicant=next(r["id"] for r in post("accounts",owner) if r["username"]=="applicationui")
                    post("review",owner,id=applicant,status="active")
                    actx, ap=open_page("applicationui","/console/contributor")
                    expect(ap.get_by_text("Application status: No application",exact=True)).to_be_visible(timeout=15000)
                    ap.get_by_role("button",name="Submit contributor application").click()
                    ap.get_by_role("button",name="Confirm",exact=True).click()
                    expect(ap.get_by_text("Application status: Pending",exact=True)).to_be_visible(timeout=15000)
                    ap.reload()
                    expect(ap.get_by_text("Application status: Pending",exact=True)).to_be_visible(timeout=15000)
                    assert post_browser(ap,"applications",{})==403 and post_browser(ap,"my-application",{"id":admin_id})==400
                    post("contribution",owner,id=applicant,approve=False,decision="reject")
                    ap.reload()
                    expect(ap.get_by_text("Application status: Rejected",exact=True)).to_be_visible(timeout=15000)
                    ap.get_by_role("button",name="Submit contributor application").click()
                    ap.get_by_role("button",name="Confirm",exact=True).click()
                    expect(ap.get_by_text("Application status: Pending",exact=True)).to_be_visible(timeout=15000)
                    actx.close()
                    post("contribution",owner,id=applicant,approve=True)
                    approved_ctx, approved=open_page("applicationui","/console/contributor")
                    expect(approved.get_by_text("Application status: Approved",exact=True)).to_be_visible(timeout=15000)
                    expect(approved.get_by_role("link",name="Contribution status")).to_be_visible()
                    approved_ctx.close()
                    print("PASS 007 actual Chromium application none/pending/rejected/reapply/approved persisted refresh/login, listing/target denial")
                    developer_ctx, developer = open_page("developer1", "/admin/")
                    expect(developer.get_by_role("heading",name="Access denied")).to_be_visible()
                    assert post_browser(developer,"accounts",{})==403
                    developer.goto(ORIGIN+"/console/servers")
                    expect(developer.get_by_role("heading",name="Access denied")).to_be_visible()
                    assert post_browser(developer,"enroll-issue",{"label":"Denied"})==403
                    developer_ctx.close()

                    owner_ctx, opage = open_page("ow", "/admin/administrators")
                    live(opage)
                    try:
                        opage.get_by_role("combobox",name="Eligible account",exact=True).select_option(admin_id)
                    except Exception:
                        print("Admin selector diagnostics", "route",opage.url.split("?")[0], "alerts",opage.get_by_role("alert").count(),"selects",opage.locator("main select").count(),"heading",opage.locator("main h1").all_text_contents(),"main status", opage.locator("main [role=status]").all_text_contents())
                        raise
                    expect(opage.get_by_label("Admin capability")).not_to_be_checked()
                    opage.get_by_label("Admin capability").check()
                    checks=opage.locator(".admin-permission-grid").get_by_role("checkbox")
                    expect(checks).to_have_count(15)
                    for c in checks.all(): c.check()
                    opage.get_by_role("button",name="Save Admin permissions").click()
                    opage.get_by_role("button",name="Confirm",exact=True).click()
                    expect(opage.get_by_text("Request accepted. Check current status for the result.")).to_be_visible()
                    granted=next(r for r in post("accounts",owner) if r["id"]==admin_id)
                    assert granted["is_admin"] and len(granted["permissions"])==15
                    admin_ctx, admin = open_page("developer1", "/admin/users")
                    live(admin)
                    expect(admin.get_by_role("heading",name="Users",exact=True)).to_be_visible()
                    expect(admin.get_by_text("contributor1",exact=True).first).to_be_visible(timeout=15000)
                    assert post_browser(admin,"accounts",{})==200
                    assert post_browser(admin,"maintenance",{"confirmed":True,"registration":False})==403
                    for path in ["administrators","enrollments","catalog","private","platform"]:
                        admin.goto(ORIGIN+"/admin/"+path)
                        expect(admin.get_by_role("heading",name="Access denied")).to_be_visible()
                    admin.goto(ORIGIN+"/admin/infrastructure"); live(admin)
                    machine_card=exact_machine(admin,".admin-machine-card",sid,"Machine details")
                    # Exercise the newly supported restore control via actual browser.
                    before=hub.registry.machine(sid)["authorization_epoch"]
                    machine_card.get_by_role("button",name="Drain shared",exact=True).click()
                    admin.get_by_role("button",name="Confirm",exact=True).click()
                    expect(admin.get_by_text("Request accepted. Check current status for the result.").first).to_be_visible(timeout=15000)
                    assert hub.registry.machine(sid)["authorization_epoch"]==before+1
                    machine_card.get_by_role("button",name="Restore shared",exact=True).click()
                    admin.get_by_role("button",name="Confirm",exact=True).click()
                    for _ in range(100):
                        machine=hub.registry.machine(sid)
                        if machine["authorization_epoch"]==before+2: break
                        time.sleep(.1)
                    assert machine["authorization_epoch"]==before+2 and machine["state"]=="disabled" and machine["provisioning_state"]=="reconciling"
                    # Quota view alone must not broaden target scope or leak request IDs.
                    contributor_id=next(r["id"] for r in post("accounts",owner) if r["username"]=="contributor1")
                    admin.goto(ORIGIN+"/admin/quotas"); live(admin)
                    admin.get_by_label("Account ID",exact=True).fill(contributor_id)
                    admin.get_by_role("button",name="View quota and usage").click()
                    expect(admin.get_by_role("heading",name="Actual usage · UTC")).to_be_visible(timeout=15000)
                    q=post("quota-usage",owner,id=contributor_id)
                    assert q["exempt_measured_tokens"]==9 and q["exempt_requests"]>=1
                    for label,field in (("Exempt measured tokens","exempt_measured_tokens"),("Exempt requests","exempt_requests")):
                        fact=admin.locator(".management-fact").filter(has=admin.get_by_text(label,exact=True))
                        expect(fact.get_by_text(str(q[field]),exact=True)).to_be_visible(timeout=15000)
                    assert post_browser(admin,"quota-usage",{"id":admin_id})==403
                    admin.goto(ORIGIN+"/admin/requests"); live(admin)
                    expect(admin.get_by_role("columnheader",name="Measured tokens",exact=True)).to_be_visible(timeout=15000)
                    initial=post("global-history",owner)
                    assert any(r["measured_tokens"] is not None and r["source"] in ("api","playground") for r in initial["items"])
                    # Current UI presents ten rows within each DB keyset page.
                    # Verify exact order and measured/charged values on every
                    # visible slice, including a second server page if present.
                    pages=[initial["items"][i:i+10] for i in range(0,len(initial["items"]),10)]
                    cursor=initial["next"]
                    if cursor:
                        older=post("global-history",owner,cursor=cursor)
                        pages.extend(older["items"][i:i+10] for i in range(0,len(older["items"]),10))
                    assert pages
                    seen=set()
                    for index,items in enumerate(pages):
                        if index:
                            admin.get_by_role("button",name="Older requests",exact=True).click()
                        request_rows(admin,items)
                        for item in items:
                            assert item["id"] not in seen
                            seen.add(item["id"])
                    if len(pages)>1:
                        admin.get_by_role("button",name="Newer requests",exact=True).click()
                        request_rows(admin,pages[-2])
                        admin.get_by_role("button",name="Latest live",exact=True).click()
                        request_rows(admin,pages[0])
                    if cursor:
                        print("PASS 007 Chromium keyset older/newer requests and explicit unknown measurement")
                    print("PASS 007 Chromium Shared restoration fence, actual quota and exempt usage, global measured/charged fields and peer denial")
                    post("admin",owner,id=admin_id,enabled=True,permissions=[])
                    admin.wait_for_url("**/login?*",timeout=20000)
                    admin_ctx.close()
                    empty_ctx, empty= open_page("developer1","/admin/")
                    expect(empty.get_by_role("heading",name="Access denied",exact=True)).to_be_visible()
                    assert post_browser(empty,"accounts",{})==403
                    empty_ctx.close()
                    # Independently granted rights cannot imply adjacent read/mutation rights.
                    post("admin",owner,id=admin_id,enabled=True,permissions=["quotas.view"])
                    qctx, qp=open_page("developer1","/admin/quotas")
                    live(qp)
                    qp.get_by_label("Account ID",exact=True).fill(contributor_id)
                    qp.get_by_role("button",name="View quota and usage").click()
                    expect(qp.get_by_role("heading",name="Actual usage · UTC")).to_be_visible(timeout=15000)
                    expect(qp.get_by_role("button",name="Advanced: replace overrides")).to_have_count(0)
                    expect(qp.get_by_role("button",name="Replace overrides")).to_have_count(0)
                    assert post_browser(qp,"quota",{"id":contributor_id,"rpm":3,"daily":50,"tokens":25000,"keys":5})==403
                    assert post_browser(qp,"global-history",{})==403
                    qp.goto(ORIGIN+"/admin/requests")
                    expect(qp.get_by_role("heading",name="Access denied")).to_be_visible()
                    qctx.close()
                    post("admin",owner,id=admin_id,enabled=True,permissions=["requests.view_global"])
                    rctx, rp=open_page("developer1","/admin/requests")
                    live(rp)
                    expect(rp.get_by_role("columnheader",name="Measured tokens",exact=True)).to_be_visible(timeout=15000)
                    assert post_browser(rp,"quota-usage",{"id":contributor_id})==403
                    rp.goto(ORIGIN+"/admin/quotas")
                    expect(rp.get_by_role("heading",name="Access denied")).to_be_visible()
                    rctx.close()
                    post("admin",owner,id=admin_id,enabled=True,permissions=["servers.control_shared"])
                    sctx, sp=open_page("developer1","/admin/infrastructure")
                    live(sp)
                    expect(sp.get_by_role("heading",name="Known shared server")).to_be_visible()
                    sp.get_by_label("Server ID",exact=True).fill(sid)
                    assert post_browser(sp,"inventory",{"server":sid})==403
                    assert post_browser(sp,"quota-usage",{"id":contributor_id})==403
                    expect(sp.get_by_role("button",name="Restore shared",exact=True)).to_be_visible()
                    sctx.close()
                    post("admin",owner,id=admin_id,enabled=False,permissions=[])
                    post("admin",owner,id=applicant,enabled=True,permissions=["audit.view"])
                    bothctx, both=open_page("applicationui","/console/servers")
                    expect(both.get_by_role("link",name="Administration")).to_be_visible()
                    both.goto(ORIGIN+"/admin/audit"); live(both)
                    expect(both.get_by_role("heading",name="Audit",exact=True)).to_be_visible()
                    both.goto(ORIGIN+"/admin/platform")
                    expect(both.get_by_role("heading",name="Access denied")).to_be_visible()
                    bothctx.close()
                    post("admin",owner,id=applicant,enabled=False,permissions=[])
                    assert next(r for r in post("accounts",owner) if r["id"]==applicant)["is_contributor"]
                    print("PASS 007 isolated browser quota/read, request/read, shared/control and dual contributor/Admin navigation")
                    owner_ctx.close()
                    print("PASS Task 019 built UI direct denial, all 15 checkbox grants, Owner-only routes, open-session revocation, zero-grant Admin")

                    cctx, cp = open_page("contributor1", "/console/servers")
                    live(cp)
                    exact_machine(cp,".machine-card",sid,"Machine details & inventory")
                    cp.get_by_role("button",name="Enroll machine",exact=True).click()
                    cp.get_by_label("Machine name").fill("UI Test Machine")
                    cp.get_by_role("button",name="Issue enrollment credential").click()
                    expect(cp.get_by_text("Enrollment credential issued.").first).to_be_visible(timeout=15000)
                    expect(cp.locator("code").filter(has_text="ownio_enroll_")).to_be_visible()
                    cp.get_by_role("button",name="Hide permanently").click()
                    expect(cp.locator("code").filter(has_text="ownio_enroll_")).to_have_count(0)
                    records=post("enrollment-status",person)
                    row=next(r for r in records if r["label"]=="UI Test Machine")
                    assert row["expires_at"] and row["state"]=="issued"
                    post("enroll-cancel",person,id=row["id"])
                    cp.goto(ORIGIN+"/console/notifications")
                    notice=cp.get_by_role("button",name="Mark as read").first
                    expect(notice).to_be_visible(timeout=15000)
                    notice.click()
                    expect(cp.get_by_text("Marked as read. This does not resolve an incident.")).to_be_visible()
                    cp.goto(ORIGIN+"/console/playground")
                    expect(cp.get_by_label("Inference route")).to_be_visible()
                    cp.set_viewport_size({"width":390,"height":844})
                    cp.get_by_role("button",name="Switch to Porcelain").click()
                    assert cp.locator("html").get_attribute("data-theme")=="porcelain"
                    cp.get_by_role("button",name="Open navigation").click()
                    expect(cp.get_by_role("dialog")).to_be_visible()
                    expect(cp.get_by_role("link",name="My servers")).to_be_visible()
                    cctx.close()
                    print("PASS Task 019 contributor UI real enrollment and secret dismissal, notification read, explicit route selector, mobile navigation and light theme")

                    dctx, dp=open_page("deletionui", "/console/settings")
                    dp.get_by_role("button",name="Delete account",exact=True).click()
                    dp.get_by_label("Current password",exact=True).fill(password)
                    dp.get_by_label("I intend to delete my account").check()
                    dp.get_by_role("button",name="Confirm deletion").click()
                    dp.wait_for_url("**/login*",timeout=20000)
                    dp.locator("#username").fill("deletionui"); dp.locator("#password").fill(password)
                    dp.get_by_role("button",name="Sign in",exact=True).click()
                    dp.wait_for_url("**/recovery",timeout=20000)
                    expect(dp.get_by_text("Normal account access is disabled.",exact=False)).to_be_visible()
                    assert post_browser(dp,"me",{})==401
                    dp.get_by_role("button",name="Restore account").click()
                    dp.get_by_role("button",name="Confirm",exact=True).click()
                    dp.wait_for_url("**/login*",timeout=15000)
                    assert next(r for r in post("accounts",owner) if r["id"]==deletion_id)["status"]=="active"
                    dctx.close()
                    assert not errors, errors
                    print("PASS Task 019 account deletion, recovery-only login, normal API denial, restore and logout")
                finally:
                    browser.close()
        finally:
            server.should_exit=True
            serving.result(15)
            post("admin",owner,id=admin_id,enabled=False,permissions=[])
