import os
from PySide6.QtWidgets import (QTableView, QAbstractItemView, QMenu, QFrame, QHeaderView,
                               QFileDialog)
from PySide6.QtCore import Qt, QSize
from src.utils.os_utils import *
from src.data_models import MiscItemsTable
from src.shared.locations import DRAGGING_ICON, BASE_ICONS_DIR, ICONS_DIR, SYSTEM_ROOT_DIR, \
    SYSTEM_DEFAULT_ICONS_DIR
from src.utils.utils import configure_context_menu, add_actions_to_context_menu, get_full_icon_path
from src.shared.vars import conf_manager as conf
from PySide6.QtCore import QMimeData
from PySide6.QtGui import QColor, QPainter, QPixmap, QDrag

DROP_LINE_THICKNESS = 2


class DragAndDropFunctionality():
    def startDrag(self, supportedActions):
        drag = QDrag(self)
        mimeData = self.model().mimeData(self.selectedIndexes())
        drag.setMimeData(mimeData)
        dropAction = drag.exec(Qt.DropAction.MoveAction)

    def dragEnterEvent(self, event):
        event.accept()

    def dragMoveEvent(self, event):
        event.accept()

    def dropEvent(self, event):
        source = event.source()
        if source is not self:
            source_model = source.model()
            target_model = self.model()
            selected_indexes = [x for x in source.selectedIndexes() if x.column() == 0]
            return source_model, target_model, selected_indexes
        else:
            return None, None, None


class LinksTable(DragAndDropFunctionality, QTableView):
    def __init__(self, favorites_dict=None,
                 row_height: int = conf.FAVORITES_ROW_HEIGHT,
                 spacer_column_indent: int = 0,
                 parent=None, encompassing_ui=None):
        super().__init__(parent=parent)
        self.encompassing_ui = encompassing_ui
        self.table = MiscItemsTable(favorites_dict, spacer_column_indent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.verticalHeader().setDefaultSectionSize(row_height)
        self.setModel(self.table)
        self.setShowGrid(False)
        if spacer_column_indent > 0:
            for col_i in range(2, len(self.table.columns)):
                self.setColumnHidden(col_i, True)
        else:
            for col_i in range(1, len(self.table.columns)):
                self.setColumnHidden(col_i, True)
        self.horizontalHeader().hide()
        self.verticalHeader().hide()
        if spacer_column_indent > 0:
            self.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            self.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        else:
            self.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.setIconSize(QSize(20, 20))

        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        # self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setDropIndicatorShown(True)

        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self.contextMenuEvent)
        self.index_right_clicked_on = None

        # Drag & drop of files coming from a file-explorer table: the row those files would
        # be moved into (-1 = none), and the dragged files, resolved once when the drag enters
        # so that dragMoveEvent doesn't hit the filesystem on every mouse move.
        self._drop_target_row = -1
        self._dragged_file_paths = []

        # Reordering the bookmarks by drag & drop, or adding folders dragged from a file-explorer
        # table: the bookmark row being dragged (-1 = none), whether the drag brings folders that
        # are not bookmarked yet, and where the item would land if dropped now, as the number of
        # rows above the line that marks the place (-1 = no line).
        self._dragged_row = -1
        self._drag_has_new_folders = False
        self._drop_line_gap = -1

    def moveCursor(self, cursorAction, modifiers):
        # Keep arrow-key navigation on the column that holds the visible item text
        # (e.g. "Desktop", "Downloads"), so selection never lands on the empty spacer
        # column or any hidden column.
        name_col = self.table.FAVORITES_FILENAME_COLUMN_INDEX
        # Home / End go to the top / bottom item. QTableView's own Home / End move along the
        # current row (first / last column), which here would leave the selection where it was.
        row_count = self.table.rowCount(0)
        if row_count > 0:
            if cursorAction == QAbstractItemView.CursorAction.MoveHome:
                return self.table.index(0, name_col)
            if cursorAction == QAbstractItemView.CursorAction.MoveEnd:
                return self.table.index(row_count - 1, name_col)
        index = super().moveCursor(cursorAction, modifiers)
        if index.isValid() and index.column() != name_col:
            index = index.siblingAtColumn(name_col)
        return index

    def dragMoveEvent(self, e):
        # Highlight the favorite the dragged files would be moved into
        self._set_drop_target_row(
            self._drop_target_row_at(e.position().toPoint()) if self._dragged_file_paths else -1)
        pos = e.position().toPoint()
        if e.source() is self and self._dragged_row >= 0:
            self._set_drop_line_gap(self._drop_line_gap_at(pos))
        elif self._drag_has_new_folders:
            self._set_drop_line_gap(self._insertion_gap_at(pos))
        else:
            self._set_drop_line_gap(-1)
        e.accept()

    def dragEnterEvent(self, event):
        source = event.source()
        paths = getattr(source, 'selected_items_paths', None) if source is not self else None
        # Only files are moved into a favorite; folders are added to the favorites list
        folder_paths = [p for p in (paths or []) if is_dir(p)]
        self._dragged_file_paths = [p for p in (paths or []) if p not in folder_paths]
        # appendRow ignores a folder whose name is already in the list
        existing_names = self.table._data.Name.to_list()
        self._drag_has_new_folders = (
            not self._is_title_table() and
            any(os.path.basename(p) not in existing_names for p in folder_paths))
        event.setDropAction(Qt.DropAction.MoveAction)
        event.accept()

    def dragLeaveEvent(self, event):
        self._set_drop_target_row(-1)
        self._dragged_file_paths = []
        self._drag_has_new_folders = False
        self._set_drop_line_gap(-1)
        super().dragLeaveEvent(event)

    def _is_title_table(self) -> bool:
        """The "Bookmarks" title is a LinksTable of its own, with one row whose Path is None."""
        return self.table.rowCount(0) > 0 and self.path_at_row(0) is None

    def _insertion_gap_at(self, pos) -> int:
        """Where a new bookmark dropped at `pos` would be inserted: the boundary between rows
        that is nearest to `pos`, as the number of rows above it."""
        row = self.indexAt(pos).row()
        if row < 0:
            return self.table.rowCount(0)
        is_in_lower_half = pos.y() >= self.rowViewportPosition(row) + self.rowHeight(row) / 2
        return row + 1 if is_in_lower_half else row

    def _reorder_target_row_at(self, pos) -> int:
        """The row a dragged bookmark would have after being dropped at `pos`. The empty space
        below the last item means the last row."""
        row = self.indexAt(pos).row()
        return row if row >= 0 else self.table.rowCount(0) - 1

    def _drop_line_gap_at(self, pos) -> int:
        target_row = self._reorder_target_row_at(pos)
        if target_row == self._dragged_row:
            return -1
        # Moving down, the item lands after the row under the cursor; moving up, before it
        return target_row + 1 if target_row > self._dragged_row else target_row

    def _set_drop_line_gap(self, gap: int):
        if gap != self._drop_line_gap:
            self._drop_line_gap = gap
            self.viewport().update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._drop_line_gap < 0:
            return
        if self._drop_line_gap == 0:
            boundary_y = self.rowViewportPosition(0)
        else:
            row_above = self._drop_line_gap - 1
            boundary_y = self.rowViewportPosition(row_above) + self.rowHeight(row_above)
        # Centered on the boundary between the two rows, but never outside the visible area
        y = max(0, min(boundary_y - DROP_LINE_THICKNESS // 2,
                       self.viewport().height() - DROP_LINE_THICKNESS))
        painter = QPainter(self.viewport())
        painter.fillRect(0, y, self.viewport().width(), DROP_LINE_THICKNESS,
                         QColor(*conf.rgb_string_into_tuple(conf.LEFT_PANE_SEPARATOR_COLOR)))
        painter.end()

    def _drop_target_row_at(self, pos) -> int:
        """The row of the favorite under `pos`, or -1 if files can't be moved into it (the
        cursor is below the last item, or the row has no real folder behind it - as is the
        case for the "Bookmarks" title row, whose Path is None)."""
        row = self.indexAt(pos).row()
        if row < 0:
            return -1
        path = self.path_at_row(row)
        return row if path and is_dir(path) else -1

    def _set_drop_target_row(self, row: int):
        if row == self._drop_target_row:
            return
        self._drop_target_row = row
        self.table.drop_target_row = row
        # The between-rows insertion line means "reorder"; don't show it while the highlight
        # says "drop into this folder"
        self.setDropIndicatorShown(row < 0)
        self.viewport().update()

    def startDrag(self, supportedActions):
        # Get the selected indexes and create the mime data
        indexes = self.selectedIndexes()
        if not indexes:
            return

        # Create a QDrag object
        drag = QDrag(self)
        mime = QMimeData()
        mime.setText(str(indexes[0].row()))
        drag.setMimeData(mime)

        # Set a custom pixmap to show while dragging.
        # DRAGGING_ICON is the fallback for when the configured icon file is missing.
        drag.setPixmap(QPixmap(get_full_icon_path(conf.DRAGGED_ITEM_ICON) or DRAGGING_ICON))

        # Start the drag operation. exec returns once the item was dropped or the drag was
        # cancelled.
        self._dragged_row = indexes[0].row()
        try:
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            self._dragged_row = -1
            self._set_drop_line_gap(-1)

    def dropEvent(self, event):
        target_row = self._drop_target_row
        dragged_files = self._dragged_file_paths
        self._set_drop_target_row(-1)
        self._dragged_file_paths = []
        self._drag_has_new_folders = False
        self._set_drop_line_gap(-1)

        source_model, target_model, selected_indexes = super(LinksTable, self).dropEvent(event)
        if source_model is not None:
            # Files dropped on a favorite are moved into the folder it points to. Folders fall
            # through to the loop below, which adds them to the favorites list (appendRow
            # ignores anything that isn't a directory).
            if target_row >= 0 and dragged_files:
                event.acceptProposedAction()
                self.move_files_into_favorite(target_row, dragged_files)
            if selected_indexes:
                insertion_gap = self._insertion_gap_at(event.position().toPoint())
                for index in selected_indexes:
                    if index.isValid():
                        new_item_name = index.data()
                        new_item_path = os.path.join(source_model.path, index.data())
                        previous_row_count = target_model.rowCount(0)
                        target_model.appendRow(new_item_name,
                                               new_item_path,
                                               get_full_icon_path(conf.FOLDER_ICON_NAME))
                        target_model._data.reset_index(drop=True, inplace=True)
                        if target_model.rowCount(0) > previous_row_count:
                            # appendRow adds at the end; move the new row to where the line was
                            target_model.changeItemRow(previous_row_count, insertion_gap)
                            insertion_gap += 1
                        self.update_config_file_favorites_dict()
            event.acceptProposedAction()
        elif type(event.source()).__name__ == "LinksTable":
            self.table.changeItemRow(int(event.mimeData().text()),
                                     self._reorder_target_row_at(event.position().toPoint()))
            self.update_config_file_favorites_dict()
        else:
            super().dropEvent(event)

    def move_files_into_favorite(self, row: int, file_paths: list[str]):
        dest_path = self.path_at_row(row)
        # A file dropped on the favorite of its own folder should do nothing. Without this,
        # paste_items would treat source == destination as a "keep both" request and duplicate it.
        file_paths = [p for p in file_paths if extract_parent_path_from_path(p) != dest_path]
        if not file_paths or self.encompassing_ui is None:
            return
        self.encompassing_ui.encompassing_uis_manager.paste_items(
            dest_path=dest_path, source_paths=file_paths, delete_source_after_paste=True)

    def contextMenuEvent(self, event):
        contextMenu = QMenu(self)
        configure_context_menu(contextMenu)
        self.index_right_clicked_on = self.indexAt(event)
        if (self.index_right_clicked_on.data() == conf.FAVORITES_TITLE or
                self.index_right_clicked_on.data() is None):
            return

        selected_item_path = self.model()._data[
            self.model()._data.Name == self.index_right_clicked_on.data()
        ].Path.iloc[0]

        actions_list = [{"menu_item_name": "Remove from list",
                         "associated_method": self.remove_item_from_list},
                        {"menu_item_name": "Change icon",
                         "associated_method": self.select_new_icon},
                        {"menu_item_name": "Revert to default icon",
                         "associated_method": lambda: self.revert_to_default_folder_icon(selected_item_path)}]
        add_actions_to_context_menu(contextMenu, self, actions_list)

        # Show context menu at the position of the mouse event
        contextMenu.exec(self.mapToGlobal(event))
        self.clearSelection()

    def remove_item_from_list(self):
        item_name_to_remove = self.selectedIndexes()[0].data()
        if item_name_to_remove in self.table._data.Name.to_list():
            self.table.deleteRow(item_name_to_remove)
            self.table._data.reset_index(drop=True, inplace=True)
            self.update_config_file_favorites_dict()

    def revert_to_default_folder_icon(self, item_path):
        if item_path in conf.default_config['BASIC_FAVORITES_DICT']['Path']:
            if item_path == os.path.expanduser("~/Desktop"):
                default_icon_path = os.path.join(BASE_ICONS_DIR, '_desktop_.png')
            elif item_path == os.path.expanduser("~/Downloads"):
                default_icon_path = os.path.join(BASE_ICONS_DIR, '_downloads_.png')
            elif item_path == os.path.expanduser("~/Documents"):
                default_icon_path = os.path.join(BASE_ICONS_DIR, '_document_.png')
        else:
            default_icon_path = os.path.join(BASE_ICONS_DIR, conf.FOLDER_ICON_NAME + '.png')

        self.change_icon(default_icon_path)

    def select_new_icon(self):
        # Open where the previous icon was picked from; fall back to the system icons folder on
        # first use, or if that folder has since been deleted or its volume unmounted
        start_dir = conf.LAST_ICON_SELECTION_DIR
        if not start_dir or not os.path.isdir(start_dir):
            start_dir = SYSTEM_DEFAULT_ICONS_DIR
        # Open dialog box and wait for user selection. getOpenFileName is a static method that
        # builds its own dialog, so no instance is kept here - one used to be stored on self and
        # then never released.
        icon_file_path, _ = \
            QFileDialog.getOpenFileName(self,
                                        "Select icon",
                                        start_dir,
                                        options=QFileDialog.Option.DontResolveSymlinks)
        if icon_file_path == '':
            return
        # Written to config.json along with the rest of the config when the last window closes
        conf.set_attr('LAST_ICON_SELECTION_DIR', os.path.dirname(icon_file_path))
        self.change_icon(icon_file_path)

    def change_icon(self, new_icon_full_path: str):
        if self.index_right_clicked_on is not None:
            icn_name = ('favorites_' +
                        self.index_right_clicked_on.data() +
                        '.' +
                        extract_extension_from_path(new_icon_full_path))
            dest_icon_name = os.path.join(ICONS_DIR, icn_name)
            copy_item(new_icon_full_path, dest_icon_name)
            self.table._data.iloc[self.index_right_clicked_on.row(), 3] = dest_icon_name
            self.clearSelection()
            self.update_config_file_favorites_dict()

    def update_config_file_favorites_dict(self):
        fv_dct = self.table._data.loc[:, ['Name', 'Path', 'icon_full_path']].to_dict(orient='list')
        conf.set_attr('BASIC_FAVORITES_DICT', new_att_value=fv_dct)

    def path_at_row(self, row: int) -> str:
        return self.table._data.loc[row, 'Path']
