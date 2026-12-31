import os

from sourcerylib.config import SlaptSrcConfig, SourceryConfig

from .util import SystemTestCase


class SourceryConfigTest(SystemTestCase):

    def load(self, text):
        self.write('sourcery.conf', text)
        return SourceryConfig(self.paths.config)

    def test_missing_file(self):
        config = SourceryConfig(self.path('nothing'))
        self.assertTrue(config.dependencies)
        self.assertIsNone(config.window_size)

    def test_invalid_files(self):
        for text in ('garbage', '[Sourcery]\ndependencies = perhaps\n',
                     '[Window]\nwidth = big\nheight = 1\n',
                     '[Window]\nwidth = 0\nheight = 0\n'):
            with self.subTest(text):
                config = self.load(text)
                self.assertTrue(config.dependencies)
                self.assertIsNone(config.window_size)

    def test_write(self):
        config = self.load('[Sourcery]\ndependencies = True\n')
        config.dependencies = False
        config.window_size = (640, 480)
        config.write()
        config = SourceryConfig(self.paths.config)
        self.assertFalse(config.dependencies)
        self.assertEqual(config.window_size, (640, 480))


class SlaptSrcConfigTest(SystemTestCase):

    def test_read(self):
        config = SlaptSrcConfig(self.paths.slaptsrcrc)
        self.assertEqual(config.sources, ['file:///a/', 'file:///b/'])
        self.assertEqual(config.data_file, self.path('build/slackbuilds_data'))
        self.assertFalse(config.changed)

    def test_write(self):
        config = SlaptSrcConfig(self.paths.slaptsrcrc)
        config.sources = ['file:///c/']
        config.builddir = '/x'
        self.assertTrue(config.changed)
        config.write()
        self.assertFalse(config.changed)
        self.assertEqual(sorted(self.read('slapt-srcrc').splitlines()),
                         ['BUILDDIR=/x', 'PKGEXT=txz', 'SOURCE=file:///c/'])

    def test_remove_all_sources(self):
        config = SlaptSrcConfig(self.paths.slaptsrcrc)
        config.sources = []
        config.write()
        self.assertEqual(SlaptSrcConfig(self.paths.slaptsrcrc).sources, [])

    def test_missing_file(self):
        os.remove(self.paths.slaptsrcrc)
        config = SlaptSrcConfig(self.paths.slaptsrcrc)
        self.assertEqual(config.builddir, '/usr/src/slapt-src')
        config.sources = ['file:///c/']
        config.write()
        self.assertEqual(SlaptSrcConfig(self.paths.slaptsrcrc).sources,
                         ['file:///c/'])
