"""What the user has asked for, and the commands that make it happen."""

import enum
import os
import re
import shlex
from dataclasses import dataclass


class Action(enum.IntEnum):
    NONE = 0
    INSTALL = 1
    REINSTALL = 2
    REMOVE = 3


class Phase(enum.Enum):
    DOWNLOAD = 'download'
    BUILD = 'build'
    REMOVE = 'remove'


def parse_options(text):
    """Turn 'A=1 B="x y"' into a dict. Raises ValueError if it's not valid."""
    options = {}
    for word in shlex.split(text):
        name, sep, value = word.partition('=')
        if not sep or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name):
            raise ValueError(word)
        options[name] = value
    return options


class ActionQueue:
    """Pending actions and build options, by (name, version).

    It is independent of what is displayed, so it is not affected by searches.
    """

    def __init__(self):
        self._actions = {}
        self._options = {}

    def __len__(self):
        return len(self._actions)

    def get(self, key):
        return self._actions.get(key, Action.NONE)

    def set(self, key, action):
        if action == Action.NONE:
            self._actions.pop(key, None)
            self._options.pop(key, None)
            return
        # only one version of a package can be installed
        for other in [k for k in self._actions if k[0] == key[0] and k != key]:
            self.set(other, Action.NONE)
        self._actions[key] = action

    def options(self, key):
        return self._options.get(key, '')

    def set_options(self, key, text):
        text = text.strip()
        parse_options(text)
        if text:
            self._options[key] = text
        else:
            self._options.pop(key, None)

    def clear(self):
        self._actions.clear()
        self._options.clear()

    def items(self):
        return list(self._actions.items())

    def keep_only(self, available):
        """Forget about whatever available(key) is not true for."""
        for key in [k for k in self._actions if not available(k)]:
            self.set(key, Action.NONE)

    def to_build(self):
        """What needs its dependencies.

        That includes what is already installed: a newer version can have more
        dependencies.
        """
        return [k for k, a in self._actions.items()
                if a in (Action.INSTALL, Action.REINSTALL)]


@dataclass(frozen=True)
class Task:
    name: str
    version: str
    action: Action
    options: str = ''
    dependency: bool = False

    @property
    def target(self):
        """How slapt-src wants it."""
        return target(self.name, self.version)


def target(name, version):
    return '%s:%s' % (name, version) if version else name


def dependency_command(queue):
    """A command that prints what has to be built, in the right order."""
    return ['slapt-src', '-t', '-i'] + [
        target(*key) for key in queue.to_build()]


def dependency_environment():
    """The messages that are parsed below must not be translated."""
    return dict(os.environ, LC_ALL='C', LANGUAGE='')


class DependencyError(Exception):
    """missing is the name of the missing package, if that was the reason."""

    def __init__(self, output, missing=None):
        super().__init__(output)
        self.missing = missing


def parse_dependencies(status, output):
    """Names of the packages to install, from the dependency_command output."""
    # %README% is not a package. It means that the README has more information.
    for missing in re.findall(r'^Missing slackbuild: \S+ requires (\S+)',
                              output, re.MULTILINE):
        if missing != '%README%':
            raise DependencyError(output, missing)
    names = re.findall(r'^INSTALL: (\S+)', output, re.MULTILINE)
    if status != 0 or not names:
        raise DependencyError(output.strip())
    return names


def make_tasks(queue, repository, install_order=None):
    """List what will be done.

    install_order has the names from parse_dependencies, or is None if
    dependencies should not be handled.
    """
    requested = dict(queue.to_build())  # name: version
    if install_order is None:
        install_order = list(requested)
    tasks = []
    for name in install_order:
        version = requested.pop(name, None)
        dependency = version is None
        if dependency:
            found = repository.find(name)
            version = found.version if found else ''
        action = Action.INSTALL if dependency else queue.get((name, version))
        tasks.append(Task(name, version, action,
                          queue.options((name, version)), dependency))
    for (name, version), action in queue.items():
        if action == Action.REMOVE or name in requested:
            tasks.append(Task(name, version, action,
                              queue.options((name, version))))
    return tasks


@dataclass(frozen=True)
class Step:
    """One command to run."""

    task: Task
    phase: Phase
    argv: tuple
    env: dict = None
    log: str = None
    append: bool = False


def make_steps(tasks, logs):
    """The commands for a list of tasks, with logs being a LogDirectory."""
    steps = []
    for task in tasks:
        if task.action == Action.REMOVE:
            steps.append(Step(task, Phase.REMOVE, (
                'slapt-get', '-y', '--remove', '--no-dep', task.name)))
            continue
        env = dict(os.environ, **parse_options(task.options))
        log = logs.path(task.name, task.version)
        steps.append(Step(task, Phase.DOWNLOAD, (
            'slapt-src', '-y', '-n', '-f', task.target), env, log))
        steps.append(Step(task, Phase.BUILD, (
            'slapt-src', '-y', '-n', '-i', task.target), env, log, True))
    return steps
