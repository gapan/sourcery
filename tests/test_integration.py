"""Tests with the real slapt-src and slapt-get.
They update the cache and install and remove a package, so they only run when
SOURCERY_INTEGRATION=1, and that should only be set in a disposable system.
"""

import os
import subprocess
import unittest

from sourcerylib.actions import (
    Action, ActionQueue, DependencyError, dependency_command,
    dependency_environment, make_steps, make_tasks, parse_dependencies)
from sourcerylib.config import Paths, SlaptSrcConfig
from sourcerylib.repository import (
    LogDirectory, Repository, clean_output, installed_packages)
from sourcerylib.runner import Outcome, Process, Transaction

from .util import wait_for

PACKAGE = os.environ.get('SOURCERY_TEST_PACKAGE', 'sl')


def run(argv, env=None):
    output, status = bytearray(), []
    Process(argv, output.extend, status.append, env=env)
    wait_for(lambda: status, 300)
    return status[0], output.decode('utf-8', 'replace')


@unittest.skipUnless(os.environ.get('SOURCERY_INTEGRATION') == '1',
                     'SOURCERY_INTEGRATION is not 1')
class IntegrationTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.paths = Paths()
        status, output = run(['slapt-src', '-u'])
        assert status == 0, output
        cls.repo = Repository.load(
            SlaptSrcConfig(cls.paths.slaptsrcrc).data_file)

    def test_same_list_as_slapt_src(self):
        listed = subprocess.run(['slapt-src', '--list'], check=True,
                                stdout=subprocess.PIPE).stdout.decode()
        self.assertEqual(
            set(listed.splitlines()),
            {'%s:%s - %s' % (sb.name, sb.version, sb.description)
             for sb in self.repo})

    def test_same_search_as_slapt_src(self):
        for text in ('editor', '^lib', 'PYTHON', 'games/'):
            with self.subTest(text):
                listed = subprocess.run(
                    ['slapt-src', '-s', text], stdout=subprocess.PIPE
                ).stdout.decode().splitlines()
                found = {'%s:%s' % sb.key for sb in self.repo.search(text)}
                self.assertEqual(
                    {line.partition(' - ')[0] for line in listed}, found)

    def test_dependencies(self):
        """Every SlackBuild has a plan that ends with it, or an error."""
        plans = errors = 0
        for sb in list(self.repo)[::40]:
            queue = ActionQueue()
            queue.set(sb.key, Action.INSTALL)
            result = run(dependency_command(queue), dependency_environment())
            try:
                names = parse_dependencies(*result)
            except DependencyError as error:
                self.assertTrue(error.missing, (sb.name, error))
                errors += 1
            else:
                self.assertEqual(names[-1], sb.name)
                plans += 1
        self.assertTrue(plans and errors, (plans, errors))

    def execute(self, action):
        queue = ActionQueue()
        queue.set(self.repo.find(PACKAGE).key, action)
        results = []
        Transaction(make_steps(make_tasks(queue, self.repo),
                               LogDirectory(self.paths.logs)),
                    lambda *args: None, lambda data: None, results.append
                    ).start()
        wait_for(lambda: results, 600)
        self.assertEqual(results[0].outcome, Outcome.SUCCESS,
                         clean_output(results[0].output))
        return PACKAGE in installed_packages(self.paths.packages)

    def test_install_reinstall_remove(self):
        self.assertTrue(self.execute(Action.INSTALL))
        log = LogDirectory(self.paths.logs).read(
            PACKAGE, self.repo.find(PACKAGE).version)
        self.assertIn('Fetching', log)
        self.assertNotIn('\b', log)
        self.assertTrue(self.execute(Action.REINSTALL))
        self.assertFalse(self.execute(Action.REMOVE))
