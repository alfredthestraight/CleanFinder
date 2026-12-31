import os
import tempfile
import time
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from src.non_ui_components.configurations_manager import (
    SEARCH_ALL_ITEMS, SEARCH_FILES_ONLY, SEARCH_FOLDERS_ONLY)
from src.shared.vars import conf_manager as conf
from src.ui_components.misc_widgets.search_box_window import (
    SEARCH_CASE_SENSITIVE_CONFIG_KEY, SEARCH_CURRENT_DIR_ONLY_CONFIG_KEY,
    SEARCH_FILE_EXTENSIONS_CONFIG_KEY, SEARCH_ITEM_TYPE_CONFIG_KEY, SearchWindow_threaded,
    files_iterator, parse_extensions)

TIMEOUT_SECONDS = 5
DEFAULTS = {SEARCH_CASE_SENSITIVE_CONFIG_KEY: 'N', SEARCH_CURRENT_DIR_ONLY_CONFIG_KEY: 'N',
            SEARCH_ITEM_TYPE_CONFIG_KEY: SEARCH_ALL_ITEMS, SEARCH_FILE_EXTENSIONS_CONFIG_KEY: ''}


class TestParseExtensions(unittest.TestCase):

    def test_all_the_accepted_spellings(self):
        self.assertEqual(('.pdf', '.jpg', '.png', '.tar.gz'),
                         parse_extensions(' pdf, .JPG *.png,,tar.gz '))

    def test_nothing_typed_means_no_filter(self):
        for text in ('', '  ', ',', '.', '*.*'):
            self.assertEqual((), parse_extensions(text), text)


class SearchTypeTestCase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        # conf is a process-wide singleton: put back whatever a test changes.
        for key, default in DEFAULTS.items():
            self.addCleanup(conf.set_attr, key, conf.config.get(key, default))
            conf.set_attr(key, default)
        self.addCleanup(setattr, conf, 'save_config_to_file', conf.save_config_to_file)
        conf.save_config_to_file = lambda *a, **k: None

        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        self.root = tmp_dir.name
        os.makedirs(os.path.join(self.root, 'foo_dir', 'foo_sub.pdf'))
        for name in ('foo.pdf', 'foo.TXT', 'foopdf', 'other.PDF', 'foo_dir/inner.pdf',
                     'foo_dir/inner.tar.gz'):
            with open(os.path.join(self.root, name), 'w'):
                pass


class TestFilesIterator(SearchTypeTestCase):

    def found(self, *args, **kwargs):
        return set(files_iterator(self.root, *args, **kwargs))

    def test_all(self):
        self.assertEqual({'foo.pdf', 'foo.TXT', 'foopdf', 'foo_dir', 'foo_dir/inner.pdf',
                          'foo_dir/inner.tar.gz', 'foo_dir/foo_sub.pdf'}, self.found('foo'))

    def test_folders_only(self):
        self.assertEqual({'foo_dir', 'foo_dir/foo_sub.pdf'},
                         self.found('foo', item_type=SEARCH_FOLDERS_ONLY))

    def test_files_only(self):
        self.assertEqual({'foo.pdf', 'foo.TXT', 'foopdf', 'foo_dir/inner.pdf',
                          'foo_dir/inner.tar.gz'},
                         self.found('foo', item_type=SEARCH_FILES_ONLY))

    def test_current_dir_only(self):
        for item_type, expected in (
                (SEARCH_ALL_ITEMS, {'foo.pdf', 'foo.TXT', 'foopdf', 'foo_dir'}),
                (SEARCH_FOLDERS_ONLY, {'foo_dir'}),
                (SEARCH_FILES_ONLY, {'foo.pdf', 'foo.TXT', 'foopdf'})):
            with self.subTest(item_type):
                self.assertEqual(expected, self.found('foo', current_dir_only=True,
                                                      item_type=item_type))

    def test_extensions_ignore_case_even_in_a_case_sensitive_search(self):
        self.assertEqual({'foo.pdf', 'foo.TXT', 'foo_dir/inner.pdf'},
                         self.found('foo', case_sensitive=True, item_type=SEARCH_FILES_ONLY,
                                    extensions=('.pdf', '.txt')))

    def test_extension_with_a_dot_inside(self):
        self.assertEqual({'foo_dir/inner.tar.gz'},
                         self.found('', item_type=SEARCH_FILES_ONLY, extensions=('.tar.gz',)))

    def test_a_link_to_a_folder_is_a_folder_with_and_without_subfolders(self):
        os.symlink(os.path.join(self.root, 'foo_dir'), os.path.join(self.root, 'link'))
        for current_dir_only in (True, False):
            self.assertEqual({'link'}, self.found('link', current_dir_only=current_dir_only,
                                                  item_type=SEARCH_FOLDERS_ONLY))

    def test_an_unreadable_folder_gives_no_results(self):
        self.assertEqual([], list(files_iterator(self.root + '/missing', '',
                                                 current_dir_only=True)))


class TestSearchWindow(SearchTypeTestCase):

    def new_window(self):
        dialog = SearchWindow_threaded(self.root, None)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.quit_all_threads)
        return dialog

    def results(self, dialog):
        deadline = time.time() + TIMEOUT_SECONDS
        while dialog.threads and time.time() < deadline:
            QApplication.processEvents()
        self.assertEqual([], dialog.threads, 'the search did not end in time')
        return set(dialog.results_table.model()._data.iloc[:, 0])

    def click(self, dialog, item_type):
        dialog.item_type_buttons[item_type].click()

    def test_starts_as_all_without_searching(self):
        dialog = self.new_window()
        self.assertEqual(SEARCH_ALL_ITEMS, dialog.selected_item_type())
        self.assertIsNone(dialog.files_iter)

    def test_the_extensions_box_shows_only_for_files(self):
        dialog = self.new_window()
        self.assertTrue(dialog.extensions_box.isHidden())
        self.click(dialog, SEARCH_FILES_ONLY)
        self.assertFalse(dialog.extensions_box.isHidden())
        self.click(dialog, SEARCH_FOLDERS_ONLY)
        self.assertTrue(dialog.extensions_box.isHidden())

    def test_a_click_before_any_search_does_not_start_one(self):
        dialog = self.new_window()
        dialog.search_box.setText('foo')
        self.click(dialog, SEARCH_FOLDERS_ONLY)
        self.assertIsNone(dialog.files_iter)

    def test_a_click_after_a_search_searches_again(self):
        dialog = self.new_window()
        dialog.search_box.setText('foo')
        dialog.start_search()
        self.assertIn('foo.pdf', self.results(dialog))
        self.click(dialog, SEARCH_FOLDERS_ONLY)
        self.assertEqual({'foo_dir', 'foo_dir/foo_sub.pdf'}, self.results(dialog))

    def test_enter_in_the_extensions_box_searches_with_empty_text(self):
        dialog = self.new_window()
        self.click(dialog, SEARCH_FILES_ONLY)
        dialog.extensions_box.setText('pdf')
        QTest.keyClick(dialog.extensions_box, Qt.Key.Key_Return)
        self.assertEqual({'foo.pdf', 'other.PDF', 'foo_dir/inner.pdf'}, self.results(dialog))

    def test_empty_text_without_an_extension_does_nothing(self):
        dialog = self.new_window()
        for item_type in (SEARCH_ALL_ITEMS, SEARCH_FOLDERS_ONLY, SEARCH_FILES_ONLY):
            self.click(dialog, item_type)
            dialog.start_search()
            self.assertIsNone(dialog.files_iter)

    def test_leaving_files_clears_an_extension_only_search_and_returning_repeats_it(self):
        dialog = self.new_window()
        self.click(dialog, SEARCH_FILES_ONLY)
        dialog.extensions_box.setText('txt')
        dialog.start_search()
        self.assertEqual({'foo.TXT'}, self.results(dialog))
        self.click(dialog, SEARCH_FOLDERS_ONLY)
        self.assertEqual(set(), self.results(dialog))
        self.assertEqual('', dialog.status_label.full_text)
        self.click(dialog, SEARCH_FILES_ONLY)
        self.assertEqual({'foo.TXT'}, self.results(dialog))

    def test_the_next_window_remembers_and_uses_both_choices(self):
        first = self.new_window()
        self.click(first, SEARCH_FILES_ONLY)
        first.extensions_box.setText('txt')
        first.start_search()
        first.reject()
        self.assertEqual('files', conf.config[SEARCH_ITEM_TYPE_CONFIG_KEY])
        self.assertEqual('txt', conf.config[SEARCH_FILE_EXTENSIONS_CONFIG_KEY])

        second = self.new_window()
        self.assertFalse(second.extensions_box.isHidden())
        second.search_box.setText('foo')
        second.start_search()
        self.assertEqual({'foo.TXT'}, self.results(second))

    def test_invalid_config_values_fall_back(self):
        conf.SEARCH_ITEM_TYPE = 'nonsense'
        conf.SEARCH_FILE_EXTENSIONS = None
        dialog = self.new_window()
        self.assertEqual(SEARCH_ALL_ITEMS, dialog.selected_item_type())
        self.assertEqual('', dialog.extensions_box.text())


if __name__ == '__main__':
    unittest.main()
