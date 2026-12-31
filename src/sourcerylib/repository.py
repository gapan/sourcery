"""The available SlackBuilds, the installed packages and the build logs."""

import http.client
import os
import re
import urllib.request
from dataclasses import dataclass


@dataclass(frozen=True)
class SlackBuild:
    name: str
    version: str
    description: str = ''
    sourceurl: str = ''
    location: str = ''
    files: tuple = ()
    requires: tuple = ()

    @property
    def key(self):
        return self.name, self.version


def decode(data):
    """Decode text that is UTF-8 most of the time.

    If it's not, only the lines that need it are read as something else.
    """
    def decode_line(line):
        try:
            return line.decode('utf-8')
        except UnicodeDecodeError:
            return line.decode('latin-1')
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError:
        return '\n'.join(map(decode_line, data.split(b'\n')))


def parse_data(text):
    """Yield the SlackBuilds in the text of a slackbuilds_data file."""
    fields = {}
    # the empty line at the end makes sure that the last one is included
    for line in text.split('\n') + ['']:
        if line.startswith('SLACKBUILD '):
            key, _, value = line[len('SLACKBUILD '):].partition(':')
            fields[key] = value.strip()
        elif not line.strip() and fields:
            if fields.get('NAME'):
                yield SlackBuild(
                    name=fields['NAME'],
                    version=fields.get('VERSION', ''),
                    description=fields.get('SHORT DESCRIPTION', ''),
                    sourceurl=fields.get('SOURCEURL', ''),
                    location=fields.get('LOCATION', ''),
                    files=tuple(fields.get('FILES', '').split()),
                    requires=tuple(
                        fields.get('REQUIRES', '').replace(',', ' ').split()))
            fields = {}


class Repository:
    """All available SlackBuilds, by (name, version)."""

    def __init__(self, slackbuilds=()):
        self._by_key = {}
        self._by_name = {}
        for sb in slackbuilds:
            # The same version can be in more than one source. The first one
            # is what slapt-src uses.
            self._by_key.setdefault(sb.key, sb)
            self._by_name.setdefault(sb.name, sb)

    @classmethod
    def load(cls, path):
        with open(path, 'rb') as f:
            return cls(parse_data(decode(f.read())))

    def __len__(self):
        return len(self._by_key)

    def __iter__(self):
        return iter(self._by_key.values())

    def get(self, name, version):
        return self._by_key.get((name, version))

    def find(self, name):
        """The SlackBuild with that name, whatever its version, or None."""
        return self._by_name.get(name)

    def search(self, text):
        """Search like slapt-src does, in names, locations and descriptions.

        The text is a regular expression, if it is a valid one. Things like c++
        are searched for literally.
        """
        text = text.strip()
        if not text:
            return list(self)
        try:
            pattern = re.compile(text, re.IGNORECASE)
        except re.error:
            pattern = re.compile(re.escape(text), re.IGNORECASE)
        return [sb for sb in self
                if pattern.search(sb.name) or pattern.search(sb.location)
                or pattern.search(sb.description)]


def installed_packages(directory):
    """The names of all installed packages."""
    try:
        files = os.listdir(directory)
    except OSError:
        return set()
    # name-version-arch-build
    return {f.rsplit('-', 3)[0] for f in files if f.count('-') >= 3}


def fetch_text(slackbuild, filename, timeout=30):
    """Download a file of a SlackBuild. Returns None if there isn't any."""
    if filename not in slackbuild.files:
        return None
    url = slackbuild.sourceurl + slackbuild.location + filename
    try:
        with urllib.request.urlopen(url, timeout=timeout) as f:
            return decode(f.read())
    except (OSError, ValueError, http.client.HTTPException):
        # OSError includes URLError and timeouts
        return None


def parse_slack_desc(text, name):
    """The lines of the description in a slack-desc file."""
    prefix = name + ':'
    return '\n'.join(line[len(prefix):].strip() for line in text.splitlines()
                     if line.startswith(prefix)).strip()


def fetch_info(slackbuild):
    """Download (slack-desc, README). Either is None if not available."""
    desc = fetch_text(slackbuild, 'slack-desc')
    if desc is not None:
        desc = parse_slack_desc(desc, slackbuild.name)
    return desc or None, fetch_text(slackbuild, 'README')


class LogDirectory:
    """The build logs, in files called name-version."""

    def __init__(self, directory):
        self.directory = directory

    def path(self, name, version):
        filename = '%s-%s' % (name, version) if version else name
        return os.path.join(self.directory, filename.replace('/', '_'))

    def entries(self):
        """(name, version) for each log."""
        try:
            files = sorted(os.listdir(self.directory))
        except OSError:
            return []
        entries = []
        for filename in files:
            name, _, version = filename.rpartition('-')
            entries.append((name, version) if name else (filename, ''))
        return entries

    def read(self, name, version):
        with open(self.path(name, version), 'rb') as f:
            return clean_output(f.read())

    def delete(self, name, version):
        try:
            os.remove(self.path(name, version))
        except FileNotFoundError:
            pass


# Escape sequences: window titles etc., colors etc., character sets, the rest
ESCAPES = re.compile(r'\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)'
                     r'|\[[0-?]*[ -/]*[@-~]|[ -/]+[0-~]|[0-Z\\^-~])')


def clean_output(data):
    """Turn terminal output into plain text.

    Progress indicators overwrite themselves with backspaces and carriage
    returns. Only what would be visible at the end is kept.
    """
    lines = []
    text = ESCAPES.sub('', decode(data).replace('\0', ''))
    for line in text.split('\n'):
        line = line.rstrip('\r').rpartition('\r')[2]
        if '\b' in line:
            chars = []
            for char in line:
                if char != '\b':
                    chars.append(char)
                elif chars:
                    chars.pop()
            line = ''.join(chars)
        lines.append(line)
    return '\n'.join(lines)
