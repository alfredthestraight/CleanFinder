import os
from PySide6.QtWidgets import QMenu
from src.non_ui_components.custom_actions import CustomAction, custom_actions_store
from src.utils.utils import configure_context_menu, add_actions_to_context_menu
from src.utils.file_explorer_utils import change_items_names_case, open_file_as_app
from src.utils.os_utils import open_path_in_terminal, \
    get_apps_capable_of_opening_file, get_open_with_menu_labels


# Wide enough for real app names ("Numbers Creator Studio"), unlike the 150px main menu.
OPEN_WITH_SUBMENU_WIDTH = 230
CUSTOM_ACTIONS_SUBMENU_WIDTH = 230


class NewFileCreationWrapper:
    def __init__(self, file_exp_obj, filename: str = 'New_file', extension: str = ''):
        self.file_exp_obj = file_exp_obj
        self._filename_with_ext = filename + '.' + extension

    def __call__(self) -> int:
        return self.file_exp_obj.create_new_file(self._filename_with_ext)


class OpenWithAppWrapper:
    """Opens one item with one specific app.

    A class rather than a lambda because QAction.triggered passes a bool as the first
    argument: a `lambda app=app_path: ...` would receive False instead of the app path.
    """

    def __init__(self, file_exp_obj, item_path: str, app_path: str):
        self.file_exp_obj = file_exp_obj
        self.item_path = item_path
        self.app_path = app_path

    def __call__(self):
        return self.file_exp_obj.open_item_with_app(self.item_path, self.app_path)


class CustomActionWrapper:
    """Runs one custom action on the items that were selected when the menu opened.

    A class rather than a lambda for the same reason as OpenWithAppWrapper.
    """

    def __init__(self, file_exp_obj, action: CustomAction, item_paths: list[str]):
        self.file_exp_obj = file_exp_obj
        self.action = action
        self.item_paths = list(item_paths)

    def __call__(self):
        return self.file_exp_obj.run_custom_action(self.action, self.item_paths)


class ContextMenuDelegate:

    def __init__(self, file_exp_obj):
        self.file_exp_obj = file_exp_obj

        # Persistent, pre-configured menu containers. configure_context_menu is the
        # expensive part (stylesheet parse + frameless/translucent window flags, which
        # force native popup-window creation on macOS), so it runs once here instead of
        # on every right-click. populate_context_menu only clears and re-adds the cheap
        # actions, reusing these same menus (and their already-created native windows).
        self.main_menu = QMenu(file_exp_obj)
        configure_context_menu(self.main_menu)  # keeps setFixedWidth(150)

        self.new_file_submenu = QMenu(file_exp_obj)
        configure_context_menu(self.new_file_submenu)
        self.new_file_submenu.setFixedWidth(180)
        self.new_file_submenu.setTitle("  New file")

        self.custom_actions_submenu = QMenu(file_exp_obj)
        configure_context_menu(self.custom_actions_submenu)
        self.custom_actions_submenu.setFixedWidth(CUSTOM_ACTIONS_SUBMENU_WIDTH)
        self.custom_actions_submenu.setTitle("  Custom actions")

        self.manipulate_name_submenu = QMenu(file_exp_obj)
        configure_context_menu(self.manipulate_name_submenu)
        self.manipulate_name_submenu.setFixedWidth(180)

        self.open_with_submenu = QMenu(file_exp_obj)
        configure_context_menu(self.open_with_submenu)
        self.open_with_submenu.setFixedWidth(OPEN_WITH_SUBMENU_WIDTH)
        self.open_with_submenu.setTitle("  Open with")

    def reconfigure_styles(self):
        """Re-apply menu styling after a live theme/color change. The persistent menus
        keep the stylesheet captured at construction time, so this must be called from
        FileExplorerTable.refresh_all_configurations when the config changes."""
        for menu in (self.main_menu, self.new_file_submenu, self.custom_actions_submenu,
                     self.manipulate_name_submenu, self.open_with_submenu):
            configure_context_menu(menu)
        # configure_context_menu resets width to 150; restore the submenu widths.
        self.new_file_submenu.setFixedWidth(180)
        self.custom_actions_submenu.setFixedWidth(CUSTOM_ACTIONS_SUBMENU_WIDTH)
        self.manipulate_name_submenu.setFixedWidth(180)
        self.open_with_submenu.setFixedWidth(OPEN_WITH_SUBMENU_WIDTH)

    def _repopulate_new_file_submenu(self, new_file_types: list[str]):
        # NewFileCreationWrapper captures the table's current path, so the actions are
        # rebuilt on every open even though the submenu container is reused.
        self.new_file_submenu.clear()
        new_files_list = []
        for file_type in new_file_types:
            new_files_list.append(
                {"menu_item_name": file_type,
                 "associated_method": NewFileCreationWrapper(
                     self.file_exp_obj, extension=file_type)
                 })

        new_files_list.append(
            {"menu_item_name": "Default (no extension)",
             "associated_method": NewFileCreationWrapper(self.file_exp_obj)})

        add_actions_to_context_menu(self.new_file_submenu, self.file_exp_obj, new_files_list)

    def _repopulate_custom_actions_submenu(self, item_paths: list[str]):
        submenu = self.custom_actions_submenu
        submenu.clear()
        actions = custom_actions_store.get_actions()
        # "&&" shows as "&"; a single one would be read as marking a keyboard mnemonic
        self.append_to_context_menu(submenu, [
            {"menu_item_name": action.name.replace("&", "&&"),
             "associated_method": CustomActionWrapper(self.file_exp_obj, action, item_paths)}
            for action in actions])
        for menu_action in submenu.actions():
            menu_action.setEnabled(bool(item_paths))    # Nothing to run on in empty space

        footer = [{"menu_item_name": "SEP"}] if actions else []
        if custom_actions_store.error:
            footer.append({"menu_item_name": "Show error in actions file...",
                           "associated_method": self.file_exp_obj.show_custom_actions_error})
        footer.append({"menu_item_name": "Edit custom actions...",
                       "associated_method": self.file_exp_obj.edit_custom_actions})
        self.append_to_context_menu(submenu, footer)

    def _repopulate_manipulate_name_submenu(self, submenu_title: str):
        self.manipulate_name_submenu.clear()
        self.manipulate_name_submenu.setTitle(submenu_title)
        add_actions_to_context_menu(self.manipulate_name_submenu, self.file_exp_obj,
                                    self.item_name_manipulations_list)

    def _repopulate_open_with_submenu(self, item_full_path: str, app_paths: list[str]):
        # The apps depend on the clicked item's type, so the entries are rebuilt on every
        # right-click even though the submenu container itself is reused.
        self.open_with_submenu.clear()
        apps_list = [{"menu_item_name": label,
                      "associated_method": OpenWithAppWrapper(self.file_exp_obj,
                                                              item_full_path, app_path)}
                     for app_path, label in zip(app_paths, get_open_with_menu_labels(app_paths))]
        apps_list.append({"menu_item_name": "SEP"})  # Separating line
        apps_list.append({"menu_item_name": "Other app...",
                          "associated_method":
                              lambda: self.file_exp_obj.open_file_with_specified_app(item_full_path)})
        add_actions_to_context_menu(self.open_with_submenu, self.file_exp_obj, apps_list)

    @property
    def click_on_empty_space_actions_list(self):
        return [{"menu_item_name": "Copy current path",
                 "associated_method": self.file_exp_obj.copy_current_path_to_clipboard},
                {"menu_item_name": "Paste",
                 "associated_method": self.file_exp_obj.paste_items_from_clipboard},
                {"menu_item_name": "Zip",
                 "associated_method":
                     lambda: self.file_exp_obj.zip_items(
                         self.file_exp_obj.currently_selected_filename_indices
                     )},
                {"menu_item_name": "Open path in terminal",
                 "associated_method": self.file_exp_obj.open_path_in_terminal},
                {"menu_item_name": "Show in Finder",
                 "associated_method": self.file_exp_obj.show_in_finder},
                ]

    @property
    def item_name_manipulations_list(self):
        return [{"menu_item_name": "Add prefix/suffix",
                 "associated_method": self.file_exp_obj.add_prefix_or_suffix_to_items_names},
                {"menu_item_name": "Replace text in name(s)",
                 "associated_method": self.file_exp_obj.replace_substring_in_items_names},
                {"menu_item_name": "Delete text from name(s)",
                 "associated_method": self.file_exp_obj.delete_substring_from_items_names},
                {"menu_item_name": "To lowerchase",
                 "associated_method": change_items_names_case(self.file_exp_obj, 'lower')},
                {"menu_item_name": "To UPPERCASE",
                 "associated_method": change_items_names_case(self.file_exp_obj, 'upper')}]

    # A method rather than a property: the "Copy name(s)" label depends on how many items are
    # selected, the same way the "Manipulate name(s)" submenu title does below.
    def copy_cut_paste_actions_list(self, num_selected_items: int):
        return [{"menu_item_name": "SEP"},  # Separating line
                {"menu_item_name": "Copy",
                 "associated_method": self.file_exp_obj.copy_selected_items_to_clipboard},
                {"menu_item_name": "Copy full path",
                 "associated_method": self.file_exp_obj.copy_item_path_to_clipboard},
                {"menu_item_name": "Copy name" if num_selected_items == 1 else "Copy names",
                 "associated_method": self.file_exp_obj.copy_items_names_to_clipboard},
                {"menu_item_name": "Cut",
                 "associated_method": self.file_exp_obj.cut_item},
                {"menu_item_name": "Paste",
                 "associated_method": self.file_exp_obj.paste_items_from_clipboard}]

    def append_to_context_menu(self, menu: QMenu, actions_list: list[dict]):
        add_actions_to_context_menu(menu, self.file_exp_obj, actions_list)

    def populate_context_menu(self, clicked_on_empty_space: bool,
                              clicked_item_name: str,
                              items_list: list[str],
                              new_file_types: list[str] = ["txt", "xlsx", "docx"]):

        menu = self.main_menu
        menu.clear()

        self._repopulate_new_file_submenu(new_file_types)
        menu.addMenu(self.new_file_submenu)
        self.append_to_context_menu(menu, [{"menu_item_name": "New folder",
                                            "associated_method": self.file_exp_obj.create_new_dir}])
        self._repopulate_custom_actions_submenu([] if clicked_on_empty_space else items_list)
        menu.addMenu(self.custom_actions_submenu)
        self.append_to_context_menu(menu, [{"menu_item_name": "SEP"}])  # Separating line

        clicked_on_app = False
        if len(items_list) == 1:
            if items_list[0][-4:].lower() == '.app':
                clicked_on_app = True
    
        if clicked_on_empty_space:
            self.append_to_context_menu(menu, self.click_on_empty_space_actions_list)
    
        else:
            """ Functions bulk #1 - open """
            if len(items_list) == 1:
                self.append_to_context_menu(menu, [
                    {"menu_item_name": "Open",
                     "associated_method": self.file_exp_obj.open_item_from_context_menu}])


            """ Functions bulk #2 - open with / open as app """
            if len(items_list) == 1:
                if clicked_on_app:
                    actions_list = [{"menu_item_name": "Open as app",
                                     "associated_method": open_file_as_app(items_list[0])}]
                else:
                    item_full_path = os.path.join(self.file_exp_obj.path, clicked_item_name)
                    apps = get_apps_capable_of_opening_file(item_full_path)
                    if apps:
                        # Submenu listing the apps macOS knows can open this item, plus a way
                        # to reach the pick-any-app dialog.
                        self._repopulate_open_with_submenu(item_full_path, apps)
                        menu.addMenu(self.open_with_submenu)
                        actions_list = []
                    else:
                        # Nothing registered for this type: go straight to the dialog.
                        actions_list = [{"menu_item_name": "Open with",
                                         "associated_method": \
                                             lambda: self.file_exp_obj.open_file_with_specified_app(item_full_path)}]
                if actions_list:
                    self.append_to_context_menu(menu, actions_list)


            """ Functions bulk #3 - remove / rename """
            actions_list = [{"menu_item_name": "Delete",
                             "associated_method": self.file_exp_obj.remove_items},
                            {"menu_item_name": "SEP"},  # Separating line
                            {"menu_item_name": "Rename",
                             "associated_method": self.file_exp_obj.rename_item}]
            self.append_to_context_menu(menu, actions_list)


            """ Functions bulk #4 - string manipulation """
            submenu_item_name = "  Manipulate name" + ("" if len(items_list) == 1 else "s")
            self._repopulate_manipulate_name_submenu(submenu_item_name)
            menu.addMenu(self.manipulate_name_submenu)


            """ Functions bulk #5 - cut / copy / paste / zip / properties """
            actions_list = self.copy_cut_paste_actions_list(len(items_list)) + \
                           [{"menu_item_name": "Zip",
                             "associated_method": lambda: self.file_exp_obj.zip_items(
                                 self.file_exp_obj.currently_selected_filename_indices)},
                            {"menu_item_name": "SEP"},  # Separating line
                            ]
            if len(items_list) == 1:
                item_full_path = os.path.join(self.file_exp_obj.path, clicked_item_name)
                terminal_path = item_full_path if os.path.isdir(item_full_path) else self.file_exp_obj.path
                actions_list.append({"menu_item_name": "Open path in terminal",
                                     "associated_method": lambda: open_path_in_terminal(terminal_path)})
            actions_list.append({"menu_item_name": "Show in Finder",
                                 "associated_method": self.file_exp_obj.show_in_finder})
            actions_list.append({"menu_item_name": "Properties",
                                 "associated_method": self.file_exp_obj.open_properties})
            self.append_to_context_menu(menu, actions_list)

        return menu
