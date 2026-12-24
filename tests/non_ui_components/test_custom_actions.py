import json
import os
import shutil
import subprocess
import tempfile
import unittest
import wave
from unittest.mock import patch

from src.non_ui_components.custom_actions import (CustomAction, CustomActionsStore,
                                                  STARTER_ACTIONS, build_script)
from src.utils import os_utils


class TmpDirTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp_dir, True)


class TestStore(TmpDirTestCase):
    def setUp(self):
        super().setUp()
        self.store = CustomActionsStore(os.path.join(self.tmp_dir, 'sub', 'actions.json'))

    def test_missing_file_means_no_actions_and_no_error(self):
        self.assertEqual([], self.store.get_actions())
        self.assertIsNone(self.store.error)

    def test_created_file_is_valid_and_never_overwritten(self):
        self.store.create_file_if_missing()
        self.assertEqual([STARTER_ACTIONS[0]['name']], [a.name for a in self.store.get_actions()])
        with open(self.store.file_path, 'w') as f:
            f.write('[]')
        self.store.create_file_if_missing()
        self.assertEqual([], self.store.get_actions())

    def test_unchanged_file_is_not_read_again(self):
        self.store.create_file_if_missing()
        self.store.get_actions()
        with patch('src.non_ui_components.custom_actions.json.load') as load:
            self.store.get_actions()
        load.assert_not_called()

    def test_wrong_structure_is_an_error(self):
        os.makedirs(os.path.dirname(self.store.file_path))
        for content in ({}, ["x"], [{"name": "x"}], [{"name": "", "command": "true"}]):
            with open(self.store.file_path, 'w') as f:
                json.dump(content, f)
            self.store._loaded_version = None
            self.store.get_actions()
            self.assertIsNotNone(self.store.error, content)


class TestScript(TmpDirTestCase):
    def run_action(self, command, names):
        script_path = os.path.join(self.tmp_dir, 'script.command')
        with open(script_path, 'w') as f:
            f.write(build_script(CustomAction("It's $HOME", command),
                                 [os.path.join(self.tmp_dir, n) for n in names], self.tmp_dir))
        os.chmod(script_path, 0o700)
        # SHELL=true: the script ends by starting $SHELL, which would wait for input
        result = subprocess.run([script_path], capture_output=True, text=True, timeout=30,
                                env={**os.environ, 'SHELL': '/usr/bin/true'})
        self.assertFalse(os.path.exists(script_path), "the script should delete itself")
        return result.stdout

    def test_awkward_names_are_passed_untouched(self):
        names = ["a b.txt", "it's.txt", "$(touch hacked).txt", '"q`x`.txt', "-n.txt", "שלום.txt"]
        for name in names:
            open(os.path.join(self.tmp_dir, name), 'w').close()
        out = self.run_action('mv -- "$in" "$in.done"', names)
        self.assertIn("It's $HOME: all 6 done", out)
        self.assertEqual(sorted(n + '.done' for n in names), sorted(os.listdir(self.tmp_dir)))

    def test_a_failure_or_exit_does_not_stop_the_loop(self):
        out = self.run_action('[[ $in == *bad ]] && exit 3; touch "$in.ok"', ['bad', 'good'])
        self.assertIn("1 of 2 failed", out)
        self.assertTrue(os.path.exists(os.path.join(self.tmp_dir, 'good.ok')))

    def test_a_syntax_error_is_reported_as_failure(self):
        self.assertIn("2 of 2 failed", self.run_action('echo "unclosed', ['a', 'b']))

    def test_convert_to_40kbps(self):
        source = os.path.join(self.tmp_dir, 'my song.m4a')
        wav = os.path.join(self.tmp_dir, 'source.wav')
        # Mono: AAC refuses 40 kbps for 44.1/48 kHz stereo
        with wave.open(wav, 'wb') as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(44100)
            w.writeframes(bytes(2 * 44100))
        subprocess.run(['afconvert', '-f', 'm4af', '-d', 'aac', wav, source], check=True)
        out = self.run_action(STARTER_ACTIONS[0]['command'], ['my song.m4a'])
        self.assertIn("all 1 done", out)
        self.assertGreater(os.path.getsize(os.path.join(self.tmp_dir, 'my song_2.m4a')), 0)


class TestRunScriptInTerminal(unittest.TestCase):
    def test_opens_an_executable_script_with_the_terminal_app(self):
        with patch.object(os_utils.subprocess, 'run') as run:
            os_utils.run_script_in_terminal('echo hi', 'SomeTerminal')
        command = run.call_args.args[0]
        self.addCleanup(os.remove, command[-1])
        self.assertEqual(['open', '-a', 'SomeTerminal'], command[:3])
        self.assertTrue(command[-1].endswith('.command'))
        self.assertTrue(os.access(command[-1], os.X_OK))


if __name__ == '__main__':
    unittest.main()
