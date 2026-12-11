import unittest

from src.utils.os_utils import get_open_with_menu_labels, drop_copies_with_same_name_and_version

INSTALLED = '/Applications/WordCraft.app'
OLD_DMG = '/Volumes/WordCraft/WordCraft.app'
NEW_DMG = '/Volumes/WordCraft 1/WordCraft.app'
VERSIONS = {INSTALLED: '0.21.0', OLD_DMG: '0.20.2', NEW_DMG: '0.21.0'}


def fake_version(app_path):
    return VERSIONS.get(app_path)


class TestOpenWithMenuLabels(unittest.TestCase):
    def test_unique_names_get_plain_labels(self):
        paths = ['/Applications/TextEdit.app', '/Applications/Xcode.app']
        self.assertEqual(get_open_with_menu_labels(paths, fake_version), ['TextEdit', 'Xcode'])

    def test_repeated_name_gets_version_and_unique_name_does_not(self):
        paths = [INSTALLED, '/Applications/TextEdit.app', OLD_DMG]
        self.assertEqual(get_open_with_menu_labels(paths, fake_version),
                         ['WordCraft (0.21.0)', 'TextEdit', 'WordCraft (0.20.2)'])

    def test_repeated_name_with_unreadable_version_keeps_plain_name(self):
        paths = [INSTALLED, '/Users/x/WordCraft.app']
        self.assertEqual(get_open_with_menu_labels(paths, fake_version),
                         ['WordCraft (0.21.0)', 'WordCraft'])


class TestDropCopiesWithSameNameAndVersion(unittest.TestCase):
    def test_same_version_keeps_copy_outside_volumes(self):
        paths = [NEW_DMG, OLD_DMG, INSTALLED]
        self.assertEqual(drop_copies_with_same_name_and_version(paths, None, fake_version),
                         [OLD_DMG, INSTALLED])

    def test_same_version_keeps_default_app_even_on_a_volume(self):
        paths = [INSTALLED, OLD_DMG, NEW_DMG]
        self.assertEqual(drop_copies_with_same_name_and_version(paths, NEW_DMG, fake_version),
                         [OLD_DMG, NEW_DMG])

    def test_different_apps_all_kept_in_order(self):
        paths = ['/Applications/Xcode.app', '/Applications/TextEdit.app', OLD_DMG]
        self.assertEqual(drop_copies_with_same_name_and_version(paths, None, fake_version), paths)


if __name__ == '__main__':
    unittest.main()
