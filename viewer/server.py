"""Serve the viewer page, stream the screen as AV1 and pass input on to Chrome.

Usage: VIEWER_TOKEN=<secret> FFMPEG=<path> DISPLAY=:99 python3 server.py
Everything but the password form at / is under /<secret>/. Needs the standard library and
an ffmpeg with libaom. With the packages of requirements.txt in $RTC_PACKAGES, video and
input also move from the tunnel to a direct WebRTC connection where the network allows it.
Shows Chrome on an X11 display, or with GNOME=1 instead of DISPLAY a GNOME desktop.
SOUND is the directory with the speaker and the microphone of viewer/audio.sh.
"""
import asyncio
import base64
import contextlib
import fcntl
import hashlib
import hmac
import itertools
import json
import math
import os
import pathlib
import shutil
import struct
import subprocess
import sys
import urllib.parse
import urllib.request

import gnome
import x11

PORT = int(os.environ.get("VIEWER_PORT", "6080"))
CDP_PORT = int(os.environ.get("CDP_PORT", "9222"))
TOKEN = os.environ["VIEWER_TOKEN"]
DISPLAY = os.environ.get("DISPLAY")
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
MIN_WIDTH, MAX_WIDTH, MAX_HEIGHT, FPS = 500, 1920, 2160, 30  # Chrome's narrowest window. Tall enough for phones.
# Frames sent but not yet shown. Keeps a slow connection from building up delay.
MAX_UNSHOWN = 20
RTC_PACKAGES = os.environ.get("RTC_PACKAGES", "")
STUN_SERVERS = ["stun:stun.cloudflare.com:3478", "stun:stun.l.google.com:19302"]
SOUND = os.environ.get("SOUND")
SOUND_NUMBER = 0xFFFFFFFF  # Marks sound among the numbered video frames in the tunnel.
CHUNK = 16 * 1024  # Largest message that every WebRTC implementation accepts.
MAX_TEXT = 1 << 22  # Of what is copied to the viewer.
MAX_PICTURE = 15 << 20  # What fits into an X11 request. Bigger ones are pasted as a file.
GNOME = bool(os.environ.get("GNOME"))
PAGE = pathlib.Path(__file__).with_name("index.html").read_bytes()
if GNOME:
    PAGE = PAGE.replace(b"Remote Chrome", b"Remote GNOME")
LOGIN = b"""<!DOCTYPE html><meta charset="utf-8"><title>Remote Chrome</title>
<form onsubmit="location.href = '/' + encodeURIComponent(p.value) + '/'; return false">
<label>Password <input id="p" type="password" autofocus required></label> <button>Open</button></form>"""


def browser_path():
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
        f"http://127.0.0.1:{CDP_PORT}/json/version", timeout=5
    ) as res:
        return urllib.parse.urlsplit(json.load(res)["webSocketDebuggerUrl"]).path


def response(status, body=b"", kind="text/html"):
    return (
        f"HTTP/1.1 {status}\r\nContent-Type: {kind}; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n"
        "Referrer-Policy: no-referrer\r\nConnection: close\r\n\r\n"
    ).encode() + body


def downloads():
    """The folder's name depends on the language. xdg-user-dir returns the home directory if there is none."""
    home = pathlib.Path.home()
    try:
        path = subprocess.run(["xdg-user-dir", "DOWNLOAD"], stdout=subprocess.PIPE, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        path = ""
    path = pathlib.Path(path) if path and pathlib.Path(path) != home else home / "Downloads"
    path.mkdir(parents=True, exist_ok=True)
    return path


def uploaded(name):
    if not name or name in (".", "..") or "/" in name or "\0" in name:
        raise ValueError("bad file name")
    return downloads() / name


async def upload(headers, query, reader):
    """Saves a part of a file, as Cloudflare limits the size of a request. Returns the file's name."""
    query = urllib.parse.parse_qs(query)
    name, offset = query["name"][0], int(query["offset"][0])
    left = int(next(h.split(":", 1)[1] for h in headers if h.lower().startswith("content-length:")))
    if offset:
        path = await asyncio.to_thread(uploaded, name)
        file = path.open("r+b")
        file.seek(offset)
    else:
        stem, suffix = os.path.splitext(name.replace("/", "_"))
        stem, suffix = stem.encode()[:200].decode(errors="ignore"), suffix.encode()[:40].decode(errors="ignore")
        for number in itertools.count(1):  # Keeps files that are there already.
            path = await asyncio.to_thread(uploaded, f"{stem} ({number}){suffix}" if number > 1 else stem + suffix)
            with contextlib.suppress(FileExistsError):
                file = path.open("xb")
                break
    with file:
        while left:
            data = await reader.read(min(left, 1 << 20))
            if not data:
                raise asyncio.IncompleteReadError(b"", left)
            file.write(data)
            left -= len(data)
    return path.name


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


async def ws_read(reader, limit=1 << 24):
    """Returns (opcode, payload) of one message."""
    kind, message = 0, b""
    while True:
        first, second = await reader.readexactly(2)
        size = second & 127
        if size > 125:
            size = int.from_bytes(await reader.readexactly(2 if size == 126 else 8), "big")
        if size + len(message) > limit:
            raise ValueError("WebSocket message is too big")
        mask = await reader.readexactly(4) if second & 128 else None
        data = await reader.readexactly(size)
        if mask:
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        opcode = first & 15
        if opcode > 8:  # Pings and pongs may come between the parts of a message.
            continue
        if opcode == 8:
            return opcode, data
        # Browsers split long messages. Only the first part tells the kind.
        kind, message = opcode or kind, message + data
        if first & 128:
            return kind, message


# Finds out where the page is in the window, and whether keys go to a text field.
PROBE = """(() => {
  if (document.visibilityState !== 'visible') return null;
  let e = document.activeElement;
  for (let inner; inner = e?.shadowRoot?.activeElement ?? e?.contentDocument?.activeElement;) e = inner;
  return {
    top: outerHeight - innerHeight * devicePixelRatio / SCALE, focused: document.hasFocus(),
    editable: !!e && (e.isContentEditable || e.tagName === 'TEXTAREA' || e.tagName === 'IFRAME' ||
      e.tagName === 'INPUT' && !/^(button|checkbox|color|file|image|radio|range|reset|submit)$/.test(e.type)),
  };
})()"""


class Browser:
    """DevTools connection to Chrome: keeps its windows as big as the video and scrolls smoothly."""

    def __init__(self):
        self.width, self.height, self.scale = MAX_WIDTH, MAX_HEIGHT, 1
        self.writer, self.pages, self.replies, self.ids = None, {}, {}, itertools.count(1)
        self.windows, self.on_windows = {}, lambda: None  # Target -> window

    def ready(self):
        return bool(self.pages)

    async def run(self):
        while True:  # Closing the last tab quits Chrome, which is then started again.
            try:
                await self.session()
            except (OSError, ValueError, asyncio.IncompleteReadError):
                pass
            self.writer = None
            self.pages.clear()
            self.windows.clear()
            self.on_windows()
            for reply in self.replies.values():
                reply.cancel()
            self.replies.clear()
            await asyncio.sleep(0.3)

    async def session(self):
        path = await asyncio.to_thread(browser_path)
        reader, writer = await asyncio.open_connection("127.0.0.1", CDP_PORT)
        key = base64.b64encode(os.urandom(16)).decode()
        writer.write(
            f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{CDP_PORT}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {key}\r\n\r\n".encode()
        )
        await reader.readuntil(b"\r\n\r\n")
        self.writer = writer
        self.send("Target.setDiscoverTargets", {"discover": True})
        try:
            while True:
                opcode, data = await ws_read(reader)
                if opcode == 8:
                    return
                if opcode == 1:
                    self.receive(json.loads(data))
        finally:
            writer.close()

    def receive(self, message):
        params = message.get("params", {})
        if reply := self.replies.pop(message.get("id"), None):
            if not reply.done():
                reply.set_result(message.get("result", {}))
        elif message.get("method") == "Target.targetCreated" and params["targetInfo"]["type"] == "page":
            background(self.add(params["targetInfo"]["targetId"]))
        elif message.get("method") == "Target.targetDestroyed":
            self.pages.pop(params["targetId"], None)
            self.windows.pop(params["targetId"], None)
            self.on_windows()

    def send(self, method, params, session=None):
        if not self.writer:
            return None
        message = {"id": next(self.ids), "method": method, "params": params}
        if session:
            message["sessionId"] = session
        self.writer.write(ws_frame(1, json.dumps(message).encode(), masked=True))
        return message["id"]

    async def call(self, method, params, session=None):
        number = self.send(method, params, session)
        if number is None:
            return {}
        reply = self.replies[number] = asyncio.get_running_loop().create_future()
        try:
            return await asyncio.wait_for(reply, 1)  # A page may hang or show a dialog.
        except (asyncio.TimeoutError, asyncio.CancelledError):
            if not reply.cancelled():
                raise
            return {}
        finally:
            self.replies.pop(number, None)

    async def add(self, target):
        self.pages[target] = (await self.call("Target.attachToTarget", {"targetId": target, "flatten": True})).get("sessionId")
        await self.fit(target)

    async def fit(self, target):
        # Sizes count in scaled pixels, so wait until Chrome has noticed a change of the scale.
        for _ in range(20):
            reply = await self.call("Runtime.evaluate", {"expression": "screen.width"}, self.pages.get(target))
            if abs(reply.get("result", {}).get("value", 0) - MAX_WIDTH / self.scale) < 2:
                break
            await asyncio.sleep(0.05)
        window = await self.call("Browser.getWindowForTarget", {"targetId": target})
        if "windowId" in window and target in self.pages:
            self.windows[target] = window["windowId"]
            self.on_windows()
            size = {"left": 0, "top": 0, "width": math.ceil(self.width / self.scale), "height": math.ceil(self.height / self.scale)}
            await self.call("Browser.setWindowBounds", {"windowId": window["windowId"], "bounds": size})

    async def resize(self, width, height, scale):
        self.width, self.height, self.scale = width, height, scale
        await asyncio.gather(*(self.fit(target) for target in list(self.pages)))

    async def editable(self):
        """Tells whether what has the focus takes text. Outside of the page that is the address bar."""
        page = await self.probe()
        return not page or not page["focused"] or page["editable"]

    async def probe(self):
        """Describes the page in front."""
        sessions = [session for session in self.pages.values() if session]
        expression = {"expression": PROBE.replace("SCALE", str(self.scale)), "returnByValue": True}
        replies = await asyncio.gather(*(self.call("Runtime.evaluate", expression, session) for session in sessions))
        found = [
            {**value, "session": session}
            for session, reply in zip(sessions, replies)
            if (value := reply.get("result", {}).get("value"))
        ]
        # Several windows can be visible at once.
        return max(found, key=lambda page: page["focused"], default=None)


class Input:
    """Carries out what the viewer sends, one after the other."""

    def __init__(self, display, browser, answer):
        self.display, self.browser, self.answer = display, browser, answer
        self.queue, self.page, self.last_wheel, self.notches = asyncio.Queue(), None, 0, [0, 0]

    async def run(self):
        while True:
            event = await self.queue.get()
            try:
                await getattr(self, "on_" + event["type"])(event)
            except (KeyError, TypeError, ValueError, AttributeError, asyncio.TimeoutError, RuntimeError) as error:
                print("Input:", repr(error), file=sys.stderr, flush=True)

    def move(self, event):
        x = max(0, min(self.browser.width - 1, int(event["x"])))
        y = max(0, min(self.browser.height - 1, int(event["y"])))
        self.display.move(x, y)
        return x, y

    async def on_move(self, event):
        self.move(event)

    async def on_down(self, event):
        self.move(event)
        self.display.button(int(event["button"]) + 1, True)

    async def on_up(self, event):
        self.move(event)
        self.display.button(int(event["button"]) + 1, False)

    async def on_wheel(self, event):
        x, y = self.move(event)
        if GNOME:
            self.display.scroll(float(event["dx"]), float(event["dy"]))
            return
        now = asyncio.get_running_loop().time()
        if now - self.last_wheel > 0.3:
            self.page = await self.browser.probe()
            self.notches = [0, 0]
        self.last_wheel = now
        delta, scale = [float(event["dx"]), float(event["dy"])], self.browser.scale
        if self.page and self.page["focused"] and y / scale >= self.page["top"]:
            position = {"x": x / scale, "y": y / scale - self.page["top"]}
            self.browser.send(
                "Input.dispatchMouseEvent", {"type": "mouseWheel", **position, "deltaX": delta[0], "deltaY": delta[1]}, self.page["session"]
            )
            return
        # Chrome's own menus and lists only know the notches of a mouse wheel.
        for axis, (back, forward) in enumerate([(6, 7), (4, 5)]):
            self.notches[axis] += delta[axis] / 53
            while abs(self.notches[axis]) >= 1:
                step = 1 if self.notches[axis] > 0 else -1
                self.notches[axis] -= step
                self.display.button(forward if step > 0 else back, True)
                self.display.button(forward if step > 0 else back, False)

    async def on_key(self, event):
        await self.display.key(event["key"], bool(event["down"]))

    async def on_text(self, event):
        await self.display.type(event["text"])

    async def on_paste(self, event):
        await self.display.paste(event["text"])

    async def on_paste_own(self, event):
        await self.display.paste_own(event["text"])

    async def on_paste_files(self, event):
        paths = [await asyncio.to_thread(uploaded, name) for name in event["names"]]
        if event["picture"] and paths[0].stat().st_size <= MAX_PICTURE:
            await self.display.paste_data("image/png", paths[0].read_bytes())
        else:
            await self.display.paste_data("text/uri-list", "".join(f"{path.as_uri()}\r\n" for path in paths).encode())

    async def on_drop(self, event):
        paths = [str(await asyncio.to_thread(uploaded, name)) for name in event["names"]]
        x, y = self.move(event)
        if GNOME:
            await self.display.drop(paths, x, y)
            return
        page, scale = await self.browser.probe(), self.browser.scale
        if not page or y / scale < page["top"]:
            return  # Chrome's own bars. The files are in the downloads.
        drag = {"x": x / scale, "y": y / scale - page["top"], "data": {"items": [], "files": paths, "dragOperationsMask": 1}}
        await self.browser.call("Runtime.evaluate", {"expression": WATCH_DRAG}, page["session"])
        for kind in ("dragEnter", "dragOver", "dragOver"):
            await self.browser.call("Input.dispatchDragEvent", {"type": kind, **drag}, page["session"])
            await asyncio.sleep(0.05)
        accepted = (await self.browser.call("Runtime.evaluate", {"expression": ACCEPTS_DRAG}, page["session"])).get("result", {}).get("value")
        await self.browser.call("Input.dispatchDragEvent", {"type": "drop" if accepted else "dragCancel", **drag}, page["session"])

    async def on_release(self, event):
        self.display.release()

    async def on_close_window(self, event):
        """Closes the newest window. It covers the others, and pop-up windows have no close button."""
        windows = self.browser.windows
        if len(set(windows.values())) > 1:
            for target in [target for target, window in windows.items() if window == max(windows.values())]:
                self.browser.send("Target.closeTarget", {"targetId": target})

    async def on_probe(self, event):
        self.answer({"editable": await self.browser.editable()})


def load_aiortc():
    """The packages may still be downloading when the first viewer connects."""
    if not RTC_PACKAGES or not os.path.isdir(RTC_PACKAGES):
        return None
    if RTC_PACKAGES not in sys.path:
        sys.path.insert(0, RTC_PACKAGES)
    import aiortc

    return aiortc


async def ogg_packets(reader):
    """Returns the packets of an Ogg stream that has one packet per page."""
    while True:
        head = await reader.readexactly(27)
        yield await reader.readexactly(sum(await reader.readexactly(head[26])))


class Sound:
    """Passes sound on between the viewer and the pipes that PipeWire's speaker and microphone are."""

    def __init__(self):
        self.send, self.microphone = lambda packet: None, None

    async def run(self):
        while SOUND:
            try:
                await self.play()
            except (OSError, asyncio.IncompleteReadError):  # Not everything is installed yet.
                pass
            await asyncio.sleep(0.5)

    async def play(self):
        speaker = os.open(f"{SOUND}/speaker", os.O_RDONLY | os.O_NONBLOCK)
        try:
            with contextlib.suppress(BlockingIOError):  # Skip what was played before.
                while os.read(speaker, 1 << 16):
                    pass
            os.set_blocking(speaker, True)
            encoder = await asyncio.create_subprocess_exec(
                FFMPEG, "-nostdin", "-loglevel", "error", "-probesize", "32", "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", "pipe:0",
                "-c:a", "libopus", "-b:a", "96k", "-application", "lowdelay", "-frame_duration", "20",
                "-page_duration", "20000", "-flush_packets", "1", "-f", "ogg", "pipe:1",
                stdin=speaker, stdout=asyncio.subprocess.PIPE,
            )  # fmt: skip
        finally:
            os.close(speaker)
        async for packet in ogg_packets(encoder.stdout):
            # Silence takes 3 bytes, and the first two packets are headers.
            if len(packet) > 3 and not packet.startswith(b"Opus"):
                self.send(packet)

    def record(self, data):
        """Takes 16-bit samples, 24000 per second."""
        try:
            if self.microphone is None:
                self.microphone = os.open(f"{SOUND}/microphone", os.O_RDWR | os.O_NONBLOCK)
                fcntl.fcntl(self.microphone, fcntl.F_SETPIPE_SZ, 4096)  # At most 85 ms may wait.
            os.write(self.microphone, data)
        except OSError:  # Full, as no program is listening, or not installed yet.
            pass


class Direct:
    """The server's end of the direct connection. The viewer opens the channels."""

    def __init__(self, on_message):
        self.connection = self.frames = self.sound = None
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
            elif channel.label == "sound":
                self.sound = channel
                channel.on("message", sound.record)
            else:
                channel.on("message", lambda data: self.on_message(data, channel.send))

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

    def send_sound(self, packet):
        if not self.sound or self.sound.readyState != "open":
            return False
        if self.sound.bufferedAmount < CHUNK:
            self.sound.send(packet)
        return True

    async def close(self):
        if self.connection:
            await self.connection.close()


def encoder_command(width, height):
    if GNOME:  # Reads what Gnome.capture writes.
        source = ["-f", "rawvideo", "-pixel_format", "nv12", "-use_wallclock_as_timestamps", "1", "-video_size", f"{width}x{height}"]
        source += ["-color_range", "tv", "-colorspace", "bt709", "-i", "pipe:0"]
    else:
        source = ["-f", "x11grab", "-draw_mouse", "0", "-framerate", str(FPS), "-video_size", f"{width}x{height}", "-i", f"{DISPLAY}+0,0"]
    return [
        FFMPEG, "-nostdin", "-loglevel", "error", *source,
        # Skip unchanged frames, but let a few through so that the picture sharpens after motion.
        "-vf", "mpdecimate=hi=1:lo=1:frac=0:keep=6,scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
        "-fps_mode", "passthrough", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-c:v", "libaom-av1", "-usage", "realtime", "-lag-in-frames", "0", "-b:v", "0", "-crf", "32", "-g", "99999",
        "-row-mt", "1", "-tiles", "2x2", "-threads", "4",
        "-aom-params", "cpu-used=9:tune-content=screen:enable-palette=1",
        "-flush_packets", "1", "-f", "ivf", "pipe:1",
    ]  # fmt: skip


background_tasks = set()


# Chrome opens files in a new tab if the page does not want them, so find out before.
WATCH_DRAG = "addEventListener('dragover', e => { window.viewerDrag = [e, e.composedPath()[0]]; }, { capture: true, once: true })"
ACCEPTS_DRAG = """(() => {
  const [event, target] = window.viewerDrag ?? [];
  delete window.viewerDrag;
  // What a frame does with it can't be seen from here.
  return !event || event.defaultPrevented || target.type === 'file' || target.tagName === 'IFRAME';
})()"""


def background(work):
    task = asyncio.create_task(work)
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)


browser = gnome.Gnome() if GNOME else Browser()
sound = Sound()
display = None
copied_picture = b""
current_video = None  # Only one viewer can choose the screen size, so the latest one wins.


async def video(headers, query, reader, writer):
    global current_video, display
    key = next(h.split(":", 1)[1].strip() for h in headers if h.lower().startswith("sec-websocket-key:"))
    size = urllib.parse.parse_qs(query)
    width = max(MIN_WIDTH, min(MAX_WIDTH, int(size["width"][0]))) & ~3  # GStreamer pads the lines of other widths.
    height = max(240, min(MAX_HEIGHT, int(size["height"][0]))) & ~1
    scale = max(1, min(4, width / MIN_WIDTH, float(size["scale"][0])))
    accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
    writer.write(
        f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n".encode()
    )
    if current_video:
        current_video.write(ws_frame(8, struct.pack(">H", 4001)))
        current_video.close()
    current_video = writer
    # The page can be opened while the programs are still being installed.
    while not (browser.ready() and shutil.which(FFMPEG)):
        await asyncio.sleep(0.1)
        if current_video is not writer or reader.at_eof():
            return

    if GNOME:
        display = browser
    elif not display:
        connecting = x11.Display()
        await connecting.connect(DISPLAY)
        display = connecting
    if not GNOME:  # Which has a settings daemon and a window manager for that.
        await display.set_scale(scale)
        await display.set_work_area(width, height)
    await browser.resize(width, height, scale)
    frames = browser.frames if GNOME else None
    encoder = await asyncio.create_subprocess_exec(*encoder_command(width, height), stdin=frames, stdout=asyncio.subprocess.PIPE)
    unshown = asyncio.Semaphore(MAX_UNSHOWN)
    answer = lambda message: writer.write(ws_frame(1, json.dumps(message).encode()))
    viewer_input = Input(display, browser, answer)

    def on_message(data, reply=lambda text: writer.write(ws_frame(1, text.encode()))):
        if isinstance(data, bytes):
            unshown.release() if len(data) == 1 else sound.record(data)
        elif "ping" in (message := json.loads(data)):  # Measures the delay, so it goes back the same way at once.
            reply(json.dumps({"pong": message["ping"]}))
        else:
            viewer_input.queue.put_nowait(message)

    browser.on_windows = lambda: answer({"windows": len(set(browser.windows.values()))})
    browser.on_windows()
    direct = Direct(on_message)

    def on_copy(text, picture):
        global copied_picture
        if text and len(text) <= MAX_TEXT:
            answer({"copied": text})
        elif picture:
            copied_picture = picture
            answer({"copied": None})

    display.on_copy = on_copy

    def send_sound(packet):
        # Late sound is of no use, so leave it out when the tunnel is congested.
        if not direct.send_sound(packet) and writer.transport.get_write_buffer_size() < CHUNK * 8:
            writer.write(ws_frame(2, struct.pack(">I?", SOUND_NUMBER, True) + packet))

    sound.send = send_sound

    async def negotiate(sdp):
        try:
            sdp = await direct.answer(sdp)
        except Exception as error:  # The tunnel keeps working, so this is never fatal.
            print("Direct connection:", repr(error), file=sys.stderr, flush=True)
            sdp = None
        answer({"answer": sdp})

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
    tasks = [asyncio.create_task(keep_alive()), asyncio.create_task(viewer_input.run())]
    try:
        await asyncio.wait(essential, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in essential + tasks:
            task.cancel()
        await asyncio.gather(*essential, *tasks, return_exceptions=True)
        if encoder.returncode is None:
            encoder.kill()
        await encoder.wait()
        if GNOME and current_video is writer:
            await browser.stop()
        display.release()
        if current_video is writer:
            display.on_copy = lambda text, picture: None
        await direct.close()
        if current_video is writer:
            current_video, browser.on_windows, sound.send = None, lambda: None, lambda packet: None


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
        elif path == "video":
            await video(headers, query, reader, writer)
        elif path == "upload" and request.startswith("POST "):
            name = await upload(headers, query, reader)
            writer.write(response("200 OK", json.dumps({"name": name}).encode(), "application/json"))
        elif path == "copied.png":
            writer.write(response("200 OK", copied_picture, "image/png"))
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
    background(browser.run())
    background(sound.run())
    server = await asyncio.start_server(handle, "127.0.0.1", PORT)
    async with server:
        await server.serve_forever()


asyncio.run(main())
