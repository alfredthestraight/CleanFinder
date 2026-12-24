import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from src.non_ui_components.custom_actions import CustomAction, custom_actions_store
from src.non_ui_components.servers import ThreadsUiServer
from src.non_ui_components.uis_manager import UiWindowManager
from src.shared.vars import conf_manager as conf, threads_server


class TestCustomActionsSubmenu(unittest.TestCase):
    """"Custom actions" is a submenu directly below "New folder" in every context menu."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        patcher = patch.object(conf, 'save_config_to_file')
        patcher.start()
        self.addCleanup(patcher.stop)

        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, True)
        for name in ('a.txt', 'b.txt'):
            open(os.path.join(self.tmp_dir, name), 'w').close()

        self.actions_file = os.path.join(self.tmp_dir, 'actions.json')
        self.write_actions([{"name": "Do & go", "command": "true"}])
        path_patcher = patch.object(custom_actions_store, 'file_path', self.actions_file)
        path_patcher.start()
        self.addCleanup(path_patcher.stop)

        self.manager = UiWindowManager()
        self.manager.save_columns_sorting_scheme_per_path = lambda *a, **k: None
        threads_server.setdefault('s1', ThreadsUiServer(self.manager))
        window = self.manager.create_new_window(root_dir_path=self.tmp_dir)
        self.app.processEvents()
        self.delegate = window.file_explorer.context_menu_delegate

        def close_windows():
            for w in list(self.manager.windows):
                w.close()
            self.app.processEvents()
        self.addCleanup(close_windows)

    def write_actions(self, content):
        with open(self.actions_file, 'w') as f:
            f.write(content if isinstance(content, str) else json.dumps(content))

    def check_menu(self, items):
        # Populated twice because the menus are reused between right-clicks
        for _ in range(2):
            menu = self.delegate.populate_context_menu(
                clicked_on_empty_space=not items,
                clicked_item_name=items[0] if items else None,
                items_list=items)
        actions = menu.actions()
        labels = [action.text().strip() for action in actions]
        self.assertEqual(['New file', 'New folder', 'Custom actions', ''], labels[:4])
        self.assertTrue(actions[3].isSeparator())
        self.assertEqual(1, labels.count('New folder'))
        self.assertIs(self.delegate.custom_actions_submenu, actions[2].menu())
        return {a.text().strip(): a for a in actions[2].menu().actions() if not a.isSeparator()}

    def test_empty_space_disables_the_actions_but_not_edit(self):
        entries = self.check_menu([])
        self.assertEqual(['Do && go', 'Edit custom actions...'], list(entries))
        self.assertFalse(entries['Do && go'].isEnabled())
        self.assertTrue(entries['Edit custom actions...'].isEnabled())

    def test_clicking_runs_the_action_on_every_selected_item(self):
        for items in (['/x/a.txt'], ['/x/a.txt', '/x/b.txt']):
            entries = self.check_menu(items)
            with patch.object(self.delegate.file_exp_obj, 'run_custom_action') as run:
                entries['Do && go'].trigger()
            run.assert_called_once_with(CustomAction('Do & go', 'true'), items)

    def test_edits_show_up_and_a_broken_file_keeps_the_last_valid_actions(self):
        self.write_actions([{"name": "Other one", "command": "true"}])
        self.assertIn('Other one', self.check_menu(['a.txt']))
        self.write_actions('[{"name": ')
        entries = self.check_menu(['a.txt'])
        self.assertIn('Other one', entries)
        self.assertIn('Show error in actions file...', entries)
        self.write_actions([])
        self.assertEqual(['Edit custom actions...'], list(self.check_menu(['a.txt'])))


if __name__ == '__main__':
    unittest.main()
