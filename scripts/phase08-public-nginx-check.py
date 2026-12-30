"""Run the actual staged nginx template against a synthetic loopback peer."""
import http.client
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
HOST = "fixture.tailnet.ts.net:8443"
WEB = "https://ownio-test.vercel.app"
PROXY = "a" * 64  # synthetic only
records = []


class Peer(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_GET(self):
        self.do_POST()

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        records.append((self.path, dict(self.headers), body))
        if self.path == "/public/playground":
            # Existing upstream CORS is replaced exactly once at the proxy.
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Access-Control-Allow-Origin", WEB)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "18")
            self.end_headers()
            self.wfile.write(b"data: 1\n\n"); self.wfile.flush()
            time.sleep(.7)
            self.wfile.write(b"data: 2\n\n"); self.wfile.flush()
            return
        # Do not artificially emit headers early. Preserve upstream status.
        time.sleep(.15)
        self.send_response(429 if self.path == "/v1/chat/completions" else 200)
        self.send_header("Content-Length", "2")
        self.send_header("Retry-After", "2")
        self.end_headers()
        self.wfile.write(b"{}")


def request(method, path, headers=None, body=None):
    c = http.client.HTTPConnection("127.0.0.1", 8080, timeout=5)
    try:
        c.request(method, path, body, headers={"Host": HOST, **(headers or {})})
        r = c.getresponse()
        return r.status, r.getheaders(), r.read()
    finally:
        c.close()


def main():
    nginx = os.environ.get("OWNIO_TEST_NGINX") or shutil.which("nginx")
    assert nginx, "Isolated nginx executable required"
    with tempfile.TemporaryDirectory(prefix="ownio-nginx-fixture.") as temp:
        base = Path(temp)
        peer = ThreadingHTTPServer(("127.0.0.1", 0), Peer)
        thread = threading.Thread(target=peer.serve_forever, daemon=True)
        thread.start()
        template = (ROOT/"deploy/ownio-public-nginx.conf.example").read_text()
        template = template.replace("__OWNIO_PUBLIC_HOST__",HOST.split(":")[0]).replace(
            "__OWNIO_WEB_ORIGIN__",WEB).replace("__OWNIO_INGRESS_PROXY_SECRET__",PROXY).replace(
            "__PRIVATE_LOG_SINK__",str(base/"error.log")).replace("127.0.0.1:8000",f"127.0.0.1:{peer.server_port}")
        config = base/"nginx.conf"
        config.write_text(f"""daemon off; master_process off;
pid {base}/nginx.pid; error_log {base}/error.log crit;
events {{ worker_connections 128; }}
http {{ client_body_temp_path {base}/body; proxy_temp_path {base}/proxy;
fastcgi_temp_path {base}/fastcgi; uwsgi_temp_path {base}/uwsgi; scgi_temp_path {base}/scgi;
{template}
}}
""")
        args = [nginx,"-p",str(base)+"/","-c",str(config)]
        subprocess.run([*args,"-t"],check=True)
        proc = subprocess.Popen(args,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                assert proc.poll() is None
                try:
                    with socket.create_connection(("127.0.0.1",8080),timeout=.1): break
                except OSError: time.sleep(.05)
            else: raise AssertionError("Local nginx unavailable")
            status,headers,_=request("POST","/v1/chat/completions",
                {"Authorization":"Bearer synthetic","X-Ownio-Proxy":"forged","Forwarded":"forged",
                 "X-Forwarded-Host":"evil.invalid","X-Real-IP":"192.0.2.1","Content-Type":"application/json"},
                b'{"mock":true}')
            assert status==429 and ("Retry-After","2") in headers
            path,h,body=records[-1]
            assert path=="/v1/chat/completions" and body==b'{"mock":true}'
            h={k.lower():v for k,v in h.items()}
            assert h["x-ownio-proxy"]==PROXY and h["x-forwarded-proto"]=="https" and h["host"]==HOST
            assert not {"forwarded","x-forwarded-host","x-real-ip"} & h.keys()
            count=len(records)
            for method,path in [("GET","/health"),("GET","/v1/status"),("GET","/admin"),("POST","/account/me"),
                ("POST","/account/browser/accounts"),("POST","/account/browser/%6de"),("POST","/account/browser/me/"),
                ("POST","/account/browser/me?x=1"),("POST","/account/browser//me"),("POST","/account/browser/a/../me"),
                ("GET","/v1/chat/completions"),("POST","/v1/models"),("GET","/V1/models"),("GET","/connector")]:
                assert request(method,path)[0] in (400,403,404,421), (method,path)
            assert request("GET","/v1/models",{"Host":"evil.invalid"})[0]==421
            assert request("GET","/v1/models",{"Upgrade":"websocket"})[0]==403
            assert len(records)==count
            c=http.client.HTTPConnection("127.0.0.1",8080,timeout=5)
            try:
                c.request("POST","/public/playground",b"{}",{"Host":HOST,"Origin":WEB,
                    "Content-Type":"application/json","X-Ownio-Ticket":"synthetic"})
                r=c.getresponse()
                assert r.status==200
                assert [v for k,v in r.getheaders() if k.lower()=="access-control-allow-origin"]==[WEB]
                start=time.monotonic()
                assert r.readline()==b"data: 1\n"
                assert r.readline()==b"\n"
                assert time.monotonic()-start<.5
                assert r.readline()==b"data: 2\n"
                assert time.monotonic()-start>=.5
            finally: c.close()
            print("PASS actual nginx syntax, public path/method/Host rejection, proof and forwarding sanitization, delayed error status and unbuffered SSE with exact CORS")
        finally:
            proc.terminate()
            proc.wait(timeout=5)
            peer.shutdown()
            peer.server_close()


if __name__ == "__main__":
    main()
