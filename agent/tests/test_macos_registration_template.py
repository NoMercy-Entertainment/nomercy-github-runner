import json
from pathlib import Path
import runpy
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


TEMPLATE = Path(__file__).resolve().parents[2] / 'images/macos/template/register'


class MacRegistrationTemplateTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / 'reg'
        self.home = self.root / 'agent'
        self.home.mkdir(parents=True)
        (self.root / 'provider').write_text('github')
        self.register = runpy.run_path(str(TEMPLATE))['register']

    def test_replacement_clears_migrated_configuration_before_configure(self):
        (self.home / '.runner').write_text(json.dumps({'agentId': 2908}))
        (self.home / '.runner_migrated').write_text(json.dumps({'agentId': 2908}))
        for name in ('.credentials', '.credentials_migrated', '.credentials_rsaparams'):
            (self.home / name).write_text('old-test-credential')
        cache = self.root.parent / 'cache'
        cache.mkdir()
        sentinel = cache / 'keep'
        sentinel.write_text('cached-work')

        def configure(*args, **kwargs):
            # The upstream listener treats either file as an existing registration.
            if any((self.home / name).exists() for name in ('.runner', '.runner_migrated')):
                return SimpleNamespace(returncode=1, communicate=lambda **kw: ('already configured', None))
            self.assertFalse((self.home / '.credentials_migrated').exists())
            self.assertFalse((self.home / '.credentials_rsaparams').exists())
            (self.home / '.runner').write_text(json.dumps({'agentId': 2928}))
            return SimpleNamespace(returncode=0, communicate=lambda **kw: ('configured', None))

        with patch('subprocess.Popen', side_effect=configure) as command:
            result = self.register({'replace': True, 'url': 'https://example.invalid/org',
                                    'token': 'test-registration-token'}, self.root)
        self.assertEqual(result['registration_id'], '2928')
        self.assertEqual(command.call_count, 1)
        self.assertEqual(sentinel.read_text(), 'cached-work')

    def test_existing_registration_remains_unchanged_without_replace(self):
        (self.home / '.runner').write_text(json.dumps({'agentId': 2908}))
        migrated = self.home / '.runner_migrated'
        migrated.write_text('retained-migration')
        with patch('subprocess.Popen') as command:
            result = self.register({}, self.root)
        self.assertEqual(result['registration_id'], '2908')
        self.assertEqual(migrated.read_text(), 'retained-migration')
        command.assert_not_called()


if __name__ == '__main__':
    unittest.main()
