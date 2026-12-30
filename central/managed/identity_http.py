"""V3 account routes mounted on the existing Central gateway."""
import asyncio
from collections import deque
from datetime import UTC, datetime
from time import monotonic
from uuid import uuid4

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response

from gateway.keys import Fault
from gateway.schemas import strict_json
from gateway.main import failure
from . import identity
from .api import COOKIE, NO_STORE, OPS, validate, credentials
from .service import check
from .control import worker
from connector.management import Denied

EXTRA = {'delete':'current','delete-authenticated':'username password','recovery-status':'','recover':'','quota-target':'id','quota-usage':'id','my-application':'','global-history':'?cursor','notification-read':'id','notification-page':'?cursor','audit':'?before_id','quota':'id rpm daily tokens keys','contribution':'id approve ?decision'}
ALLOWED = identity.NORMAL | {'catalog','register','login','logout','delete-authenticated','recovery-status','recover'}
PUBLIC = {'register','login','delete-authenticated'}
HASHED = {'register','login','password','reset','delete','delete-authenticated'}


def payload(op,data):
    if op not in EXTRA:
        return validate(op,data)
    # Existing validate is deliberately unchanged for legacy clients.
    fields=EXTRA[op].split()
    check(isinstance(data,dict) and set(data)<={x.lstrip('?') for x in fields} and all(x.startswith('?') or x in data for x in fields),400,'invalid_request')
    if op=='contribution':
        decision=data.get('decision')
        result=validate('contribution',{k:v for k,v in data.items() if k!='decision'})
        if 'decision' in data:
            check(decision in ('approve','reject','revoke'),400,'invalid_request'); result['decision']=decision
        return result
    if op in ('quota-target','quota-usage','notification-read'): return validate('request',data)
    if op in ('global-history','notification-page'):
        if 'cursor' not in data: return {}
        from .reports import timestamp
        check(type(data['cursor']) is str and len(data['cursor'])<=128,400,'invalid_cursor')
        stamp, ref = data['cursor'].split('|')
        from uuid import UUID
        return {'before_time':timestamp(stamp),'before_id':UUID(ref)}
    if op=='quota':
        check(isinstance(data['id'],str),400,'invalid_request')
        present={k:v for k,v in data.items() if v is not None}
        result=validate('quota',present)
        return {**data,**result}
    for k,v in data.items():
        if k=='before_id': check(type(v) is int and 1<=v<=2**63-1,400,'invalid_request')
        else: check(isinstance(v,str) and len(v)<=128 and v.isprintable(),400,'invalid_request')
    return data


def install_identity_routes(app, control):
    from . import policy, distributed, live
    streams = live.Streams()
    from central.public_access import Tickets
    tickets = Tickets()
    from .routing import selector
    fleet=getattr(control,"fleet",None)
    store=control.store
    def catalog_snapshot():
        # No observed model/registry state is available before reconciliation.
        return {'state':'unavailable','as_of':datetime.now(UTC),
            'models':[],'settings':{'stream':True,'temperature':[0,2],'max_tokens':[1,1024],
            'context':4096,'max_messages':20,'message_bytes':4096,'total_bytes':8192,
            'roles':['system','user','assistant']}}
    @app.get('/public/catalog')
    async def public_catalog():
        if not control.online:
            return failure(Fault(503,'database_unavailable'),uuid4().hex)
        try:
            result=catalog_snapshot()
            if fleet:
                result.update(await fleet.discovery())
            return JSONResponse(jsonable_encoder(result),headers=NO_STORE)
        except Exception:
            return failure(Fault(503,'database_unavailable'),uuid4().hex)

    attempts={name:deque() for name in HASHED}
    hashes=asyncio.Semaphore(2)

    async def handle(op,req,browser):
        try:
            # Reuse exact existing Host/Origin/cookie contract. Extended protected
            # operations use its 'me' credential validation, not its route list.
            token=credentials(req,browser,'login' if op in PUBLIC else 'me')
            managed=fleet and (op in policy.OPS or op in distributed.OPS or op in ("events", "operation-submit", "operation-reconcile", "emergency-submit", "emergency-status", "incident-resolve") or op in ("usage","request","requests","export","analytics"))
            if fleet and op=='playground':
                from gateway.main import ChatResponse
                from .service import digest
                check(control.online,503,'database_unavailable')
                check(req.headers.get('content-type','').split(';')[0]=='application/json',400,'invalid_request')
                return ChatResponse(playground=digest(token))
            if op == "playground-ticket":
                check(fleet and req.scope.get("ownio_public_browser"), 403, "forbidden")
                check(control.online,503,'database_unavailable')
                check(req.headers.get('content-type','').split(';')[0]=='application/json',400,'invalid_request')
                body = bytearray()
                async with asyncio.timeout(10):
                    async for piece in req.stream():
                        check(len(body)+len(piece)<=256,413,'body_too_large')
                        body.extend(piece)
                data = strict_json(body)
                check(isinstance(data, dict) and set(data) == {"sha256"}, 400, "invalid_request")
                from .service import digest
                verifier = digest(token)
                await worker(identity.whoami, store, verifier)
                return JSONResponse({"ticket": tickets.issue(verifier, data["sha256"], selector(req.headers))},
                                    headers=NO_STORE)
            check(managed or op in ALLOWED or op in OPS,404,'unsupported_route')
            check(managed or op in ALLOWED,503,'integration_pending')
            check(control.online,503,'database_unavailable')
            check(req.headers.get('content-type','').split(';')[0]=='application/json',400,'invalid_request')
            body=bytearray()
            async with asyncio.timeout(10):
                async for piece in req.stream():
                    check(len(body)+len(piece)<=8192,413,'body_too_large'); body.extend(piece)
            data=strict_json(body)
            if managed:
                if op in ("distributed-snapshot", "events"):
                    check(data == {}, 400, "invalid_request")
                    if op == "events":
                        return await streams.response(fleet, token, req, public=req.scope.get("ownio_public_browser", False))
                    result = await live.projection(fleet, token)
                elif op == "operation-submit":
                    result = await fleet.operations.submit(token, data)
                elif op == "operation-reconcile":
                    result = await fleet.operations.reconcile(token,data)
                elif op == "emergency-submit":
                    result = await fleet.emergency.start(token, data)
                elif op == "incident-resolve":
                    from .crash import manual
                    result = await manual(fleet,token,data)
                elif op == "emergency-status":
                    result = await worker(fleet.emergency.status,token,data)
                elif op in distributed.OPS:
                    result = await worker(distributed.execute,fleet,token,op,data)
                elif op=='usage':
                    check(data=={},400,'invalid_request')
                    result=await worker(policy.capacity,store,token)
                elif op in ('request','requests','export','analytics'):
                    result=await worker(policy.history,store,token,op,validate(op,data,scoped_model=True))
                    if op=='export':
                        body,info=result
                        return Response(body,media_type='text/csv',headers={**NO_STORE,
                            'Content-Disposition':'attachment; filename="ownio-requests.csv"',
                            'X-Ownio-As-Of':info['as_of'].isoformat(),'X-Ownio-Start':info['start'].isoformat(),
                            'X-Ownio-End':info['end_exclusive'].isoformat(),'X-Ownio-Partial':str(info['partial']).lower()})
                else:
                    result=await worker(policy.operation,fleet,token,op,data)
                return JSONResponse(jsonable_encoder(result),headers=NO_STORE)
            data=payload(op,data)
            if fleet and op=='catalog':
                actor=await worker(identity.action,store,token,'me',{})
                result=catalog_snapshot()
                result.update(await fleet.discovery(actor,selector(req.headers)))
                return JSONResponse(jsonable_encoder(result),headers=NO_STORE)
            if op in HASHED:
                bucket=attempts[op]
                while bucket and monotonic()-bucket[0]>=60: bucket.popleft()
                check(len(bucket)<(30 if op=='login' else 10),429,'auth_rate'); bucket.append(monotonic())
            def dispatch():
                if op=='register': return identity.register(store,data)
                if op=='login': return identity.login(store,data,browser=browser)
                if op=='delete-authenticated': return identity.delete_authenticated(store,data)
                if op=='catalog':
                    identity.action(store,token,'me',{})
                    return catalog_snapshot()
                return identity.action(store,token,op,data)
            if op in HASHED:
                async with hashes: result=await worker(dispatch)
            else: result=await worker(dispatch)
            if browser and op=='login':
                secret=result.pop('session')
                response=JSONResponse(jsonable_encoder(result),headers=NO_STORE)
                response.set_cookie(COOKIE,secret,max_age=result['expires_in'],path='/account/browser',httponly=True,secure=req.url.scheme=='https',samesite='strict')
                return response
            response=JSONResponse(jsonable_encoder(result),headers=NO_STORE)
            if browser and op in ('logout','delete','delete-authenticated','recover'):
                response.delete_cookie(COOKIE,path='/account/browser',httponly=True,secure=req.url.scheme=='https',samesite='strict')
            return response
        except Fault as e: return failure(e,uuid4().hex)
        except (ValueError,TypeError,KeyError,RecursionError,OverflowError,Denied): return failure(Fault(400,'invalid_request'),uuid4().hex)
        except Exception: return failure(Fault(503,'service_unavailable'),uuid4().hex)

    @app.post('/public/playground')
    async def public_playground(req: Request):
        try:
            check(fleet and req.scope.get("ownio_public_play"), 403, "forbidden")
            check(control.online, 503, "database_unavailable")
            check(req.headers.get('content-type','').split(';')[0]=='application/json',400,'invalid_request')
            verifier, expected = tickets.consume(req.headers.get("x-ownio-ticket"), selector(req.headers))
            from gateway.main import ChatResponse
            return ChatResponse(playground=verifier, expected_digest=expected)
        except Fault as e:
            return failure(e, uuid4().hex)

    @app.post('/account/{op}')
    async def account(op:str,req:Request): return await handle(op,req,False)
    @app.post('/account/browser/{op}')
    async def browser(op:str,req:Request): return await handle(op,req,True)
    return app


def create_identity_app(store, root):
    """Disposable test fixture; exactly the same Central gateway/lifespan."""
    from central.hub import Hub
    from gateway.main import create_app
    hub=Hub(root,'127.0.0.1',0,None,account_only=True,max_servers=1)
    hub.control=identity.IdentityControl(store)
    return create_app(root,remote=hub)
