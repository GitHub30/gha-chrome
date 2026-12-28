"""Serve the viewer page, relay DevTools commands to Chrome and stream the screen as AV1.

Usage: DISPLAY=:99 VIEWER_TOKEN=<secret> FFMPEG=<path> python3 server.py
Everything but the password form at / is under /<secret>/. Only the standard library
and an ffmpeg with libaom are used.
"""
import asyncio
import base64
import hashlib
import hmac
import json
import os
import pathlib
import struct
import urllib.parse
import urllib.request

PORT = int(os.environ.get("VIEWER_PORT", "6080"))
CDP_PORT = int(os.environ.get("CDP_PORT", "9222"))
TOKEN = os.environ["VIEWER_TOKEN"]
DISPLAY = os.environ["DISPLAY"]
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
MAX_WIDTH, MAX_HEIGHT, FPS = 1920, 1080, 30
# Frames sent but not yet shown. Keeps a slow connection from building up delay.
MAX_UNSHOWN = 20
PAGE = pathlib.Path(__file__).with_name("index.html").read_bytes()
LOGIN = b"""<!DOCTYPE html><meta charset="utf-8"><title>Remote Chrome</title>
<form onsubmit="location.href = '/' + encodeURIComponent(p.value) + '/'; return false">
<label>Password <input id="p" type="password" autofocus required></label> <button>Open</button></form>"""


def browser_path():
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
        f"http://127.0.0.1:{CDP_PORT}/json/version", timeout=5
    ) as res:
        return urllib.parse.urlsplit(json.load(res)["webSocketDebuggerUrl"]).path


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
    path = await asyncio.to_thread(browser_path)
    chrome_reader, chrome_writer = await asyncio.open_connection("127.0.0.1", CDP_PORT)
    # Chrome rejects foreign Host and Origin headers, so only pass on the handshake.
    keep = [h for h in headers if h.lower().startswith(("upgrade:", "connection:", "sec-websocket-"))]
    head = [f"GET {path} HTTP/1.1", f"Host: 127.0.0.1:{CDP_PORT}", *keep]
    chrome_writer.write(("\r\n".join(head) + "\r\n\r\n").encode())
    await asyncio.gather(pipe(reader, chrome_writer), pipe(chrome_reader, writer))


class Mouse:
    """Moves the X pointer with the XTEST extension.

    Unlike DevTools input, this also reaches Chrome's own menus such as <select> lists.
    """

    MOTION, KEY_PRESS, KEY_RELEASE, PRESS, RELEASE = 6, 2, 3, 4, 5
    # DevTools modifier bit -> X keycode of Alt, Control and Shift.
    MODIFIERS = {1: 64, 2: 37, 8: 50}

    async def connect(self):
        number = DISPLAY.split(":")[1].split(".")[0]
        reader, self.writer = await asyncio.open_unix_connection(f"/tmp/.X11-unix/X{number}")
        self.writer.write(struct.pack("<BxHHHHxx", ord("l"), 11, 0, 0, 0))
        status, _, _, _, length = struct.unpack("<BBHHH", await reader.readexactly(8))
        await reader.readexactly(length * 4)
        if status != 1:
            raise OSError("X server refused the connection")
        name = b"XTEST"
        self.writer.write(struct.pack("<BxHHxx", 98, 2 + (len(name) + 3) // 4, len(name)) + name.ljust(8, b"\0"))
        self.opcode = (await reader.readexactly(32))[9]
        self.drain = asyncio.create_task(reader.read())

    def fake(self, kind, detail=0, x=0, y=0):
        self.writer.write(struct.pack("<BBHBBxxIIxxxxxxxxhhxxxxxxxx", self.opcode, 2, 9, kind, detail, 0, 0, x, y))

    def handle(self, event, width, height):
        x = max(0, min(width - 1, int(event["x"])))
        y = max(0, min(height - 1, int(event["y"])))
        self.fake(self.MOTION, x=x, y=y)
        if event["type"] == "move":
            return
        button = {0: 1, 1: 2, 2: 3}[event["button"]]
        held = [code for bit, code in self.MODIFIERS.items() if event.get("modifiers", 0) & bit]
        for code in held:
            self.fake(self.KEY_PRESS, code)
        self.fake(self.PRESS if event["type"] == "down" else self.RELEASE, button)
        for code in held:
            self.fake(self.KEY_RELEASE, code)

    def close(self):
        for button in (1, 2, 3):
            self.fake(self.RELEASE, button)
        self.drain.cancel()
        self.writer.close()


def ws_frame(opcode, payload):
    size = len(payload)
    if size < 126:
        head = struct.pack(">BB", 0x80 | opcode, size)
    elif size < 65536:
        head = struct.pack(">BBH", 0x80 | opcode, 126, size)
    else:
        head = struct.pack(">BBQ", 0x80 | opcode, 127, size)
    return head + payload


async def ws_read(reader):
    """Returns (opcode, payload) of one short message, which is all the viewer sends."""
    first, second = await reader.readexactly(2)
    size = second & 127
    if not second & 128 or size > 125:
        raise ValueError("unexpected WebSocket frame")
    mask = await reader.readexactly(4)
    data = await reader.readexactly(size)
    return first & 15, bytes(b ^ mask[i % 4] for i, b in enumerate(data))


def encoder_command(width, height):
    return [
        FFMPEG, "-nostdin", "-loglevel", "error",
        "-f", "x11grab", "-draw_mouse", "0", "-framerate", str(FPS), "-video_size", f"{width}x{height}", "-i", f"{DISPLAY}+0,0",
        # Skip unchanged frames, but let a few through so that the picture sharpens after motion.
        "-vf", "mpdecimate=hi=1:lo=1:frac=0:keep=6,scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
        "-fps_mode", "passthrough", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-c:v", "libaom-av1", "-usage", "realtime", "-lag-in-frames", "0", "-b:v", "0", "-crf", "32", "-g", "99999",
        "-row-mt", "1", "-tiles", "2x2", "-threads", "4",
        "-aom-params", "cpu-used=9:tune-content=screen:enable-palette=1",
        "-flush_packets", "1", "-f", "ivf", "pipe:1",
    ]  # fmt: skip


current_video = None  # Only one viewer can choose the screen size, so the latest one wins.


async def video(headers, query, reader, writer):
    global current_video
    key = next(h.split(":", 1)[1].strip() for h in headers if h.lower().startswith("sec-websocket-key:"))
    size = urllib.parse.parse_qs(query)
    width = max(320, min(MAX_WIDTH, int(size["width"][0]))) & ~1
    height = max(240, min(MAX_HEIGHT, int(size["height"][0]))) & ~1
    accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
    writer.write(
        f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n".encode()
    )
    if current_video:
        current_video.write(ws_frame(8, struct.pack(">H", 4001)))
        current_video.close()
    current_video = writer

    mouse = Mouse()
    await mouse.connect()
    encoder = await asyncio.create_subprocess_exec(*encoder_command(width, height), stdout=asyncio.subprocess.PIPE)
    unshown = asyncio.Semaphore(MAX_UNSHOWN)

    async def send():
        await encoder.stdout.readexactly(32)  # IVF file header
        while True:
            length = struct.unpack("<Iq", await encoder.stdout.readexactly(12))[0]
            frame = await encoder.stdout.readexactly(length)
            await unshown.acquire()
            writer.write(ws_frame(2, frame))
            await writer.drain()

    async def receive():
        while True:
            opcode, data = await ws_read(reader)
            if opcode == 8:
                return
            if opcode == 2:
                unshown.release()
            elif opcode == 1:
                mouse.handle(json.loads(data), width, height)

    tasks = [asyncio.create_task(send()), asyncio.create_task(receive())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if encoder.returncode is None:
            encoder.kill()
        await encoder.wait()
        mouse.close()
        if current_video is writer:
            current_video = None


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
        path, _, query = path.partition("?")
        if not hmac.compare_digest(token.encode(), TOKEN.encode()):
            writer.write(response("404 Not Found"))
        elif path == "ws":
            await relay(headers, reader, writer)
        elif path == "video":
            await video(headers, query, reader, writer)
        elif path == "":
            writer.write(response("200 OK", PAGE))
        else:
            writer.write(response("404 Not Found"))
        await writer.drain()
    except (ValueError, IndexError, KeyError, StopIteration, RuntimeError):
        writer.write(response("404 Not Found"))
    except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
        pass
    finally:
        writer.close()


async def main():
    server = await asyncio.start_server(handle, "127.0.0.1", PORT)
    async with server:
        await server.serve_forever()


asyncio.run(main())
