"""Owner-only negative LAN authentication check using a synthetic token."""
import argparse
import asyncio

from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus, WebSocketException

from central.config import client_tls, endpoint
from central.protocol import WS_OPTIONS


async def check(url, tls, remote=False):
    from .policy import PROTOCOL
    try:
        async with connect(url, ssl=tls, proxy=None, **WS_OPTIONS,
                           subprotocols=[PROTOCOL] if remote else None,
                           additional_headers={"Authorization": "Bearer ownio_srv_" + "a" * 43}):
            raise SystemExit("FAIL: synthetic unauthorized connection was accepted.")
    except InvalidStatus as error:
        if error.response.status_code not in ((403, 503) if remote else (401, 503)):
            raise SystemExit("FAIL: unexpected handshake status.") from None
        print("Unauthorized synthetic enrollment refused.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--ca", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--remote", action="store_true")
    mode.add_argument("--tailnet", action="store_true")
    args = parser.parse_args()
    try:
        with open(args.ca, "rb") as file:
            pem = file.read(16385)
        if len(pem) > 16384:
            raise ValueError
        asyncio.run(check(endpoint(args.endpoint, remote=args.remote, tailnet=args.tailnet), client_tls(pem), args.remote or args.tailnet))
    except (OSError, ValueError, TimeoutError, WebSocketException):
        raise SystemExit("FAIL: cannot verify TLS connection or rejection.") from None


if __name__ == "__main__":
    main()
