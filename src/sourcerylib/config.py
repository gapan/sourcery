"""Configuration files and the locations of everything on the system."""

import configparser
import os
import shutil
import tempfile
from dataclasses import dataclass

from textconfig import TextConfig


@dataclass(frozen=True)
class Paths:
    """System locations. The tests replace them with temporary ones."""

    config: str = '/etc/sourcery.conf'
    slaptsrcrc: str = '/etc/slapt-get/slapt-srcrc'
    packages: str = '/var/log/packages'
    logs: str = '/var/log/sourcery'


def write_atomically(path, text):
    """Replace the contents of a file, so that it is never left half written."""
    path = os.path.realpath(path)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.sourcery-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(text)
        if os.path.exists(path):
            shutil.copymode(path, tmp)
        else:
            os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


class SourceryConfig:
    """The settings of sourcery itself."""

    def __init__(self, path):
        self.path = path
        self.dependencies = True
        self.window_size = None
        parser = configparser.RawConfigParser()
        try:
            parser.read(path, encoding='utf-8')
        except (configparser.Error, UnicodeDecodeError):
            return
        try:
            self.dependencies = parser.getboolean(
                'Sourcery', 'dependencies', fallback=True)
        except ValueError:
            pass
        try:
            width = parser.getint('Window', 'width', fallback=0)
            height = parser.getint('Window', 'height', fallback=0)
        except ValueError:
            return
        if width > 0 and height > 0:
            self.window_size = (width, height)

    def write(self):
        lines = ['[Sourcery]', 'dependencies = %s' % self.dependencies, '']
        if self.window_size:
            lines += ['[Window]', 'width = %d' % self.window_size[0],
                      'height = %d' % self.window_size[1], '']
        write_atomically(self.path, '\n'.join(lines))


class SlaptSrcConfig:
    """The sources and the build directory in the slapt-srcrc file."""

    DEFAULT_BUILDDIR = '/usr/src/slapt-src'

    def __init__(self, path):
        self.path = path
        try:
            config = TextConfig(path).configopts
        except FileNotFoundError:
            config = {}
        self.sources = self._get_all(config, 'SOURCE')
        builddir = self._get_all(config, 'BUILDDIR')
        self.builddir = builddir[0] if builddir else self.DEFAULT_BUILDDIR
        self._saved = self._values()

    @staticmethod
    def _get_all(config, option):
        values = (value.strip() for value in config.get(option, []))
        return [value for value in values if value]

    def _values(self):
        return list(self.sources), self.builddir

    @property
    def data_file(self):
        """The database that slapt-src --update writes."""
        return os.path.join(self.builddir, 'slackbuilds_data')

    @property
    def changed(self):
        return self._values() != self._saved

    def write(self):
        """Write the file, keeping all other options (but not comments)."""
        if not os.path.exists(self.path):
            write_atomically(self.path, '')
        config = TextConfig(self.path)
        for option, values in (('BUILDDIR', [self.builddir]),
                               ('SOURCE', self.sources)):
            if option in config.configopts:
                config.remove_all(option)
            for value in values:
                config.add(option, value)
        config.write()
        self._saved = self._values()
