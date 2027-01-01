import os
import shutil
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer

from src.non_ui_components.app import CleanFinderApplication
from src.non_ui_components.servers import ThreadsUiServer
from src.non_ui_components.uis_manager import UiWindowManager
from src.shared.vars import conf_manager as conf, threads_server


class TestAppKeepsRunning(unittest.TestCase):
    """One test, because a process can have only one application object and one manager for it."""

    def test_close_reopen_paste_and_quit(self):
        patcher = patch.object(conf, 'save_config_to_file')
        save = patcher.start()
        self.addCleanup(patcher.stop)
        tmp_dir = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp_dir, True)
        dest = os.path.join(tmp_dir, 'dest')
        os.mkdir(dest)
        source = os.path.join(tmp_dir, 'a.txt')
        open(source, 'w').close()
        self.addCleanup(conf.set_attr, 'DEFAULT_PATH', conf.DEFAULT_PATH)
        conf.set_attr('DEFAULT_PATH', tmp_dir)

        app = CleanFinderApplication([])
        manager = UiWindowManager()
        manager.save_columns_sorting_scheme_per_path = lambda *a, **k: None
        threads_server['s1'] = ThreadsUiServer(manager)
        app.set_manager(manager)
        seen, seen_later = [], []

        def wait_until(condition):
            deadline = time.time() + 5
            while not condition() and time.time() < deadline:
                app.processEvents()
                time.sleep(0.01)
            return condition()

        def scenario():
            try:
                app.open_default_window_soon()
                seen.append(('first window', wait_until(lambda: len(manager.windows) == 1)))
                height = conf.WINDOW_HEIGHT
                self.addCleanup(conf.set_attr, 'WINDOW_HEIGHT', height)
                manager.windows[0].close()
                seen.append(('config saved on close', save.called))

                conf.set_attr('WINDOW_HEIGHT', height + 7)
                app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
                seen.append(('Dock click opens one', wait_until(lambda: len(manager.windows) == 1)))
                seen.append(('with the current size', manager.windows[0].height == height + 7))

                manager.pasting_delegate.paste_items(dest, [source], False)
                seen.append(('pasting still works', wait_until(
                    lambda: os.path.exists(os.path.join(dest, 'a.txt')))))

                app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
                QTimer.singleShot(400, lambda: seen_later.append(1))
                wait_until(lambda: seen_later)
                seen.append(('activating with a window opens no other',
                             len(manager.windows) == 1))

                with patch.object(manager, 'confirm_quit', return_value=False):
                    app.sendEvent(app, QEvent(QEvent.Type.Quit))
                seen.append(('a refused quit closes nothing', len(manager.windows) == 1))
            finally:
                app.quit()

        QTimer.singleShot(0, scenario)
        # If the app quit by itself when the window closed, the scenario would be cut short
        QTimer.singleShot(40000, lambda: app.exit(99))
        with patch.object(manager.custom_actions_runner, 'stop_all') as stop_all:
            self.assertEqual(0, app.exec())
        stop_all.assert_called_once()
        self.assertEqual(7, len(seen), seen)
        self.assertEqual([], [name for name, ok in seen if not ok])
        self.assertEqual([], manager.windows)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        manager.folders_tree_model = None


if __name__ == '__main__':
    unittest.main()
