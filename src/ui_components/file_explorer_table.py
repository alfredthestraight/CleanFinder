import os.path
import subprocess
import time
from time import sleep

import numpy as np
import datetime
from PySide6 import QtWidgets, QtCore
from PySide6.QtGui import QFont, QColor, QPixmap, QKeySequence, QDrag, QShortcut, QMouseEvent
from PySide6.QtCore import (Qt, QSize, QItemSelectionModel, QMimeData, QUrl, QRect, QItemSelection,
                            QEvent, QTimer)
from PySide6.QtWidgets import (QApplication, QTableView, QAbstractItemView, QMessageBox,
                               QScrollBar, QHeaderView)
from src.ui_components.misc_widgets.properties_window import (PropertiesWindowSingleItem,
                                                              PropertiesWindowMultipleItems)
from src.ui_components.misc_widgets.dialogs_and_messages import QDialogFreeTextButtons, \
    message_box_w_arrow_keys_enabled, prompt_message, prompt_trash_unavailable
from src.ui_components.misc_widgets.misc_widgets import QFileDialogWithCheckbox
from src.non_ui_components.custom_actions import (CustomAction, RUN_IN_BACKGROUND, build_script,
                                                  custom_actions_store)
from src.non_ui_components.user_actions import UserAction_RenameItem, UserAction_CreateItem
from src.shared.locations import DRAGGING_ICON, ICONS_DIR, APPLICATION_DIRECTORIES
from src.shared.vars import conf_manager as conf, logger as logger, extensions_to_icons_mapper
from src.utils.os_utils import (get_item_date_modified, get_dataframe_of_file_names_in_directory,
                                rename_file_or_dir, run_file_in_terminal, beautify_bytes_size,
                                is_dir, is_path_an_app, get_all_items_in_path, parent_directory,
                                extract_extension_from_path, extract_filename_from_path, is_root,
                                save_app_icon_in_app_icons_dir, open_path_in_terminal, show_in_finder, dir_,
                                run_script_in_terminal,
                                create_file, increment_max_item_name, get_all_item_names_in_directory,
                                get_type_as_icon_string, get_file_type, size_bytes_to_string,
                                volume_of_path)
from src.utils.utils import SinglePathQFileSystemWatcherWithContextManager, single_run_qtimer, \
    map_key_to_new_row_num, create_qaction_key_sequence, \
    update_type_ahead_buffer, resolve_type_ahead, get_full_icon_path
from src.utils.file_explorer_utils import DeletionThread, MyStyledItem, ReplaceTextInSelectedItems,\
    next_new_dir_name, paths_history, ItemsZipper, map_shortcut_name_to_func, RowSelectionExtender,\
     PrefixSuffixChangeInSelectedItems, validate_name_change_is_approved
from src.ui_components.misc_widgets.context_menu import ContextMenuDelegate
from src.shared.vars import threads_server


# Maps the configurable MULTISELECT_MODIFIER string to a Qt modifier flag. On macOS Qt swaps
# Ctrl/Meta by default, so the Command key arrives as ControlModifier and the physical Control
# key as MetaModifier. Qt's ExtendedSelection toggles individual rows on ControlModifier, so
# remapping translates the chosen physical key into ControlModifier.
# The remap must be applied to press, move AND release, not just press: Qt re-derives the
# selection command from whichever event it is handling. A real click always drifts a pixel or
# two, and an un-remapped move event (carrying Alt rather than Control) makes Qt fall through to
# ClearAndSelect, collapsing the selection to the clicked row instead of toggling it. Release
# matters too: for a click on an already-selected row Qt returns NoUpdate on press (so a plain
# drag can still move the whole selection) and decides on release.
MULTISELECT_MODIFIER_MAP = {
    "command": Qt.KeyboardModifier.ControlModifier,
    "cmd": Qt.KeyboardModifier.ControlModifier,
    "control": Qt.KeyboardModifier.MetaModifier,
    "ctrl": Qt.KeyboardModifier.MetaModifier,
    "option": Qt.KeyboardModifier.AltModifier,
    "alt": Qt.KeyboardModifier.AltModifier,
    "shift": Qt.KeyboardModifier.ShiftModifier,
}


# How hard to try to re-select what a paste just created. The names are recorded as soon as
# the copy finishes, but the listing behind the table can still be showing the folder as it
# was: normally the filesystem watcher's refresh brings the new items in, yet on a network
# or WebDAV volume that event may never arrive, and waiting for it left the pasted items
# unselected for good. So poll for them instead of depending on an event.
KEPT_SELECTION_RETRY_MS = 150
KEPT_SELECTION_MAX_RETRIES = 20     # roughly 3 seconds

# How many file names the delete confirmation lists before summarising the rest. Enough to
# recognise what is about to go, few enough that the box stays a box.
MAX_ITEMS_NAMED_WHEN_DELETING = 10


class FileExplorerTable(QTableView):
    def __init__(self, data_model: QtCore.QAbstractTableModel,
                 root_dir_path: str,
                 xdim: int = None, ydim: int = None,
                 parent=None, encompassing_ui=None):
        self._context_menu_reopen_pos = None
        super().__init__(parent=parent)

        self.structure_changed = False
        self.just_changed_path_flag = False
        self.started_dragging = False
        self.click_timer = None

        self.prev_selected_index = None
        self.last_selected_index = None
        self._pending_created_item_name = None
        # True between creating an item and its name editor opening - see _is_naming_new_item
        self._new_item_editor_is_due = False
        # A just-named item to scroll to once the list has been re-sorted
        self._name_to_scroll_to = None
        # Item names to keep selected across directory refreshes (see
        # _reapply_kept_selection), and a guard so re-applying that selection isn't
        # mistaken for the user picking something else.
        self._names_to_keep_selected = []
        self._reapplying_selection = False
        # Own timer for the post-paste selection - see _attempt_kept_selection
        self._kept_selection_timer = None
        self._kept_selection_retries = 0

        self.last_selection_change_time = 0.0
        self._type_ahead_buffer = ''
        self._type_ahead_last_keystroke = 0.0
        self.encompassing_ui = encompassing_ui
        self.browsing_history_manager = paths_history(root_dir_path.lstrip())
        self.row_selection_extender = RowSelectionExtender(self)  # When user presses Shift+Up/Down
        self.deletion_threads = []
        self.zipping_threads = []
        self.user_communications_ui = threads_server['s1']
        self.cols_to_hide = [4, 5, 6, 7, 8, 9]


        """
         Source data
        """
        self.pandasModel = data_model
        self.setModel(self.pandasModel)
        self.make_cut_items_greyed_out()
        self.num_columns = self.source_data.shape[1]


        """
         Drag & drop support
        """
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.drag_start_pos = None
        self.rubber_band = None
        self.setMouseTracking(True)


        """
         General visibility
        """
        self.setFrameStyle(QtWidgets.QFrame.Shape.NoFrame)
        self.xdim = xdim
        self.ydim = ydim
        # logger.info("Resizing to " + str(xdim) + ", " + str(ydim))
        self.setStyleSheet(conf.FILE_EXPLORER_STYLE)
        self.setAlternatingRowColors(conf.FILE_EXPLORER_ALTERNATING_ROW_COLORS)
        # QTableView wraps cell text by default, and a row is only tall enough for one
        # line - so a long filename was laid out as wrapped text and the single visible
        # line was cut at the last word boundary it could find, leaving the rest of the
        # Name column empty ("for-the-purpose-of-encapsulated-..." stopping 30+ pixels
        # short of the column edge). Without wrapping, the name runs to the edge of the
        # column and the ellipsis lands there instead.
        self.setWordWrap(False)
        self.delegate = MyStyledItem(self, margin=0, radius=10, border_width=1,
                                     border_color=QColor("lightgrey"))
        self.setItemDelegate(self.delegate)
        self.delegate.editingFinishedSignal.connect(self.replace_item_name)

        # Selection visibility & behavior
        # https://doc.qt.io/qtforpython-6/overviews/stylesheet-examples.html
        # https://doc.qt.io/qt-5/qabstractitemview.html#SelectionMode-enum
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)  # SelectItems / SelectColumns / SelectRows
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)    # NoEditTriggers / DoubleClicked
        self._configure_headers()
        self.horizontalHeader().sectionResized.connect(self.update_structure_changed)
        self._set_cols_widths()
        self.set_scrollbars()


        """
         context menu:
        """
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self.show_context_menu)
        # Persistent delegate: builds/configures the menu objects once (the costly part)
        # and only re-adds actions on each right-click. See ContextMenuDelegate.
        self.context_menu_delegate = ContextMenuDelegate(self)
        self.properties_dialog_boxes = []


        """
         Functionality & usability
        """
        selection_model = self.selectionModel()
        selection_model.selectionChanged.connect(self.on_selectionChanged)
        self.clicked.connect(self.on_clicked)
        self.doubleClicked.connect(self.on_doubleClicked)
        # shortcut = QShortcut(QKeySequence("Meta+Space"), self)
        # shortcut.activated.connect(self.trigger_context_menu)


        try:
            self.initialize_all_key_sequences()
        except:
            pass

        # Track changes in the file system. Refreshes go through a debounce timer - see
        # _schedule_refresh - so a burst of changes costs one directory re-read, not hundreds.
        self._refresh_debounce_timer = QTimer(self)
        self._refresh_debounce_timer.setSingleShot(True)
        self._refresh_debounce_timer.timeout.connect(self._refresh_source_data)
        self.connect_filesystem_watcher()


    @property
    def path(self):
        return self.pandasModel.path

    @property
    def source_data(self):
        return self.pandasModel._data

    @property
    def num_items(self):
        return self.source_data.shape[0]

    @property
    def encompassing_uis_manager(self):
        return self.encompassing_ui.encompassing_uis_manager

    @property
    def first_selected_item_index(self):
        if len(self.selectedIndexes()) > 0:
            return self.selectedIndexes()[0]
        else:
            return None

    @property
    def currently_selected_filename_indices(self):
        return [x for x in self.selectedIndexes() if x.column() == 0]

    @property
    def currently_selected_filenames(self):
        return [x.data() for x in self.selectedIndexes() if x.column() == 0]

    def total_size_of_selected_files(self):
        try:
            return int(self.source_data[
                           (self.source_data['Name'].isin(self.currently_selected_filenames)) &
                           (~self.source_data['is_folder'])
                       ].size_raw.sum())
        except:
            print("Error in total_size_of_selected_files")

    @property
    def selected_item_path(self):
        if len(self.selectedIndexes()) > 0:
            filename = self.first_selected_item_index.data()
            return os.path.join(self.path, filename)
        else:
            return None

    @property
    def selected_items_paths(self):
        return self._extract_full_paths_from_indices(self.selectedIndexes())

    # E.g., when user selected "cut_items", which means some rows should be greyed out
    def refresh_display_for_items(self, from_row: int, to_row: int):
        self.pandasModel.dataChanged.emit(from_row, to_row, [Qt.ItemDataRole.DisplayRole])

    def row_nums_where_items_texts_are(self, txts_list: list[str]):
        if len(txts_list) == 0:
            return []
        return list(self.source_data[
            self.source_data.iloc[:, conf.FILENAME_COLUMN_INDEX].isin(txts_list)
        ].index)

    def index_at_row_and_col(self, row_num: int, col_num: int) -> QtCore.QModelIndex:
        return self.model().index(row_num, col_num)

    def index_of_item_name(self, item_name: str):
        if item_name in self.source_data.Name.values:
            row_num = self.source_data.index[self.source_data.Name == item_name][0]
            return self.index_at_row_and_col(row_num, 0)
        else:
            return None

    def _retrieve_only_filename_indices(self, indices: list[QtCore.QModelIndex]):
        if len(indices) == 0:
            return []
        else:
            return [indices[i]
                    for i in range(len(indices))
                    if indices[i].column() == 0]

    def _extract_item_rows_from_indices(self, indices: list[QtCore.QModelIndex]):
        return [ind.row() for ind in self._retrieve_only_filename_indices(indices)]

    def _extract_full_paths_from_indices(self, indices: list[QtCore.QModelIndex]):
        return [os.path.join(self.path, ind.data())
                for ind in self._retrieve_only_filename_indices(indices)]

    def get_filenames_from_indices(self, indices: list[QtCore.QModelIndex]):
        return [x.data() for x in indices if x.column() == 0]

    def get_full_path_of_index(self, index: QtCore.QModelIndex):
        return os.path.join(self.path, index.data())

    def select_rows(self, start_row: int, end_row: int):
        # Single batched range selection so on_selectionChanged (which recomputes the selected
        # files' total size) fires once, not once per row — keeps Shift+End/Home instantaneous.
        selection_model = self.selectionModel()
        top = self.index_at_row_and_col(start_row, 0)
        bottom = self.index_at_row_and_col(end_row, 0)
        selection_model.select(
            QItemSelection(top, bottom),
            QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows
        )

    def select_row_where_item_text_is(self, txt: str):
        self.select_rows_where_items_texts_are([txt])

    def select_rows_where_items_texts_are(self, txts_list: list[str]):
        # One pass over the table matching against a set, and one batched selection. Scanning
        # every row once per wanted name (and selecting row by row) made pasting a few thousand
        # files into a large folder freeze the UI for minutes after the copy had finished.
        if len(txts_list) == 0:
            return
        wanted = set(txts_list)
        filenames = self.source_data.iloc[:, conf.FILENAME_COLUMN_INDEX].tolist()
        matching_rows = [row for row, name in enumerate(filenames) if name in wanted]
        if len(matching_rows) == 0:
            return

        # Collapse consecutive rows into ranges so the selection model gets a handful of blocks
        # instead of one select() call - and one on_selectionChanged - per row
        selection = QItemSelection()
        range_start = matching_rows[0]
        prev_row = matching_rows[0]
        for row in matching_rows[1:] + [None]:
            if row is not None and row == prev_row + 1:
                prev_row = row
                continue
            selection.select(self.pandasModel.index(range_start, 0),
                             self.pandasModel.index(prev_row, 0))
            if row is not None:
                range_start = row
                prev_row = row

        self.selectionModel().select(selection,
                                     QItemSelectionModel.SelectionFlag.Select |
                                     QItemSelectionModel.SelectionFlag.Rows)

    def _reapply_kept_selection(self) -> bool:
        """Re-select the items recorded in _names_to_keep_selected, if they are on screen.

        A directory refresh that finds any change calls beginResetModel/endResetModel
        (PandasModelBase.refresh_data), and a model reset wipes the view's selection. So a
        one-shot "select what was just pasted" timer loses its highlight to the next
        filesystem-watcher refresh - which, for a paste, lands a few hundred milliseconds
        later. Re-applying here instead makes the selection survive every refresh until the
        user selects something else or navigates away.

        Returns False when there was nothing to re-apply: either nothing is recorded, or
        the names are not in the table yet (the disk re-read hasn't caught up - a later
        refresh retries).
        """
        if len(self._names_to_keep_selected) == 0:
            return False
        present = set(self.source_data.iloc[:, conf.FILENAME_COLUMN_INDEX].tolist())
        wanted = [name for name in self._names_to_keep_selected if name in present]
        if len(wanted) == 0:
            return False
        self._reapplying_selection = True
        try:
            self.clearSelection()
            self.select_rows_where_items_texts_are(wanted)
        finally:
            self._reapplying_selection = False
        return True

    def _attempt_kept_selection(self):
        """Select the recorded items, re-reading the directory and retrying if they are not
        in the table yet.

        _reapply_kept_selection can only match names it can actually see, and right after a
        paste the table may still be showing the pre-paste listing. Usually the filesystem
        watcher's refresh brings the new items in a moment later, but where that event never
        comes nothing else would either, and the paste ended up with nothing selected. Doing
        our own bounded re-read makes it depend on polling rather than on an event that may
        never arrive. Stops as soon as the items are found, when the user selects something
        else (which empties the record), or after KEPT_SELECTION_MAX_RETRIES.
        """
        if self._reapply_kept_selection():
            self._kept_selection_retries = 0
            return
        if (len(self._names_to_keep_selected) == 0
                or self._kept_selection_retries >= KEPT_SELECTION_MAX_RETRIES):
            return
        self._kept_selection_retries += 1
        self.pandasModel.refresh_data()
        if self._reapply_kept_selection():
            self._kept_selection_retries = 0
            return
        self._kept_selection_timer = single_run_qtimer(KEPT_SELECTION_RETRY_MS,
                                                       self._attempt_kept_selection)

    def select_only_this_item(self, item_name: str):
        """One-item form of select_only_these_items."""
        self.select_only_these_items([item_name])

    def select_only_these_items(self, item_names: list[str]):
        """Leave <item_names> as the only selected rows, and keep them that way through the
        directory refreshes the change sets off.

        A rename, a create or a delete makes the watcher re-read the directory a moment later,
        which resets the model, wipes the selection and re-selects prev_selected_index - the row
        selected before the current one. A one-shot "select it in 300ms" timer loses that race
        whenever the refresh is the slower of the two, which is why the names are recorded here
        instead: _refresh_source_data re-applies recorded names and returns before the
        prev_selected_index restore, so any refresh, early or late, ends with these items selected.
        """
        self.delayed_select_rows_where_items_texts_are(item_names, keep_after_refresh=True)
        # Immediate, so the row is selected now rather than after the delay. It clears the
        # previous selection first, and its _reapplying_selection guard stops
        # on_selectionChanged from discarding the record set just above.
        self._reapply_kept_selection()
        # Nothing stale left for a refresh to restore
        self.prev_selected_index = None

    def delayed_select_rows_where_items_texts_are(self, new_items_names, delay=300,
                                                  clear_first=False,
                                                  keep_after_refresh=False):
        if keep_after_refresh:
            # Recorded before the timer fires, so a refresh landing inside the delay window
            # selects them too rather than being raced by it.
            self._names_to_keep_selected = list(new_items_names)
            self._kept_selection_retries = 0
            # Its own timer attribute on purpose: print_stuff_timer is overwritten by the
            # next delayed selection, and the replaced timer object is then garbage
            # collected mid-flight, so its callback never runs.
            self._kept_selection_timer = single_run_qtimer(delay,
                                                           self._attempt_kept_selection)
            return

        def _do_select():
            if clear_first:
                self.clearSelection()
            self.select_rows_where_items_texts_are(new_items_names)
        self.print_stuff_timer = single_run_qtimer(delay, _do_select)

    """
     Structure change
    """
    def update_structure_changed(self):
        if self.encompassing_ui._allow_structure_updates:
            self.structure_changed = True

    def adapt_width_of_last_column(self):
        self.setColumnWidth(3,
                            self.width() - self.columnWidth(0) - self.columnWidth(1) -
                            self.columnWidth(2) - 30)


    """
     User actions undo/redo
    """
    def keep_last_action(self, action):
        self.encompassing_uis_manager.keep_last_action(action)

    def undo_last_action(self):
        self.encompassing_uis_manager.undo_last_action()
        with self.watcher:  # Temporarily disable files watcher
            self.pandasModel.refresh_data()

    def redo_last_undone_action(self):
        self.encompassing_uis_manager.redo_last_undone_action()
        with self.watcher:  # Temporarily disable files watcher
            self.pandasModel.refresh_data()


    """
    Mouse events 
    """

    def _remap_multiselect_modifier(self, event):
        """Rewrite the event's modifiers so the configured key (conf.MULTISELECT_MODIFIER) acts
        as the click-to-multiselect toggle instead of Command. Returns the (possibly new) event."""
        desired = MULTISELECT_MODIFIER_MAP.get(
            str(conf.MULTISELECT_MODIFIER).lower(), Qt.KeyboardModifier.ControlModifier)
        if desired == Qt.KeyboardModifier.ControlModifier:
            return event  # Command (default Qt behavior) — nothing to remap
        mods = event.modifiers()
        # Drop Control (so plain Command no longer toggles) and the desired flag itself, then
        # set Control only when the desired key is actually held. Shift (range-select) is left as-is.
        new_mods = mods & ~Qt.KeyboardModifier.ControlModifier & ~desired
        if mods & desired:
            new_mods |= Qt.KeyboardModifier.ControlModifier
        return QMouseEvent(event.type(), event.position(), event.scenePosition(),
                           event.globalPosition(), event.button(), event.buttons(), new_mods)

    def mousePressEvent(self, event):
        self.mouse_press_event_tmp = event
        event = self._remap_multiselect_modifier(event)
        self.last_row = self.num_items
        self.tmp_bool = True
        self.press_pos = event.position()
        if event.button() == Qt.MouseButton.LeftButton:
            index = self.indexAt(self.press_pos.toPoint())
            # Clicking in an empty area:
            if index.data() is None:
                # logger.info("mousePressEvent in an empty area")
                self.drag_start_pos = event.position()
                self.rubber_band = QRect(self.drag_start_pos.x(),
                                         self.drag_start_pos.y(),
                                         0, 0)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        """
        If user started by clicking not on an item, but on the empty space, and then moved the
        cursor - any item the cursor goes over will e included in the selection:
        """
        event = self._remap_multiselect_modifier(event)
        if self.drag_start_pos:
            if event.buttons() == Qt.MouseButton.LeftButton:
                self.setDragEnabled(False)
                index = self.indexAt(event.position().toPoint())
                curr_row = index.row()
                self.selectRow(curr_row)
                if self.tmp_bool:
                    if curr_row != -1 and curr_row < self.last_row:
                        for i in range(curr_row, self.last_row):
                            self.selectRow(i)
                        self.tmp_bool = False
        elif event.buttons() == Qt.MouseButton.LeftButton:
            self.started_dragging = True
            index = self.indexAt(event.position().toPoint())
            if index.isValid():
                if (self.press_pos.x() - event.position().x() > 4 or
                        self.press_pos.y() - event.position().y() > 4):
                    self.startDrag(index)
        else:
            self.started_dragging = False
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        event = self._remap_multiselect_modifier(event)
        if self.structure_changed:
            self.structure_changed = False
            self.adapt_width_of_last_column()

        self.setDragEnabled(True)
        self.drag_start_pos = None
        self.tmp_bool = True
        self.pandasModel.allow_decoration_role = True
        self.started_dragging = False

        super().mouseReleaseEvent(event)


    """
    Drag & drop events, item selection via cursor dragging
    """
    # Moving the cursor with an item dragged
    def dragMoveEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        if index.isValid():
            self.refresh_display_for_items(index, index.siblingAtRow(index.row()-1))
            self.refresh_display_for_items(index, index.siblingAtRow(index.row()+1))

    def dragEnterEvent(self, event):
        if self.started_dragging:
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()
        elif event.mimeData().hasUrls():
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()

    def startDrag(self, index):
        if not self.started_dragging:
            return

        # Create a QDrag object
        drag = QDrag(self)

        # Set up the data to drag
        mime_data = QMimeData()
        # The text carried on the drag (could be dropped in any text editor)
        mime_data.setText("\n".join(self.selected_items_paths))
        mime_data.setUrls([QUrl.fromLocalFile(p) for p in self.selected_items_paths])
        drag.setMimeData(mime_data)

        # Set the custom pixmap for the dragged item (no decorations).
        # DRAGGING_ICON is the fallback for when the configured icon file is missing.
        pixmap = QPixmap(get_full_icon_path(conf.DRAGGED_ITEM_ICON) or DRAGGING_ICON)
        drag.setPixmap(pixmap)

        # Start the drag operation
        drag.exec(Qt.DropAction.MoveAction | Qt.DropAction.CopyAction | Qt.DropAction.LinkAction)


    def dropEvent(self, event):
        is_external = not self.started_dragging
        self.started_dragging = False
        self.cancel_cut_items()
        self.viewport().update()
        self.drag_start_pos = None

        if is_external:
            if not event.mimeData().hasUrls():
                return
            source_paths = [url.toLocalFile() for url in event.mimeData().urls()
                            if url.isLocalFile()]
            if not source_paths:
                return
            dest_name = self.indexAt(event.position().toPoint()).data()
            dest_path = (os.path.join(self.path, dest_name)
                         if dest_name and os.path.isdir(os.path.join(self.path, dest_name))
                         else self.path)
            event.acceptProposedAction()
            self.encompassing_uis_manager.paste_items(dest_path=dest_path,
                                                      source_paths=source_paths,
                                                      delete_source_after_paste=False)
            return

        source_paths = self.selected_items_paths
        dest_name = self.indexAt(event.position().toPoint()).data()
        if dest_name is not None:
            dest_path = os.path.join(self.path, dest_name)
            if dest_path in source_paths:
                return
            if not os.path.isdir(dest_path):
                pass
            else:
                event.acceptProposedAction()    # NOTE: this cancels the dragging-back animation
                self.encompassing_uis_manager.\
                    paste_items(dest_path=dest_path,
                                source_paths=source_paths,
                                delete_source_after_paste=True)

    def select_items_within_rubber_band(self):
        selection_rect = self.rubber_band.normalized()
        table_bottom_last_coor = self.rowViewportPosition(self.num_items-1)
        rect_coors = selection_rect.getCoords()
        if rect_coors[2] <= table_bottom_last_coor:
            self.releaseMouse()
            self.mousePressEvent(self.mouse_press_event_tmp)


    def eventFilter(self, obj, event):
        if (self._context_menu_reopen_pos is None
                and event.type() == QEvent.Type.MouseButtonPress
                and event.button() == Qt.MouseButton.RightButton):
            global_pos = event.globalPosition().toPoint()
            viewport_pos = self.viewport().mapFromGlobal(global_pos)
            if self.viewport().rect().contains(viewport_pos):
                self._context_menu_reopen_pos = viewport_pos
        return super().eventFilter(obj, event)

    """
    Context menu
    """

    def show_context_menu(self, pos):
        """
        `pos` is a QPoint in viewport coordinates (from customContextMenuRequested,
        the keyboard shortcut, or the reopen recursion). This is a plain slot, not an
        override of QWidget.contextMenuEvent, so Qt never invokes it with a native
        QContextMenuEvent.
        """

        if not os.path.exists(self.path):
            prompt_message("Path no longer exists",
                           "The current path you are in (" + self.path + ") no longer exist")
            return

        index_clicked = self.index_at_row_and_col(self.indexAt(pos).row(), 0)
        clicked_item_name = index_clicked.data()
        clicked_on_empty_space = clicked_item_name is None

        if not clicked_on_empty_space:
            selected_rows = {x.row() for x in self.selectedIndexes()}
            if index_clicked.row() not in selected_rows:
                self.selectRow(index_clicked.row())
            self.keep_selection_as_prev(self.selectedIndexes())

        items_paths = self.selected_items_paths

        contextMenu = self.context_menu_delegate.populate_context_menu(
            clicked_on_empty_space, clicked_item_name, items_paths
        )

        # Discard the right-click that opened this menu so it isn't mistaken for a
        # reopen request. Only right-clicks captured *while* the menu is open (during
        # exec) should trigger a reopen at the new position.
        self._context_menu_reopen_pos = None

        # Filter at the application level for the lifetime of exec(): QMenu.exec()
        # grabs mouse input, so a viewport-level filter never sees the right-click
        # that dismisses the menu until after it has already closed. An app-level
        # filter sees that press while the menu is still open, letting us reopen at
        # the new position.
        app = QApplication.instance()
        app.installEventFilter(self)
        contextMenu.exec(self.viewport().mapToGlobal(pos))
        app.removeEventFilter(self)

        reopen_pos = self._context_menu_reopen_pos
        self._context_menu_reopen_pos = None

        if reopen_pos is not None:
            self.show_context_menu(reopen_pos)


    def open_item_from_context_menu(self):
        self.on_doubleClicked(self.currently_selected_filename_indices[0])

    def open_path_in_terminal(self):
        open_path_in_terminal(self.path)

    def show_in_finder(self):
        selected_item_paths = [os.path.join(self.path, name) for name in self.currently_selected_filenames]
        show_in_finder(self.path, selected_item_paths)
    
    """
    Custom actions
    """
    def run_custom_action(self, action: CustomAction, item_paths: list[str]):
        logger.info(f"FileExplorerTable.run_custom_action: {action.name}, {item_paths}")
        try:
            if action.run_in == RUN_IN_BACKGROUND:
                self.encompassing_uis_manager.custom_actions_runner.run(
                    action, item_paths, self.path)
            else:
                run_script_in_terminal(build_script(action, item_paths, self.path))
        except (OSError, subprocess.CalledProcessError) as e:
            prompt_message("Custom action", f"Could not run \"{action.name}\":\n{e}")

    def edit_custom_actions(self):
        try:
            custom_actions_store.create_file_if_missing()
            # -t opens it in the default text editor, whichever app .json files belong to
            subprocess.run(["open", "-t", custom_actions_store.file_path], check=True)
        except (OSError, subprocess.CalledProcessError) as e:
            prompt_message("Custom actions", f"Could not open {custom_actions_store.file_path}:\n{e}")

    def show_custom_actions_error(self):
        prompt_message("Custom actions",
                       f"{custom_actions_store.file_path} has an error, so the last valid "
                       f"actions are still in use:\n\n{custom_actions_store.error}")

    """
    Items name manipulation
    """
    def add_prefix_or_suffix_to_items_names(self):
        dialog = PrefixSuffixChangeInSelectedItems()
        reply = dialog.exec()
        if reply == 1 and (dialog.prefix != "" or dialog.suffix != ""):
            for path in self.selected_items_paths:
                filename = extract_filename_from_path(path)
                ext = extract_extension_from_path(path)
                if '.' in filename:
                    ext = '.' + ext
                self.replace_item_name(filename,
                                       dialog.prefix +
                                       filename.replace(ext, "") +
                                       dialog.suffix +
                                       ext,
                                       select_after=False)


    def replace_substring_in_items_names(self):
        dialog = ReplaceTextInSelectedItems("replace")
        reply = dialog.exec()
        if dialog.existing_text == dialog.new_text:
            return
        if reply == 1 and dialog.existing_text != "":
            new_items_names = \
                self.replace_substring_in_selected_names_aux(dialog.existing_text, dialog.new_text)
            self.delayed_select_rows_where_items_texts_are(new_items_names)


    def delete_substring_from_items_names(self):
        dialog = ReplaceTextInSelectedItems("remove")
        reply = dialog.exec()
        if reply == 1 and dialog.existing_text != "":
            self.replace_substring_in_selected_names_aux(dialog.existing_text, "")


    def replace_substring_in_selected_names_aux(self, old_text: str, new_text: str) -> list[str]:
        new_items_names = []
        for path in self.selected_items_paths:
            filename = extract_filename_from_path(path)
            ext = extract_extension_from_path(path)
            if '.' in filename:
                ext = '.' + ext
            new_file_name = filename.replace(ext, "").replace(old_text, new_text) + ext
            self.replace_item_name(filename, new_file_name, select_after=False)
            new_items_names.append(new_file_name)
        return new_items_names

    def replace_item_name(self, old_text: str, new_text: str, select_after: bool = True):
        logger.info(f"FileExplorerTable.replace_item_name: {old_text} -> {new_text}")
        # If this rename finalizes a just-created item, remember its name so we can keep it
        # selected even when the rename is cancelled or a no-op (flag set only by create_*).
        pending_created = self._pending_created_item_name
        try:
            self._apply_item_rename(old_text, new_text, select_after, pending_created)
        finally:
            self._pending_created_item_name = None
            if pending_created is not None:
                # The item was held on the first row while it was being named; the refresh sorts
                # it into place. Scheduled, not immediate: the editor is still closing here.
                is_name_unchanged = self.index_of_item_name(pending_created) is not None
                self._name_to_scroll_to = pending_created if is_name_unchanged else new_text
                self._schedule_refresh()

    def _apply_item_rename(self, old_text: str, new_text: str, select_after: bool,
                           pending_created: str | None):
        if old_text == '___User_clicked_esc___' and new_text == '___User_clicked_esc___':
            if select_after and pending_created is not None:
                self.select_only_this_item(pending_created)
            return
        if old_text == new_text:
            if select_after and pending_created is not None:
                self.select_only_this_item(new_text)
            return
        existing_names_in_path = self.source_data.iloc[:, conf.FILENAME_COLUMN_INDEX].tolist()
        approval = validate_name_change_is_approved(old_text, new_text,
                                                    new_text in existing_names_in_path)
        if approval == 0:
            if select_after and pending_created is not None:
                self.select_only_this_item(pending_created)
            return
        changed_row = \
            np.where(self.source_data.iloc[:, conf.FILENAME_COLUMN_INDEX] == old_text)[0][0]
        # Update the pandas model
        self.source_data.iloc[changed_row, conf.FILENAME_COLUMN_INDEX] = new_text
        # Update the name in the OS
        rename_file_or_dir(os.path.join(self.path, old_text), new_text)
        self.keep_last_action(UserAction_RenameItem(self.path, old_text, new_text))
        # Keep the renamed/just-created item as the only selection, through the refreshes the
        # disk change sets off.
        if select_after:
            self.select_only_this_item(new_text)

    def rename_item(self):
        if len(self.selected_items_paths) == 1:
            self.invoke_filename_editor(
                index=self.currently_selected_filename_indices[len(self.currently_selected_filename_indices)-1]
            )


    """
    Item deletion
    """
    def make_sure_user_wants_to_remove_items(self, item_names: list[str],
                                             permanently: bool = False):
        """Ask about the items named in <item_names> - the ones the caller has already decided
        to delete. The names are in the question on purpose: without them there was no way to
        tell from the box which file was about to go."""
        if len(item_names) == 1:
            message_end = 'delete this item?'
        else:
            message_end = f'delete these {len(item_names)} items?'
        if permanently:
            message_end = 'permanently ' + message_end
        shown = item_names[:MAX_ITEMS_NAMED_WHEN_DELETING]
        more = len(item_names) - len(shown)
        message = ("Are you sure you want to " + message_end + "\n\n"
                   + "\n".join(shown)
                   + (f"\n... and {more} more" if more > 0 else ""))
        if permanently:
            message += "\n\nThis cannot be undone."
        return message_box_w_arrow_keys_enabled(message, "Delete").exec()


    def _item_name_to_select_after_removing(self, rows_being_removed: set):
        """The item to leave selected once <rows_being_removed> are gone: the first one below the
        bottom-most of them, or the last item in the folder when they reach the bottom. None when
        the whole folder is being removed.

        Row numbers are display positions: PandasModel sorts its DataFrame in place and re-indexes
        it, and this view has no proxy model, so a row number means the same thing in both.
        """
        names = self.source_data.iloc[:, conf.FILENAME_COLUMN_INDEX].tolist()
        remaining = [row for row in range(len(names)) if row not in rows_being_removed]
        if len(remaining) == 0:
            return None
        below = [row for row in remaining if row > max(rows_being_removed)]
        return names[below[0]] if below else names[remaining[-1]]


    def _remove_items(self, permanently: bool = False):
        # Read the selection BEFORE asking, and delete exactly what was read. The question box
        # runs its own event loop, so a directory refresh landing while it is open used to be
        # able to move the selection (see _refresh_source_data re-selecting prev_selected_index)
        # - and what then got deleted was not what the user had highlighted.
        paths = self._extract_full_paths_from_indices(self.selectedIndexes())
        if len(paths) == 0:
            return
        item_names = [extract_filename_from_path(p) for p in paths]
        # Worked out here, while the rows are still on screen
        name_to_select_after = self._item_name_to_select_after_removing(
            {index.row() for index in self.currently_selected_filename_indices})

        reply = self.make_sure_user_wants_to_remove_items(item_names, permanently)
        if reply != QMessageBox.StandardButton.Yes:
            logger.info("FileExplorerTable._remove_items - the user said no")
            return
        else:
            logger.info(f"FileExplorerTable._remove_items - "
                        f"{'permanently deleting' if permanently else 'moving to the Trash'} "
                        f"{len(paths)} item(s): {paths}")
            for thrd in self.deletion_threads:
                if not thrd.currently_running:
                    thrd.quit()
                    self.deletion_threads.remove(thrd)

            self.cancel_cut_items()
            self.browsing_history_manager.remove_paths_and_subpaths_from_history(paths)
            deletion_thread = DeletionThread(paths, permanently)
            self.deletion_threads.append(deletion_thread)
            # The worker can't put up a dialog itself, so it records a missing Trash and we
            # report it here, on the UI thread, once it has finished - which is also when the
            # items are actually gone and the next item can be selected.
            deletion_thread.finished.connect(
                lambda: self._after_deletion(deletion_thread, item_names,
                                             name_to_select_after))
            deletion_thread.start()
            self.encompassing_uis_manager.remove_paths_and_subpaths_from_browsing_histories(paths)
            self.deletion_timer = \
                single_run_qtimer(200, lambda: self.encompassing_uis_manager.refresh_all_uis())


    def _after_deletion(self, deletion_thread, deleted_item_names: list[str],
                        name_to_select: str = None):
        """Runs on the UI thread when the deletion thread has finished."""
        if getattr(deletion_thread, 'trash_unavailable', False):
            # Nothing was deleted (the volume has no Trash), so the items the user tried to
            # delete are still there. Keep them selected - the refresh this deletion scheduled
            # would otherwise clear the selection, leaving the user nothing to retry with
            # (permanent deletion is the offered way out).
            prompt_trash_unavailable(volume_of_path(self.path), len(deleted_item_names))
            self.select_only_these_items(deleted_item_names)
            return
        if name_to_select is not None:
            # Recorded rather than selected once, so the selection survives the directory
            # refresh that the deletion sets off a moment later
            self.select_only_this_item(name_to_select)

    def remove_items(self):
        self._remove_items(permanently=False)

    def permanently_remove_items(self):
        self._remove_items(permanently=True)


    def open_properties(self):
        # Discard any closed properties dialog boxes
        self.properties_dialog_boxes = [prop_box for prop_box in self.properties_dialog_boxes
                                        if prop_box.is_currently_presented]
        items_paths = self._extract_full_paths_from_indices(self.selectedIndexes())
        if len(items_paths) == 1:
            properties = PropertiesWindowSingleItem(self.selected_item_path, self)
        else:
            properties = PropertiesWindowMultipleItems(items_paths, self)
        try:
            properties.move_to_random_position(self.encompassing_ui.splitter.pos().x(),
                                               self.encompassing_ui.splitter.pos().y())
            properties.show()
            self.properties_dialog_boxes.append(properties)
        except:
            pass


    def keep_selection_as_prev(self, indices: list[QtCore.QModelIndex]):
        if len(indices) > 0:  # Something was already selected
            self.prev_selected_index = indices[0]
        else:
            self.prev_selected_index = None


    def change_path(self, new_path: str,
                    reset_path_history: bool = True,
                    direction: int = None,   # In case user clicks on back/forward button
                    reset_tree_selection: bool = True,
                    selected_path_after_change: str = None):

        if new_path == self.browsing_history_manager.curr_path():
            return 1

        logger.info(f"Changing path from {self.path} to {new_path}")

        self.pandasModel.replace_data_and_path(
            get_dataframe_of_file_names_in_directory(new_path), new_path,
            self.encompassing_uis_manager.get_columns_ordering_scheme(new_path))
        self.connect_filesystem_watcher()

        self.encompassing_ui.path_changed(self, new_path, reset_tree_selection)

        if direction is not None:
            self.browsing_history_manager.move_to_path_in_direction(direction)
        else:
            self.browsing_history_manager.add_path(new_path)

        if reset_path_history:
            self.browsing_history_manager.reset_head_to_current_path()
        self.prev_selected_index = None
        self._names_to_keep_selected = []
        self._name_to_scroll_to = None
        self.just_changed_path_flag = True

        # Select the directory from which user changed path
        if selected_path_after_change is not None:
            text = selected_path_after_change.split('/')[-1]
            self.select_row_where_item_text_is(text)

        return 1


    def _move_item_to_first_row(self, item_name: str):
        """Show <item_name> above everything else, folders included, whatever the sort order.
        Lasts until the next re-sort or refresh; refreshes wait while the item is being named."""
        is_item = (self.source_data.iloc[:, conf.FILENAME_COLUMN_INDEX] == item_name).to_numpy()
        new_order = np.concatenate([np.flatnonzero(is_item), np.flatnonzero(~is_item)])
        self.pandasModel.beginResetModel()
        self.pandasModel._data = self.source_data.iloc[new_order].reset_index(drop=True)
        self.pandasModel.endResetModel()
        self.scrollToTop()

    def _is_naming_new_item(self) -> bool:
        # The view's state is checked because a re-sort (a click on a column header) closes the
        # editor without reporting it, which leaves _pending_created_item_name set.
        return self._new_item_editor_is_due or (
            self._pending_created_item_name is not None
            and self.state() == QAbstractItemView.State.EditingState)

    def create_new_dir(self):
        if not os.path.exists(self.path):
            prompt_message("Path no longer exists",
                           "The current path you are in (" + self.path + ") no longer exist")
        all_current_directories = get_all_items_in_path(self.browsing_history_manager.curr_path(), 2)
        new_dir_name = next_new_dir_name(all_current_directories, conf.NEW_FOLDER_NAME_TEMPLATE)
        new_folder_path = os.path.join(self.browsing_history_manager.curr_path(), new_dir_name)
        logger.info("file_explorer_table.create_new_dir: " + new_folder_path)
        os.mkdir(new_folder_path)
        self._pending_created_item_name = new_dir_name
        self.encompassing_uis_manager.keep_last_action(UserAction_CreateItem(new_folder_path))
        with self.watcher:  # Temporarily disable files watcher
            self.pandasModel.insertRows({'Name': new_dir_name,
                                         'Date modified': get_item_date_modified(new_folder_path),
                                         'Size': '--',
                                         'Type': 'Folder',
                                         'file_type': conf.FOLDER_ICON_NAME,
                                         'size_raw': 0,
                                         'extension_n_char': 0,
                                         'date_modified_raw': os.path.getmtime(new_folder_path),
                                         'is_folder': True, 'is_hidden': False})
            self._move_item_to_first_row(new_dir_name)
        self._new_item_editor_is_due = True
        self.click_timer = \
            single_run_qtimer(100, self.invoke_filename_editor,
                              index=self.index_of_item_name(new_dir_name))

    def create_new_file(self, filename_with_ext: str):
        if not os.path.exists(self.path):
            prompt_message("Path no longer exists",
                           "The current path you are in (" + self.path + ") no longer exist")
            return
        new_file_path = increment_max_item_name(
            get_all_item_names_in_directory(self.path), self.path, filename_with_ext)
        new_file_name = os.path.basename(new_file_path)
        logger.info("file_explorer_table.create_new_file: " + new_file_path)
        success = create_file(new_file_path)
        self._pending_created_item_name = new_file_name
        self.encompassing_uis_manager.keep_last_action(UserAction_CreateItem(new_file_path))
        with self.watcher:  # Temporarily disable files watcher
            self.pandasModel.insertRows({'Name': new_file_name,
                                         'Date modified': get_item_date_modified(new_file_path),
                                         'Size': size_bytes_to_string(0),
                                         'Type': get_file_type(new_file_path),
                                         'file_type': get_type_as_icon_string(new_file_path),
                                         'size_raw': 0,
                                         'extension_n_char':
                                             len(extract_extension_from_path(new_file_path)),
                                         'date_modified_raw': os.path.getmtime(new_file_path),
                                         'is_folder': False, 'is_hidden': False})
            self._move_item_to_first_row(new_file_name)
        self._new_item_editor_is_due = True
        self.click_timer = \
            single_run_qtimer(100, self.invoke_filename_editor,
                              index=self.index_of_item_name(new_file_name))
        return success

    def add_new_ui(self):
        logger.info("Adding new ui")
        self.encompassing_uis_manager.create_new_window(root_dir_path=conf.DEFAULT_PATH)


    def open_item(self, item_path: str, app_name: str = None):
        logger.info("FileExplorerTable.open_item")
        if is_dir(item_path):
            success = self.change_path(item_path)
        else:
            success = run_file_in_terminal(item_path, app_name)
        return success


    def on_enter(self):
        selected_indices = self.selectedIndexes()
        if len(selected_indices) == 0:
            # Nothing selected
            return
        if len(selected_indices) > self.num_columns_shown:
            # More than one item selected
            return
        new_path = self.get_full_path_of_index(selected_indices[0])
        if is_dir(new_path):
            try:
                self.change_path(new_path)
            except:
                pass
        else:
            self.open_item(new_path)


    def open_file_with_specified_app(self, full_file_path: str):
        select_app_dialog = \
            QFileDialogWithCheckbox(directory=APPLICATION_DIRECTORIES[0],
                                    checkbox_text="Use this app as the defalt app "
                                                  "for itmes of this type")
        outcome = select_app_dialog.exec()
        selected_app = select_app_dialog.selectedFiles()[0]
        if outcome == 1:
            if is_path_an_app(selected_app):
                if select_app_dialog.checkbox.isChecked():
                    self.set_default_app_for_files_with_extension(full_file_path, selected_app)
                self.open_item(full_file_path, selected_app)
            else:
                prompt_message("Not an app",
                               f"Selection ('{selected_app}') is not a valid app",
                               QMessageBox.StandardButton.Ok)


    def open_item_with_app(self, item_path: str, app_path: str):
        """Open one item with a specific app, picked from the "Open with" submenu.

        Unlike open_item, a directory is handed to the app instead of being navigated into -
        that is the point of choosing e.g. Terminal or VS Code for a folder.
        """
        logger.info(f"FileExplorerTable.open_item_with_app: {item_path}, {app_path}")
        return run_file_in_terminal(item_path, app_path)


    def set_default_app_for_files_with_extension(self, path_of_file_with_ext: str, app_path: str):
        logger.info(f"FileExplorerTable.set_default_app_for_files_with_extension: {path_of_file_with_ext}, {app_path}")
        extensions_to_icons_mapper. \
            set_default_app_for_extension(path_of_file_with_ext, app_path)
        ext = extract_extension_from_path(path_of_file_with_ext)
        if extensions_to_icons_mapper.extension_has_existing_icon(ext):
            icon_full_path = \
                extensions_to_icons_mapper.get_icon_path_for_extension(
                    extract_extension_from_path(path_of_file_with_ext)
                )
            save_app_icon_in_app_icons_dir(icon_full_path, ext,
                                           delete_tmp_dir_after_completion=True)


    def invoke_filename_editor(self, **args):
        self._new_item_editor_is_due = False
        try:
            self.edit(args['index'])
            logger.info("FileExplorerTable.invoke_filename_editor: success")
        except:
            logger.info("FileExplorerTable.invoke_filename_editor: failure")
            return


    def on_selectionChanged(self, selected, deselected):
        """
        Called when the selection is changed (either by clicking on a not-selected item,
        or by using the arrow keys).
        Clicking on an already-selected item will not invoke this method.
        """
        time_now = time.time()
        # The user picking something else ends the "keep the pasted items selected" state.
        # Our own re-application sets the guard, so it doesn't cancel itself.
        if not self._reapplying_selection:
            self._names_to_keep_selected = []
        self.prev_selected_index = deselected.indexes()[0] if len(deselected.indexes()) > 0 else None
        self.last_selected_index = selected.indexes()[0] if len(selected.indexes()) > 0 else None
        size_items = beautify_bytes_size(self.total_size_of_selected_files())[2]
        num_items = len(self.currently_selected_filename_indices)
        self.encompassing_ui.refresh_bottom_toolbar_text(self, num_items, size_items)
        self.last_selection_change_time = time_now


    def on_clicked(self, index):
        time_now = time.time()
        if self.click_timer is not None:
            self.click_timer.stop_timer()

        # on_selectionChanged will not be invoked when user clicks on the same item which was
        #  already selected, so need to check this programatically
        time_lag_since_last_selection_change = time_now - self.last_selection_change_time

        # Rename item:
        if time_lag_since_last_selection_change > 0.32:
                self.click_timer = \
                    single_run_qtimer(500, self.invoke_filename_editor, index=index)
        self.keep_selection_as_prev(self.selectedIndexes())



    def on_doubleClicked(self, index):
        if self.click_timer is not None:
            self.click_timer.stop_timer()
        logger.info("FileExplorerTable.on_doubleClicked")
        clicked_item_full_path = os.path.join(self.path, index.data())
        success = self.open_item(clicked_item_full_path)
        if success == 256:  # Could not find an application to open the file with
            msg = f"Could not find a proper application to open item {index.data()}"
            select_app_txt = "Select app"
            dialog = QDialogFreeTextButtons([select_app_txt, "Cancel"],
                                            title_text="No app found", message_text=msg,
                                            btn_width=120)
            dialog.exec()
            if dialog.clicked_button == select_app_txt:
                self.open_file_with_specified_app(clicked_item_full_path)

    def trigger_context_menu(self):
        if len(self.selectedIndexes()) > 0:
            index = self.selectedIndexes()[0]
        else:
            return None
        if index.isValid():
            rect = self.visualRect(index)
            pos = rect.center()
            self.show_context_menu(pos)


    """
        Copy, cut, paste...
    """
    def copy_selected_items_to_clipboard(self):
        item_paths = self.selected_items_paths
        mime_data = QMimeData()
        mime_data.setUrls([QUrl.fromLocalFile(p) for p in item_paths])
        QApplication.clipboard().setMimeData(mime_data)
        self.cancel_cut_items()
        logger.info(f"Copied item(s) {item_paths} to clipboard")

    def copy_item_path_to_clipboard(self):
        item_path = self.selected_item_path
        if item_path is None:
            return
        QApplication.clipboard().setText(item_path)
        self.make_cut_items_greyed_out()
        self.cancel_cut_items()
        logger.info(f"Copied file path {item_path} to clipboard")

    def copy_items_names_to_clipboard(self):
        """Put the selected item names on the clipboard as plain text, one per line."""
        # Row order, not click order: selectedIndexes() lists indexes in the order they were
        # selected, and a paste should read the way the table reads. One line per name is what
        # makes a paste into a text editor land on adjacent rows.
        names = [index.data() for index in
                 sorted(self.currently_selected_filename_indices, key=lambda i: i.row())]
        if len(names) == 0:
            return
        QApplication.clipboard().setText("\n".join(names))
        # Putting text on the clipboard replaces the file URLs a pending cut left there, so the
        # cut state goes too - same reasoning as copy_item_path_to_clipboard
        self.cancel_cut_items()
        logger.info(f"Copied item name(s) {names} to clipboard")

    def copy_current_path_to_clipboard(self):
        QApplication.clipboard().setText(self.path)


    def paste_items_from_clipboard(self):
        delete_after_pasting = (len(self.encompassing_uis_manager.cut_items_names) > 0)
        self.encompassing_uis_manager.\
            paste_items_from_clipboard(dest_path=self.path,
                                       delete_source_after_paste=delete_after_pasting)
        self.cancel_cut_items()


    def cut_item(self):
        logger.info("FileExplorerTable.cut_item")
        self.copy_selected_items_to_clipboard()
        indices = self.selectedIndexes()
        item_names = list(set(self.get_filenames_from_indices(indices)))
        self.encompassing_uis_manager.cut_items_names = item_names
        self.encompassing_uis_manager.cut_items_path = self.path
        self.make_cut_items_greyed_out()

    def make_cut_items_greyed_out(self):
        self.pandasModel.cut_items = self.encompassing_uis_manager.cut_items_names
        self.pandasModel.cut_items_path = self.encompassing_uis_manager.cut_items_path
        row_nums = self.row_nums_where_items_texts_are(self.pandasModel.cut_items)
        if len(row_nums) > 0:
            self.refresh_display_for_items(min(row_nums), max(row_nums))

    def on_escape(self):
        self.cancel_cut_items()

    def cancel_cut_items(self):
        if len(self.encompassing_uis_manager.cut_items_names) > 0:
            cut_items_tmp = self.pandasModel.cut_items.copy()
            self.pandasModel.cut_items = []
            self.encompassing_uis_manager.cancel_cut_items()
            row_nums = self.row_nums_where_items_texts_are(cut_items_tmp)
            if len(row_nums) > 0:
                self.refresh_display_for_items(min(row_nums), max(row_nums))

    """
        Navigation using keyboard shortcuts
    """
    def go_to_previous_path(self):
        logger.info("FileExplorerTable.go_to_previous_path")
        if self.browsing_history_manager.has_history():
            prev_path = self.browsing_history_manager.prev_path()
            if os.path.exists(prev_path):
                self.change_path(prev_path, False, 1)

    def go_to_next_path(self):
        logger.info("FileExplorerTable.go_to_next_path")
        if self.browsing_history_manager.has_forward_paths():
            next_path = self.browsing_history_manager.next_path()
            if os.path.exists(next_path):
                self.change_path(next_path, False, -1)

    def go_to_parent_dir(self):
        logger.info("FileExplorerTable.go_to_parent_dir")
        if is_root(self.browsing_history_manager.curr_path()):
            return
        parent_path = parent_directory(self.browsing_history_manager.curr_path())
        if is_dir(parent_path):
            try:
                curr_path = self.browsing_history_manager.curr_path()
                if os.path.exists(self.path):
                    self.change_path(parent_path, selected_path_after_change=curr_path)
                else:
                    # Path user is in no longer exists (was deleted)
                    self.change_path(parent_path)
            except:
                pass

    def extend_selection_downwards(self):
        self.row_selection_extender(1)

    def extend_selection_upwards(self):
        self.row_selection_extender(-1)

    def select_all(self):
        logger.info("FileExplorerTable.select_all")
        self.selectAll()

    def go_to_item_starting_with_string(self, st: str):
        names_arr = self.source_data['Name'].str.lower().to_numpy()
        items_starting_with_st = np.where([x[0] == st for x in names_arr])[0]
        if items_starting_with_st.shape[0] > 0:
            self.selectRow(items_starting_with_st[0])


    """
        Keyboard shortcuts mappings
    """
    def initialize_all_key_sequences(self):
        # Remove all existing shortcuts:
        for act in self.actions():
            act.setShortcut(QKeySequence())
        for i in range(len(conf.get("keyboard_shortcuts"))):
            func_name = list(conf.get("keyboard_shortcuts").keys())[i]
            for shortcut in conf.get("keyboard_shortcuts")[func_name]:
                create_qaction_key_sequence(self, shortcut,
                                            map_shortcut_name_to_func(self, func_name))


    def select_all_items_from_curr_to_end(self):
        if len(self.selectedIndexes()) == 0:
            self.select_all()
        else:
            self.select_rows(self.first_selected_item_index.row(), self.num_items - 1)
        self.row_selection_extender.reset()

    def select_all_items_from_curr_to_head(self):
        if len(self.selectedIndexes()) > 0:
            self.select_rows(0, self.first_selected_item_index.row())
            self.row_selection_extender.reset()


    def focusInEvent(self, event):
        # Mark this table's pane as the active one whenever it gains focus
        # (click, Tab, or programmatic setFocus). No-op in single-pane mode.
        if self.encompassing_ui is not None:
            self.encompassing_ui.set_active_pane_by_table(self)
        super().focusInEvent(event)

    # Key press events in general (not related to any specific widget)
    def keyPressEvent(self, e):
        if not self.hasFocus():
            return
        new_row = map_key_to_new_row_num(e.key(), self)
        if new_row is not None:
            self.keep_selection_as_prev(self.selectedIndexes())
            self.selectRow(new_row)
        else:
            if e.key() == QtCore.Qt.Key.Key_Delete:  # Delete
                if len(self.selectedIndexes()) > 0:
                    self.remove_items()
            elif e.key() == QtCore.Qt.Key.Key_F2:    # F2
                self.rename_item()
            elif (e.key() == QtCore.Qt.Key.Key_Return) or (e.key() == QtCore.Qt.Key.Key_Enter):    # Enter
                    self.on_enter()
            elif e.key() == QtCore.Qt.Key.Key_Escape:    # Enter
                self.on_escape()
            else:
                self._type_ahead_search(e)

    def _type_ahead_search(self, e):
        """Windows-style type-to-navigate: printable keystrokes accumulate into a
        buffer (reset after a short pause) and jump to the first matching filename.
        If the accumulated buffer matches nothing, the keystroke is retried on its own
        rather than being ignored - see resolve_type_ahead()."""
        # Ctrl/Cmd/Alt combos are keyboard shortcuts, not type-ahead input.
        disallowed = (QtCore.Qt.KeyboardModifier.ControlModifier
                      | QtCore.Qt.KeyboardModifier.MetaModifier
                      | QtCore.Qt.KeyboardModifier.AltModifier)
        if e.modifiers() & disallowed:
            return
        char = e.text()
        if not char or not char.isprintable() or char.isspace():
            return

        now = time.monotonic()
        self._type_ahead_buffer = update_type_ahead_buffer(
            self._type_ahead_buffer, char, now - self._type_ahead_last_keystroke)
        self._type_ahead_last_keystroke = now

        filenames = self.model()._data.iloc[:, conf.FILENAME_COLUMN_INDEX].tolist()
        selected = self.selectedIndexes()
        current_row = selected[0].row() if len(selected) > 0 else None
        # resolve_type_ahead may rewrite the buffer down to this single keystroke when the
        # accumulated one matched nothing, so assign it back rather than discarding it.
        target_row, self._type_ahead_buffer = resolve_type_ahead(
            filenames, self._type_ahead_buffer, current_row)
        if target_row is not None:
            self.keep_selection_as_prev(selected)
            self.selectRow(target_row)
            self.scrollTo(self.model().index(target_row, 0))


    """
        Miscellaneous methods
    """
    def on_header_clicked(self, col):
        logger.info("FileExplorerTable.on_header_clicked")
        self.encompassing_uis_manager.switch_ordering_of_file_explorer_column(col, self.path)
        self.pandasModel.columns_ordering_scheme = \
            self.encompassing_uis_manager.get_columns_ordering_scheme(self.path)
        with self.watcher:  # Temporarily disable files watcher
            self.pandasModel.enforce_sorting()

    def format_headers(self, cols_to_hide: list[int] = []):
        logger.info("FileExplorerTable.format_headers")
        self.header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft)
        self.header.setFont(QFont(conf.TEXT_FONT))
        self.header.setStretchLastSection(True)
        self.header.setStyleSheet(conf.FILE_EXPLORER_HEADER_STYLE)
        for col_i in cols_to_hide:
            self.hideColumn(col_i)

    def _configure_headers(self):
        # Rows
        if conf.FILE_EXPLORER_SHOW_ROW_NUMBERS:
            self.verticalHeader().setVisible(True)
            self.verticalHeader().setStyleSheet(conf.FILE_EXPLORER_ROWS_STYLE)
        else:
            self.verticalHeader().setVisible(False)
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.verticalHeader().setDefaultSectionSize(conf.FILE_EXPLORER_ROW_HEIGHT)

        # Headers
        self.header = self.horizontalHeader()
        self.num_columns_shown = self.num_columns - len(self.cols_to_hide)
        self.format_headers(self.cols_to_hide)
        self.header.sectionClicked.connect(self.on_header_clicked)

    def _set_cols_widths(self):
        for col_width_pair in [(0, conf.FILE_EXPLORER_COL_WIDTH_1),
                               (1, conf.FILE_EXPLORER_COL_WIDTH_2),
                               (2, conf.FILE_EXPLORER_COL_WIDTH_3),
                               (3, conf.FILE_EXPLORER_COL_WIDTH_4)]:
            self.setColumnWidth(col_width_pair[0], col_width_pair[1])


    def _schedule_refresh(self, changed_path: str = None):
        """
        Coalesces filesystem-change notifications into a single refresh. A paste or delete of N
        items fires up to N notifications, and each _refresh_source_data is a full directory
        re-read on the UI thread - restarting this timer collapses the whole burst into one.
        """
        self._refresh_debounce_timer.start(conf.REFRESH_DEBOUNCE_MS)

    def _refresh_source_data(self):
        if self._is_naming_new_item():
            # A refresh would re-sort the list and close the name editor, losing what was typed.
            # Try again shortly.
            self._schedule_refresh()
            return
        logger.info("FileExplorerTable._refresh_source_data")
        # NOTE: deliberately not wrapped in `with self.watcher:`. That removes and re-adds the
        # only watched path, which tears down and rebuilds the FSEvents stream on every refresh
        # (slow, and changes landing in the gap are lost). A refresh we trigger ourselves is
        # harmless now: it coalesces through _schedule_refresh, and refresh_data() early-returns
        # when the directory contents are unchanged.
        self.pandasModel.refresh_data()
        # Items a paste (or anything else using keep_after_refresh) asked to keep selected
        # win over the single-row restore below: that restore's selectRow would fire
        # on_selectionChanged and drop the recorded names on the very refresh they are
        # meant to survive.
        is_selection_kept = self._reapply_kept_selection()
        name_to_scroll_to, self._name_to_scroll_to = self._name_to_scroll_to, None
        # Only while it is still selected: the user may have clicked another item since
        if name_to_scroll_to in self.currently_selected_filenames:
            self.scrollTo(self.index_of_item_name(name_to_scroll_to))
        if is_selection_kept or len(self._names_to_keep_selected) > 0:
            return
        # Select the item which was selected before the refresh
        if self.prev_selected_index is not None:
            row = self.prev_selected_index.row()
            if self.source_data.shape[0] > row:
                logger.info("FileExplorerTable._refresh_source_data, self.source_data.shape[0] > row")
                if self.source_data.iloc[row, conf.FILENAME_COLUMN_INDEX] == \
                        self.prev_selected_index.data():
                    try:
                        self.selectRow(self.prev_selected_index.row())
                    except:
                        self.keep_selection_as_prev(self.selectedIndexes())

    def zip_items(self, indices_to_zip: list[QtCore.QModelIndex] = None):
        if indices_to_zip is not None:
            paths_to_zip = self._extract_full_paths_from_indices(indices_to_zip)
        else:
            paths_to_zip = self._extract_full_paths_from_indices(self.selectedIndexes())
        zip_filename = "zip_" + datetime.datetime.now().strftime('%Y%m%d_%H%M%S') + ".zip"
        zip_filename_path = os.path.join(self.path, zip_filename)

        zipping_thread = ItemsZipper(paths_to_zip, zip_filename_path,
                                     user_communications_ui=self.user_communications_ui)
        self.zipping_threads.append(zipping_thread)
        zipping_thread.run()

        self.click_timer = \
            single_run_qtimer(1000,
                              lambda: self.encompassing_uis_manager.refresh_all_uis())

    def refresh_all_configurations(self):
        logger.info("FileExplorerTable.refresh_all_configurations")
        self.header.setStyleSheet(conf.FILE_EXPLORER_HEADER_STYLE)
        self.verticalHeader().setStyleSheet(conf.FILE_EXPLORER_ROWS_STYLE)
        self.verticalHeader().setDefaultSectionSize(conf.FILE_EXPLORER_ROW_HEIGHT)
        self.setStyleSheet(conf.FILE_EXPLORER_STYLE)
        self.vertical_scrollbar.setStyleSheet(conf.VERTICAL_SCROLLBAR_STYLE)
        self.horizontal_scrollbar.setStyleSheet(conf.HORIZONTAL_SCROLLBAR_STYLE)
        # The persistent context menus keep the stylesheet from construction time, so
        # re-style them here when the config (e.g. theme colors) changes.
        self.context_menu_delegate.reconfigure_styles()
        self.model().refresh_data()

    def set_scrollbars(self):
        logger.info("FileExplorerTable.set_scrollbars")
        self.vertical_scrollbar = QScrollBar()
        self.horizontal_scrollbar = QScrollBar()
        self.vertical_scrollbar.setStyleSheet(conf.VERTICAL_SCROLLBAR_STYLE)
        self.horizontal_scrollbar.setStyleSheet(conf.HORIZONTAL_SCROLLBAR_STYLE)
        self.setVerticalScrollBar(self.vertical_scrollbar)
        self.setHorizontalScrollBar(self.horizontal_scrollbar)

    def sizeHint(self):
        if self.xdim is None:
            return super().sizeHint()
        else:
            return QSize(self.xdim, 681)

    def release_resources(self):
        """Stop and drop everything this table keeps running. Called from ui.release_resources
        when the window closes, while the widgets are still valid - see the explanation there."""
        logger.info("FileExplorerTable.release_resources")
        watcher = getattr(self, 'watcher', None)
        if watcher is not None:
            try:
                watcher.directoryChanged.disconnect(self._schedule_refresh)
                watcher.fileChanged.disconnect(self._schedule_refresh)
            except (RuntimeError, TypeError):
                # Already disconnected, or the C++ object is gone - either way there is
                # nothing left to disconnect
                pass
            watched = watcher.directories() + watcher.files()
            if watched:
                watcher.removePaths(watched)
            self.watcher = None

        self._refresh_debounce_timer.stop()
        # single_run_qtimer objects: each holds a bound method of this table, so a pending one
        # would also fire against a window that is on its way out
        for timer_attribute in ('click_timer', 'print_stuff_timer', '_kept_selection_timer'):
            timer = getattr(self, timer_attribute, None)
            if timer is not None:
                timer.stop_timer()
                setattr(self, timer_attribute, None)
        self._names_to_keep_selected = []

        for prop_box in self.properties_dialog_boxes:
            prop_box.close()
        self.properties_dialog_boxes = []

        for zipper in self.zipping_threads:
            zipper.cancel()
        self.zipping_threads = []

    # Reacts to changes in the file system (e.g., renaming, deleting, etc.)
    def connect_filesystem_watcher(self):
        if getattr(self, 'watcher', None) is not None:
            self.watcher.directoryChanged.disconnect(self._schedule_refresh)
            self.watcher.fileChanged.disconnect(self._schedule_refresh)
            if self.watcher.path in self.watcher.directories():
                self.watcher.removePath(self.watcher.path)
        # Drop a refresh queued for the directory we just navigated away from
        self._refresh_debounce_timer.stop()
        self.watcher = SinglePathQFileSystemWatcherWithContextManager(self.path)
        self.watcher.directoryChanged.connect(self._schedule_refresh)
        self.watcher.fileChanged.connect(self._schedule_refresh)
