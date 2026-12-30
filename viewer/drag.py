"""A small window that files can be dragged out of, as only programs can start a drag. Used by viewer/gnome.py.

Usage: python3 drag.py <file>...  Says "ready", then "dragging", then "accepted" once the program below takes them, and ends with the drag.
"""
import sys

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

Gtk.init()
loop = GLib.MainLoop()
files = Gdk.FileList.new_from_list([Gio.File.new_for_path(path) for path in sys.argv[1:]])
source = Gtk.DragSource(actions=Gdk.DragAction.COPY, content=Gdk.ContentProvider.new_for_value(files))


def begin(_, drag):
    drag.connect("notify::selected-action", lambda *_: drag.get_selected_action() and print("accepted", flush=True))
    print("dragging", flush=True)


source.connect("drag-begin", begin)
source.connect("drag-end", lambda *_: loop.quit())
box = Gtk.Box(width_request=48, height_request=48)
box.add_controller(source)
window = Gtk.Window(title="viewer-drag", decorated=False, resizable=False, child=box)
window.connect("map", lambda *_: GLib.timeout_add(100, lambda: print("ready", flush=True)))
window.present()
loop.run()
