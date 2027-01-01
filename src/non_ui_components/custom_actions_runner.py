"""
Runs custom actions marked "run_in": "background": without a terminal window, silently when they
succeed, and with a message when they fail.
"""
import os
import signal
import subprocess
import tempfile
from dataclasses import dataclass
from typing import BinaryIO, Callable

from PySide6.QtCore import QObject, Qt, QTimer

from src.non_ui_components.custom_actions import (CustomAction, build_background_script,
                                                  parse_failed_items)
from src.shared.locations import LOG_FILE_PATH
from src.shared.vars import logger
from src.ui_components.misc_widgets.dialogs_and_messages import QDialogFreeTextButtons
from src.utils.os_utils import write_temporary_script

POLL_INTERVAL_MS = 200
# How long a stopped action gets to end by itself before it is killed
STOP_WAIT_SECONDS = 2
# Limits that keep the failure message on the screen; the log has everything
MAX_ITEMS_IN_MESSAGE = 5
MAX_OUTPUT_LINES_IN_MESSAGE = 10
MAX_OUTPUT_CHARS_IN_MESSAGE = 1000


@dataclass
class _RunningAction:
    action: CustomAction
    num_items: int
    process: subprocess.Popen
    script_path: str
    stdout: BinaryIO
    stderr: BinaryIO


def failure_message(action_name: str, num_items: int, failed_items: list[str],
                    output: str) -> str:
    if failed_items:
        lines = [f'"{action_name}" failed for {len(failed_items)} of {num_items} item(s):']
        lines += ['  ' + os.path.basename(path) for path in failed_items[:MAX_ITEMS_IN_MESSAGE]]
        if len(failed_items) > MAX_ITEMS_IN_MESSAGE:
            lines.append(f'  ... and {len(failed_items) - MAX_ITEMS_IN_MESSAGE} more')
    else:
        lines = [f'"{action_name}" stopped before it finished.']
    output_end = '\n'.join(output.strip().splitlines()[-MAX_OUTPUT_LINES_IN_MESSAGE:])
    if output_end:
        lines += ['', output_end[-MAX_OUTPUT_CHARS_IN_MESSAGE:]]
    return '\n'.join(lines + ['', f'Full output: {LOG_FILE_PATH}'])


class CustomActionsRunner(QObject):
    """
    Owned by UiWindowManager, so an action outlives the window it was started from.

    The processes are checked by one timer rather than each being a QProcess with its own signal
    connections, and they write to temporary files rather than pipes, which would block a command
    once full.
    """

    def __init__(self, parent: QObject = None, on_status_changed: Callable[[], None] = None):
        super().__init__(parent)
        self.on_status_changed = on_status_changed
        self._running: list[_RunningAction] = []
        self._messages = []     # Open failure messages; unreferenced ones would disappear
        self._timer = QTimer(self)
        self._timer.setInterval(POLL_INTERVAL_MS)
        self._timer.timeout.connect(self._collect_finished)

    @property
    def is_running(self) -> bool:
        return any(running.process.poll() is None for running in self._running)

    @property
    def status_text(self) -> str:
        if not self._running:
            return ''
        return 'Running: ' + ', '.join(running.action.name for running in self._running)

    def run(self, action: CustomAction, item_paths: list[str], working_dir: str):
        """Start the action and return at once. Raises OSError if it cannot be started."""
        script_path = write_temporary_script(
            build_background_script(action, item_paths, working_dir))
        stdout, stderr = tempfile.TemporaryFile(), tempfile.TemporaryFile()
        try:
            # No input, so a command that asks a question fails instead of waiting for ever. A
            # session of its own, so that _stop reaches the programs the script started as well.
            process = subprocess.Popen([script_path], stdin=subprocess.DEVNULL, stdout=stdout,
                                       stderr=stderr, start_new_session=True)
        except OSError:
            stdout.close()
            stderr.close()
            os.remove(script_path)
            raise
        logger.info(f'Custom action "{action.name}" started in the background, pid {process.pid}')
        self._running.append(
            _RunningAction(action, len(item_paths), process, script_path, stdout, stderr))
        self._timer.start()
        self._status_changed()

    def stop_all(self):
        """Stop every running action, without reporting it as a failure."""
        self._timer.stop()
        for running in self._running:
            self._stop(running)
            self._read_and_close(running)
        self._running = []
        self._status_changed()

    def _stop(self, running: _RunningAction):
        if running.process.poll() is not None:
            return
        logger.info(f'Stopping custom action "{running.action.name}"')
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(running.process.pid, sig)
                running.process.wait(STOP_WAIT_SECONDS)
                break
            except ProcessLookupError:
                break
            except subprocess.TimeoutExpired:
                continue
        # The script deletes itself when it starts, unless it was stopped before that
        if os.path.exists(running.script_path):
            os.remove(running.script_path)

    def _collect_finished(self):
        finished = [r for r in self._running if r.process.poll() is not None]
        if not finished:
            return
        self._running = [r for r in self._running if r not in finished]
        if not self._running:
            self._timer.stop()
        self._status_changed()
        for running in finished:
            failed_items, output = self._read_and_close(running)
            if running.process.returncode != 0:
                self._show_failure(failure_message(running.action.name, running.num_items,
                                                   failed_items, output))

    def _read_and_close(self, running: _RunningAction) -> tuple[list[str], str]:
        with running.stdout, running.stderr:
            running.stdout.seek(0)
            running.stderr.seek(0)
            failed_items = parse_failed_items(running.stdout.read())
            output = running.stderr.read().decode('utf-8', errors='replace')
        logger.info(f'Custom action "{running.action.name}" ended with exit code '
                    f'{running.process.returncode}. Failed items: {failed_items}. '
                    f'Output:\n{output}')
        return failed_items, output

    def _show_failure(self, text: str):
        message = QDialogFreeTextButtons(button_texts=['OK'], title_text='Custom action',
                                         message_text=text, btn_width=90)
        # File names and command output are not HTML, whatever they look like
        message.message.setTextFormat(Qt.TextFormat.PlainText)
        message.message.setWordWrap(True)
        message.message.setMinimumWidth(450)
        self._messages = [m for m in self._messages if m.isVisible()] + [message]
        message.show()

    def _status_changed(self):
        if self.on_status_changed is not None:
            self.on_status_changed()
