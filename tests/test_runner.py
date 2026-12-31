import os
import threading
import time

from sourcerylib.actions import Action, Phase, Step, Task
from sourcerylib.runner import Outcome, Process, Transaction, run_in_thread

from .util import SystemTestCase, process_exists, wait_for


class ProcessTest(SystemTestCase):

    def run_process(self, script, **kwargs):
        self.output = bytearray()
        self.statuses = []
        return Process(['bash', '-c', script], self.output.extend,
                       self.statuses.append, **kwargs)

    def finish(self):
        wait_for(lambda: self.statuses)
        self.assertEqual(len(self.statuses), 1)
        return self.statuses[0]

    def test_output_and_status(self):
        self.run_process('echo out; echo err >&2; exit 3')
        self.assertEqual(self.finish(), 3)
        self.assertEqual(self.output, b'out\nerr\n')

    def test_lots_of_output_is_complete(self):
        self.run_process('head -c 5000000 /dev/zero')
        self.assertEqual(self.finish(), 0)
        self.assertEqual(len(self.output), 5000000)

    def test_missing_command(self):
        self.output, self.statuses = bytearray(), []
        Process(['/nonexistent/x'], self.output.extend, self.statuses.append,
                answer_no=True)
        self.assertEqual(self.statuses, [])  # not before the constructor ends
        self.assertEqual(self.finish(), 127)
        self.assertIn(b'nonexistent', self.output)

    def test_answers(self):
        self.run_process('read a; read b; echo $a$b', answer_no=True)
        self.finish()
        self.assertEqual(self.output, b'nn\n')

    def test_no_answers(self):
        self.run_process('read a || echo eof')
        self.finish()
        self.assertEqual(self.output, b'eof\n')

    def test_cancel(self):
        process = self.run_process('sleep 60 & echo $!; wait')
        wait_for(lambda: self.output.endswith(b'\n'))
        process.cancel()
        process.cancel()
        self.assertLess(self.finish(), 0)
        self.assertFalse(process.running)
        wait_for(lambda: not process_exists(int(self.output)))

    def test_cancel_what_ignores_sigterm(self):
        process = self.run_process(
            'trap "" TERM; echo $$; while :; do sleep 0.1; done')
        process.KILL_TIMEOUT = 200
        wait_for(lambda: self.output.endswith(b'\n'))
        process.cancel()
        self.assertEqual(self.finish(), -9)
        self.assertFalse(process_exists(int(self.output)))

    def test_daemon_left_behind(self):
        # it keeps the pipe open, but that must not be waited for
        start = time.monotonic()
        self.run_process('sleep 8 & echo done')
        self.assertEqual(self.finish(), 0)
        self.assertLess(time.monotonic() - start, 5)
        self.assertEqual(self.output, b'done\n')

    def test_many_do_not_leak(self):
        before = len(os.listdir('/proc/self/fd'))
        for _ in range(50):
            self.run_process('echo x', answer_no=True)
            self.assertEqual(self.finish(), 0)
        self.assertLessEqual(len(os.listdir('/proc/self/fd')), before + 2)

    def test_thread_calls_back_in_the_main_loop(self):
        calls = []
        run_in_thread(
            threading.get_ident,
            lambda ident: calls.append((ident, threading.get_ident())))
        wait_for(lambda: calls)
        worker, main = calls[0]
        self.assertEqual(main, threading.get_ident())
        self.assertNotEqual(worker, main)


class TransactionTest(SystemTestCase):

    def run_transaction(self, *scripts):
        task = Task('x', '1', Action.INSTALL)
        self.started, self.results = [], []
        self.output = bytearray()
        log = os.path.join(self.paths.logs, 'x-1')
        transaction = Transaction(
            [Step(task, Phase.BUILD, ('bash', '-c', script), None, log, i > 0)
             for i, script in enumerate(scripts)],
            lambda step, index, total: self.started.append(index),
            self.output.extend, self.results.append)
        transaction.start()
        return transaction

    def finish(self):
        wait_for(lambda: self.results)
        self.assertEqual(len(self.results), 1)
        return self.results[0]

    def test_success(self):
        self.run_transaction('echo 1', 'echo 2')
        self.assertEqual(self.finish().outcome, Outcome.SUCCESS)
        self.assertEqual(self.output, b'1\n2\n')
        self.assertEqual(self.read('logs/x-1'), '1\n2\n')

    def test_stops_at_failure(self):
        self.run_transaction('echo 1', 'echo 2; exit 1', 'echo 3')
        result = self.finish()
        self.assertEqual(result.outcome, Outcome.FAILED)
        self.assertEqual(result.output, b'2\n')
        self.assertEqual(self.started, [0, 1])

    def test_cancel(self):
        transaction = self.run_transaction('echo 1; sleep 60', 'echo 2')
        wait_for(lambda: self.output)
        transaction.cancel()
        self.assertEqual(self.finish().outcome, Outcome.CANCELLED)
        self.assertEqual(self.started, [0])

    def test_unwritable_log(self):
        self.write('logs', 'this is not a directory')
        self.run_transaction('echo 1')
        self.assertEqual(self.finish().outcome, Outcome.SUCCESS)
        self.assertIn(b'1\n', self.output)
