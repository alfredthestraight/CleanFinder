"""QApplication subclass that handles macOS "open file/folder" events.

Catches ``QFileOpenEvent`` (delivered when you run ``open -a CleanFinder <path>``,
pick CleanFinder in Finder's "Open With", or drag a folder onto the dock icon)
and forwards the path to a ``FileOpenRouter``, which resolves it and opens a
window via the UiWindowManager.

It also keeps the app running once its last window is closed, so that the next window opens
without the time it takes to start the app. Cmd+Q is what quits it.

The routing/queuing logic lives in ``file_open_router.py`` (unit-tested); this
class is the thin Qt glue.
"""

from PySide6 import QtCore, QtWidgets
from PySide6.QtCore import Qt, QTimer

from src.non_ui_components.file_open_router import FileOpenRouter
from src.shared.vars import conf_manager as conf, logger

# macOS can deliver "open this folder" shortly after it starts or activates the app. Waiting for it
# avoids opening the default window next to the one for that folder.
DEFAULT_WINDOW_DELAY_MS = 150


class CleanFinderApplication(QtWidgets.QApplication):
    def __init__(self, argv):
        super().__init__(argv)
        self.file_open_router = FileOpenRouter()
        self._manager = None

    def set_manager(self, manager):
        """Attach the UiWindowManager, once it exists, and keep running without windows."""
        self._manager = manager
        self.file_open_router.set_manager(manager)
        self.setQuitOnLastWindowClosed(False)
        self.applicationStateChanged.connect(self._on_state_changed)
        self.aboutToQuit.connect(manager.stop_background_work)

    def open_default_window_soon(self):
        QTimer.singleShot(DEFAULT_WINDOW_DELAY_MS, self._open_default_window_if_none)

    def _open_default_window_if_none(self):
        if not self._manager.windows:
            logger.info("Opening a window (default path)")
            self._manager.create_new_window(root_dir_path=conf.DEFAULT_PATH)

    def _on_state_changed(self, state):
        # Qt sends this for every click on the Dock icon, even if the app is already active.
        if state == Qt.ApplicationState.ApplicationActive and not self._manager.windows:
            self.open_default_window_soon()

    def event(self, e):
        if e.type() == QtCore.QEvent.Type.FileOpen:
            self.file_open_router.handle_path(e.file())
            return True
        if e.type() == QtCore.QEvent.Type.Quit:
            if self._manager is not None and not self._manager.confirm_quit():
                e.ignore()
                return True
        return super().event(e)
