# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

CleanFinder is a macOS desktop file manager (PySide6/Qt), styled after the Windows 10 file explorer, meant to be cleaner and more customizable than Finder. Entry point is `CleanFinder.py`. Tested informally on Sonoma; "a bit buggy" on Sequoia.

## Setup

The project's venv is at `/Users/roi.granot/PycharmProjects/CleanFinderVenv` (not inside this repo).

```
pip install --upgrade pip
pip install Foundation==0.1.0a0.dev1
# Then rename the two "foundation" site-packages folders to "Foundation" (capital F):
#   .../site-packages/foundation -> Foundation
#   .../site-packages/foundation-0.1.0a0.dev1.dist-info -> Foundation-...
pip install -r requirements.txt
```

Key deps: PySide6 (Qt UI), pandas/numpy (file-explorer-table backing store), pyobjc/Foundation (macOS integration), send2trash, icnsutil, pillow.

## Running

```
python CleanFinder.py
```

On first run (governed by `should_reset.txt` containing `"1"`), an `InstallationUiWidget` (`src/installation.py`) runs a setup flow before the main app starts; setting that file's contents back to `"1"` forces the installation flow again. `results/` (logs, generated icons, cached config) is created on demand next to wherever the app's working directory resolves to — see the docstring at the top of `CleanFinder.py` for the script-vs-bundled-app working-directory logic (matters for py2app/Nuitka/PyInstaller builds).

## Tests

Tests use `unittest`, not pytest (pytest is not installed in the venv). Run from the repo root so `src` resolves as a package:

```
python3 -m unittest tests.utils.test_utils -v
```

`unittest discover` does **not** work — the `tests/` folders have no `__init__.py`, so name the modules explicitly (`python3 -m unittest tests.utils.test_move_item tests.ui_components.test_rename_selection ...`). UI tests set `QT_QPA_PLATFORM=offscreen` at import time and build real windows through `UiWindowManager`, patching `conf.save_config_to_file` (and replacing `save_columns_sorting_scheme_per_path`) so a test run never writes to `resources/config.json` or `results/` — copy that setup from `tests/ui_components/test_window_teardown.py`.

Note: several tests in `tests/utils/test_utils.py` currently fail/error (they `patch('os_utils.X', ...)` instead of `patch('src.utils.os_utils.X', ...)`, and one assertion is stale) — this is pre-existing breakage, not something to silently "fix" as a side effect of unrelated work.

## Packaging

Built with PyInstaller (see `CleanFinder.spec`):

```
pyinstaller --noconfirm --windowed --name="CleanFinder" --icon="resources/black_binder.icns" \
    --add-data "resources:resources" CleanFinder.py
```

py2app and Nuitka were also tried; README.md documents several environment-specific gotchas with both (Foundation/foundation casing, setuptools version, full-project Nuitka compilation not working — only `nuitka --module` per file does).

## Architecture

### Layering

- `src/shared/` — cross-cutting globals, created once at import time and shared everywhere:
  - `vars.py`: instantiates the single `conf_manager` (config), `extensions_to_icons_mapper`, `logger`, and the `threads_server` dict. Most modules do `from src.shared.vars import conf_manager as conf, logger`.
  - `locations.py`: all filesystem paths (resources dir, results dir, icons dir, config file, log file, OS-dependent root dir).
- `src/non_ui_components/` — logic that doesn't directly subclass Qt widgets (though some still inherit `QWidget`/`QMainWindow` for signal/slot plumbing):
  - `configurations_manager.py` (`ConfigurationsManager`): loads `resources/config.json` into ~50 plain attributes (colors, fonts, column indices, grid style, window dims) consumed throughout the UI layer. Changing visual/behavioral config means editing this file's schema and `resources/config.json` together. **Recipe for a new option**: add the key to `default_config` and `resources/config.json`; load it in `upload_all_configurations_from_json` (use `.get(key, default)` so pre-existing config files don't `KeyError`); for a Y/N boolean add a `@property`+setter that maps `'Y'/'y'`→`True` (see `SHOW_FAVORITES_TITLE`), for a color add it to `rgb_attribute_names`; add the key to the validation whitelist in `_update_individual_attribute`; and list it in `get_user_styles_config()` to make it editable live in the **Edit → Edit configurations** dialog (which persists via `set_attr` → saved on last-window-close). Options added this way include `DUAL_PANE_MODE` (Y/N) and `LEFT_PANE_SEPARATOR_COLOR` (rgb, the line between the left pane and the pane area). A key the app writes for itself rather than the user (e.g. `LAST_ICON_SELECTION_DIR`, the folder the bookmarks' "Change icon" dialog reopens in, or `LEFT_PANE_SPLIT_HEIGHTS`, the bookmarks/folder-tree heights saved when the user drags the divider between them) follows the same recipe but is deliberately left out of `get_user_styles_config()`, so it never appears in the config dialog.
  - `uis_manager.py` (`UiWindowManager`): the top-level controller. Owns the list of open windows (`self.windows`, each a `ui` instance — multiple Finder-style windows can be open at once), the undo/redo stack (`UserActionsManager`), cut/copy state shared across windows, per-path column-sorting schemes persisted via pickle to `results/columns_sorting_scheme_per_path`, and the single `folders_tree_model` (`QFileSystemModel`) that backs **every** window's left-pane folder tree (Qt runs one background thread per such model, so one per window leaked a thread per window; expansion state is per view, so sharing changes nothing on screen). Also contains `PastingDelegate`, which resolves copy/move conflicts (prompts "keep both" via `TableWithRadioButtons` when names collide) before delegating to `PastingManager`.
  - `user_actions.py`: undo/redo as a command pattern — `UserAction` subclasses (`MoveFile`, `CreateItem`, `CopyPasteItem`, `RenameItem`, `MoveFilesUsingThread`, `CopyPasteItemsUsingThread`) each implement `undo()`/`redo()`; `UserActionsManager` holds the stacks. Long-running file ops (paste/move via threads) re-invoke `uis_manager.paste_items(...)` on undo/redo rather than touching the filesystem directly.
  - `extensions_to_icons_mapper.py`, `servers.py` (`ThreadsUiServer` — lets background `QThread`s pop up progress bars/message boxes on the UI thread via a dict of callables).
- `src/ui_components/` — the Qt widget tree:
  - `ui.py` (`ui` class, subclasses `QMainWindow`): one instance per open file-explorer window. Owns the left-pane sidebar (favorites/quick-access tree) and **one or two file-explorer panes side by side**. A `Pane` (helper class in this file) bundles a `PandasModel`, a `FileExplorerTable`, and a breadcrumb `TextboxNavigator` + editable path textbox. The layout is column-based: `subsplitter` splits `[left_column | panes_splitter]`, where `left_column` = `[nav buttons | sidebar]` and each pane is a column `[breadcrumb toolbar | table]` — so every top band lines up on one row and each breadcrumb stays directly above its own table. Dual vs single is chosen by `conf.DUAL_PANE_MODE`, read at window construction (so toggling it applies to newly-opened windows, not already-open ones). **`ui.file_explorer` is a property returning the _active_ pane's table** (the last-focused one, tracked via `FileExplorerTable.focusInEvent` → `ui.set_active_pane_by_table`); shared controls (toolbar back/forward/up buttons, tree/favorites clicks, bottom status bar, editable path box) all act on the active pane. Use `ui.all_tables()` to reach every pane's table, and `ui.active_pane` for the active `Pane`. The sidebar's folder tree is built on the manager's shared `folders_tree_model` and opened with `expandToDepth(0)` — the top row (`/`) open, every folder inside it shut. (`expandAll()` used to be called here, but on a lazily-populated `QFileSystemModel` it expanded whatever happened to be loaded at that instant.)
  - `file_explorer_table.py` (`FileExplorerTable`, subclasses `QTableView`): the actual file listing — drag/drop, selection, context menu wiring, in-place rename. Calls back into its `encompassing_ui` passing `self` (e.g. `path_changed(self, ...)`, `refresh_bottom_toolbar_text(self, ...)`) so the window can route updates to the correct pane.
  - `misc_widgets/`: dialogs (`dialogs_and_messages.py`), context menu (`context_menu.py` — `ContextMenuDelegate`, pre-built once at construction time and repopulated cheaply on each right-click), properties window (`properties_window.py`), search box (`search_box_window.py`), the favorites/tree-view sidebar (`tree_file_explorer.py`, `links_table.py`), menu bar (`menu_bar.py`), keyboard shortcut config (`shortcut_keys_configuration.py`).
- `src/utils/` — stateless helpers, deliberately UI-agnostic so they're usable from threads:
  - `os_utils.py`: filesystem primitives (path math, trash, copy/move, building the pandas DataFrame of a directory's contents, icon resolution). `copy_tree_with_progress` copies file by file so a paste can report progress and be cancelled; `move_item` renames within a volume and only falls back to copy-then-`delete_item` across volumes (`is_same_volume`, `MOVE_SOURCE_NOT_REMOVED`).
  - `pasting_items.py`: threaded copy/move engine (`PastingManager`) plus the `TableWithRadioButtons` conflict-resolution dialog. `PasteItemsThread.run` picks `move_item` vs `copy_tree_with_progress` from `delete_source_after_paste`, and reports back what it skipped: `items_skipped`, `items_missing` (sources that were not on disk), `sources_not_removed` (moved across volumes but the original could not be deleted).
  - `file_explorer_utils.py`, `utils.py`: general formatting/icon-path helpers.
- `src/data_models.py`: Qt model classes wrapping pandas DataFrames for `QAbstractTableModel`-based views — `PandasModelBase`/`PandasModel` back the main file table (sorting, drag/drop, cut/grey-out rendering, icon decoration by file type), `MiscItemsTable` backs the favorites sidebar, `SimplePandasModel`/`SimplePandasModel2` are lighter-weight variants used elsewhere (e.g. properties window).

### Copy-paste vs cut-paste

Both go through `PastingDelegate.paste_items` → `PastingManager` → `PasteItemsThread`; `delete_source_after_paste` is the only difference, and it changes the mechanics, not just a cleanup step:

- **Copy** copies the tree with `copy_tree_with_progress` and leaves the source alone.
- **Cut on the same volume** is `os.rename` — instant whatever the size, no second copy, nothing in the Trash.
- **Cut across volumes** copies with progress and then deletes the original **permanently** (`delete_item`), and only if the copy fully succeeded; a cancelled or failed copy leaves the source untouched. Nothing is sent to the Trash by a move any more.
- **Cut + paste into the folder the item is already in** does nothing: `PastingDelegate.paste_items` drops paths whose parent is `dest_path` (copy-paste there still produces "name 2").

### Data flow for a typical operation

UI widget (e.g. `FileExplorerTable` context menu) → calls into `UiWindowManager` (passed down at window-construction time as `encompassing_uis_manager`) → manager mutates shared state (cut/copy buffers, undo stack) and/or delegates to `PastingDelegate`/`PastingManager` for actual filesystem work on a background thread → on completion, `refresh_all_uis()` re-pulls `PandasModel` data from disk for **every table in every open window** (`for w in windows: for t in w.all_tables(): ...`), so changes propagate across all windows and both panes. The manager's fan-out loops (refresh, cut/copy broadcast, browsing-history cleanup, paste-selection) all iterate `w.all_tables()` rather than a single `w.file_explorer`.

### Config and persistence

- `resources/config.json` is the editable config source of truth; `ConfigurationsManager` (`src/shared/vars.py: conf`) is the in-memory typed view of it, read everywhere as `conf.SOME_ATTR`.
- `should_reset.txt` is a one-byte sentinel file (`"1"` or not) controlling whether the installation flow runs on next launch.
- `results/` holds runtime-generated state: `log.log` (rotating file handler), `icons/` (generated icon cache), and `columns_sorting_scheme_per_path` (pickled per-directory column sort order).

### Custom actions

The context menu's "Custom actions" submenu lists user-defined commands from `resources/custom_actions.json` (a list of `{"name", "command", "run_in"}`; separate from `config.json`, which the app rewrites from memory; bundled into the `.app`, so a rebuild replaces the installed copy with the repo's). `src/non_ui_components/custom_actions.py` holds the store (re-reads the file only when it changed; an invalid file keeps the last valid actions) and `build_script`, which wraps the command in a zsh loop with each selected item's full path in `$in`. `os_utils.run_script_in_terminal` opens that script, as a temporary `.command` file, in `conf.DEFAULT_TERMINAL_APP`.

With `"run_in": "background"` (default `"terminal"`) no window opens: `CustomActionsRunner` (`custom_actions_runner.py`, owned by `UiWindowManager`) runs the `build_background_script` version, shows "Running: ..." in every window's bottom bar, logs the output, and shows a message only on failure. Quitting while one runs asks first (`UiWindowManager.confirm_quit`) and then stops it.

### Running without windows, and starting at login

Closing the last window does not quit the app, so that the next window opens without the start-up time (`CleanFinderApplication.set_manager`, `src/non_ui_components/app.py`); Cmd+Q quits. Closing it still saves the config, but work that should stop only on quit belongs in `UiWindowManager.stop_background_work` (`aboutToQuit`), not `on_ui_close`. A click on the Dock icon arrives as `applicationStateChanged(Active)` and opens a window if there is none. Since the app rarely restarts, a hand edit of `config.json` needs a Cmd+Q first.

`START_AT_LOGIN` (Y/N, default Y) is applied by `src/non_ui_components/login_item.py`, which writes or deletes `~/Library/LaunchAgents/com.cleanfinder.app.login.plist`, only when run from an app in an Applications folder. It starts the app with `--background`, which opens no window.

## Gotchas

- **Qt `triggered` signal**: `QAction.triggered` emits `checked: bool` as its first argument. Any lambda connected via `action.triggered.connect(fn)` must be **zero-arg** (`lambda: ...`) — a lambda with a parameter (even one with a default) will receive `False` instead of the intended value. All existing lambdas in `context_menu.py` follow this zero-arg pattern. (This is why the `JUMP_TO_PATH_TEXTBOX` shortcut binds to zero-arg `ui.jump_to_path_textbox`, not directly to the pane-taking `expose_input_textbox`.)
- **`ui.file_explorer` is the _active_ pane's table, not a fixed widget**: with dual-pane there are 1–2 tables per window. Iterate `w.all_tables()` when an operation must touch every pane; use `w.file_explorer` only when you mean "the currently focused pane".
- **Per-table keyboard shortcuts must be `WidgetWithChildrenShortcut`**: shortcuts are `QAction`s added to each `FileExplorerTable` via `create_qaction_key_sequence` (`src/utils/utils.py`). With two panes registering identical keys in one window, the default `WindowShortcut` context makes Qt see an *ambiguous shortcut overload* and fire none of them — so that helper sets `WidgetWithChildrenShortcut`, which also correctly routes each shortcut to whichever pane has focus.
- **A modal dialog keeps the app's timers running**: `QMessageBox.exec()` / `QDialog.exec()` spin a nested event loop, so the directory watcher's debounced refresh still fires while a dialog is open — and `_refresh_source_data` re-selects `prev_selected_index`, i.e. the selection can move under a dialog. Any handler that asks first and acts on the selection afterwards can therefore act on the wrong item. Read the selection **before** showing the dialog and act on exactly what you read (see `FileExplorerTable._remove_items`, which also names the items in the question and logs the paths it deletes).
- **Keeping an item selected after a rename, a create or a delete**: use `FileExplorerTable.select_only_this_item(name)` (or `select_only_these_items(names)`; a delete selects the first remaining item below the bottom-most deleted one via `_item_name_to_select_after_removing`, applied in `_after_deletion` once the thread has finished). Writing to disk wakes the watcher, whose refresh resets the model (dropping the selection) and restores `prev_selected_index`; a one-shot "select it in 300ms" timer races that refresh and loses when the refresh is slower. `select_only_this_item` records the name via `keep_after_refresh` (which `_refresh_source_data` re-applies *before* the `prev_selected_index` restore), applies it immediately, and clears `prev_selected_index`. The record is dropped when the user selects something else or changes folder.
- **Reading file paths off the clipboard or a drop**: use `QUrl.toLocalFile()`, never `toString()` with the `file://` prefix stripped. `toString()` percent-escapes what a URL cannot carry literally, so `a | b.png` came back as `a %7C b.png` and the paste silently copied nothing (`get_clipboard_copied_files_paths`, `os_utils.py`).
- **A closed window's Python objects outlive its C++ ones**: windows are created with `WA_DeleteOnClose` (`UiWindowManager.create_new_window`), so Qt deletes the widgets at close while PySide's wrappers stay alive — measurably, one stale `ui` wrapper survives at a time, kept by PySide-internal references the garbage collector cannot see or break. So whatever a window *holds* has to be given up explicitly: `ui.on_close` calls `ui.release_resources()`, which calls `FileExplorerTable.release_resources()` per pane (directory watcher, debounce and `single_run_qtimer` timers, open properties windows, running zips) and drops the tree view's link to the shared model. Add teardown there for any new long-lived per-window resource.
- **Shortcuts in the left pane are a second, separate binding**: because those `QAction`s live on the tables, a key pressed while the favorites list or the folder tree has focus reaches nothing — and clicking a bookmark or a tree folder navigates the active pane but leaves focus in the left pane. `ui.reload_left_pane_shortcuts` therefore binds the window-level / active-pane-level subset (`LEFT_PANE_ACTIONS` in `ui.py`) onto the left-pane widgets too, tagging each action with the `is_left_pane_shortcut` property so a keymap reload can clear them. Handlers are built by `ui._active_pane_shortcut_handler`, which resolves the action against `self.file_explorer` **when the key is pressed**, not when it is bound — `map_shortcut_name_to_func` returns a method bound to one specific table. Actions needing a file selection (copy, cut, delete, enter, Shift+arrow selection, …) are deliberately left out of that list.

## Adding a keyboard shortcut

For the step-by-step recipe (action-name mapping, `config.json` + `default_config` entries, the auto-populated config dialog) and its gotchas (`triggered` emits `bool`; close windows via `.close()` not `on_close()`), see [docs/adding-a-keyboard-shortcut.md](docs/adding-a-keyboard-shortcut.md).

## Adding a context-menu item

For the step-by-step recipe (declare a menu-item dict in `ContextMenuDelegate`, implement a zero-arg handler on `FileExplorerTable`, choose the empty-space / single-vs-multi / `.app` branch, add a submenu) and its gotchas (`triggered` emits `bool`; menus are built once and only actions are rebuilt; new submenus must be added to `reconfigure_styles`), see [docs/adding-a-context-menu-item.md](docs/adding-a-context-menu-item.md).
