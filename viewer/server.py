"""Serve the viewer page, relay DevTools commands to Chrome and stream the screen as AV1.

Usage: DISPLAY=:99 VIEWER_TOKEN=<secret> FFMPEG=<path> python3 server.py
Everything but the password form at / is under /<secret>/. Needs the standard library and
an ffmpeg with libaom. With the packages of requirements.txt in $RTC_PACKAGES, video and
input also move from the tunnel to a direct WebRTC connection where the network allows it.
"""
import asyncio
import base64
import hashlib
import hmac
import itertools
import json
import os
import pathlib
import struct
import sys
import urllib.parse
import urllib.request

PORT = int(os.environ.get("VIEWER_PORT", "6080"))
CDP_PORT = int(os.environ.get("CDP_PORT", "9222"))
TOKEN = os.environ["VIEWER_TOKEN"]
DISPLAY = os.environ["DISPLAY"]
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
MAX_WIDTH, MAX_HEIGHT, FPS = 1920, 2160, 30  # Tall enough for phones.
# Frames sent but not yet shown. Keeps a slow connection from building up delay.
MAX_UNSHOWN = 20
RTC_PACKAGES = os.environ.get("RTC_PACKAGES", "")
STUN_SERVERS = ["stun:stun.cloudflare.com:3478", "stun:stun.l.google.com:19302"]
CHUNK = 16 * 1024  # Largest message that every WebRTC implementation accepts.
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


def ws_frame(opcode, payload, masked=False):
    size, mask = len(payload), 0x80 if masked else 0
    if size < 126:
        head = struct.pack(">BB", 0x80 | opcode, mask | size)
    elif size < 65536:
        head = struct.pack(">BBH", 0x80 | opcode, mask | 126, size)
    else:
        head = struct.pack(">BBQ", 0x80 | opcode, mask | 127, size)
    # Clients have to send a mask. An all-zero one leaves the payload as it is.
    return head + (bytes(4) if masked else b"") + payload


async def ws_read(reader, limit=1 << 20):
    """Returns (opcode, payload) of one unfragmented message."""
    first, second = await reader.readexactly(2)
    size = second & 127
    if size > 125:
        size = int.from_bytes(await reader.readexactly(2 if size == 126 else 8), "big")
    if not first & 128 or size > limit:
        raise ValueError("unexpected WebSocket frame")
    mask = await reader.readexactly(4) if second & 128 else None
    data = await reader.readexactly(size)
    return first & 15, bytes(b ^ mask[i % 4] for i, b in enumerate(data)) if mask else data


class PageInput:
    """Forwards key and wheel events that arrived over the direct connection to Chrome."""

    async def connect(self):
        path = await asyncio.to_thread(browser_path)
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", CDP_PORT)
        key = base64.b64encode(os.urandom(16)).decode()
        self.writer.write(
            f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{CDP_PORT}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {key}\r\n\r\n".encode()
        )
        await self.reader.readuntil(b"\r\n\r\n")
        self.ids, self.sessions, self.replies, self.queue = itertools.count(1), {}, {}, asyncio.Queue()
        self.tasks = [asyncio.create_task(self.read()), asyncio.create_task(self.work())]

    def send(self, method, params, session=None):
        message = {"id": next(self.ids), "method": method, "params": params}
        if session:
            message["sessionId"] = session
        self.writer.write(ws_frame(1, json.dumps(message).encode(), masked=True))
        return message["id"]

    async def read(self):
        while True:
            opcode, data = await ws_read(self.reader)
            if opcode == 1:
                message = json.loads(data)
                if reply := self.replies.pop(message.get("id"), None):
                    reply.set_result(message.get("result", {}))

    async def work(self):
        while True:
            event = await self.queue.get()
            target = event["target"]
            if target not in self.sessions:
                reply = asyncio.get_running_loop().create_future()
                self.replies[self.send("Target.attachToTarget", {"targetId": target, "flatten": True})] = reply
                self.sessions[target] = (await reply).get("sessionId")
            if self.sessions[target]:
                self.send(event["method"], event["params"], self.sessions[target])

    def handle(self, event):
        if event["method"].startswith("Input."):
            self.queue.put_nowait(event)

    def close(self):
        for task in self.tasks:
            task.cancel()
        self.writer.close()


def load_aiortc():
    """The packages may still be downloading when the first viewer connects."""
    if not RTC_PACKAGES or not os.path.isdir(RTC_PACKAGES):
        return None
    if RTC_PACKAGES not in sys.path:
        sys.path.insert(0, RTC_PACKAGES)
    import aiortc

    return aiortc


class Direct:
    """The server's end of the direct connection. The viewer opens one channel per direction."""

    def __init__(self, on_message):
        self.connection = self.frames = None
        self.on_message = on_message

    async def answer(self, sdp):
        rtc = await asyncio.to_thread(load_aiortc)
        if not rtc:
            return None
        await self.close()  # The viewer gave up on an earlier attempt.
        self.connection = rtc.RTCPeerConnection(rtc.RTCConfiguration([rtc.RTCIceServer(url) for url in STUN_SERVERS]))

        @self.connection.on("datachannel")
        def opened(channel):
            if channel.label == "video":
                self.frames = channel
            else:
                channel.on("message", self.on_message)

        await self.connection.setRemoteDescription(rtc.RTCSessionDescription(sdp, "offer"))
        await self.connection.setLocalDescription(await self.connection.createAnswer())
        return self.connection.localDescription.sdp

    def send(self, number, frame):
        """Returns whether the frame went out. Falls back to the tunnel otherwise."""
        if not self.frames or self.frames.readyState != "open":
            return False
        for start in range(0, len(frame), CHUNK):
            last = start + CHUNK >= len(frame)
            self.frames.send(struct.pack(">I?", number, last) + frame[start : start + CHUNK])
        return True

    async def close(self):
        if self.connection:
            await self.connection.close()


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
    page_input = PageInput()
    await page_input.connect()

    def on_message(data):
        if isinstance(data, bytes):
            unshown.release()
            return
        event = json.loads(data)
        if "method" in event:
            page_input.handle(event)
        else:
            mouse.handle(event, width, height)

    direct = Direct(on_message)

    async def negotiate(sdp):
        try:
            answer = await direct.answer(sdp)
        except Exception as error:  # The tunnel keeps working, so this is never fatal.
            print("Direct connection:", repr(error), file=sys.stderr, flush=True)
            answer = None
        writer.write(ws_frame(1, json.dumps({"answer": answer}).encode()))

    async def send():
        await encoder.stdout.readexactly(32)  # IVF file header
        for number in itertools.count():
            length = struct.unpack("<Iq", await encoder.stdout.readexactly(12))[0]
            frame = await encoder.stdout.readexactly(length)
            await unshown.acquire()
            if not direct.send(number, frame):
                writer.write(ws_frame(2, struct.pack(">I?", number, True) + frame))
                await writer.drain()

    async def receive():
        while True:
            opcode, data = await ws_read(reader)
            if opcode == 8:
                return
            if opcode == 2:
                on_message(data)
            elif opcode == 1:
                text = data.decode()
                if text.startswith('{"offer"'):
                    tasks.append(asyncio.create_task(negotiate(json.loads(text)["offer"])))
                else:
                    on_message(text)

    async def keep_alive():
        # Cloudflare closes connections that are silent for 100 seconds.
        while True:
            await asyncio.sleep(30)
            writer.write(ws_frame(9, b""))

    essential = [asyncio.create_task(send()), asyncio.create_task(receive())]
    tasks = [asyncio.create_task(keep_alive())]
    try:
        await asyncio.wait(essential, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in essential + tasks:
            task.cancel()
        await asyncio.gather(*essential, *tasks, return_exceptions=True)
        if encoder.returncode is None:
            encoder.kill()
        await encoder.wait()
        mouse.close()
        page_input.close()
        await direct.close()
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
