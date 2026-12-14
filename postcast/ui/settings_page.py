from pathlib import Path

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
gi.require_version("Gio", "2.0")
from gi.repository import Adw, Gio, GLib, Gtk

from ..config import APP_VERSION, safe_unlink
from ..interop import export_opml


def _accessible_label(widget, label):
    try:
        widget.update_property([Gtk.AccessibleProperty.LABEL], [label])
    except (AttributeError, TypeError):
        pass


class SettingsPage(Adw.NavigationPage):
    def __init__(self, window):
        super().__init__(title="Settings")
        self.window = window
        self.app = window.app

        toolbar = Adw.ToolbarView.new()
        header = Adw.HeaderBar.new()
        toolbar.add_top_bar(header)

        pref = Adw.PreferencesPage.new()
        pref.set_margin_top(16)

        # --- storage group ---
        group = Adw.PreferencesGroup()
        group.set_title("Storage")
        group.set_description("Manage where downloaded episodes are stored.")

        self._dir_row = Adw.ActionRow()
        self._dir_row.set_title("Download folder")
        self._dir_row.set_subtitle(str(self.app._download_dir()))
        dir_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        dir_actions.set_valign(Gtk.Align.CENTER)
        choose_btn = Gtk.Button(label="Choose")
        choose_btn.add_css_class("flat")
        choose_btn.set_tooltip_text("Choose download folder")
        _accessible_label(choose_btn, "Choose download folder")
        choose_btn.connect("clicked", self._choose_download_dir)
        dir_actions.append(choose_btn)
        open_btn = Gtk.Button(label="Open")
        open_btn.add_css_class("flat")
        open_btn.set_tooltip_text("Open download folder")
        _accessible_label(open_btn, "Open download folder")
        open_btn.connect("clicked", self._open_dir)
        dir_actions.append(open_btn)
        self._dir_row.add_suffix(dir_actions)
        group.add(self._dir_row)

        clear_btn_row = Adw.ActionRow()
        self._clear_row = clear_btn_row
        clear_btn_row.set_title("Clear downloads")
        clear_btn_row.set_subtitle("Delete all downloaded episode files")
        clear_btn = Gtk.Button(label="Clear")
        clear_btn.add_css_class("destructive-action")
        clear_btn.set_valign(Gtk.Align.CENTER)
        _accessible_label(clear_btn, "Clear all downloaded episodes")
        clear_btn.connect("clicked", self._clear_downloads)
        clear_btn_row.add_suffix(clear_btn)
        group.add(clear_btn_row)
        self._update_storage_subtitle()

        pref.add(group)

        notifications = Adw.PreferencesGroup()
        notifications.set_title("Notifications")
        notifications.set_description("Choose which background updates notify you.")
        new_episode_row = Adw.ActionRow()
        new_episode_row.set_title("New episode notifications")
        new_episode_row.set_subtitle("Notify after scheduled feed refreshes")
        new_episode_switch = Gtk.Switch()
        _accessible_label(new_episode_switch, "New episode notifications")
        new_episode_switch.set_valign(Gtk.Align.CENTER)
        new_episode_switch.set_active(
            self.app.db.get_setting("notify_new_episodes", "1") == "1"
        )
        new_episode_switch.connect(
            "notify::active",
            lambda switch, _pspec: self.app.db.set_setting(
                "notify_new_episodes", "1" if switch.get_active() else "0"
            ),
        )
        new_episode_row.add_suffix(new_episode_switch)
        notifications.add(new_episode_row)
        pref.add(notifications)

        shortcuts = Adw.PreferencesGroup()
        shortcuts.set_title("Keyboard")
        shortcuts_row = Adw.ActionRow()
        shortcuts_row.set_title("Keyboard shortcuts")
        shortcuts_row.set_subtitle("View playback keyboard controls")
        shortcuts_button = Gtk.Button(label="View")
        shortcuts_button.add_css_class("flat")
        _accessible_label(shortcuts_button, "View keyboard shortcuts")
        shortcuts_button.set_valign(Gtk.Align.CENTER)
        shortcuts_button.connect("clicked", lambda *_: self.window.open_shortcuts())
        shortcuts_row.add_suffix(shortcuts_button)
        shortcuts.add(shortcuts_row)
        pref.add(shortcuts)

        backup = Adw.PreferencesGroup()
        backup.set_title("Backup and migration")
        backup.set_description("Move subscriptions and playback state between devices.")
        export_row = Adw.ActionRow()
        export_row.set_title("Export subscriptions")
        export_row.set_subtitle("Save your subscriptions as an OPML file")
        export_btn = Gtk.Button(label="Export")
        export_btn.add_css_class("flat")
        _accessible_label(export_btn, "Export subscriptions")
        export_btn.set_valign(Gtk.Align.CENTER)
        export_btn.connect("clicked", self._pick_export_opml)
        export_row.add_suffix(export_btn)
        backup.add(export_row)
        import_row = Adw.ActionRow()
        import_row.set_title("Import subscriptions")
        import_row.set_subtitle("Import subscriptions from an OPML file")
        import_btn = Gtk.Button(label="Import")
        import_btn.add_css_class("flat")
        _accessible_label(import_btn, "Import subscriptions")
        import_btn.set_valign(Gtk.Align.CENTER)
        import_btn.connect("clicked", self._pick_import_opml)
        import_row.add_suffix(import_btn)
        backup.add(import_row)

        export_state_row = Adw.ActionRow()
        export_state_row.set_title("Export library state")
        export_state_row.set_subtitle("Save playback state as a JSON file")
        export_state_btn = Gtk.Button(label="Export")
        export_state_btn.add_css_class("flat")
        _accessible_label(export_state_btn, "Export library state")
        export_state_btn.set_valign(Gtk.Align.CENTER)
        export_state_btn.connect("clicked", self._pick_export_library)
        export_state_row.add_suffix(export_state_btn)
        backup.add(export_state_row)

        import_state_row = Adw.ActionRow()
        import_state_row.set_title("Merge library state")
        import_state_row.set_subtitle("Merge a previously exported JSON file")
        import_state_btn = Gtk.Button(label="Merge")
        import_state_btn.add_css_class("flat")
        _accessible_label(import_state_btn, "Merge library state")
        import_state_btn.set_valign(Gtk.Align.CENTER)
        import_state_btn.connect("clicked", self._pick_import_library)
        import_state_row.add_suffix(import_state_btn)
        backup.add(import_state_row)
        pref.add(backup)

        stats = Adw.PreferencesGroup()
        stats.set_title("Listening")
        stats_row = Adw.ActionRow()
        stats_row.set_title("Statistics")
        stats_row.set_subtitle("Listening time and completed episodes")
        stats_btn = Gtk.Button(label="View")
        stats_btn.add_css_class("flat")
        _accessible_label(stats_btn, "View listening statistics")
        stats_btn.set_valign(Gtk.Align.CENTER)
        stats_btn.connect("clicked", lambda *_: self.window.open_statistics())
        stats_row.add_suffix(stats_btn)
        stats.add(stats_row)
        pref.add(stats)

        # --- about group ---
        about = Adw.PreferencesGroup()
        about.set_title("About Postcast")
        about.set_description("A simple podcast player for mobile Linux.")

        about_btn_row = Adw.ActionRow()
        about_btn_row.set_title("Postcast")
        about_btn_row.set_subtitle(f"Version {APP_VERSION} · GPL-3.0-or-later")
        about_row = Gtk.Button(label="About")
        about_row.add_css_class("flat")
        _accessible_label(about_row, "About Postcast")
        about_row.set_valign(Gtk.Align.CENTER)
        about_row.connect("clicked", lambda *_: self.window.open_about())
        about_btn_row.add_suffix(about_row)
        about.add(about_btn_row)

        pref.add(about)

        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.set_child(pref)
        toolbar.set_content(scroll)
        self.set_child(toolbar)

    # ---------- actions ----------
    def _storage_used_text(self):
        total = 0
        try:
            episodes = self.app.db.episodes_with_downloads()
        except Exception:
            episodes = []
        for ep in episodes:
            if ep.downloaded_path:
                try:
                    total += Path(ep.downloaded_path).stat().st_size
                except OSError:
                    continue
        if total >= 1_000_000:
            return f"{total / 1_000_000:.1f} MB"
        if total >= 1_000:
            return f"{total / 1_000:.0f} KB"
        return f"{total} bytes"

    def _update_storage_subtitle(self):
        self._clear_row.set_subtitle(
            f"Delete all downloaded episode files ({self._storage_used_text()} used)"
        )

    def _run_file_dialog(self, title, on_path, save=False, initial_name=None, folder=False):
        new_dialog = getattr(Gtk, "FileDialog", None)
        if new_dialog is None:
            self.window.toast("File picker is unavailable.")
            return
        dialog = new_dialog.new()
        dialog.set_title(title)
        if initial_name:
            try:
                dialog.set_initial_name(initial_name)
            except Exception:
                pass

        def done(dlg, result, *_args):
            finish_name = (
                "select_folder_finish"
                if folder
                else "save_finish"
                if save
                else "open_finish"
            )
            finish = getattr(dlg, finish_name, None)
            if not callable(finish):
                self.window.toast("File picker is unavailable.")
                return
            try:
                chosen = finish(result)
            except GLib.Error:
                return
            except Exception:
                return
            path = chosen.get_path() if chosen is not None else None
            if path:
                on_path(path)

        try:
            if folder:
                dialog.select_folder(self.window, None, done, None)
            elif save:
                dialog.save(self.window, None, done, None)
            else:
                dialog.open(self.window, None, done, None)
        except Exception:
            self.window.toast("File picker is unavailable.")

    def _choose_download_dir(self, *args):
        def on_path(path):
            self.app.set_download_dir(path)
            self._dir_row.set_subtitle(path)
            self._update_storage_subtitle()
            self.window.toast(f"Download folder set to {path}.")

        self._run_file_dialog("Choose download folder", on_path, folder=True)

    def _pick_export_opml(self, *args):
        self._run_file_dialog(
            "Export subscriptions", self._export_opml,
            save=True, initial_name="subscriptions.opml",
        )

    def _pick_import_opml(self, *args):
        self._run_file_dialog(
            "Import subscriptions", lambda path: self.window.import_opml(path)
        )

    def _pick_export_library(self, *args):
        self._run_file_dialog(
            "Export library state", lambda path: self.window.export_library(path),
            save=True, initial_name="library-sync.json",
        )

    def _pick_import_library(self, *args):
        self._run_file_dialog(
            "Merge library state", lambda path: self.window.import_library(path)
        )

    def _open_dir(self, *args):
        Gio.AppInfo.launch_default_for_uri(Path(self.app._download_dir()).as_uri())

    def _clear_downloads(self, *args):
        dlg = Adw.AlertDialog.new(
            "Clear downloads?",
            "This deletes all downloaded episode audio files from disk.",
        )
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("clear", "Clear")
        dlg.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")

        def on_response(d, resp):
            if resp != "clear":
                return

            def work():
                episodes = self.app.db.episodes_with_downloads()
                manager = getattr(self.app, "_downloads", None)
                if manager is not None:
                    cancel_ids = {ep.id for ep in episodes}
                    active_id = manager.active_id()
                    if active_id is not None:
                        cancel_ids.add(active_id)
                    try:
                        jobs = self.app.db.download_jobs(
                            statuses=("queued", "downloading")
                        )
                    except Exception:
                        jobs = []
                    cancel_ids.update(job["episode_id"] for job in jobs)
                    for episode_id in cancel_ids:
                        if manager.is_queued_or_active(episode_id):
                            manager.cancel(episode_id)
                removed = 0
                for ep in episodes:
                    if not ep.downloaded_path:
                        continue
                    existed = Path(ep.downloaded_path).exists()
                    if safe_unlink(
                        ep.downloaded_path, allowed_root=self.app._download_dir()
                    ):
                        removed += 1
                        self.app.db.clear_download(ep.id)
                    elif not existed:
                        self.app.db.clear_download(ep.id)
                return removed

            def done(result):
                if isinstance(result, Exception):
                    self.window.toast(f"Could not clear downloads: {result}")
                    return
                self._update_storage_subtitle()
                self.window.toast("Downloads cleared.")
                self.window.refresh_current_page()

            self.app.async_tasks.submit(
                "clear-downloads", work, done,
                lambda callback: GLib.idle_add(callback),
            )

        dlg.connect("response", on_response)
        dlg.present(self.window)

    def _export_opml(self, path):
        try:
            export_opml(self.app.db, path)
        except Exception as exc:
            self.window.toast(f"Could not export subscriptions: {exc}")
            return
        self.window.toast(f"Subscriptions exported to {path}.")
