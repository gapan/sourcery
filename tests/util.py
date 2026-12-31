"""Things that more than one test needs."""

import os
import tempfile
import time
import unittest
from unittest import mock

from gi.repository import GLib

from sourcerylib.config import Paths

from . import HERE

NAMES = ('app', 'lib', 'plain', 'needsmissing', 'failfetch', 'failbuild',
         'slow', 'asks', 'stuck')


def make_data(names, version='1.0'):
    return ''.join('''SLACKBUILD NAME: {0}
SLACKBUILD SOURCEURL: file:///nonexistent/
SLACKBUILD LOCATION: misc/{0}/
SLACKBUILD FILES: {0}.SlackBuild README slack-desc
SLACKBUILD VERSION: {1}
SLACKBUILD REQUIRES: {2}
SLACKBUILD SHORT DESCRIPTION: {0} (test package)

'''.format(name, version, 'lib' if name == 'app' else '') for name in names)


def wait_for(condition, timeout=15):
    """Run the main loop until the condition is true."""
    context = GLib.MainContext.default()
    end = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > end:
            raise AssertionError('timeout')
        if not context.iteration(False):
            time.sleep(0.005)


def process_exists(pid):
    try:
        with open('/proc/%d/stat' % pid) as f:
            return f.read().rpartition(')')[2].split()[0] != 'Z'
    except OSError:
        return False


class SystemTestCase(unittest.TestCase):
    """Has a temporary system, and the commands in tests/bin."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.paths = Paths(
            config=self.path('sourcery.conf'),
            slaptsrcrc=self.path('slapt-srcrc'),
            packages=self.path('packages'),
            logs=self.path('logs'))
        os.mkdir(self.paths.packages)
        os.mkdir(self.path('build'))
        self.write('slapt-srcrc', 'BUILDDIR=%s\nPKGEXT=txz\nSOURCE=file:///a/\n'
                   'SOURCE=file:///b/\n' % self.path('build'))
        self.write('build/slackbuilds_data', make_data(NAMES))
        self.write('calls', '')
        env = mock.patch.dict(os.environ, {
            'PATH': os.path.join(HERE, 'bin') + ':' + os.environ['PATH'],
            'FAKE_CALLS': self.path('calls'),
            'FAKE_PID': self.path('pid'),
            'FAKE_PACKAGES': self.paths.packages})
        env.start()
        self.addCleanup(env.stop)

    def path(self, name):
        return os.path.join(self.tmp, name)

    def write(self, name, text):
        with open(self.path(name), 'w') as f:
            f.write(text)

    def read(self, name):
        with open(self.path(name)) as f:
            return f.read()

    def calls(self):
        return self.read('calls').splitlines()

    def install(self, name):
        self.write('packages/%s-1.0-noarch-1' % name, '')
