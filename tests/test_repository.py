import http.client
import os
from unittest import mock

from sourcerylib.repository import (
    LogDirectory, Repository, SlackBuild, clean_output, fetch_info,
    installed_packages, parse_data)

from .util import SystemTestCase, make_data


class RepositoryTest(SystemTestCase):

    def test_parse(self):
        sb = next(parse_data(make_data(['app'])))
        self.assertEqual(sb.key, ('app', '1.0'))
        self.assertEqual(sb.description, 'app (test package)')
        self.assertEqual(sb.files, ('app.SlackBuild', 'README', 'slack-desc'))
        self.assertEqual(sb.requires, ('lib',))

    def test_parse_without_final_newline(self):
        self.assertEqual(len(list(parse_data('SLACKBUILD NAME: x'))), 1)

    def test_duplicates(self):
        repo = Repository([SlackBuild('a', '1', 'first'),
                           SlackBuild('a', '1', 'second'),
                           SlackBuild('a', '2')])
        self.assertEqual(len(repo), 2)
        self.assertEqual(repo.get('a', '1').description, 'first')
        self.assertEqual(repo.find('a').version, '1')
        self.assertIsNone(repo.find('b'))

    def test_search(self):
        repo = Repository([SlackBuild('Foo', '1', 'a thing', location='games/Foo/'),
                           SlackBuild('c++x', '1', 'other'),
                           SlackBuild('xfoo', '1', 'other')])

        def search(text):
            return [sb.name for sb in repo.search(text)]
        self.assertEqual(search(''), ['Foo', 'c++x', 'xfoo'])
        self.assertEqual(search('foo'), ['Foo', 'xfoo'])
        self.assertEqual(search('^foo'), ['Foo'])
        self.assertEqual(search('THING'), ['Foo'])
        self.assertEqual(search('^games/'), ['Foo'])
        self.assertEqual(search('c++'), ['c++x'])  # not a valid expression

    def test_installed_packages(self):
        for name in ('a-b-1.0-x86_64-1gv', 'c-2-noarch-1', 'garbage'):
            self.write('packages/' + name, '')
        self.assertEqual(installed_packages(self.paths.packages), {'a-b', 'c'})
        self.assertEqual(installed_packages(self.path('nothing')), set())

    def test_fetch_info(self):
        os.mkdir(self.path('foo'))
        self.write('foo/slack-desc', '# x\n   |---|\nfoo: foo (Foo)\nfoo:\n'
                                     'foo: It does things\nfoo:\n')
        with open(self.path('foo/README'), 'wb') as f:
            f.write('café'.encode('latin-1'))
        url = 'file://%s/' % self.tmp
        sb = SlackBuild('foo', '1', '', url, 'foo/', ('README', 'slack-desc'))
        self.assertEqual(fetch_info(sb),
                         ('foo (Foo)\n\nIt does things', 'café'))
        # not listed, not there, and not a URL
        for args in ((url, 'foo/', ()), (url, 'bar/', ('README',)),
                     ('', '', ('README',))):
            self.assertEqual(
                fetch_info(SlackBuild('foo', '1', '', *args)), (None, None))

    def test_broken_download(self):
        sb = SlackBuild('foo', '1', '', 'http://x/', 'foo/', ('README',))
        for error in (http.client.IncompleteRead(b'x', 5),
                      http.client.InvalidURL('x'), TimeoutError()):
            with self.subTest(error), \
                    mock.patch('urllib.request.urlopen', side_effect=error):
                self.assertEqual(fetch_info(sb), (None, None))


class LogTest(SystemTestCase):

    def test_logs(self):
        logs = LogDirectory(self.paths.logs)
        self.assertEqual(logs.entries(), [])
        os.mkdir(self.paths.logs)
        self.write('logs/a-b-1.0', 'text')
        self.write('logs/nodash', '')
        self.assertEqual(logs.entries(), [('a-b', '1.0'), ('nodash', '')])
        self.assertEqual(logs.read('a-b', '1.0'), 'text')
        logs.delete('a-b', '1.0')
        logs.delete('nodash', '')
        logs.delete('nodash', '')
        self.assertEqual(logs.entries(), [])
        self.assertEqual(os.path.dirname(logs.path('../x', '1')),
                         self.paths.logs)

    def test_clean_output(self):
        self.assertEqual(clean_output(b'a\r\n 0%\b\b\b50%\n1\r2\nx'),
                         'a\n50%\n2\nx')
        self.assertEqual(clean_output(b'\x1b[31mred\x1b[0m\0'), 'red')
        self.assertEqual(clean_output(b'\x1b(B\x1b[mx\x1b]0;title\x07y'), 'xy')
        # one bad line must not affect the others
        self.assertEqual(clean_output(b'caf\xe9\n' + '‘x’'.encode()),
                         'caf\xe9\n‘x’')
