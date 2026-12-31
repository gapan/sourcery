"""Running commands without blocking the user interface.

Everything here happens in the GLib main loop, with callbacks, and there are no
threads. The only exception is run_in_thread(), for functions that can only
block. Those must never touch GTK.
"""

import enum
import os
import signal
import subprocess
import threading
from dataclasses import dataclass

from gi.repository import GLib

from .actions import Phase, Step


def run_in_thread(function, callback):
    """Call function in a thread, then callback(result) in the main loop."""
    def target():
        GLib.idle_add(callback, function())
    threading.Thread(target=target, daemon=True).start()


class Process:
    """A command with its own process group, so it can be cancelled completely.

    on_output(bytes) gets stdout and stderr, and on_exit(status) is called once,
    always from the main loop and after all of the output. The status is
    negative if the command was killed by a signal, and 127 if it can't run.
    """

    CHUNK = 65536
    KILL_TIMEOUT = 3000  # ms between asking politely and SIGKILL

    def __init__(self, argv, on_output, on_exit, env=None, answer_no=False):
        self.cancelled = False
        self._on_output = on_output
        self._on_exit = on_exit
        self._output_watch = 0
        self._kill_timeout = 0
        self._yes = None
        self._popen = None
        stdin = subprocess.DEVNULL
        try:
            if answer_no:
                # Some SlackBuilds ask questions, e.g. Eterm offers to download
                # libast if it's missing. It's better to answer "no" and have
                # it fail, than to wait for an answer forever.
                self._yes = subprocess.Popen(
                    ['yes', 'n'], stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                stdin = self._yes.stdout
            self._popen = subprocess.Popen(
                argv, stdin=stdin, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, bufsize=0, env=env,
                start_new_session=True)
        except OSError as error:
            self._stop_yes()
            GLib.idle_add(self._failed_to_start, '%s\n' % error)
            return
        if self._yes:
            self._yes.stdout.close()
        self._fd = self._popen.stdout.fileno()
        os.set_blocking(self._fd, False)
        # Low priority: a command that prints a lot must not freeze the window
        self._output_watch = GLib.io_add_watch(
            self._fd, GLib.PRIORITY_DEFAULT_IDLE,
            GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR,
            self._output_ready)
        GLib.child_watch_add(
            GLib.PRIORITY_DEFAULT_IDLE, self._popen.pid, self._exited)

    @property
    def running(self):
        return self._popen is not None and self._popen.returncode is None

    def cancel(self):
        """Stop the command. on_exit will still be called."""
        if self.cancelled:
            return
        self.cancelled = True
        if self.running:
            self._signal(signal.SIGTERM)
            self._kill_timeout = GLib.timeout_add(
                self.KILL_TIMEOUT, self._kill_timed_out)

    def kill(self):
        """Stop the command immediately, for when the application exits."""
        self.cancelled = True
        if self.running:
            self._signal(signal.SIGKILL)
        self._stop_yes()

    def _failed_to_start(self, message):
        self._on_output(message.encode())
        self._on_exit(127)
        return GLib.SOURCE_REMOVE

    def _signal(self, signum):
        try:
            os.killpg(self._popen.pid, signum)
        except (ProcessLookupError, PermissionError):
            pass

    def _kill_timed_out(self):
        self._kill_timeout = 0
        self._signal(signal.SIGKILL)
        return GLib.SOURCE_REMOVE

    def _read(self):
        """Returns False if there is nothing more to read for now."""
        try:
            data = os.read(self._fd, self.CHUNK)
        except BlockingIOError:
            return False
        if data:
            self._on_output(data)
        return bool(data)

    def _output_ready(self, fd, condition):
        if self._read() or not condition & (
                GLib.IOCondition.HUP | GLib.IOCondition.ERR):
            return GLib.SOURCE_CONTINUE
        self._output_watch = 0
        return GLib.SOURCE_REMOVE

    def _exited(self, pid, wait_status):
        # GLib has already reaped it, so subprocess must not try to
        self._popen.returncode = os.waitstatus_to_exitcode(wait_status)
        if self._kill_timeout:
            GLib.source_remove(self._kill_timeout)
            self._kill_timeout = 0
        if self.cancelled:
            # whatever ignored the SIGTERM
            self._signal(signal.SIGKILL)
        # Get what is left in the pipe. Don't wait for it to close: a daemon
        # that the command left behind could keep it open forever.
        for _ in range(64):
            if not self._read():
                break
        if self._output_watch:
            GLib.source_remove(self._output_watch)
            self._output_watch = 0
        self._popen.stdout.close()
        self._stop_yes()
        self._on_exit(self._popen.returncode)

    def _stop_yes(self):
        if self._yes:
            self._yes.stdout.close()
            self._yes.kill()
            self._yes.wait()
            self._yes = None


class Outcome(enum.Enum):
    SUCCESS = 'success'
    FAILED = 'failed'
    CANCELLED = 'cancelled'


@dataclass(frozen=True)
class Result:
    outcome: Outcome
    step: Step = None  # the one that failed or was cancelled
    output: bytes = b''  # of that step


class Transaction:
    """Runs steps one after the other, until one fails or it is cancelled."""

    def __init__(self, steps, on_step, on_output, on_finished):
        self._steps = list(steps)
        self._on_step = on_step
        self._on_output = on_output
        self._on_finished = on_finished
        self._index = -1
        self._process = None
        self._log = None
        self._output = bytearray()

    def start(self):
        self._next()

    def cancel(self):
        self._process.cancel()

    def kill(self):
        self._process.kill()

    def _next(self):
        self._index += 1
        if self._index == len(self._steps):
            self._on_finished(Result(Outcome.SUCCESS))
            return
        step = self._steps[self._index]
        self._output.clear()
        self._log = self._open_log(step)
        self._on_step(step, self._index, len(self._steps))
        self._process = Process(step.argv, self._got_output, self._step_exited,
                                env=step.env,
                                answer_no=step.phase == Phase.BUILD)

    def _open_log(self, step):
        if not step.log:
            return None
        try:
            os.makedirs(os.path.dirname(step.log), exist_ok=True)
            return open(step.log, 'ab' if step.append else 'wb', buffering=0)
        except OSError as error:
            self._got_output(('%s\n' % error).encode())
            return None

    def _got_output(self, data):
        self._output += data
        if self._log:
            try:
                self._log.write(data)
            except OSError:  # disk full: the build will find out by itself
                self._log.close()
                self._log = None
        self._on_output(data)

    def _step_exited(self, status):
        if self._log:
            self._log.close()
            self._log = None
        if self._process.cancelled:
            outcome = Outcome.CANCELLED
        elif status != 0:
            outcome = Outcome.FAILED
        else:
            self._next()
            return
        self._on_finished(Result(
            outcome, self._steps[self._index], bytes(self._output)))
