import unittest

from sourcerylib.actions import (
    Action, ActionQueue, DependencyError, Phase, dependency_command,
    make_steps, make_tasks, parse_dependencies, parse_options)
from sourcerylib.repository import LogDirectory, Repository, SlackBuild

APP, LIB, OLD = ('app', '1'), ('lib', '2'), ('old', '3')


class OptionsTest(unittest.TestCase):

    def test_valid(self):
        self.assertEqual(parse_options(''), {})
        self.assertEqual(
            parse_options(' A=1  B=x=y C="two words" D= '),
            {'A': '1', 'B': 'x=y', 'C': 'two words', 'D': ''})

    def test_invalid(self):
        for text in ('A', '=1', '1A=1', 'A="x', 'A = 1'):
            with self.subTest(text), self.assertRaises(ValueError):
                parse_options(text)


class QueueTest(unittest.TestCase):

    def test_unmark_forgets_options(self):
        queue = ActionQueue()
        queue.set(APP, Action.INSTALL)
        queue.set_options(APP, 'A=1')
        queue.set(APP, Action.NONE)
        self.assertEqual((len(queue), queue.options(APP)), (0, ''))

    def test_invalid_options_change_nothing(self):
        queue = ActionQueue()
        queue.set_options(APP, 'A=1')
        with self.assertRaises(ValueError):
            queue.set_options(APP, 'nonsense')
        self.assertEqual(queue.options(APP), 'A=1')

    def test_one_version_only(self):
        queue = ActionQueue()
        queue.set(('app', '1'), Action.INSTALL)
        queue.set(('app', '2'), Action.INSTALL)
        self.assertEqual(queue.items(), [(('app', '2'), Action.INSTALL)])


    def test_keep_only(self):
        queue = ActionQueue()
        for key in (APP, LIB):
            queue.set(key, Action.INSTALL)
            queue.set_options(key, 'A=1')
        queue.keep_only(lambda key: key == LIB)
        self.assertEqual(queue.items(), [(LIB, Action.INSTALL)])
        self.assertEqual((queue.options(APP), queue.options(LIB)),
                         ('', 'A=1'))


class DependenciesTest(unittest.TestCase):

    def test_order(self):
        self.assertEqual(
            parse_dependencies(0, 'INSTALL: lib\nINSTALL: app\n'),
            ['lib', 'app'])

    def test_missing(self):
        with self.assertRaises(DependencyError) as caught:
            parse_dependencies(1, 'Missing slackbuild: a requires b\nUnable')
        self.assertEqual(caught.exception.missing, 'b')

    def test_readme_is_not_a_package(self):
        self.assertEqual(parse_dependencies(
            0, 'Missing slackbuild: a requires %README%\nINSTALL: a\n'), ['a'])

    def test_other_errors(self):
        for status, output in ((1, 'Unable'), (0, ''), (1, 'INSTALL: a')):
            with self.assertRaises(DependencyError) as caught:
                parse_dependencies(status, output)
            self.assertIsNone(caught.exception.missing)


class TasksTest(unittest.TestCase):

    def setUp(self):
        self.repo = Repository([SlackBuild(*APP), SlackBuild(*LIB)])
        self.queue = ActionQueue()

    def tasks(self, order):
        return [(t.name, t.version, t.action, t.dependency)
                for t in make_tasks(self.queue, self.repo, order)]

    def test_dependencies_first(self):
        self.queue.set(OLD, Action.REMOVE)
        self.queue.set(APP, Action.INSTALL)
        self.assertEqual(dependency_command(self.queue),
                         ['slapt-src', '-t', '-i', 'app:1'])
        self.assertEqual(self.tasks(['lib', 'app']), [
            ('lib', '2', Action.INSTALL, True),
            ('app', '1', Action.INSTALL, False),
            ('old', '3', Action.REMOVE, False)])
        # making the list must not change what is pending
        self.assertEqual(len(self.queue), 2)

    def test_requested_dependency(self):
        self.queue.set(APP, Action.INSTALL)
        self.queue.set(LIB, Action.INSTALL)
        self.assertEqual(self.tasks(['lib', 'app']), [
            ('lib', '2', Action.INSTALL, False),
            ('app', '1', Action.INSTALL, False)])

    def test_dependencies_of_reinstalled(self):
        self.queue.set(APP, Action.REINSTALL)
        self.assertEqual(dependency_command(self.queue),
                         ['slapt-src', '-t', '-i', 'app:1'])
        self.assertEqual(self.tasks(['lib', 'app']), [
            ('lib', '2', Action.INSTALL, True),
            ('app', '1', Action.REINSTALL, False)])

    def test_unknown_dependency(self):
        self.queue.set(APP, Action.INSTALL)
        self.assertEqual(self.tasks(['unknown', 'app'])[0],
                         ('unknown', '', Action.INSTALL, True))

    def test_without_dependencies(self):
        self.queue.set(APP, Action.INSTALL)
        self.assertEqual(self.tasks(None),
                         [('app', '1', Action.INSTALL, False)])

    def test_steps(self):
        self.queue.set(APP, Action.REINSTALL)
        self.queue.set_options(APP, 'A=1')
        self.queue.set(OLD, Action.REMOVE)
        steps = make_steps(make_tasks(self.queue, self.repo),
                           LogDirectory('/logs'))
        self.assertEqual([(s.phase, ' '.join(s.argv)) for s in steps], [
            (Phase.DOWNLOAD, 'slapt-src -y -n -f app:1'),
            (Phase.BUILD, 'slapt-src -y -n -i app:1'),
            (Phase.REMOVE, 'slapt-get -y --remove --no-dep old')])
        self.assertEqual([s.log for s in steps],
                         ['/logs/app-1', '/logs/app-1', None])
        self.assertEqual(steps[1].env['A'], '1')
        self.assertIn('PATH', steps[1].env)
