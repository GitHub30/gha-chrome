"""Fits a GNOME desktop on X11 to the size and scale of the viewer."""
import asyncio
import re

DISPLAY_CONFIG = [
    "gdbus", "call", "--session", "--dest", "org.gnome.Mutter.DisplayConfig",
    "--object-path", "/org/gnome/Mutter/DisplayConfig", "--method",
]  # fmt: skip


async def run(*command):
    process = await asyncio.create_subprocess_exec(
        *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )
    return (await process.communicate())[0].decode()


class Gnome:
    """Has the interface of server.Browser."""

    def __init__(self):
        self.width, self.height, self.scale = 0, 0, 1
        self.windows, self.on_windows = {}, lambda: None

    async def run(self):
        """There is no connection to keep."""

    async def resize(self, width, height, scale):
        self.width, self.height, self.scale = width, height, scale
        output = re.search(r"^(\S+) connected", await run("xrandr"), re.M)[1]
        mode = f"{width}x{height}"
        # The timing is made up, a virtual display does not need any.
        await run("xrandr", "--newmode", mode, "60", *[str(width)] * 4, *[str(height)] * 4)
        await run("xrandr", "--addmode", output, mode)
        await run("xrandr", "--output", output, "--mode", mode)
        for _ in range(20):
            state = await run(*DISPLAY_CONFIG, "org.gnome.Mutter.DisplayConfig.GetCurrentState")
            current = re.search(rf"\('({mode}@[\d.]+)', {width}, {height}, [\d.]+, [\d.]+, \[([\d., ]+)\], {{'is-current': <true>", state)
            if current:
                break
            await asyncio.sleep(0.1)
        else:
            return
        # GNOME only has whole steps on X11, and refuses those that leave too little space.
        steps = [float(step) for step in current[2].split(",") if float(step) <= scale + 0.2]
        serial = re.search(r"\(uint32 (\d+)", state)[1]
        monitor = f"[(0, 0, {max(steps, default=1.0)}, 0, true, [('{output}', '{current[1]}', {{}})])]"
        await run(*DISPLAY_CONFIG, "org.gnome.Mutter.DisplayConfig.ApplyMonitorsConfig", serial, "1", monitor, "{}")

    async def probe(self):
        """Pages are described by server.Browser only."""
        return None
