// Does what Mutter's remote desktop interface can't: enter characters that no key has,
// tell whether what has the focus takes text, copy and tell what was copied, place the window of viewer/drag.py, and fit the windows to a smaller screen.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const INTERFACE = `<node><interface name="viewer.Text">
  <method name="Commit"><arg type="s" direction="in"/><arg type="b" direction="out"/></method>
  <method name="Copy"><arg type="s" direction="in"/></method>
  <method name="CopyPrimary"><arg type="s" direction="in"/></method>
  <method name="WaitForCopy"><arg type="s" direction="out"/><arg type="ay" direction="out"/></method>
  <method name="CopyData"><arg type="s" direction="in"/><arg type="ay" direction="in"/></method>
  <method name="PlaceDrag"><arg type="i" direction="in"/><arg type="i" direction="in"/><arg type="ai" direction="out"/></method>
  <method name="Editable"><arg type="b" direction="out"/></method>
</interface></node>`;

export default class Viewer {
  enable() {
    this.service = Gio.DBusExportedObject.wrapJSObject(INTERFACE, this);
    this.service.export(Gio.DBus.session, '/viewer/Text');
    this.dock = new Gio.Settings({ schema_id: 'org.gnome.shell.extensions.dash-to-dock' });
    this.selection = global.display.get_selection();
    this.copied = this.selection.connect('owner-changed', (_, type, source) => {
      if (type === Meta.SelectionType.SELECTION_CLIPBOARD && source && !this.copying) this.tellCopy(source instanceof Meta.SelectionSourceMemory);
    });
    // Windows of a big screen would stick out of a phone's.
    this.resized = Main.layoutManager.connect('monitors-changed', () => this.fit());
    this.created = global.display.connect('window-created', (_, window) => {
      const actor = window.get_compositor_private();
      const drawn = actor?.connect('first-frame', () => {
        actor.disconnect(drawn);
        if (this.isPhone() && window.can_maximize()) window.maximize();
      });
    });
    // It has a button that would stop the video.
    this.indicator = Main.panel.statusArea.screenSharing;
    if (!this.indicator) return;
    this.indicator.visible = false;
    this.shown = this.indicator.connect('notify::visible', () => { this.indicator.visible = false; });
  }

  disable() {
    this.service.unexport();
    this.selection.disconnect(this.copied);
    Main.layoutManager.disconnect(this.resized);
    global.display.disconnect(this.created);
    if (this.fitting) GLib.Source.remove(this.fitting);
    this.indicator?.disconnect(this.shown);
  }

  isPhone() {
    return Main.layoutManager.primaryMonitor?.width < 700;
  }

  fit() {
    if (this.fitting) GLib.Source.remove(this.fitting);
    // Beside the dock, a phone has no room for Chrome. It still shows when no window needs its place, and in the overview.
    this.dock.set_boolean('dock-fixed', !this.isPhone());
    // GNOME first moves the windows itself.
    this.fitting = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 300, () => {
      this.fitting = 0;
      if (!Main.layoutManager.primaryMonitor) return GLib.SOURCE_REMOVE;
      for (const window of global.get_window_actors().map(actor => actor.meta_window)) {
        const area = window.get_work_area_current_monitor(), size = window.get_frame_rect();
        if (window.can_maximize() && (this.isPhone() || size.width > area.width || size.height > area.height)) window.maximize();
      }
      return GLib.SOURCE_REMOVE;
    });
  }

  // As an input method does it. Returns false if the program does not support those.
  Commit(text) {
    if (!this.Editable()) return false;
    Main.inputMethod.commit(text);
    return true;
  }

  Copy(text) {
    this.copying = true;
    St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, text);
    this.copying = false;
    this.CopyPrimary(text);
  }

  CopyPrimary(text) {
    St.Clipboard.get_default().set_text(St.ClipboardType.PRIMARY, text);
  }

  // Answers once a program copies something: with the text, or else a picture.
  WaitForCopyAsync(_, invocation) {
    this.waiting = invocation;
  }

  // GNOME itself takes over what was copied when its program ends. That is nothing new.
  tellCopy(takenOver) {
    const clipboard = St.Clipboard.get_default(), type = St.ClipboardType.CLIPBOARD;
    const tell = (text, picture) => {
      const last = text || picture.length;
      if (takenOver && last === this.last) return;
      this.last = last;
      this.waiting?.return_value(new GLib.Variant('(say)', [text, picture]));
      this.waiting = null;
    };
    clipboard.get_text(type, (_, text) => {
      if (text) tell(text, []);
      else if (clipboard.get_mimetypes(type).includes('image/png')) clipboard.get_content(type, 'image/png', (_, bytes) => tell('', bytes.toArray()));
    });
  }

  CopyData(type, data) {
    this.copying = true;
    St.Clipboard.get_default().set_content(St.ClipboardType.CLIPBOARD, type, new GLib.Bytes(data));
    this.copying = false;
  }

  // Puts the window next to where the files are to be dropped. Returns its middle, or nothing if it is not there.
  PlaceDrag(x, y) {
    const window = global.get_window_actors().map(actor => actor.meta_window).find(w => w.title === 'viewer-drag');
    if (!window) return [];
    const { width, height } = window.get_frame_rect(), screen = Main.layoutManager.primaryMonitor;
    window.make_above();
    window.move_frame(false, x + 16 + width < screen.width ? x + 16 : x - 16 - width,
      Math.max(0, Math.min(screen.height - height, y - Math.round(height / 2))));
    const placed = window.get_frame_rect();
    return [placed.x + Math.round(placed.width / 2), placed.y + Math.round(placed.height / 2)];
  }

  Editable() {
    return !!Main.inputMethod._currentFocus;
  }
}
