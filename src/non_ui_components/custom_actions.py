"""
User-defined commands shown in the context menu's "Custom actions" submenu.

They live in resources/custom_actions.json, next to config.json but not inside it: config.json is
rewritten from memory on exit, which would discard edits made while the app runs.

The file is a list of {"name": ..., "command": ..., "run_in": ...}. The command is zsh code that
runs once per selected item, with the item's full path in $in. "run_in" is optional: "terminal"
(the default) opens a terminal window, "background" runs without one (see custom_actions_runner.py).
"""
import json
import os
import shlex
from dataclasses import dataclass

from src.shared.locations import CUSTOM_ACTIONS_FILE_PATH
from src.shared.vars import logger

RUN_IN_TERMINAL = 'terminal'
RUN_IN_BACKGROUND = 'background'

# Written when the user asks to edit a file that does not exist yet, to show the format.
STARTER_ACTIONS = [{
    "name": "Convert to 40kbps",
    "command": 'out="${in%.m4a}_2.m4a"\nafconvert -f m4af -d aac -b 40000 "$in" "$out"',
}]


@dataclass(frozen=True)
class CustomAction:
    name: str
    command: str
    run_in: str = RUN_IN_TERMINAL


def _parse_actions(content) -> list[CustomAction]:
    if not isinstance(content, list):
        raise ValueError("The file must contain a list: [ ... ]")
    actions = []
    for position, entry in enumerate(content, start=1):
        if not isinstance(entry, dict):
            raise ValueError(f'Action number {position} must look like {{"name": ..., "command": ...}}')
        for key in ("name", "command"):
            if not isinstance(entry.get(key), str) or not entry[key].strip():
                raise ValueError(f'Action number {position} needs a non-empty text for "{key}"')
        run_in = entry.get("run_in", RUN_IN_TERMINAL)
        if run_in not in (RUN_IN_TERMINAL, RUN_IN_BACKGROUND):
            raise ValueError(f'"run_in" of action number {position} must be '
                             f'"{RUN_IN_TERMINAL}" or "{RUN_IN_BACKGROUND}"')
        actions.append(CustomAction(entry["name"].strip(), entry["command"], run_in))
    return actions


class CustomActionsStore:
    """Reads the actions file lazily, and again only when it has changed on disk."""

    def __init__(self, file_path: str = CUSTOM_ACTIONS_FILE_PATH):
        self.file_path = file_path
        self.error = None   # Why the file's current contents could not be used, if they could not
        self._actions = []
        self._loaded_version = None

    def get_actions(self) -> list[CustomAction]:
        """The current actions. If the file is invalid, the last valid ones, with self.error set."""
        try:
            stat = os.stat(self.file_path)
        except FileNotFoundError:
            self._actions, self.error, self._loaded_version = [], None, None
            return self._actions
        except OSError as e:
            self.error = str(e)
            return self._actions

        version = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
        if version != self._loaded_version:
            self._loaded_version = version
            try:
                with open(self.file_path, encoding='utf-8') as f:
                    self._actions = _parse_actions(json.load(f))
                self.error = None
            except (OSError, ValueError) as e:  # json and unicode errors are ValueErrors
                self.error = str(e)
                logger.warning(f"Custom actions file {self.file_path} not loaded: {e}")
        return self._actions

    def create_file_if_missing(self):
        os.makedirs(os.path.dirname(self.file_path), exist_ok=True)
        try:
            with open(self.file_path, 'x', encoding='utf-8') as f:
                json.dump(STARTER_ACTIONS, f, indent=2, ensure_ascii=False)
        except FileExistsError:
            pass


custom_actions_store = CustomActionsStore()


def _script_setup(action: CustomAction, item_paths: list[str], working_dir: str) -> str:
    """
    The part both scripts share: go to the folder and define the action and its items.

    Every piece of outside text is inserted through shlex.quote, so a file name is only ever data.
    Both scripts run the command through eval in a subshell: a syntax error, `cd` or `exit` in it
    then affects the current item only, not the loop. -l loads the login profile, where Homebrew
    sets PATH.
    """
    items = "\n".join("  " + shlex.quote(path) for path in item_paths)
    return f"""#!/bin/zsh -l
rm -f -- "$0"
cd -- {shlex.quote(working_dir)} || exit 1

cf_name={shlex.quote(action.name)}
cf_command={shlex.quote(action.command)}
cf_items=(
{items}
)
"""


def build_script(action: CustomAction, item_paths: list[str], working_dir: str) -> str:
    """The zsh script that runs an action over the items, one at a time, in a terminal window."""
    return _script_setup(action, item_paths, working_dir) + """cf_failed=()
cf_count=0

for cf_item in "${cf_items[@]}"; do
  cf_count=$((cf_count + 1))
  print -r -- "[$cf_count/${#cf_items}] $cf_name: ${cf_item:t}"
  ( in="$cf_item"; eval "$cf_command" ) || cf_failed+=("$cf_item")
done

print
if (( ${#cf_failed} )); then
  print -r -- "$cf_name: ${#cf_failed} of ${#cf_items} failed:"
  for cf_item in "${cf_failed[@]}"; do print -r -- "  $cf_item"; done
else
  print -r -- "$cf_name: all ${#cf_items} done"
fi

# Leave a normal prompt open, so the output stays readable
exec "${SHELL:-/bin/zsh}" -l
"""


def build_background_script(action: CustomAction, item_paths: list[str], working_dir: str) -> str:
    """
    Like build_script, for running without a terminal window.

    Everything the command prints goes to stderr, which leaves stdout for the paths of the failed
    items (read back by parse_failed_items). The exit code is 0 only if every item succeeded.
    """
    return _script_setup(action, item_paths, working_dir) + """cf_exit=0

printf '\\0'
for cf_item in "${cf_items[@]}"; do
  ( in="$cf_item"; eval "$cf_command" ) 1>&2 || { cf_exit=1; printf '%s\\0' "$cf_item"; }
done
exit $cf_exit
"""


def parse_failed_items(stdout: bytes) -> list[str]:
    """The failed items' paths, from the stdout of a build_background_script script.

    Each path ends with a NUL byte, the one character a path cannot contain. What comes before the
    first NUL or after the last is not ours: a login profile or logout file may print there.
    """
    return [os.fsdecode(path) for path in stdout.split(b'\0')[1:-1]]
