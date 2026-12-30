"""The few X11 requests that the viewer needs: fake input, typing any text, clipboard and display scale."""
import asyncio
import struct

KEYSYMS = {
    "Backspace": 0xFF08, "Tab": 0xFF09, "Enter": 0xFF0D, "Escape": 0xFF1B, "Delete": 0xFFFF, "Insert": 0xFF63,
    "Home": 0xFF50, "ArrowLeft": 0xFF51, "ArrowUp": 0xFF52, "ArrowRight": 0xFF53, "ArrowDown": 0xFF54,
    "PageUp": 0xFF55, "PageDown": 0xFF56, "End": 0xFF57, "Shift": 0xFFE1, "Control": 0xFFE3, "Alt": 0xFFE9,
    "Meta": 0xFFE3,  # Command of a Mac is Control here.
    **{f"F{n}": 0xFFBD + n for n in range(1, 13)},
}
SHIFT = KEYSYMS["Shift"]
MOTION, KEY_PRESS, KEY_RELEASE, BUTTON_PRESS, BUTTON_RELEASE = 6, 2, 3, 4, 5
STRUCTURE_NOTIFY_MASK, PROPERTY_CHANGE_MASK = 0x20000, 0x400000


def pad(data):
    return data + bytes(-len(data) % 4)


def keysym_of(char):
    code = ord(char)
    if char == "\n":
        return KEYSYMS["Enter"]
    return code if 0x20 <= code <= 0x7E or 0xA0 <= code <= 0xFF else 0x1000000 | code


class Display:
    async def connect(self, display):
        number = display.split(":")[1].split(".")[0]
        self.reader, self.writer = await asyncio.open_unix_connection(f"/tmp/.X11-unix/X{number}")
        self.writer.write(struct.pack("<BxHHHHxx", ord("l"), 11, 0, 0, 0))
        status, _, _, _, length = struct.unpack("<BBHHH", await self.reader.readexactly(8))
        setup = await self.reader.readexactly(length * 4)
        if status != 1:
            raise OSError("X server refused the connection")
        self.next_id, = struct.unpack_from("<I", setup, 4)
        vendor, = struct.unpack_from("<H", setup, 16)
        self.first_code, self.last_code = setup[26], setup[27]
        self.root, = struct.unpack_from("<I", setup, 32 + vendor + -vendor % 4 + setup[21] * 8)
        self.sequence, self.replies, self.atoms = 0, {}, {}
        self.on_copy, self.copying = lambda text, picture: None, None
        self.notified, self.changes, self.fixes_event = asyncio.Queue(), asyncio.Queue(), 0
        self.held, self.buttons, self.clipboard = set(), set(), ("UTF8_STRING", b"")
        self.task = asyncio.create_task(self.read())
        self.xtest = (await self.ask(98, 0, struct.pack("<Hxx", 5) + pad(b"XTEST")))[9]
        # Allows requests over 256 KB, as pictures need. The answer to turning it on is not of interest.
        await self.ask((await self.ask(98, 0, struct.pack("<Hxx", 12) + pad(b"BIG-REQUESTS")))[9], 0, b"")
        await self.load_keys()
        self.window = self.next_id
        self.request(1, 0, struct.pack("<IIhhHHHHII", self.window, self.root, -1, -1, 1, 1, 0, 2, 0, 0))
        self.request(2, 0, struct.pack("<III", self.window, 1 << 11, PROPERTY_CHANGE_MASK))
        # Tells when a program copies something.
        fixes = await self.ask(98, 0, struct.pack("<Hxx", 6) + pad(b"XFIXES"))
        await self.ask(fixes[9], 0, struct.pack("<II", 1, 0))
        self.request(fixes[9], 2, struct.pack("<III", self.window, await self.atom("CLIPBOARD"), 1))
        self.fixes_event = fixes[10]
        self.settings_owned, self.serial = False, 0

    def request(self, opcode, detail, body):
        size = 1 + len(body) // 4
        head = struct.pack("<BBH", opcode, detail, size) if size < 65536 else struct.pack("<BBHI", opcode, detail, 0, size + 1)
        self.writer.write(head + body)
        self.sequence = self.sequence + 1 & 0xFFFF

    async def ask(self, opcode, detail, body):
        self.request(opcode, detail, body)
        reply = self.replies[self.sequence] = asyncio.get_running_loop().create_future()
        return await reply

    async def read(self):
        while True:
            packet = await self.reader.readexactly(32)
            kind, sequence = packet[0] & 127, struct.unpack_from("<H", packet, 2)[0]
            if kind == 1:
                packet += await self.reader.readexactly(struct.unpack_from("<I", packet, 4)[0] * 4)
            if kind < 2:
                if reply := self.replies.pop(sequence, None):
                    if kind:
                        reply.set_result(packet)
                    else:
                        reply.set_exception(OSError(f"X error {packet[1]}"))
            elif kind == 30:
                asyncio.create_task(self.hand_over(packet))
            elif kind == 31:
                self.notified.put_nowait(struct.unpack_from("<I", packet, 20)[0])
            elif kind == 28 and not packet[16]:
                self.changes.put_nowait(None)
            elif kind == self.fixes_event and struct.unpack_from("<I", packet, 8)[0] not in (0, self.window):
                if self.copying:
                    self.copying.cancel()
                self.copying = asyncio.create_task(self.copied())

    async def atom(self, name):
        if name not in self.atoms:
            data = name.encode()
            self.atoms[name] = struct.unpack_from("<I", await self.ask(16, 0, struct.pack("<Hxx", len(data)) + pad(data)), 8)[0]
        return self.atoms[name]

    def change_property(self, window, name, kind, bits, data):
        self.request(18, 0, struct.pack("<IIIBxxxI", window, name, kind, bits, len(data) * 8 // bits) + pad(data))

    # Display scale, announced the way a desktop's settings daemon does it.
    async def set_scale(self, scale):
        name, dpi = b"Xft/DPI", round(96 * 1024 * scale)
        self.serial += 1
        data = struct.pack("<BxxxII", 0, self.serial, 1)
        data += struct.pack("<BxH", 0, len(name)) + pad(name) + struct.pack("<Ii", self.serial, dpi)
        settings = await self.atom("_XSETTINGS_SETTINGS")
        self.change_property(self.window, settings, settings, 8, data)
        if not self.settings_owned:
            self.settings_owned = True
            selection, manager = await self.atom("_XSETTINGS_S0"), await self.atom("MANAGER")
            self.request(22, 0, struct.pack("<III", self.window, selection, 0))
            event = struct.pack("<BBHIIIII", 33, 32, 0, self.root, manager, 0, selection, self.window) + bytes(8)
            self.request(25, 0, struct.pack("<II", self.root, STRUCTURE_NOTIFY_MASK) + event)

    async def set_work_area(self, width, height):
        """Keeps Chrome's menus inside the part of the display that is shown."""
        cardinal = 6
        self.change_property(self.root, await self.atom("_NET_WORKAREA"), cardinal, 32, struct.pack("<IIII", 0, 0, width, height))

    # Input
    def fake(self, kind, detail=0, x=0, y=0):
        self.request(self.xtest, 2, struct.pack("<BBxxIIxxxxxxxxhhxxxxxxxx", kind, detail, 0, 0, x, y))

    def move(self, x, y):
        self.fake(MOTION, x=x, y=y)

    def button(self, number, down):
        (self.buttons.add if down else self.buttons.discard)(number)
        self.fake(BUTTON_PRESS if down else BUTTON_RELEASE, number)

    async def load_keys(self):
        count = self.last_code - self.first_code + 1
        reply = await self.ask(101, 0, struct.pack("<BBxx", self.first_code, count))
        self.per_code, self.keys, self.spare = reply[1], {}, []
        for i in range(count):
            symbols = struct.unpack_from(f"<{self.per_code}I", reply, 32 + i * self.per_code * 4)
            if not any(symbols):
                self.spare.append(self.first_code + i)
            for level, symbol in enumerate(symbols[:2]):
                if symbol:
                    self.keys.setdefault(symbol, (self.first_code + i, level))

    def find_key(self, symbol):
        """Returns (keycode, needs shift). Puts symbols that the keyboard lacks on an unused key."""
        if symbol not in self.keys:
            code = self.spare.pop(0)
            self.spare.append(code)
            self.keys = {s: key for s, key in self.keys.items() if key[0] != code}
            self.request(100, 1, struct.pack("<BBxx", code, self.per_code) + struct.pack("<I", symbol) * self.per_code)
            self.keys[symbol] = code, None
        return self.keys[symbol]

    async def key(self, name, down):
        """Presses or releases a key by its DOM name, whatever the layout of the viewer's keyboard."""
        symbol = KEYSYMS.get(name) or (keysym_of(name) if len(name) == 1 else None)
        if not symbol:
            return
        added = symbol not in self.keys
        code, level = self.find_key(symbol)
        if added:
            await asyncio.sleep(0.05)  # Chrome reads the changed keyboard later than the key.
        shift = self.find_key(SHIFT)[0]
        # Only what is typed needs the right shift state, Shift with Enter and the like stays as it is.
        wrong = down and len(name) == 1 and name != " " and level is not None and (shift in self.held) != bool(level)
        if wrong:
            self.fake(KEY_RELEASE if shift in self.held else KEY_PRESS, shift)
        self.fake(KEY_PRESS if down else KEY_RELEASE, code)
        if wrong:
            self.fake(KEY_PRESS if shift in self.held else KEY_RELEASE, shift)
        (self.held.add if down else self.held.discard)(code)

    async def type(self, text):
        # Put as many of the missing symbols on the keyboard as fit, and then type those at once.
        for start in range(0, len(text), len(self.spare)):
            names = ["Enter" if char == "\n" else char for char in text[start : start + len(self.spare)]]
            symbols = [KEYSYMS.get(name) or keysym_of(name) for name in names]
            kept = [self.keys[s][0] for s in symbols if s in self.keys]
            self.spare.sort(key=lambda code: code in kept)
            missing = {s for s in symbols if s not in self.keys}
            for symbol in missing:
                self.find_key(symbol)
            if missing:
                await asyncio.sleep(0.05)
            for name in names:
                await self.key(name, True)
                await self.key(name, False)
            await asyncio.sleep(0.05 if missing else 0)

    def release(self):
        for code in self.held:
            self.fake(KEY_RELEASE, code)
        for number in self.buttons:
            self.fake(BUTTON_RELEASE, number)
        self.held, self.buttons = set(), set()

    # Clipboard
    async def copied(self):
        """Fetches what a program has copied."""
        await asyncio.sleep(0.03)  # Some programs announce it several times.
        targets = await self.fetch("TARGETS")
        targets = struct.unpack(f"<{len(targets) // 4}I", targets)
        if await self.atom("UTF8_STRING") in targets and (text := await self.fetch("UTF8_STRING")):
            self.on_copy(text.decode(errors="replace"), None)
        elif await self.atom("image/png") in targets and (picture := await self.fetch("image/png")):
            self.on_copy(None, picture)

    async def fetch(self, target):
        while not self.notified.empty():
            self.notified.get_nowait()
        name = await self.atom("VIEWER_COPY")
        self.request(24, 0, struct.pack("<IIIII", self.window, await self.atom("CLIPBOARD"), await self.atom(target), name, 0))
        if not await asyncio.wait_for(self.notified.get(), 3):
            return b""
        while not self.changes.empty():
            self.changes.get_nowait()
        kind, data = await self.take_property(name)
        if kind != await self.atom("INCR"):
            return data
        parts = []  # Long data comes piece by piece, each after the one before was taken.
        while True:
            await asyncio.wait_for(self.changes.get(), 3)
            _, data = await self.take_property(name)
            if not data:
                return b"".join(parts)
            parts.append(data)

    async def take_property(self, name):
        reply = await self.ask(20, 1, struct.pack("<IIIII", self.window, name, 0, 0, 1 << 26))
        kind, _, count = struct.unpack_from("<III", reply, 8)
        return kind, reply[32 : 32 + count * reply[1] // 8]

    async def paste(self, text):
        await self.paste_data("UTF8_STRING", text.encode())

    async def paste_data(self, kind, data):
        # Shift+Insert also works in terminals, which take the primary selection then.
        await self.offer(kind, data, "CLIPBOARD", "PRIMARY")
        await self.press_paste()

    async def offer(self, kind, data, *selections):
        self.clipboard = kind, data
        for selection in selections:
            self.request(22, 0, struct.pack("<III", self.window, await self.atom(selection), 0))

    async def press_paste(self):
        held = [code for code in self.held if code in (self.find_key(KEYSYMS["Control"])[0], self.find_key(SHIFT)[0])]
        for code in held:
            self.fake(KEY_RELEASE, code)
        await self.key("Shift", True)
        await self.key("Insert", True)
        await self.key("Insert", False)
        await self.key("Shift", False)
        for code in held:
            self.fake(KEY_PRESS, code)
        self.held.update(held)

    async def paste_own(self, text):
        """Pastes what a program here has copied, with all its formats. The text is for terminals."""
        if text:
            await self.offer("UTF8_STRING", text.encode(), "PRIMARY")
        await self.press_paste()

    async def hand_over(self, event):
        time, _, requestor, selection, target, name = struct.unpack_from("<IIIIII", event, 4)
        kind, data = self.clipboard
        kind, targets, name = await self.atom(kind), await self.atom("TARGETS"), name or target
        if target == targets:
            self.change_property(requestor, name, 4, 32, struct.pack("<II", targets, kind))
        elif target == kind:
            self.change_property(requestor, name, kind, 8, data)
        else:
            name = 0
        answer = struct.pack("<BxHIIIII", 31, 0, time, requestor, selection, target, name) + bytes(8)
        self.request(25, 0, struct.pack("<II", requestor, 0) + answer)
