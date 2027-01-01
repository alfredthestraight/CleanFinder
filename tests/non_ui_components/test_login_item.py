import os
import plistlib
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from src.non_ui_components import login_item
from src.non_ui_components.configurations_manager import ConfigurationsManager
from src.shared.locations import CONFIG_FILE_PATH

INSTALLED = '/Applications/CleanFinder.app'


class TestInstalledAppPath(unittest.TestCase):
    def path_for(self, executable, frozen=True):
        with patch.object(sys, 'frozen', frozen, create=True), \
                patch.object(sys, 'executable', executable):
            return login_item.installed_app_path()

    def test_only_an_app_in_an_applications_folder_counts(self):
        home_app = os.path.expanduser('~/Applications/CleanFinder.app')
        for app in (INSTALLED, home_app):
            self.assertEqual(app, self.path_for(app + '/Contents/MacOS/CleanFinder'))
        self.assertIsNone(self.path_for('/Users/x/dist/CleanFinder.app/Contents/MacOS/CleanFinder'))
        self.assertIsNone(self.path_for(INSTALLED + '/Contents/MacOS/CleanFinder', frozen=False))


class TestUpdateLoginItem(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, True)
        self.plist = os.path.join(self.tmp_dir, 'LaunchAgents', 'x.plist')
        patcher = patch.object(login_item, 'LAUNCH_AGENT_PATH', self.plist)
        patcher.start()
        self.addCleanup(patcher.stop)

    def update(self, enabled, app_path=INSTALLED):
        with patch.object(login_item, 'installed_app_path', return_value=app_path):
            login_item.update_login_item(enabled)

    def test_on_writes_it_once_and_off_deletes_it(self):
        self.update(True)
        with open(self.plist, 'rb') as f:
            content = plistlib.load(f)
        self.assertEqual(['/usr/bin/open', '-g', INSTALLED, '--args', '--background'],
                         content['ProgramArguments'])
        self.assertTrue(content['RunAtLoad'])
        os.utime(self.plist, (1, 1))
        self.update(True)
        self.assertEqual(1, os.path.getmtime(self.plist), 'rewritten without a change')
        self.update(False)
        self.assertFalse(os.path.exists(self.plist))
        self.update(False)

    def test_a_moved_app_updates_it(self):
        self.update(True)
        self.update(True, '/Users/x/Applications/CleanFinder.app')
        with open(self.plist, 'rb') as f:
            self.assertIn('/Users/x/Applications/CleanFinder.app',
                          plistlib.load(f)['ProgramArguments'])

    def test_not_installed_changes_nothing(self):
        self.update(True, None)
        self.assertFalse(os.path.exists(self.plist))
        self.update(True)
        self.update(False, None)
        self.assertTrue(os.path.exists(self.plist))


class TestOption(unittest.TestCase):
    def test_on_by_default_also_for_an_older_config_file(self):
        import json
        tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp_dir, True)
        with open(CONFIG_FILE_PATH) as f:
            config = json.load(f)
        config.pop('START_AT_LOGIN', None)
        path = os.path.join(tmp_dir, 'config.json')
        with open(path, 'w') as f:
            json.dump(config, f)
        manager = ConfigurationsManager(path)
        self.assertTrue(manager.START_AT_LOGIN)
        self.assertEqual('Y', manager.get(['START_AT_LOGIN']))
        manager.set_attr(['START_AT_LOGIN'], 'N')
        self.assertFalse(manager.START_AT_LOGIN)
        self.assertIn(['START_AT_LOGIN'],
                      [s.get('config_keys_path') for s in manager.get_user_styles_config()])


if __name__ == '__main__':
    unittest.main()
