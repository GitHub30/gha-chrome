// Does what Mutter's remote desktop interface can't: enter characters that no key has,
// tell whether what has the focus takes text, and fit the windows to a smaller screen.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const INTERFACE = `<node><interface name="viewer.Text">
  <method name="Commit"><arg type="s" direction="in"/><arg type="b" direction="out"/></method>
  <method name="Copy"><arg type="s" direction="in"/></method>
  <method name="Mouse"><arg type="b" direction="in"/></method>
  <method name="Editable"><arg type="b" direction="out"/></method>
</interface></node>`;

export default class Viewer {
  enable() {
    this.service = Gio.DBusExportedObject.wrapJSObject(INTERFACE, this);
    this.service.export(Gio.DBus.session, '/viewer/Text');
    this.dock = new Gio.Settings({ schema_id: 'org.gnome.shell.extensions.dash-to-dock' });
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
    Main.layoutManager.disconnect(this.resized);
    global.display.disconnect(this.created);
    if (this.fitting) GLib.Source.remove(this.fitting);
    this.indicator?.disconnect(this.shown);
  }

  isPhone() {
    return Main.layoutManager.primaryMonitor?.width < 700;
  }

  // With a mouse, the dock only shows at the left edge. A finger can't point there, so then it stays,
  // except on phones: beside it, they have no room for Chrome. There it shows while no window needs its place.
  placeDock() {
    this.dock.set_boolean('dock-fixed', !this.mouse && !this.isPhone());
    this.dock.set_boolean('intellihide', !this.mouse);
  }

  Mouse(mouse) {
    this.mouse = mouse;
    this.placeDock();
  }

  fit() {
    if (this.fitting) GLib.Source.remove(this.fitting);
    this.placeDock();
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
    const clipboard = St.Clipboard.get_default();
    clipboard.set_text(St.ClipboardType.CLIPBOARD, text);
    clipboard.set_text(St.ClipboardType.PRIMARY, text);
  }

  Editable() {
    return !!Main.inputMethod._currentFocus;
  }
}
