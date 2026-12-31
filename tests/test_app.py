"""Tests of the user interface. They need a display, see "make check"."""

import os
import re
import threading
import unittest
from unittest import mock

import gi
gi.require_version('Gtk', '3.0')
from gi.repository import GLib, Gtk  # noqa: E402

HAVE_DISPLAY = Gtk.init_check([])[0]

from sourcerylib import app as app_module  # noqa: E402
from sourcerylib.actions import Action  # noqa: E402
from sourcerylib.config import SlaptSrcConfig, SourceryConfig  # noqa: E402

from .util import (  # noqa: E402
    NAMES, SystemTestCase, make_data, process_exists, wait_for)


@unittest.skipUnless(HAVE_DISPLAY, 'no display')
class AppTest(SystemTestCase):

    def setUp(self):
        super().setUp()
        # Anything that GTK complains about is a bug
        self.messages = []

        def log_writer(level, fields, n_fields, data):
            text = GLib.log_writer_format_fields(level, fields, False)
            if level <= GLib.LogLevelFlags.LEVEL_WARNING and \
                    'IBUS' not in text:
                self.messages.append(text)
            return GLib.LogWriterOutput.HANDLED
        self.addCleanup(lambda: self.assertEqual(self.messages, []))
        if not hasattr(AppTest, 'writer_messages'):
            AppTest.writer_messages = None
            GLib.log_set_writer_func(
                lambda *args: AppTest.current_writer(*args), None)
        AppTest.current_writer = staticmethod(log_writer)

    def start(self):
        self.app = app_module.Sourcery(self.paths)
        self.addCleanup(self.close)
        self.app.start()
        self.settle()
        return self.app

    def close(self):
        if self.app.job:
            self.app.job.kill()
        for name in list(self.app.pulses):
            self.app.stop_pulse(name)
        # Not Gtk.Window.list_toplevels(): it includes the window that GTK uses
        # for tooltips, and GTK crashes if that is destroyed
        for name in self.window_ids():
            self.app.get(name).destroy()
        self.settle()

    def window_ids(self):
        with open(os.path.join(app_module.DATA_DIR, 'sourcery.ui')) as f:
            return re.findall(r'class="Gtk\w*(?:Dialog|Window)" id="(\w+)"',
                              f.read())

    def settle(self):
        while Gtk.events_pending():
            Gtk.main_iteration()

    def visible(self, name):
        return self.app.get(name).get_visible()

    def wait_visible(self, name):
        wait_for(lambda: self.visible(name))
        self.settle()

    def click(self, name):
        widget = self.app.get(name)
        self.assertTrue(widget.is_sensitive(), name)
        if isinstance(widget, Gtk.MenuItem):
            widget.activate()
        elif isinstance(widget, Gtk.ToolButton):
            widget.emit('clicked')
        else:
            widget.clicked()
        self.settle()

    def names(self):
        return [row[1] for row in self.app.ls_pkg]

    def mark(self, name, action):
        self.app.select((name, '1.0'))
        self.click('menuitem_' + action)

    def execute(self, *marks):
        for name, action in marks:
            self.mark(name, action)
        self.click('toolbutton_exec')
        self.wait_visible('dialog_summary')

    def buffer(self, name):
        buffer = self.app.get(name)
        return buffer.get_text(*buffer.get_bounds(), True)

    # Package list

    def test_list(self):
        self.install('lib')
        app = self.start()
        self.assertEqual(self.names(), list(NAMES))
        self.assertEqual([row[1] for row in app.ls_pkg if row[4]], ['lib'])
        self.assertIn(str(len(NAMES)), app.get('label_statusbar').get_text())

    def test_search_keeps_pending_and_sorting(self):
        app = self.start()
        self.mark('plain', 'install')
        app.ls_pkg.set_sort_column_id(1, Gtk.SortType.DESCENDING)
        app.entry_search.set_text('^fail')
        app.entry_search.activate()
        self.assertEqual(self.names(), ['failfetch', 'failbuild'])
        self.assertIsNone(app.selected_key())
        app.entry_search.set_text('no such thing')
        app.entry_search.activate()
        self.assertEqual(self.names(), [])
        app.on_entry_search_icon_release(
            app.entry_search, Gtk.EntryIconPosition.PRIMARY, None)
        self.assertEqual(self.names(), sorted(NAMES, reverse=True))
        icon = next(row[0] for row in app.ls_pkg if row[1] == 'plain')
        self.assertEqual(icon, app.icons.actions[Action.INSTALL])

    def test_menus(self):
        self.install('lib')
        app = self.start()

        def enabled():
            return {n for n in ('unmark', 'install', 'reinstall', 'remove',
                                'setoptions', 'getinfo')
                    if app.get('menuitem_' + n).get_sensitive()}
        self.assertEqual(enabled(), set())
        self.assertFalse(app.get('toolbutton_exec').get_sensitive())
        app.select(('lib', '1.0'))
        self.assertEqual(enabled(), {'reinstall', 'remove', 'getinfo'})
        self.mark('lib', 'remove')
        self.assertEqual(enabled(), {'unmark', 'reinstall', 'getinfo'})
        self.mark('plain', 'install')
        self.assertEqual(enabled(), {'unmark', 'setoptions', 'getinfo'})
        self.assertTrue(app.get('toolbutton_exec').get_sensitive())
        self.click('menuitem_unmarkall')
        self.assertEqual(enabled(), {'install', 'getinfo'})
        self.assertFalse(app.get('toolbutton_exec').get_sensitive())

    def test_context_menu(self):
        app = self.start()
        app.select(('plain', '1.0'))
        self.assertTrue(app.tv_pkg.emit('popup-menu'))
        self.settle()
        self.assertTrue(app.menu_pkgaction.get_visible())
        app.menu_pkgaction.popdown()
        # because it was not a real key press
        self.messages = [m for m in self.messages
                         if 'no trigger event' not in m]

    def test_unreadable_data(self):
        os.remove(self.path('build/slackbuilds_data'))
        app = self.start()
        self.assertTrue(self.visible('dialog_firstrun'))
        # the main window must appear, whichever way it is closed
        app.on_dialog_firstrun_delete_event(None, None)
        self.assertTrue(self.visible('sourcery'))

    def test_first_run_updates(self):
        os.remove(self.path('build/slackbuilds_data'))
        self.start()
        self.click('button_firstrun_create')
        wait_for(lambda: not self.app.job)
        self.assertEqual(self.calls(), ['slapt-src -u'])

    # Execution

    def test_install_with_dependencies(self):
        app = self.start()
        self.mark('app', 'install')
        self.click('menuitem_setoptions')
        app.get('entry_setoptions').set_text('OPT="a b"')
        self.click('button_setoptions_ok')
        self.execute()
        self.assertEqual([(r[1], r[2]) for r in app.ls_summary],
                         [('lib', '1.0'), ('app', '1.0')])
        self.click('button_summary_apply')
        self.wait_visible('messagedialog_success')
        self.assertEqual(self.calls(), [
            'slapt-src -t -i app:1.0',
            'slapt-src -y -n -f lib:1.0', 'slapt-src -y -n -i lib:1.0',
            'slapt-src -y -n -f app:1.0', 'slapt-src -y -n -i app:1.0'])
        self.assertFalse(self.visible('dialog_exec'))
        self.assertEqual([r[1] for r in app.ls_pkg if r[4]], ['app', 'lib'])
        self.assertEqual(len(app.queue), 0)
        self.assertEqual(self.read('logs/app-1.0'),
                         'Fetching app\nBuilding app with OPT=a b\n')
        # the terminal has it too
        wait_for(lambda: re.search(r'(?m)^Building app with OPT=a b\s*$',
                                   app.terminal.get_text(None, None)[0]))

    def test_rearranged_tasks(self):
        self.install('lib')
        app = self.start()
        self.execute(('plain', 'install'), ('lib', 'remove'))
        app.ls_summary.swap(*[row.iter for row in app.ls_summary])
        self.click('button_summary_apply')
        self.wait_visible('messagedialog_success')
        self.assertEqual(self.calls()[1:], [
            'slapt-get -y --remove --no-dep lib',
            'slapt-src -y -n -f plain:1.0', 'slapt-src -y -n -i plain:1.0'])

    def test_without_dependencies(self):
        self.write('sourcery.conf', '[Sourcery]\ndependencies = False\n')
        self.start()
        self.execute(('app', 'install'))
        self.assertEqual(self.calls(), [])
        self.assertEqual(len(self.app.ls_summary), 1)

    def test_summary_cancel_keeps_pending(self):
        app = self.start()
        self.execute(('app', 'install'), ('lib', 'install'))
        self.click('button_summary_cancel')
        self.assertFalse(self.visible('dialog_summary'))
        self.assertEqual(len(app.queue), 2)

    def test_close_while_looking_for_dependencies(self):
        app = self.start()
        self.mark('app', 'install')
        with mock.patch.dict(os.environ, FAKE_SLOW_DEPS='1'):
            self.click('toolbutton_exec')
        app.get('dialog_wait').close()
        wait_for(lambda: not app.job)
        self.settle()
        self.assertFalse(self.visible('dialog_wait'))
        self.assertFalse(self.visible('dialog_depmissing'))
        self.assertFalse(self.visible('dialog_summary'))
        # and it still works
        self.click('toolbutton_exec')
        self.wait_visible('dialog_summary')

    def test_reinstall_with_new_dependency(self):
        self.install('app')
        app = self.start()
        self.execute(('app', 'reinstall'))
        self.assertEqual([(t.name, t.action) for t in app.tasks],
                         [('lib', Action.INSTALL), ('app', Action.REINSTALL)])

    def test_missing_dependency(self):
        app = self.start()
        # one that is fine afterwards must not hide the error
        self.mark('needsmissing', 'install')
        self.mark('plain', 'install')
        self.click('toolbutton_exec')
        self.wait_visible('dialog_depmissing')
        self.assertIn('nosuchpkg', app.get('label_depmissing').get_text())
        self.assertFalse(self.visible('dialog_wait'))

    def test_failed_download(self):
        app = self.start()
        self.execute(('failfetch', 'install'), ('plain', 'install'))
        self.click('button_summary_apply')
        self.wait_visible('dialog_pkginstallerror')
        self.assertIn('failfetch', app.get('label_pkginstallerror').get_text())
        self.assertFalse(any('plain' in c for c in self.calls()[1:]))
        self.assertEqual(len(app.queue), 0)

    def test_failed_build(self):
        self.start()
        self.execute(('failbuild', 'install'))
        self.click('button_summary_apply')
        self.wait_visible('dialog_pkginstallerror')
        self.click('button_pkginstallerror_log')
        self.assertIn('it is broken', self.buffer('textbuffer_pkglog'))

    def test_remove(self):
        self.install('lib')
        app = self.start()
        self.execute(('lib', 'remove'))
        self.click('button_summary_apply')
        self.wait_visible('messagedialog_success')
        self.assertEqual(self.calls(), ['slapt-get -y --remove --no-dep lib'])
        self.assertFalse(any(row[4] for row in app.ls_pkg))

    def test_failed_removal_is_reported(self):
        self.install('stuck')
        self.start()
        self.execute(('stuck', 'remove'))
        self.click('button_summary_apply')
        self.wait_visible('dialog_pkginstallerror')
        self.assertFalse(self.visible('messagedialog_success'))

    def test_questions_do_not_block(self):
        self.start()
        self.execute(('asks', 'install'))
        self.click('button_summary_apply')
        self.wait_visible('messagedialog_success')
        self.assertIn('answer: n', self.read('logs/asks-1.0'))

    def test_cancel(self):
        app = self.start()
        self.execute(('slow', 'install'))
        self.click('button_summary_apply')
        wait_for(lambda: os.path.exists(self.path('pid'))
                 and self.read('pid').strip())
        pid = int(self.read('pid'))
        # it's not possible to hide it, or to close the main window
        self.assertTrue(app.on_dialog_exec_delete_event(None, None))
        with mock.patch.object(Gtk, 'main_quit') as main_quit:
            app.on_sourcery_delete_event(None, None)
        main_quit.assert_not_called()
        self.click('button_exec_cancel')
        self.assertFalse(self.visible('messagedialog_canceled'))
        self.wait_visible('messagedialog_canceled')
        self.assertFalse(process_exists(pid))
        self.assertIsNone(app.job)

    def test_quit_stops_everything(self):
        """This is what happens for SIGTERM."""
        app = self.start()
        self.execute(('slow', 'install'))
        self.click('button_summary_apply')
        wait_for(lambda: os.path.exists(self.path('pid'))
                 and self.read('pid').strip())
        with mock.patch.object(Gtk, 'main_quit') as main_quit:
            app.quit()
        main_quit.assert_called_once()
        wait_for(lambda: not process_exists(int(self.read('pid'))))
        wait_for(lambda: app.job is None)

    # Everything else

    def test_update(self):
        self.start()
        self.write('build/slackbuilds_data', make_data(['new']))
        self.app.get('toolbutton_update').emit('clicked')
        self.assertTrue(self.visible('dialog_cacheupdate'))
        wait_for(lambda: self.names() == ['new'])
        self.assertFalse(self.visible('dialog_cacheupdate'))

    def test_update_forgets_old_versions(self):
        app = self.start()
        self.mark('plain', 'install')
        self.mark('lib', 'install')
        self.write('build/slackbuilds_data',
                   make_data(['lib']) + make_data(['plain'], '2.0'))
        app.refresh()
        self.assertEqual(app.queue.items(), [(('lib', '1.0'), Action.INSTALL)])

    def test_failed_update(self):
        self.start()
        with mock.patch.dict(os.environ, FAKE_FAIL_UPDATE='1'):
            self.click('toolbutton_update')
        self.wait_visible('dialog_errorcache')

    def test_cancel_update(self):
        self.start()
        with mock.patch.dict(os.environ, FAKE_SLOW_UPDATE='1'):
            self.click('toolbutton_update')
        self.click('button_cacheupdate_cancel')
        wait_for(lambda: not self.visible('dialog_cacheupdate'))
        self.assertIsNone(self.app.job)
        self.assertFalse(self.visible('dialog_errorcache'))

    def test_info(self):
        app = self.start()
        app.select(('app', '1.0'))
        self.click('menuitem_getinfo')
        self.wait_visible('dialog_pkginfo')
        self.assertFalse(self.visible('dialog_fetchpkginfo'))
        self.assertEqual(app.get('label_pkginfo_deps').get_text(), 'lib')

    def test_info_closed_while_downloading(self):
        app = self.start()
        app.select(('app', '1.0'))
        closed, done = threading.Event(), []

        def fetch_info(slackbuild):
            closed.wait(10)
            GLib.timeout_add(100, done.append, True)
            return None, None
        with mock.patch.object(app_module, 'fetch_info', fetch_info):
            self.click('menuitem_getinfo')
            self.assertTrue(self.visible('dialog_fetchpkginfo'))
            app.on_dialog_fetchpkginfo_delete_event(None, None)
            closed.set()
            wait_for(lambda: done)
        self.assertFalse(self.visible('dialog_pkginfo'))

    def test_invalid_options(self):
        app = self.start()
        self.mark('plain', 'install')
        self.click('menuitem_setoptions')
        app.get('entry_setoptions').set_text('nonsense')
        self.click('button_setoptions_ok')
        self.assertTrue(self.visible('messagedialog_setoptionserror'))
        app.get('messagedialog_setoptionserror').response(Gtk.ResponseType.OK)
        self.assertFalse(self.visible('messagedialog_setoptionserror'))
        self.assertTrue(self.visible('dialog_setoptions'))

    def test_preferences(self):
        app = self.start()
        self.click('menuitem_prefs')
        self.click('button_source_edit')  # nothing is selected
        self.click('button_source_del')
        self.click('button_source_add')
        app.get('entry_add_source').set_text(' file:///c/ ')
        self.click('button_add_source_add')
        app.get('treeview_sources').get_selection().select_path(0)
        self.click('button_source_edit')
        app.get('entry_edit_source').set_text('file:///z/')
        self.click('button_edit_source_apply')
        app.get('treeview_sources').get_selection().select_path(1)
        self.click('button_source_del')
        app.get('checkbutton_prefs_deps').set_active(False)
        self.click('button_prefs_apply')
        self.assertEqual(SlaptSrcConfig(self.paths.slaptsrcrc).sources,
                         ['file:///z/', 'file:///c/'])
        self.assertFalse(SourceryConfig(self.paths.config).dependencies)
        self.assertTrue(self.visible('dialog_ask_for_update'))

    def test_unchanged_preferences(self):
        self.start()
        before = self.read('slapt-srcrc')
        self.click('menuitem_prefs')
        self.click('button_prefs_apply')
        self.assertEqual(self.read('slapt-srcrc'), before)
        self.assertFalse(self.visible('dialog_ask_for_update'))

    def test_logs(self):
        os.mkdir(self.paths.logs)
        self.write('logs/a-b-1.0', 'the log')
        self.write('logs/nodash', '')
        app = self.start()
        self.click('menuitem_logs')
        self.assertEqual(len(app.ls_loglist), 2)
        selection = app.get('treeview_loglist').get_selection()
        selection.select_path(1)
        self.click('button_loglist_del')
        self.assertEqual(os.listdir(self.paths.logs), ['a-b-1.0'])
        selection.select_path(0)
        self.click('button_loglist_view')
        self.assertEqual(self.buffer('textbuffer_pkglog'), 'the log')

    def test_quit_saves_window_size(self):
        app = self.start()
        app.config.window_size = (654, 321)
        with mock.patch.object(Gtk, 'main_quit') as main_quit:
            self.click('imagemenuitem_exit')
        main_quit.assert_called_once()
        self.assertEqual(SourceryConfig(self.paths.config).window_size,
                         (654, 321))

    def test_all_dialogs(self):
        """Show everything, so that GTK can complain about it."""
        app = self.start()
        ids = self.window_ids()
        self.assertGreater(len(ids), 20)
        for name in ids:
            app.get(name).show()
            self.settle()
            if name != 'sourcery':
                app.get(name).hide()
