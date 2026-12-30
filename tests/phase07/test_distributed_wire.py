import json
from uuid import uuid4
from dataclasses import asdict
import pytest
from central.management_wire import (ConnectorFrames, CentralFrames, AuthorityRequest, AuthorityReply,
    Deliver, SessionFence, Telemetry, Progress, encode, parse)
from central.protocol import ProtocolError, MAX_FRAME, Resources
from connector.management import Fence, Operation

SID = "a"*32
ID = str(uuid4())

def test_wire_directions_and_bounds():
    f = AuthorityRequest(session=SID,id=ID,correlation="b"*32,action="claim")
    assert parse(encode(f),ConnectorFrames)==f
    with pytest.raises(ProtocolError):
        parse(encode(f),CentralFrames)
    for payload in (
        encode(f).replace('"action":"claim"','"action":"claim","action":"authorize"'),
        encode(f).replace('"action":"claim"','"action":"shell"'),
        encode(f).replace('"action":"claim"','"action":"claim","extra":true'),
        "x"*(MAX_FRAME+1),
    ):
        with pytest.raises(ProtocolError):
            parse(payload,ConnectorFrames)

def test_delivery_binds_wire_session():
    fence=Fence(ID,str(uuid4()),str(uuid4()),SID,1,1)
    op=Operation(str(uuid4()),fence,"runtime.start",10,40,85,confirmed=True)
    delivered=Deliver(session=SID,operation=asdict(op))
    assert parse(encode(delivered),CentralFrames).validated()==op
    with pytest.raises(ProtocolError):
        Deliver(session="c"*32,operation=asdict(op)).validated()

def test_telemetry_strict_and_no_unsupported_sensor():
    f=Telemetry(session=SID,seq=0,resources=Resources(sampled_at=1,age_s=0,os="Linux"))
    r=parse(encode(f),ConnectorFrames)
    assert r.resources.gpu_percent is None and r.runtime=="unknown"
    raw=json.loads(encode(f)); raw["resources"]["cpu_percent"]=120
    with pytest.raises(ProtocolError):
        parse(json.dumps(raw),ConnectorFrames)

def test_transient_progress_is_typed_and_bounded():
    f=Telemetry(session=SID,seq=1,resources=Resources(sampled_at=1,age_s=0,os="Linux"),
        progress=Progress(id=ID,phase="executing",completed_bytes=1,total_bytes=2))
    assert parse(encode(f),ConnectorFrames)==f
    for change in ({"completed_bytes":3},{"phase":"draining"},{"total_bytes":None},{"path":"/private"}):
        raw=json.loads(encode(f)); raw["progress"].update(change)
        with pytest.raises(ProtocolError):
            parse(json.dumps(raw),ConnectorFrames)
