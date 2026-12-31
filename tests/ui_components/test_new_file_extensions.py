import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QWidget

from src.non_ui_components.configurations_manager import (
    DEFAULT_NEW_FILE_EXTENSIONS, ConfigurationsManager, clean_new_file_extensions)
from src.shared.locations import CONFIG_FILE_PATH
from src.shared.vars import conf_manager as conf
from src.ui_components.misc_widgets.context_menu import ContextMenuDelegate

NO_EXTENSION_LABEL = 'Default (no extension)'


class TestCleaningTheList(unittest.TestCase):

    def test_dots_spaces_repeats_and_unusable_entries(self):
        self.assertEqual(['md', 'tar.gz', 'py'],
                         clean_new_file_extensions(['.md', ' tar.gz ', 'md', '', '.', 5, None,
                                                    'a/b', 'py']))

    def test_an_empty_list_stays_empty(self):
        self.assertEqual([], clean_new_file_extensions([]))

    def test_something_that_is_not_a_list_gives_the_default(self):
        for value in ('txt', None, 3, {}):
            self.assertEqual(DEFAULT_NEW_FILE_EXTENSIONS, clean_new_file_extensions(value))


class TestReadingTheConfigFile(unittest.TestCase):

    def load(self, change):
        tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp_dir, True)
        with open(CONFIG_FILE_PATH) as f:
            config = json.load(f)
        change(config)
        path = os.path.join(tmp_dir, 'config.json')
        with open(path, 'w') as f:
            json.dump(config, f)
        return ConfigurationsManager(path)

    def test_the_list_is_read_from_the_file(self):
        manager = self.load(lambda c: c.update(NEW_FILE_EXTENSIONS=['md', 'txt']))
        self.assertEqual(['md', 'txt'], manager.NEW_FILE_EXTENSIONS)

    def test_a_file_from_before_this_option_gives_the_default(self):
        manager = self.load(lambda c: c.pop('NEW_FILE_EXTENSIONS', None))
        self.assertEqual(DEFAULT_NEW_FILE_EXTENSIONS, manager.NEW_FILE_EXTENSIONS)


class TableStandIn(QWidget):
    def __init__(self):
        super().__init__()
        self.created = []

    def create_new_file(self, filename_with_ext):
        self.created.append(filename_with_ext)


class TestNewFileSubmenu(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_the_submenu_follows_the_config_and_creates_that_type(self):
        table = TableStandIn()
        delegate = ContextMenuDelegate(table)
        for extensions in (['md', 'py'], ['txt'], []):
            with patch.object(conf, 'NEW_FILE_EXTENSIONS', extensions):
                delegate._repopulate_new_file_submenu()
            actions = delegate.new_file_submenu.actions()
            self.assertEqual(extensions + [NO_EXTENSION_LABEL],
                             [a.text().strip() for a in actions])
            table.created.clear()
            for action in actions[:-1]:
                action.trigger()
            self.assertEqual(['New_file.' + e for e in extensions], table.created)


if __name__ == '__main__':
    unittest.main()
