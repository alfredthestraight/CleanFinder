import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from src.non_ui_components import custom_actions_runner, uis_manager
from src.non_ui_components.custom_actions import (
    CustomAction, CustomActionsStore, RUN_IN_BACKGROUND, RUN_IN_TERMINAL, parse_failed_items)
from src.non_ui_components.custom_actions_runner import CustomActionsRunner, failure_message
from src.non_ui_components.servers import ThreadsUiServer
from src.non_ui_components.uis_manager import UiWindowManager
from src.shared.vars import conf_manager as conf, threads_server
from src.ui_components import file_explorer_table

TIMEOUT_SECONDS = 10


def action(command, name='Act'):
    return CustomAction(name, command, RUN_IN_BACKGROUND)


def is_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


class RunnerTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp_dir = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp_dir, True)

    def path(self, name):
        return os.path.join(self.tmp_dir, name)

    def wait_until(self, condition):
        deadline = time.time() + TIMEOUT_SECONDS
        while not condition():
            self.assertLess(time.time(), deadline, 'timed out')
            self.app.processEvents()
            time.sleep(0.01)


class TestReadingRunIn(RunnerTestCase):
    def load(self, **extra):
        with open(self.path('actions.json'), 'w') as f:
            json.dump([{"name": "x", "command": "true", **extra}], f)
        store = CustomActionsStore(self.path('actions.json'))
        return store.get_actions(), store.error

    def test_terminal_is_the_default(self):
        self.assertEqual(RUN_IN_TERMINAL, self.load()[0][0].run_in)

    def test_background(self):
        self.assertEqual(RUN_IN_BACKGROUND, self.load(run_in='background')[0][0].run_in)

    def test_anything_else_is_an_error(self):
        for value in ('Background!', None, 1, []):
            self.assertIn('run_in', self.load(run_in=value)[1])


class TestFailureText(unittest.TestCase):
    def test_profile_output_is_not_taken_for_a_failed_item(self):
        self.assertEqual(['/a b', '/c\nd'], parse_failed_items(b'hello\0/a b\0/c\nd\0bye'))
        self.assertEqual([], parse_failed_items(b'hello\0'))
        self.assertEqual([], parse_failed_items(b''))

    def test_long_lists_and_output_are_shortened(self):
        text = failure_message('Act', 9, [f'/x/f{i}' for i in range(8)],
                               '\n'.join(f'line{i}' for i in range(50)))
        self.assertIn('failed for 8 of 9', text)
        self.assertIn('and 3 more', text)
        self.assertIn('line49', text)
        self.assertNotIn('line39\n', text)


class TestRunner(RunnerTestCase):
    def setUp(self):
        super().setUp()
        self.statuses = []
        self.runner = CustomActionsRunner(
            on_status_changed=lambda: self.statuses.append(self.runner.status_text))
        self.addCleanup(self.runner.stop_all)
        self.failures = []
        self.runner._show_failure = self.failures.append

    def run_to_end(self, command, names):
        self.runner.run(action(command), [self.path(n) for n in names], self.tmp_dir)
        self.wait_until(lambda: not self.runner._running)

    def test_success_is_silent_and_awkward_names_are_passed_untouched(self):
        names = ["a b", "it's", "$(touch hacked)", '"q`x`', "-n", "שלום"]
        self.run_to_end('echo noise; touch -- "$in.ok"', names)
        self.assertEqual(sorted(n + '.ok' for n in names), sorted(os.listdir(self.tmp_dir)))
        self.assertEqual([], self.failures)
        self.assertEqual(['Running: Act', ''], self.statuses)

    def test_a_failure_names_the_item_shows_the_output_and_does_not_stop_the_loop(self):
        self.run_to_end('[[ $in == *bad ]] && { echo why it broke; exit 3; }; touch "$in.ok"',
                        ['bad', 'good'])
        self.assertEqual(['good.ok'], os.listdir(self.tmp_dir))
        self.assertEqual(1, len(self.failures))
        self.assertIn('failed for 1 of 2 item(s):\n  bad\n', self.failures[0])
        self.assertIn('why it broke', self.failures[0])

    def test_a_command_that_asks_for_input_fails_instead_of_waiting(self):
        self.run_to_end('read answer', ['a'])
        self.assertEqual(1, len(self.failures))

    def test_a_missing_folder_is_reported(self):
        self.runner.run(action('true'), ['/x'], self.path('gone'))
        self.wait_until(lambda: not self.runner._running)
        self.assertIn('stopped before it finished', self.failures[0])

    def test_much_output_does_not_block_the_command(self):
        self.run_to_end('head -c 300000 /dev/zero | tr "\\\\0" x', ['a'])
        self.assertEqual([], self.failures)

    def test_the_script_file_is_deleted(self):
        with patch.object(custom_actions_runner, 'write_temporary_script',
                          wraps=custom_actions_runner.write_temporary_script) as write:
            self.runner.run(action('true'), ['/x'], self.tmp_dir)
        self.assertTrue(write.called)
        script_path = self.runner._running[0].script_path
        self.wait_until(lambda: not self.runner._running)
        self.assertFalse(os.path.exists(script_path))

    def test_stopping_also_stops_the_program_the_command_started(self):
        self.runner.run(action('sleep 60 & echo $! > "$in"; wait'), [self.path('pid')],
                        self.tmp_dir)
        self.wait_until(lambda: os.path.exists(self.path('pid'))
                        and os.path.getsize(self.path('pid')))
        with open(self.path('pid')) as f:
            pid = int(f.read())
        self.assertTrue(is_alive(pid))
        self.runner.stop_all()
        self.wait_until(lambda: not is_alive(pid))
        self.assertEqual('', self.runner.status_text)
        self.assertEqual([], self.failures)


class TestInTheApp(RunnerTestCase):
    def setUp(self):
        super().setUp()
        patcher = patch.object(conf, 'save_config_to_file')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.manager = UiWindowManager()
        self.manager.save_columns_sorting_scheme_per_path = lambda *a, **k: None
        threads_server.setdefault('s1', ThreadsUiServer(self.manager))
        self.window = self.manager.create_new_window(root_dir_path=self.tmp_dir)
        self.addCleanup(self.close_everything)

    def close_everything(self):
        self.manager.custom_actions_runner.stop_all()
        for w in list(self.manager.windows):
            w.close()
        self.app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.manager.folders_tree_model = None

    def start(self, command='sleep 60'):
        self.window.file_explorer.run_custom_action(action(command), [self.path('a')])

    def answer(self, button):
        """Make the "still running" dialog act as if `button` was clicked."""
        def exec_(dialog):
            self.questions += 1
            dialog.generate_click_on_button(button)
        self.questions = 0
        patcher = patch.object(uis_manager.QDialogFreeTextButtons, 'exec', exec_)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_only_terminal_actions_open_the_terminal(self):
        with patch.object(file_explorer_table, 'run_script_in_terminal') as terminal:
            self.start('touch "$in"')
            terminal.assert_not_called()
            self.wait_until(lambda: os.path.exists(self.path('a')))
            self.window.file_explorer.run_custom_action(CustomAction('T', 'true'), ['/x'])
            terminal.assert_called_once()

    def test_the_status_shows_in_every_window_also_a_new_one(self):
        self.start()
        second = self.manager.create_new_window(root_dir_path=self.tmp_dir)
        for w in (self.window, second):
            self.assertEqual('Running: Act', w.custom_actions_label.text())
        self.manager.custom_actions_runner.stop_all()
        for w in (self.window, second):
            self.assertEqual('', w.custom_actions_label.text())

    def test_a_failure_opens_a_message(self):
        self.start('echo "<b>oops"; false')
        runner = self.manager.custom_actions_runner
        self.wait_until(lambda: runner._messages)
        self.assertTrue(runner._messages[0].isVisible())
        self.assertIn('<b>oops', runner._messages[0].message.text())
        runner._messages[0].close()

    def test_keep_open_answers_no_and_leaves_the_action_running(self):
        self.answer('Keep open')
        self.start()
        self.assertFalse(self.manager.confirm_quit())
        self.assertEqual(1, self.questions)
        self.assertTrue(self.manager.custom_actions_runner.is_running)

    def test_quitting_stops_the_action(self):
        self.answer('Stop and quit')
        self.start()
        process = self.manager.custom_actions_runner._running[0].process
        self.assertTrue(self.manager.confirm_quit())
        self.manager.stop_background_work()
        self.assertIsNotNone(process.poll())

    def test_no_question_when_nothing_runs(self):
        self.answer('Keep open')
        self.assertTrue(self.manager.confirm_quit())
        self.assertEqual(0, self.questions)

    def test_closing_the_last_window_asks_nothing_and_leaves_the_action_running(self):
        self.answer('Keep open')
        self.start()
        self.assertTrue(self.window.close())
        self.assertEqual([], self.manager.windows)
        self.assertEqual(0, self.questions)
        self.assertTrue(self.manager.custom_actions_runner.is_running)


if __name__ == '__main__':
    unittest.main()
