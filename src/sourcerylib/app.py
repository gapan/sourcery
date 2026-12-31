"""The user interface."""

import gettext
import locale
import os
import signal
import sys

import gi
gi.require_version('Gdk', '3.0')
gi.require_version('Gtk', '3.0')
gi.require_version('Vte', '2.91')
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Vte  # noqa: E402

from . import _  # noqa: E402
from .actions import (  # noqa: E402
    Action, ActionQueue, DependencyError, Phase, dependency_command,
    dependency_environment, make_steps, make_tasks, parse_dependencies)
from .config import Paths, SlaptSrcConfig, SourceryConfig  # noqa: E402
from .repository import (  # noqa: E402
    LogDirectory, Repository, clean_output, fetch_info, installed_packages)
from .runner import (  # noqa: E402
    Outcome, Process, Transaction, run_in_thread)

LOCALE_DIR = '/usr/share/locale'
DATA_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


class Column:
    """Columns of liststore_pkg."""
    ICON, NAME, VERSION, DESCRIPTION, INSTALLED = range(5)


def find_pixmaps():
    # next to sourcerylib when installed, one level up in the source tree
    for directory in (DATA_DIR, os.path.dirname(DATA_DIR)):
        pixmaps = os.path.join(directory, 'pixmaps')
        if os.path.isdir(pixmaps):
            return pixmaps
    raise FileNotFoundError('pixmaps')


class Icons:
    def __init__(self):
        def load(name):
            return GdkPixbuf.Pixbuf.new_from_file(
                os.path.join(directory, 'pkg_action_%s.png' % name))
        directory = find_pixmaps()
        self.available = load('available')
        self.installed = load('installed')
        self.actions = {
            Action.INSTALL: load('install'),
            Action.REINSTALL: load('reinstall'),
            Action.REMOVE: load('remove'),
        }

    def get(self, installed, action):
        if action != Action.NONE:
            return self.actions[action]
        return self.installed if installed else self.available


class Sourcery:

    def __init__(self, paths=Paths()):
        self.paths = paths
        self.config = SourceryConfig(paths.config)
        self.logs = LogDirectory(paths.logs)
        self.queue = ActionQueue()
        self.repository = Repository()
        self.icons = Icons()
        self.job = None  # the Process or Transaction that is running
        self.tasks = []  # what the summary dialog shows
        self.failed_log = ''
        self.info_request = None
        self.pulses = {}

        builder = Gtk.Builder()
        builder.set_translation_domain('sourcery')
        builder.add_from_file(os.path.join(DATA_DIR, 'sourcery.ui'))
        self.get = builder.get_object
        self.window = self.get('sourcery')
        self.tv_pkg = self.get('treeview_pkg')
        self.ls_pkg = self.get('liststore_pkg')
        self.ls_summary = self.get('liststore_summary')
        self.ls_sources = self.get('liststore_sources')
        self.ls_loglist = self.get('liststore_loglist')
        self.entry_search = self.get('entry_search')
        self.menu_pkgaction = self.get('menu_pkgaction')
        self.menu_pkgaction.attach_to_widget(self.tv_pkg, None)

        for column, title in (
                ('status', _('Status')), ('pkgname', _('Name')),
                ('version', _('Version')), ('desc', _('Description')),
                ('loglist_name', _('Name')), ('loglist_ver', _('Version'))):
            self.get('treeviewcolumn_' + column).set_title(title)
        self.ls_loglist.set_sort_column_id(0, Gtk.SortType.ASCENDING)

        for name, installed, action in (
                ('notinstalled', False, Action.NONE),
                ('installed', True, Action.NONE),
                ('tobeinstalled', False, Action.INSTALL),
                ('tobereinstalled', True, Action.REINSTALL),
                ('toberemoved', True, Action.REMOVE)):
            self.get('image_legend_' + name).set_from_pixbuf(
                self.icons.get(installed, action))

        # It only displays output, there is no shell in it
        self.terminal = Vte.Terminal()
        self.terminal.set_input_enabled(False)
        self.terminal.set_size(80, 20)
        self.terminal.set_scrollback_lines(10000)
        box = self.get('box_terminal')
        box.pack_start(self.terminal, True, True, 0)
        box.pack_start(Gtk.Scrollbar(
            orientation=Gtk.Orientation.VERTICAL,
            adjustment=self.terminal.get_vadjustment()), False, False, 0)
        box.show_all()

        builder.connect_signals(self)
        self.selection = self.tv_pkg.get_selection()
        self.selection.connect('changed', self.on_selection_changed)
        self.window.set_default_size(*self.default_window_size())
        self.update_menus()

    def start(self):
        """Show the first window."""
        if os.path.isfile(self.data_file()):
            self.window.show()
            self.refresh()
        else:
            self.get('dialog_firstrun').show()

    def default_window_size(self):
        if self.config.window_size:
            return self.config.window_size
        display = Gdk.Display.get_default()
        monitor = display.get_primary_monitor() or display.get_monitor(0)
        if monitor is None:
            return 700, 500
        area = monitor.get_workarea()
        return int(area.width * 0.8), int(area.height * 0.8)

    def quit(self):
        if self.job:
            self.job.kill()
        try:
            self.config.write()
        except OSError as error:
            print('sourcery: %s' % error, file=sys.stderr)
        Gtk.main_quit()

    def data_file(self):
        return SlaptSrcConfig(self.paths.slaptsrcrc).data_file

    #
    # Package list
    #

    def refresh(self):
        """Read everything from the disk again."""
        try:
            self.repository = Repository.load(self.data_file())
        except FileNotFoundError:
            self.repository = Repository()
        except OSError:
            self.repository = Repository()
            self.get('messagedialog_updateerror').show()
        # after an update there can be other versions
        self.queue.keep_only(lambda key: self.repository.get(*key))
        self.show_packages()

    def show_packages(self):
        """Fill the list with what matches the search."""
        selected = self.selected_key()
        found = self.repository.search(self.entry_search.get_text())
        installed = installed_packages(self.paths.packages)
        # Much faster when it's not displayed or sorted in the meantime
        sort_column, order = self.ls_pkg.get_sort_column_id()
        self.tv_pkg.set_model(None)
        self.ls_pkg.set_sort_column_id(
            Gtk.TREE_SORTABLE_UNSORTED_SORT_COLUMN_ID, Gtk.SortType.ASCENDING)
        self.ls_pkg.clear()
        for sb in found:
            is_installed = sb.name in installed
            self.ls_pkg.append((
                self.icons.get(is_installed, self.queue.get(sb.key)),
                sb.name, sb.version, sb.description, is_installed))
        if sort_column is not None and sort_column >= 0:
            self.ls_pkg.set_sort_column_id(sort_column, order)
        self.tv_pkg.set_model(self.ls_pkg)
        self.tv_pkg.set_search_column(Column.NAME)
        self.select(selected)
        self.update_menus()

        if len(self.repository) == 0:
            message = _('Could not retrieve SlackBuild data')
        elif not found:
            message = _('No SlackBuilds found')
        elif len(found) == 1:
            message = _('One SlackBuild found')
        else:
            message = _('%(num)i SlackBuilds found') % {'num': len(found)}
        self.get('label_statusbar').set_text(message)

    def select(self, key):
        if key is None:
            return
        for row in self.ls_pkg:
            if (row[Column.NAME], row[Column.VERSION]) == key:
                self.tv_pkg.set_cursor(row.path)
                self.tv_pkg.scroll_to_cell(row.path, None, True, 0.5, 0)
                return

    def selected_row(self):
        model, iterator = self.selection.get_selected()
        return model[iterator] if iterator else None

    def selected_key(self):
        row = self.selected_row()
        return (row[Column.NAME], row[Column.VERSION]) if row else None

    def update_icons(self, name=None):
        for row in self.ls_pkg:
            if name is None or row[Column.NAME] == name:
                key = row[Column.NAME], row[Column.VERSION]
                row[Column.ICON] = self.icons.get(
                    row[Column.INSTALLED], self.queue.get(key))

    def update_menus(self):
        row = self.selected_row()
        installed = action = None
        if row:
            installed = row[Column.INSTALLED]
            action = self.queue.get(self.selected_key())
        possible = {
            'unmark': row and action != Action.NONE,
            'install': row and not installed and action != Action.INSTALL,
            'reinstall': row and installed and action != Action.REINSTALL,
            'remove': row and installed and action != Action.REMOVE,
            'setoptions': row and action in (Action.INSTALL, Action.REINSTALL),
            'getinfo': row,
        }
        for name, enabled in possible.items():
            self.get('menuitem_' + name).set_sensitive(bool(enabled))
            self.get('menuitem_pkg_' + name).set_visible(bool(enabled))
        for name in ('menuitem_unmarkall', 'menuitem_exec', 'toolbutton_exec'):
            self.get(name).set_sensitive(len(self.queue) > 0)

    def mark(self, action):
        key = self.selected_key()
        if key:
            self.queue.set(key, action)
            self.update_icons(key[0])
            self.update_menus()

    def on_selection_changed(self, selection):
        self.update_menus()

    def on_treeview_pkg_button_press_event(self, widget, event):
        if event.type != Gdk.EventType.BUTTON_PRESS or \
                event.window != widget.get_bin_window():
            return False
        found = widget.get_path_at_pos(int(event.x), int(event.y))
        if not found:
            return False
        path, column = found[:2]
        if event.button != Gdk.BUTTON_SECONDARY and not (
                event.button == Gdk.BUTTON_PRIMARY and
                column == self.get('treeviewcolumn_status')):
            return False
        widget.grab_focus()
        widget.set_cursor(path, column, False)
        self.menu_pkgaction.popup_at_pointer(event)
        return True

    def on_treeview_pkg_popup_menu(self, widget):
        path, column = widget.get_cursor()
        if path is None or self.selected_row() is None:
            return False
        area = widget.get_cell_area(path, self.get('treeviewcolumn_pkgname'))
        self.menu_pkgaction.popup_at_rect(
            widget.get_bin_window(), area, Gdk.Gravity.SOUTH_WEST,
            Gdk.Gravity.NORTH_WEST, Gtk.get_current_event())
        return True

    def on_entry_search_activate(self, widget):
        self.show_packages()

    def on_entry_search_icon_release(self, widget, icon, event):
        if icon == Gtk.EntryIconPosition.PRIMARY:
            self.entry_search.set_text('')
        self.show_packages()

    def on_menuitem_unmark_activate(self, widget):
        self.mark(Action.NONE)

    def on_menuitem_install_activate(self, widget):
        self.mark(Action.INSTALL)

    def on_menuitem_reinstall_activate(self, widget):
        self.mark(Action.REINSTALL)

    def on_menuitem_remove_activate(self, widget):
        self.mark(Action.REMOVE)

    def on_menuitem_unmarkall_activate(self, widget):
        self.queue.clear()
        self.update_icons()
        self.update_menus()

    #
    # Windows and dialogs
    #

    def on_sourcery_configure_event(self, widget, event):
        if not widget.is_maximized():
            self.config.window_size = tuple(widget.get_size())

    def on_sourcery_delete_event(self, widget, event):
        # closing it in the middle of an installation has to be explicit
        if not self.job:
            self.quit()
        return True

    def on_menuitem_exit_activate(self, widget):
        if not self.job:
            self.quit()

    def on_dialog_delete_event(self, widget, event):
        widget.hide()
        return True

    def on_dialog_response(self, widget, response):
        widget.hide()

    def on_button_dismiss_clicked(self, widget):
        widget.get_toplevel().hide()

    def on_menuitem_legend_activate(self, widget):
        self.get('dialog_iconlegend').present()

    def on_menuitem_about_activate(self, widget):
        self.get('aboutdialog').show()

    def on_button_firstrun_cancel_clicked(self, widget):
        self.get('dialog_firstrun').hide()
        self.window.show()
        self.refresh()

    def on_dialog_firstrun_delete_event(self, widget, event):
        self.on_button_firstrun_cancel_clicked(None)
        return True

    def on_button_firstrun_create_clicked(self, widget):
        self.get('dialog_firstrun').hide()
        self.window.show()
        self.update_cache()

    #
    # Progress bars that don't know how much is left
    #

    def start_pulse(self, name):
        def pulse():
            progressbar.pulse()
            return GLib.SOURCE_CONTINUE
        progressbar = self.get(name)
        if name not in self.pulses:
            self.pulses[name] = GLib.timeout_add(100, pulse)

    def stop_pulse(self, name):
        if name in self.pulses:
            GLib.source_remove(self.pulses.pop(name))

    def run_job(self, argv, dialog, progressbar, finished):
        """Run a command with a dialog that only has a cancel button.

        finished(status) is called afterwards, unless it was cancelled.
        """
        def exited(status):
            cancelled = self.job.cancelled
            self.job = None
            self.stop_pulse(progressbar)
            self.get(dialog).hide()
            if not cancelled:
                finished(status)
        if self.job:
            return
        self.job = Process(argv, lambda data: None, exited)
        self.start_pulse(progressbar)
        self.get(dialog).show()

    def cancel_job(self):
        if self.job:
            self.job.cancel()

    #
    # Updating the cache
    #

    def update_cache(self):
        self.run_job(['slapt-src', '-u'], 'dialog_cacheupdate',
                     'progressbar_cacheupdate', self.cache_updated)

    def cache_updated(self, status):
        if status != 0:
            self.get('dialog_errorcache').show()
        self.refresh()

    def on_toolbutton_update_clicked(self, widget):
        self.update_cache()

    def on_button_cacheupdate_cancel_clicked(self, widget):
        self.cancel_job()

    def on_dialog_cacheupdate_delete_event(self, widget, event):
        self.cancel_job()
        return True

    def on_button_ask_for_update_rebuild_clicked(self, widget):
        self.get('dialog_ask_for_update').hide()
        self.update_cache()

    #
    # Package information
    #

    def on_menuitem_getinfo_activate(self, widget):
        key = self.selected_key()
        slackbuild = self.repository.get(*key) if key else None
        if not slackbuild:
            return

        def fetched(info):
            # it could have been closed, and even opened for another one
            if self.info_request is request:
                self.close_fetching()
                self.show_info(slackbuild, *info)
        self.info_request = request = object()
        self.start_pulse('progressbar_fetchpkginfo')
        self.get('dialog_fetchpkginfo').show()
        run_in_thread(lambda: fetch_info(slackbuild), fetched)

    def close_fetching(self):
        self.info_request = None
        self.stop_pulse('progressbar_fetchpkginfo')
        self.get('dialog_fetchpkginfo').hide()

    def on_dialog_fetchpkginfo_delete_event(self, widget, event):
        self.close_fetching()
        return True

    def show_info(self, sb, description, readme):
        dialog = self.get('dialog_pkginfo')
        dialog.set_title('%s %s %s' % (
            _('SlackBuild information for'), sb.name, sb.version))
        for name, text in (
                ('name', sb.name), ('ver', sb.version),
                ('source', sb.sourceurl), ('location', sb.location),
                ('files', '\n'.join(sb.files)),
                ('deps', '\n'.join(sb.requires)),
                ('slackdesc', description or _('Not available.'))):
            self.get('label_pkginfo_' + name).set_text(text)
        self.get('textbuffer_pkginfo_readme').set_text(
            readme or _('Not available.'))
        dialog.present()

    #
    # Build options
    #

    def on_menuitem_setoptions_activate(self, widget):
        key = self.selected_key()
        if not key:
            return
        dialog = self.get('dialog_setoptions')
        dialog.set_title(_('Set options for %(pkg)s %(ver)s') % {
            'pkg': key[0], 'ver': key[1]})
        self.get('entry_setoptions').set_text(self.queue.options(key))
        dialog.show()

    def on_button_setoptions_ok_clicked(self, widget):
        try:
            self.queue.set_options(
                self.selected_key(), self.get('entry_setoptions').get_text())
        except ValueError:
            self.get('messagedialog_setoptionserror').show()
        else:
            self.get('dialog_setoptions').hide()

    #
    # Executing the pending actions
    #

    def on_toolbutton_exec_clicked(self, widget):
        if self.job or not self.queue:
            return
        if not self.config.dependencies or not self.queue.to_build():
            self.show_summary(None)
            return
        output = bytearray()

        def exited(status):
            cancelled = self.job.cancelled
            self.job = None
            self.get('dialog_wait').hide()
            if cancelled:
                return
            try:
                names = parse_dependencies(
                    status, output.decode('utf-8', 'replace'))
            except DependencyError as error:
                self.show_dependency_error(error)
            else:
                self.show_summary(names)
        self.job = Process(dependency_command(self.queue), output.extend,
                           exited, env=dependency_environment())
        self.get('dialog_wait').show()

    def on_dialog_wait_delete_event(self, widget, event):
        self.cancel_job()
        return True

    def show_dependency_error(self, error):
        if error.missing:
            message = _('%(d)s appears to be a missing dependency and it is not available as a SlackBuild. Install it with GSlapt and try again. If you cannot find a package in GSlapt, you might have to disable dependencies or do some manual tweaking.') % {'d': error.missing}
        else:
            message = '%s\n\n%s' % (
                _('There was an error while looking for dependencies.'), error)
        self.get('label_depmissing').set_text(message)
        self.get('dialog_depmissing').show()

    def on_button_depmissing_tryagain_clicked(self, widget):
        self.get('dialog_depmissing').hide()
        self.on_toolbutton_exec_clicked(None)

    def show_summary(self, install_order):
        self.tasks = make_tasks(self.queue, self.repository, install_order)
        self.ls_summary.clear()
        for task in self.tasks:
            if task.dependency:
                text = _('%(pkg)s %(pkgver)s is going to be installed as a dependency')
            elif task.action == Action.INSTALL:
                text = _('%(pkg)s %(pkgver)s is going to be installed')
            elif task.action == Action.REINSTALL:
                text = _('%(pkg)s %(pkgver)s is going to be reinstalled')
            else:
                text = _('%(pkg)s %(pkgver)s is going to be removed')
            self.ls_summary.append((
                text % {'pkg': task.name, 'pkgver': task.version},
                task.name, task.version, task.action))
        self.get('dialog_summary').show()

    def on_button_summary_apply_clicked(self, widget):
        self.get('dialog_summary').hide()
        if self.job:
            return
        # they can be rearranged by dragging them
        order = [(row[1], row[2], row[3]) for row in self.ls_summary]
        self.tasks.sort(key=lambda task: order.index(
            (task.name, task.version, task.action)))
        self.terminal.reset(True, True)
        self.get('button_exec_cancel').set_sensitive(True)
        self.get('dialog_exec').show()
        self.start_pulse('progressbar_exec')
        self.job = Transaction(
            make_steps(self.tasks, self.logs), self.step_started,
            self.show_output, self.transaction_finished)
        self.job.start()

    def step_started(self, step, index, total):
        package = '%s-%s' % (step.task.name, step.task.version)
        text = {
            Phase.DOWNLOAD: _('Downloading source files for'),
            Phase.BUILD: _('Compiling'),
            Phase.REMOVE: _('Removing'),
        }[step.phase]
        self.get('label_exec').set_text('%s %s...' % (text, package))
        self.get('progressbar_execoverall').set_fraction(index / total)

    def show_output(self, data):
        # it comes from a pipe and not a tty, so nothing has added the \r
        self.terminal.feed(data.replace(b'\n', b'\r\n'))

    def on_button_exec_cancel_clicked(self, widget):
        # The dialog stays until everything has really stopped
        widget.set_sensitive(False)
        self.cancel_job()

    def on_dialog_exec_delete_event(self, widget, event):
        # Also from the Escape key. Stopping has to be explicit.
        return True

    def transaction_finished(self, result):
        self.job = None
        self.stop_pulse('progressbar_exec')
        self.get('dialog_exec').hide()
        self.queue.clear()
        self.show_packages()
        if result.outcome == Outcome.SUCCESS:
            self.get('messagedialog_success').show()
        elif result.outcome == Outcome.CANCELLED:
            self.get('messagedialog_canceled').show()
        else:
            self.show_failure(result)

    def show_failure(self, result):
        task = result.step.task
        text = {
            Phase.DOWNLOAD: _('There was an error while downloading source files for %(pkg)s %(pkgver)s. All pending actions will be purged from the processing queue.'),
            Phase.BUILD: _('There was an error while compiling %(pkg)s %(pkgver)s. All pending actions will be purged from the processing queue. You can review the log file for any errors during compiling.'),
            Phase.REMOVE: _('There was an error while removing %(pkg)s %(pkgver)s. All pending actions will be purged from the processing queue.'),
        }[result.step.phase]
        self.get('label_pkginstallerror').set_text(
            text % {'pkg': task.name, 'pkgver': task.version})
        self.failed_log = clean_output(result.output)
        self.get('dialog_pkglog').set_title('%s %s-%s' % (
            _('Build log for'), task.name, task.version))
        self.get('dialog_pkginstallerror').show()

    def on_button_pkginstallerror_log_clicked(self, widget):
        self.get('dialog_pkginstallerror').hide()
        self.show_log(self.failed_log)

    #
    # Logs
    #

    def show_log(self, text):
        self.get('textbuffer_pkglog').set_text(text)
        self.get('dialog_pkglog').present()

    def fill_loglist(self):
        self.ls_loglist.clear()
        for entry in self.logs.entries():
            self.ls_loglist.append(entry)

    def selected_log(self):
        model, iterator = \
            self.get('treeview_loglist').get_selection().get_selected()
        return tuple(model[iterator]) if iterator else None

    def on_menuitem_logs_activate(self, widget):
        self.fill_loglist()
        self.get('dialog_loglist').show()

    def on_button_loglist_view_clicked(self, widget):
        entry = self.selected_log()
        if not entry:
            return
        try:
            text = self.logs.read(*entry)
        except OSError:
            text = _('Error reading log file.')
        self.get('dialog_loglist').hide()
        self.get('dialog_pkglog').set_title(
            '%s %s' % (_('Build log for'), '-'.join(filter(None, entry))))
        self.show_log(text)

    def on_button_loglist_del_clicked(self, widget):
        entry = self.selected_log()
        if not entry:
            return
        try:
            self.logs.delete(*entry)
        except OSError as error:
            print('sourcery: %s' % error, file=sys.stderr)
        self.fill_loglist()

    def on_treeview_loglist_key_release_event(self, widget, event):
        if event.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self.on_button_loglist_view_clicked(None)
        elif event.keyval in (Gdk.KEY_Delete, Gdk.KEY_KP_Delete):
            self.on_button_loglist_del_clicked(None)

    #
    # Preferences
    #

    def on_menuitem_prefs_activate(self, widget):
        dialog = self.get('dialog_prefs')
        if dialog.get_visible():  # don't lose what has been changed in it
            dialog.present()
            return
        config = SlaptSrcConfig(self.paths.slaptsrcrc)
        self.ls_sources.clear()
        for source in config.sources:
            self.ls_sources.append((source,))
        self.get('entry_workingdir').set_text(config.builddir)
        self.get('checkbutton_prefs_deps').set_active(self.config.dependencies)
        dialog.show()

    def on_button_prefs_apply_clicked(self, widget):
        config = SlaptSrcConfig(self.paths.slaptsrcrc)
        config.sources = [row[0] for row in self.ls_sources]
        # slapt-src does not work without one
        builddir = self.get('entry_workingdir').get_text().strip()
        config.builddir = builddir or config.builddir
        self.config.dependencies = \
            self.get('checkbutton_prefs_deps').get_active()
        changed = config.changed
        self.get('dialog_prefs').hide()
        try:
            if changed:
                config.write()
            self.config.write()
        except OSError as error:
            self.show_error(str(error))
            return
        if changed:
            self.get('dialog_ask_for_update').show()

    def show_error(self, message):
        dialog = Gtk.MessageDialog(
            transient_for=self.window, modal=True, text=message,
            message_type=Gtk.MessageType.ERROR, buttons=Gtk.ButtonsType.OK)
        dialog.connect('response', lambda *args: dialog.destroy())
        dialog.show()

    def on_button_source_add_clicked(self, widget):
        entry = self.get('entry_add_source')
        entry.set_text('')
        entry.grab_focus()
        self.get('dialog_add_source').show()

    def on_button_add_source_add_clicked(self, widget):
        source = self.get('entry_add_source').get_text().strip()
        if source:
            self.ls_sources.append((source,))
        self.get('dialog_add_source').hide()

    def selected_source(self):
        model, iterator = \
            self.get('treeview_sources').get_selection().get_selected()
        return model[iterator] if iterator else None

    def on_button_source_edit_clicked(self, widget):
        row = self.selected_source()
        if row:
            entry = self.get('entry_edit_source')
            entry.set_text(row[0])
            entry.grab_focus()
            self.get('dialog_edit_source').show()

    def on_button_edit_source_apply_clicked(self, widget):
        row = self.selected_source()
        source = self.get('entry_edit_source').get_text().strip()
        if row and source:
            row[0] = source
        self.get('dialog_edit_source').hide()

    def on_button_source_del_clicked(self, widget):
        row = self.selected_source()
        if row:
            self.ls_sources.remove(row.iter)

    def on_button_clear_cache_clicked(self, widget):
        self.run_job(['slapt-src', '--clean'], 'dialog_clear_cache',
                     'progressbar_clear_cache', self.cache_cleared)

    def cache_cleared(self, status):
        if status != 0:
            self.show_error(_('There was an error while clearing the cache.'))

    def on_button_clear_cache_cancel_clicked(self, widget):
        self.cancel_job()

    def on_dialog_clear_cache_delete_event(self, widget, event):
        self.cancel_job()
        return True


def main():
    try:
        locale.setlocale(locale.LC_ALL, '')
    except locale.Error as error:
        print('sourcery: %s' % error, file=sys.stderr)
    # Gtk.Builder uses the one of the C library
    locale.bindtextdomain('sourcery', LOCALE_DIR)
    locale.bind_textdomain_codeset('sourcery', 'UTF-8')
    gettext.bindtextdomain('sourcery', LOCALE_DIR)
    gettext.textdomain('sourcery')

    if not Gtk.init_check(sys.argv)[0]:
        print('sourcery: cannot open display', file=sys.stderr)
        return 1
    app = Sourcery()
    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signum, app.quit)
    app.start()
    Gtk.main()
    return 0
