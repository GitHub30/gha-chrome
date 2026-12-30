"""Shows and controls GNOME without a screen, through the interfaces its own remote desktop uses.

Mutter adds a virtual monitor as big as the PipeWire stream that is asked for.
"""
import asyncio
import os
import pathlib
import sys
import threading
import time

from x11 import KEYSYMS, SHIFT, keysym_of

MUTTER = "org.gnome.Mutter."
BUTTONS = {1: 0x110, 2: 0x112, 3: 0x111}  # X11 number -> Linux code
SCROLL_WHEEL = 2
NOTCH, NOTCH_PIXELS = 10, 120  # A notch of a mouse wheel in Wayland's units, and how far Chrome scrolls for it.


class Gnome:
    """Has the interfaces of both server.Browser and x11.Display."""

    def __init__(self):
        self.width, self.height, self.scale, self.applied_scale = 0, 0, 1, 1
        self.windows, self.on_windows = {}, lambda: None  # GNOME's windows have their own close button.
        self.held, self.buttons, self.shift_sent = set(), set(), False
        self.on_copy = lambda text, picture: None
        self.session = self.stream = self.node = self.capture = self.frames = None

    def ready(self):
        return bool(self.session)

    async def run(self):
        """Connects as soon as GNOME is installed and running."""
        while not self.session:
            try:
                await asyncio.to_thread(self.connect)
            except Exception:  # Not even the packages are there at first.
                await asyncio.sleep(0.3)
        threading.Thread(target=self.watch_copies, args=[asyncio.get_running_loop()], daemon=True).start()
        # Programs only learn with the first key that there is a keyboard, and miss that one.
        self.fake(SHIFT, True)
        self.fake(SHIFT, False)
        print("GNOME: connected", file=sys.stderr, flush=True)

    # D-Bus
    def connect(self):
        from gi.repository import Gio, GLib

        self.Gio, self.GLib = Gio, GLib
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        if not self.ask("org.freedesktop.DBus", "/", "org.freedesktop.DBus.NameHasOwner", "(s)", MUTTER + "ScreenCast")[0]:
            raise OSError("GNOME is not running")
        remote, cast = MUTTER + "RemoteDesktop", MUTTER + "ScreenCast"
        session, = self.ask(remote, "/" + remote.replace(".", "/"), remote + ".CreateSession")
        number, = self.ask(remote, session, "org.freedesktop.DBus.Properties.Get", "(ss)", remote + ".Session", "SessionId")
        options = {"remote-desktop-session-id": GLib.Variant("s", number)}
        path, = self.ask(cast, "/" + cast.replace(".", "/"), cast + ".CreateSession", "(a{sv})", options)
        # Without the pointer, the viewer's own is visible.
        options = {"cursor-mode": GLib.Variant("u", 0), "is-platform": GLib.Variant("b", True)}
        self.stream, = self.ask(cast, path, cast + ".Session.RecordVirtual", "(a{sv})", options)
        context, nodes = GLib.MainContext.new(), []
        context.push_thread_default()
        try:
            added = self.bus.signal_subscribe(
                None, cast + ".Stream", "PipeWireStreamAdded", self.stream, None, Gio.DBusSignalFlags.NONE,
                lambda *signal: nodes.append(signal[5].unpack()[0]),
            )  # fmt: skip
            self.ask(remote, session, remote + ".Session.Start")
            timeout = GLib.timeout_source_new_seconds(5)
            timeout.set_callback(lambda *_: nodes.append(None))
            timeout.attach(context)
            while not nodes:
                context.iteration(True)
            timeout.destroy()
            self.bus.signal_unsubscribe(added)
        finally:
            context.pop_thread_default()
        if nodes[0] is None:
            raise OSError("no PipeWire stream")
        self.node, self.session = nodes[0], session

    def ask(self, name, path, method, signature="()", *arguments):
        interface, _, method = method.rpartition(".")
        parameters = arguments[0] if signature is None else self.GLib.Variant(signature, arguments)
        return self.bus.call_sync(name, path, interface, method, parameters, None, self.Gio.DBusCallFlags.NONE, 3000, None).unpack()

    def notify(self, method, signature, *arguments):
        """Sends input without waiting. It stays in order."""
        if self.session:
            name, parameters = MUTTER + "RemoteDesktop", self.GLib.Variant(signature, arguments)
            self.bus.call(name, self.session, name + ".Session", method, parameters, None, self.Gio.DBusCallFlags.NONE, -1, None, None)

    async def text(self, method, signature="()", *arguments):
        """Calls viewer/gnome-extension."""
        return await asyncio.to_thread(self.ask, "org.gnome.Shell", "/viewer/Text", "viewer.Text." + method, signature, *arguments)

    def watch_copies(self, loop):
        while True:
            try:
                reply = self.bus.call_sync(
                    "org.gnome.Shell", "/viewer/Text", "viewer.Text", "WaitForCopy", None, None, self.Gio.DBusCallFlags.NONE, 2**31 - 1, None
                )
            except self.GLib.Error:  # The extension is not there yet.
                time.sleep(1)
                continue
            text, picture = reply.get_child_value(0).get_string(), reply.get_child_value(1).get_data_as_bytes().get_data()
            loop.call_soon_threadsafe(lambda text=text, picture=picture: self.on_copy(text or None, picture))

    # Picture
    async def resize(self, width, height, scale):
        """Starts the capture. Its raw frames can be read from self.frames."""
        self.width, self.height, self.scale = width, height, scale
        await self.stop()
        self.frames, output = os.pipe()
        self.capture = await asyncio.create_subprocess_exec(
            "gst-launch-1.0", "-q", "pipewiresrc", f"path={self.node}", "do-timestamp=true",
            # GNOME only sends changes. Repeated pictures let the video sharpen after motion.
            "keepalive-time=33", "!", f"video/x-raw,width={width},height={height},max-framerate=30/1", "!",
            "videoconvert", "n-threads=2", "!", "video/x-raw,format=NV12,colorimetry=bt709", "!", "fdsink", "sync=false",
            stdout=output,
        )  # fmt: skip
        os.close(output)
        await asyncio.to_thread(self.apply_scale)

    def apply_scale(self):
        config, path = MUTTER + "DisplayConfig", "/org/gnome/Mutter/DisplayConfig"
        for _ in range(50):
            serial, monitors, _, _ = self.ask(config, path, config + ".GetCurrentState")
            for (connector, *_), modes, _ in monitors:
                for mode, width, height, _, _, scales, properties in modes:
                    if properties.get("is-current") and (width, height) == (self.width, self.height):
                        # The fractional ones look blurred and are easier to get wrong.
                        scale = max([s for s in scales if s == int(s) and s <= self.scale + 0.2], default=1.0)
                        monitor = (0, 0, scale, 0, True, [(connector, mode, {})])
                        self.ask(config, path, config + ".ApplyMonitorsConfig", "(uua(iiduba(ssa{sv}))a{sv})", serial, 1, [monitor], {})
                        self.applied_scale = scale
                        return
            time.sleep(0.05)

    async def stop(self):
        if self.capture and self.capture.returncode is None:
            self.capture.terminate()
            await self.capture.wait()
        if self.frames is not None:
            os.close(self.frames)
            self.frames = None

    # Input
    def move(self, x, y):
        self.notify("NotifyPointerMotionAbsolute", "(sdd)", self.stream, x / self.applied_scale, y / self.applied_scale)

    def button(self, number, down):
        self.send_shift(SHIFT in self.held)
        (self.buttons.add if down else self.buttons.discard)(number)
        if number in BUTTONS:
            self.notify("NotifyPointerButton", "(ib)", BUTTONS[number], down)

    def scroll(self, x, y):
        self.notify("NotifyPointerAxis", "(ddu)", x * NOTCH / NOTCH_PIXELS, y * NOTCH / NOTCH_PIXELS, SCROLL_WHEEL)

    def fake(self, symbol, down):
        self.notify("NotifyKeyboardKeysym", "(ub)", symbol, down)

    def send_shift(self, down):
        if down != self.shift_sent:
            self.shift_sent = down
            self.fake(SHIFT, down)

    async def key(self, name, down):
        """Presses or releases a key by its DOM name, whatever the layout of the viewer's keyboard."""
        symbol = KEYSYMS.get(name) or (keysym_of(name) if len(name) == 1 else None)
        if not symbol:
            return
        if len(name) == 1 and not name.isascii():
            if down:
                await self.type(name)
            return
        (self.held.add if down else self.held.discard)(symbol)
        if symbol == SHIFT:
            self.send_shift(down)
            return
        if down:  # GNOME itself adds the Shift that a character needs.
            self.send_shift(SHIFT in self.held and (len(name) > 1 or name == " "))
        self.fake(symbol, down)

    async def type(self, text):
        if text.isascii():
            for char in text:
                name = "Enter" if char == "\n" else char
                await self.key(name, True)
                await self.key(name, False)
            return
        await asyncio.sleep(0.03)  # Let the keys before arrive, they take another way.
        if not (await self.text("Commit", "(s)", text))[0]:
            await self.paste(text)

    async def paste(self, text):
        await self.text("Copy", "(s)", text)
        await self.press_paste()

    async def paste_data(self, kind, data):
        GLib = self.GLib  # Would convert the data byte by byte, which takes seconds for a picture.
        data = GLib.Variant.new_from_bytes(GLib.VariantType("ay"), GLib.Bytes(data), True)
        await self.text("CopyData", None, GLib.Variant.new_tuple(GLib.Variant("s", kind), data))
        await self.press_paste()

    async def paste_own(self, text):
        """Pastes what a program here has copied, with all its formats. The text is for terminals."""
        if text:
            await self.text("CopyPrimary", "(s)", text)
        await self.press_paste()

    async def press_paste(self):
        held = [symbol for symbol in self.held if symbol == KEYSYMS["Control"]]
        for symbol in held:
            self.fake(symbol, False)
        # Unlike Ctrl+V, this also works in terminals.
        self.send_shift(True)
        self.fake(KEYSYMS["Insert"], True)
        self.fake(KEYSYMS["Insert"], False)
        self.send_shift(SHIFT in self.held)
        for symbol in held:
            self.fake(symbol, True)
        await asyncio.sleep(0.15)  # The program fetches the text before it gets the next key.

    async def drop(self, paths, x, y):
        """Drags the files out of the window of viewer/drag.py."""
        helper = await asyncio.create_subprocess_exec(
            "python3", str(pathlib.Path(__file__).with_name("drag.py")), *paths,
            stdout=asyncio.subprocess.PIPE, env={**os.environ, "GDK_BACKEND": "wayland", "GSK_RENDERER": "cairo"},
        )  # fmt: skip
        try:
            await asyncio.wait_for(helper.stdout.readline(), 10)
            start = (await self.text("PlaceDrag", "(ii)", round(x / self.applied_scale), round(y / self.applied_scale)))[0]
            if not start:
                raise RuntimeError("no window to drag from")
            start = [value * self.applied_scale for value in start]
            await asyncio.sleep(0.1)
            self.move(*start)
            await asyncio.sleep(0.1)
            self.button(1, True)
            # A program only takes this for a drag after some distance, and only then tells the others.
            for step in range(1, 11):
                await asyncio.sleep(0.02)
                self.move(start[0] + (x - start[0]) * step / 10, start[1] + (y - start[1]) * step / 10)
            await asyncio.wait_for(helper.stdout.readline(), 3)
            accepted = asyncio.create_task(helper.stdout.readline())
            for step in range(60):  # The program below may be busy. If it does not take them, nothing happens.
                self.move(x + step % 2, y)
                await asyncio.sleep(0.05)
                if accepted.done() and step > 5:
                    break
            accepted.cancel()
            self.button(1, False)
            await asyncio.wait_for(helper.wait(), 5)
        finally:
            self.button(1, False)
            if helper.returncode is None:
                helper.kill()
                await helper.wait()

    async def editable(self):
        """Tells whether what has the focus takes text."""
        return (await self.text("Editable"))[0]

    def release(self):
        for symbol in self.held - {SHIFT}:
            self.fake(symbol, False)
        for number in list(self.buttons):
            self.button(number, False)
        self.held = set()
        self.send_shift(False)
