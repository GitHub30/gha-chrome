"""Serve the viewer page and relay its WebSocket to Chrome's DevTools port.

Usage: VIEWER_TOKEN=<secret> python3 server.py
Everything but the password form at / is under /<secret>/. Only the standard library is used.
"""
import asyncio
import hmac
import json
import os
import pathlib
import urllib.parse
import urllib.request

PORT = int(os.environ.get("VIEWER_PORT", "6080"))
CDP_PORT = int(os.environ.get("CDP_PORT", "9222"))
TOKEN = os.environ["VIEWER_TOKEN"]
PAGE = pathlib.Path(__file__).with_name("index.html").read_bytes()
LOGIN = b"""<!DOCTYPE html><meta charset="utf-8"><title>Remote Chrome</title>
<form onsubmit="location.href = '/' + encodeURIComponent(p.value) + '/'; return false">
<label>Password <input id="p" type="password" autofocus required></label> <button>Open</button></form>"""


def page_target():
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
        f"http://127.0.0.1:{CDP_PORT}/json/list", timeout=5
    ) as res:
        return next(t["id"] for t in json.load(res) if t["type"] == "page")


def response(status, body=b""):
    return (
        f"HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n"
        "Referrer-Policy: no-referrer\r\nConnection: close\r\n\r\n"
    ).encode() + body


async def pipe(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except ConnectionError:
        pass
    finally:
        writer.close()


async def relay(headers, reader, writer):
    target = await asyncio.to_thread(page_target)
    chrome_reader, chrome_writer = await asyncio.open_connection("127.0.0.1", CDP_PORT)
    # Chrome rejects foreign Host and Origin headers, so only pass on the handshake.
    keep = [h for h in headers if h.lower().startswith(("upgrade:", "connection:", "sec-websocket-"))]
    head = [f"GET /devtools/page/{target} HTTP/1.1", f"Host: 127.0.0.1:{CDP_PORT}", *keep]
    chrome_writer.write(("\r\n".join(head) + "\r\n\r\n").encode())
    await asyncio.gather(pipe(reader, chrome_writer), pipe(chrome_reader, writer))


async def handle(reader, writer):
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
        request, *headers = head.decode("latin-1").rstrip().split("\r\n")
        target = request.split(" ")[1]
        if target == "/":
            writer.write(response("200 OK", LOGIN))
            await writer.drain()
            return
        _, token, path = target.split("/", 2)
        token = urllib.parse.unquote(token)
        if not hmac.compare_digest(token.encode(), TOKEN.encode()):
            writer.write(response("404 Not Found"))
        elif path == "ws":
            await relay(headers, reader, writer)
        elif path == "":
            writer.write(response("200 OK", PAGE))
        else:
            writer.write(response("404 Not Found"))
        await writer.drain()
    except (ValueError, IndexError):
        writer.write(response("404 Not Found"))
    except (OSError, StopIteration, RuntimeError, asyncio.TimeoutError, asyncio.IncompleteReadError):
        pass
    finally:
        writer.close()


async def main():
    server = await asyncio.start_server(handle, "127.0.0.1", PORT)
    async with server:
        await server.serve_forever()


asyncio.run(main())
