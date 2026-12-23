"""codepad setup: finding or installing Ollama, pulling models, and putting the commands on Path.

Nothing here installs software, starts Ollama, or touches your real Path, registry or shell files: every outside
effect is replaced by a stand-in.

Run with: python -m unittest discover -s tests"""
import contextlib
import io
import os
import runpy
import shutil
import sys
import tempfile
import unittest
import unittest.mock as mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

from test_codepad import TMP  # noqa: E402  (first: it points CODEPAD_HOME away from your real settings)

from codepad import bootstrap, main, net  # noqa: E402
from codepad.config import DEFAULTS  # noqa: E402
from codepad.model_file import MODEL_FILE, read_models  # noqa: E402
from codepad.util import ToolError  # noqa: E402

MODELS = DEFAULTS["models"]
SMALL, MEDIUM, LARGE, EMBED = MODELS["small"], MODELS["medium"], MODELS["large"], MODELS["embed"]


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


class FakeUI:
    """Collects what the program would show."""

    def __init__(self):
        self.lines, self.warnings, self.answers = [], [], []

    def print(self, text="", *names):
        self.lines.append(text)

    def warn(self, text):
        self.warnings.append(text)

    def ask(self, question):
        if not self.answers:
            raise AssertionError("unexpected question: " + question)
        return self.answers.pop(0)

    @property
    def shown(self):
        return "\n".join(self.lines + self.warnings)


class FakeWinreg:
    """The few parts of winreg that setup uses, with the Path value kept in memory."""
    HKEY_CURRENT_USER = "HKCU"
    REG_EXPAND_SZ = 2

    def __init__(self, path=None):
        self.values = {} if path is None else {"Path": (path, self.REG_EXPAND_SZ)}

    def CreateKey(self, root, name):  # noqa: N802
        return contextlib.nullcontext(self)

    def QueryValueEx(self, key, name):  # noqa: N802
        if name not in self.values:
            raise FileNotFoundError(name)
        return self.values[name]

    def SetValueEx(self, key, name, reserved, kind, value):  # noqa: N802
        self.values[name] = (value, kind)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        env = mock.patch.dict(os.environ)       # a test may change PATH; it is put back afterwards
        env.start()
        self.addCleanup(env.stop)
        MODEL_FILE.unlink(missing_ok=True)      # in the temporary home, see the import of test_codepad
        self.ui = FakeUI()

    def patch(self, *args, **kwargs):
        p = mock.patch.object(*args, **kwargs)
        self.addCleanup(p.stop)
        return p.start()


class Host(Base):
    def test_default_is_this_computer(self):
        os.environ.pop("OLLAMA_HOST", None)
        self.assertEqual(bootstrap.host(), "http://127.0.0.1:11434")

    def test_environment_variable_without_scheme(self):
        os.environ["OLLAMA_HOST"] = "10.0.0.5:9999"
        self.assertEqual(bootstrap.host(), "http://10.0.0.5:9999")

    def test_environment_variable_with_scheme_and_slash(self):
        os.environ["OLLAMA_HOST"] = "https://ollama.lan/"
        self.assertEqual(bootstrap.host(), "https://ollama.lan")

    def test_blank_variable_is_ignored(self):
        os.environ["OLLAMA_HOST"] = "   "
        self.assertEqual(bootstrap.host(), "http://127.0.0.1:11434")


class FindOllama(Base):
    def test_found_on_path(self):
        self.patch(bootstrap.shutil, "which", return_value=str(self.dir / "ollama"))
        self.assertEqual(bootstrap.find_ollama(), self.dir / "ollama")

    def test_found_in_install_folder_when_path_is_stale(self):
        exe = self.dir / "ollama.exe"
        exe.write_text("")
        self.patch(bootstrap.shutil, "which", return_value=None)
        self.patch(bootstrap, "ollama_places", return_value=[self.dir / "missing", exe])
        self.assertEqual(bootstrap.find_ollama(), exe)

    def test_not_installed(self):
        self.patch(bootstrap.shutil, "which", return_value=None)
        self.patch(bootstrap, "ollama_places", return_value=[self.dir / "missing"])
        self.assertIsNone(bootstrap.find_ollama())

    def test_places_per_system(self):
        os.environ["LOCALAPPDATA"] = str(self.dir)
        with mock.patch.object(bootstrap, "WINDOWS", True):
            self.assertEqual(bootstrap.ollama_places(), [self.dir / "Programs" / "Ollama" / "ollama.exe"])
            del os.environ["LOCALAPPDATA"]
            self.assertEqual(bootstrap.ollama_places(), [])
        with mock.patch.object(bootstrap, "WINDOWS", False), mock.patch.object(bootstrap, "MAC", True):
            self.assertIn(Path("/Applications/Ollama.app/Contents/Resources/ollama"), bootstrap.ollama_places())
        with mock.patch.object(bootstrap, "WINDOWS", False), mock.patch.object(bootstrap, "MAC", False):
            self.assertIn(Path("/usr/local/bin/ollama"), bootstrap.ollama_places())


class ServerModels(Base):
    def test_lists_names(self):
        reply = {"models": [{"name": "a:1"}, {"model": "b:2"}]}
        with mock.patch.object(net, "get_json", return_value=reply) as get:
            self.assertEqual(bootstrap.server_models(), ["a:1", "b:2"])
        self.assertTrue(get.call_args[0][0].endswith("/api/tags"))

    def test_empty_server_is_not_down(self):
        with mock.patch.object(net, "get_json", return_value={}):
            self.assertEqual(bootstrap.server_models(), [])

    def test_not_answering(self):
        for error in (net.HttpError("down", lost=True), ConnectionRefusedError(), ValueError("not json")):
            with self.subTest(error), mock.patch.object(net, "get_json", side_effect=error):
                self.assertIsNone(bootstrap.server_models())


class Models(Base):
    def test_all_four_with_enough_memory(self):
        for gb in (None, 8, 16, 64):
            with self.subTest(gb):
                self.assertEqual(bootstrap.recommended_models(gb), MODELS)

    def test_large_left_out_on_a_small_computer(self):
        for gb in (0.5, 4, 7.9):
            with self.subTest(gb):
                self.assertEqual(bootstrap.recommended_models(gb), {"small": SMALL, "medium": MEDIUM, "embed": EMBED})

    def test_has_model(self):
        self.assertTrue(bootstrap.has_model(["a:1"], "a:1"))
        self.assertFalse(bootstrap.has_model(["a:1"], "a:2"))
        self.assertTrue(bootstrap.has_model(["a:latest"], "a"))
        self.assertFalse(bootstrap.has_model(["a:1"], "a"))
        self.assertFalse(bootstrap.has_model([], "a:1"))


class Memory(Base):
    def test_linux(self):
        self.patch(bootstrap, "WINDOWS", False)
        self.patch(bootstrap, "MAC", False)
        values = {"SC_PAGE_SIZE": 4096, "SC_PHYS_PAGES": 4 * 2 ** 30 // 4096}
        with mock.patch.object(bootstrap.os, "sysconf", create=True, side_effect=values.__getitem__):
            self.assertEqual(bootstrap.memory_gb(), 4)

    def test_mac(self):
        self.patch(bootstrap, "WINDOWS", False)
        self.patch(bootstrap, "MAC", True)
        done = mock.Mock(stdout=f"{16 * 2 ** 30}\n")
        with mock.patch.object(bootstrap.subprocess, "run", return_value=done) as run:
            self.assertEqual(bootstrap.memory_gb(), 16)
        self.assertEqual(run.call_args[0][0], ["sysctl", "-n", "hw.memsize"])

    def test_unknown_is_none(self):
        self.patch(bootstrap, "WINDOWS", False)
        self.patch(bootstrap, "MAC", False)
        for error in (OSError("no"), ValueError("no"), AttributeError("no")):
            with self.subTest(error), mock.patch.object(bootstrap.os, "sysconf", create=True, side_effect=error):
                self.assertIsNone(bootstrap.memory_gb())

    def test_mac_sysctl_failure_is_none(self):
        self.patch(bootstrap, "WINDOWS", False)
        self.patch(bootstrap, "MAC", True)
        with mock.patch.object(bootstrap.subprocess, "run", side_effect=OSError("no sysctl")):
            self.assertIsNone(bootstrap.memory_gb())

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_windows_real_value(self):
        self.assertGreater(bootstrap.memory_gb(), 0.5)

    @unittest.skipIf(os.name == "nt", "not Windows")
    def test_real_value_here(self):
        gb = bootstrap.memory_gb()
        self.assertTrue(gb is None or gb > 0.1)


class Download(Base):
    def test_saves_under_the_file_name_of_the_address(self):
        reply = mock.MagicMock()
        reply.__enter__.return_value = io.BytesIO(b"payload")
        with mock.patch.object(bootstrap.urllib.request, "urlopen", return_value=reply) as opened:
            target = bootstrap.download("https://ollama.com/download/OllamaSetup.exe", self.dir)
        self.assertEqual(target, self.dir / "OllamaSetup.exe")
        self.assertEqual(target.read_bytes(), b"payload")
        self.assertTrue(opened.call_args[0][0].startswith("https://"))

    def test_fixed_addresses_are_https(self):
        self.assertTrue(bootstrap.WINDOWS_INSTALLER.startswith("https://ollama.com/"))
        self.assertTrue(bootstrap.LINUX_INSTALLER.startswith("https://ollama.com/"))


class InstallOllama(Base):
    def setUp(self):
        super().setUp()
        self.fetched = []

        def fetch(url, folder):
            self.fetched.append(url)
            return Path(folder) / url.rsplit("/", 1)[1]
        self.patch(bootstrap, "download", side_effect=fetch)
        self.run_ = self.patch(bootstrap.subprocess, "run")
        self.found = self.dir / "ollama"
        self.patch(bootstrap, "find_ollama", return_value=self.found)

    def system(self, windows=False, mac=False):
        self.patch(bootstrap, "WINDOWS", windows)
        self.patch(bootstrap, "MAC", mac)

    def test_windows_runs_the_installer_silently(self):
        self.system(windows=True)
        self.assertEqual(bootstrap.install_ollama(self.ui), self.found)
        self.assertEqual(self.fetched, [bootstrap.WINDOWS_INSTALLER])
        args = self.run_.call_args[0][0]
        self.assertTrue(args[0].endswith("OllamaSetup.exe"))
        self.assertIn("/SILENT", args)
        self.assertTrue(self.run_.call_args[1]["check"])

    def test_linux_runs_the_official_script_with_sh(self):
        self.system()
        self.assertEqual(bootstrap.install_ollama(self.ui), self.found)
        self.assertEqual(self.fetched, [bootstrap.LINUX_INSTALLER])
        args = self.run_.call_args[0][0]
        self.assertEqual(args[0], "sh")
        self.assertTrue(args[1].endswith("install.sh"))

    def test_mac_uses_homebrew(self):
        self.system(mac=True)
        self.patch(bootstrap.shutil, "which", return_value="/opt/homebrew/bin/brew")
        bootstrap.install_ollama(self.ui)
        self.assertEqual(self.run_.call_args[0][0], ["brew", "install", "ollama"])
        self.assertEqual(self.fetched, [])

    def test_mac_without_homebrew_says_what_to_do(self):
        self.system(mac=True)
        self.patch(bootstrap.shutil, "which", return_value=None)
        with self.assertRaisesRegex(ToolError, "ollama.com/download"):
            bootstrap.install_ollama(self.ui)
        self.run_.assert_not_called()

    def test_installer_failure_is_a_clear_error_with_the_cause_kept(self):
        self.system(windows=True)
        for error in (bootstrap.subprocess.CalledProcessError(1, "x"), OSError("disk full")):
            with self.subTest(error):
                self.run_.side_effect = error
                with self.assertRaises(ToolError) as caught:
                    bootstrap.install_ollama(self.ui)
                self.assertIs(caught.exception.__cause__, error)
                self.assertIn("https://ollama.com/download", str(caught.exception))

    def test_download_failure_is_a_clear_error(self):
        self.system()
        self.patch(bootstrap, "download", side_effect=OSError("no network"))
        with self.assertRaisesRegex(ToolError, "Could not install Ollama"):
            bootstrap.install_ollama(self.ui)

    def test_installed_but_not_found_asks_for_a_new_terminal(self):
        self.system()
        self.patch(bootstrap, "find_ollama", return_value=None)
        with self.assertRaisesRegex(ToolError, "new terminal"):
            bootstrap.install_ollama(self.ui)


class StartServer(Base):
    def setUp(self):
        super().setUp()
        self.sleep = self.patch(bootstrap.time, "sleep")
        self.popen = self.patch(bootstrap.subprocess, "Popen")

    def test_already_running_is_left_alone(self):
        self.patch(bootstrap, "server_models", return_value=[])
        bootstrap.start_server(self.dir / "ollama", self.ui)
        self.popen.assert_not_called()

    def test_started_when_it_is_not_running(self):
        self.patch(bootstrap, "WINDOWS", False)
        self.patch(bootstrap, "server_models", side_effect=[None, None, []])
        bootstrap.start_server(self.dir / "ollama", self.ui)
        args, kwargs = self.popen.call_args
        self.assertEqual(args[0], [str(self.dir / "ollama"), "serve"])
        self.assertTrue(kwargs["start_new_session"])           # it must outlive this command
        self.assertIs(kwargs["stdout"], bootstrap.subprocess.DEVNULL)
        self.assertEqual(self.sleep.call_count, 1)

    def test_started_detached_on_windows(self):
        self.patch(bootstrap, "WINDOWS", True)
        self.patch(bootstrap, "server_models", side_effect=[None, []])
        bootstrap.start_server(self.dir / "ollama", self.ui)
        self.assertTrue(self.popen.call_args[1]["creationflags"] & 0x08000000)    # no console window
        self.assertNotIn("start_new_session", self.popen.call_args[1])

    def test_cannot_start(self):
        self.patch(bootstrap, "server_models", return_value=None)
        self.popen.side_effect = OSError("blocked")
        with self.assertRaisesRegex(ToolError, "Could not start Ollama"):
            bootstrap.start_server(self.dir / "ollama", self.ui)

    def test_never_answers(self):
        self.patch(bootstrap, "server_models", return_value=None)
        with self.assertRaisesRegex(ToolError, "does not answer"):
            bootstrap.start_server(self.dir / "ollama", self.ui)
        self.assertEqual(self.sleep.call_count, 30)


class PullModels(Base):
    def setUp(self):
        super().setUp()
        self.failing = set()

        def run(args, check=False):
            return mock.Mock(returncode=1 if args[-1] in self.failing else 0)
        self.run_ = self.patch(bootstrap.subprocess, "run", side_effect=run)
        self.installed = self.patch(bootstrap, "server_models", return_value=[])
        self.patch(bootstrap, "memory_gb", return_value=16)
        self.ollama = self.dir / "ollama"

    def pulled(self):
        return [c[0][0][2] for c in self.run_.call_args_list]

    def file(self, text):
        MODEL_FILE.parent.mkdir(parents=True, exist_ok=True)
        MODEL_FILE.write_text(text, encoding="utf-8")

    def set_up(self, *answers):
        self.ui.answers = list(answers)
        return bootstrap.set_up_models(self.ollama, self.ui)

    def test_pulls_only_what_is_missing(self):
        self.installed.return_value = ["a:1"]
        self.assertEqual(bootstrap.pull_models(self.ollama, ["a:1", "b:2"], self.ui), [])
        self.assertEqual([c[0][0] for c in self.run_.call_args_list], [[str(self.ollama), "pull", "b:2"]])
        self.assertIn("a:1 is already installed", self.ui.shown)

    def test_one_failure_does_not_stop_the_others(self):
        self.failing = {"a:1"}
        self.assertEqual(bootstrap.pull_models(self.ollama, ["a:1", "b:2"], self.ui), ["a:1"])
        self.assertEqual(self.pulled(), ["a:1", "b:2"])

    def test_enter_downloads_nothing_and_leaves_an_empty_file(self):
        self.assertEqual(self.set_up(""), [])
        self.assertEqual(self.pulled(), [])
        self.assertTrue(MODEL_FILE.is_file())
        self.assertEqual(read_models(), {})
        self.assertIn("no model yet", self.ui.shown)

    def test_nobody_to_answer_downloads_nothing(self):
        self.assertEqual(self.set_up(None), [])
        self.assertEqual(self.pulled(), [])

    def test_skipping_is_fine_when_a_model_is_installed(self):
        self.installed.return_value = ["mine:1"]
        self.set_up("")
        self.assertIn("mine:1", self.ui.shown)
        self.assertEqual(self.ui.warnings, [])

    def test_one_name_is_downloaded_and_saved(self):
        self.assertEqual(self.set_up("qwen3:4b"), [])
        self.assertEqual(self.pulled(), ["qwen3:4b"])
        self.assertEqual(read_models(), {"medium": "qwen3:4b"})

    def test_recommended(self):
        self.set_up("recommended")
        self.assertEqual(self.pulled(), [SMALL, MEDIUM, LARGE, EMBED])
        self.assertEqual(read_models(), MODELS)

    def test_a_wrong_name_is_asked_again_and_never_run(self):
        self.set_up("--insecure", "two words", "ok:1b")
        self.assertEqual(self.pulled(), ["ok:1b"])
        self.assertEqual(len(self.ui.warnings), 2)

    def test_a_failed_download_is_not_saved(self):
        self.failing = {LARGE}
        self.assertEqual(self.set_up("recommended"), [LARGE])
        self.assertEqual(read_models(), {"small": SMALL, "medium": MEDIUM, "embed": EMBED})

    def test_the_file_decides_without_a_question(self):
        self.file("small: a:1\nmedium: null\nlarge: a:1\nembed: e:1\n")
        self.assertEqual(self.set_up(), [])              # a question would fail: there is no answer
        self.assertEqual(self.pulled(), ["a:1", "e:1"])

    def test_a_failed_download_does_not_change_the_users_file(self):
        self.file("small: a:1\n")
        self.failing = {"a:1"}
        self.assertEqual(self.set_up(), ["a:1"])
        self.assertEqual(MODEL_FILE.read_text(encoding="utf-8"), "small: a:1\n")

    def test_models_of_other_providers_are_not_pulled(self):
        self.file("small: vllm/some-model\nmedium: hf.co/me/model\nlarge: ollama/b:2\n")
        self.set_up()
        self.assertEqual(self.pulled(), ["hf.co/me/model", "b:2"])


class PathOnLinuxAndMac(Base):
    def setUp(self):
        super().setUp()
        self.patch(bootstrap, "WINDOWS", False)
        self.patch(bootstrap, "MAC", False)
        home = mock.patch("pathlib.Path.home", return_value=self.dir)
        home.start()
        self.addCleanup(home.stop)
        os.environ["PATH"] = "/usr/bin"
        self.folder = str(self.dir / "tools" / "bin")

    def add(self, shell):
        os.environ["SHELL"] = shell
        return bootstrap.add_to_path(self.folder, self.ui)

    def test_zsh(self):
        self.assertTrue(self.add("/bin/zsh"))
        self.assertEqual((self.dir / ".zshrc").read_text(), f'# added by codepad setup\nexport PATH="{self.folder}:$PATH"\n')

    def test_bash_on_linux(self):
        self.assertTrue(self.add("/bin/bash"))
        self.assertIn(self.folder, (self.dir / ".bashrc").read_text())

    def test_bash_on_mac_uses_bash_profile(self):
        self.patch(bootstrap, "MAC", True)
        self.assertTrue(self.add("/bin/bash"))
        self.assertIn(self.folder, (self.dir / ".bash_profile").read_text())
        self.assertFalse((self.dir / ".bashrc").exists())

    def test_other_shells_use_profile(self):
        self.assertTrue(self.add("/bin/dash"))
        self.assertIn(self.folder, (self.dir / ".profile").read_text())

    def test_missing_shell_variable_uses_profile(self):
        os.environ.pop("SHELL", None)
        self.assertTrue(bootstrap.add_to_path(self.folder, self.ui))
        self.assertTrue((self.dir / ".profile").exists())

    def test_fish_is_told_what_to_run_and_no_file_is_written(self):
        self.assertFalse(self.add("/usr/bin/fish"))
        self.assertIn("fish_add_path", self.ui.warnings[0])
        self.assertEqual(list(self.dir.glob(".*")), [])

    def test_twice_changes_nothing_the_second_time(self):
        self.assertTrue(self.add("/bin/zsh"))
        before = (self.dir / ".zshrc").read_text()
        self.assertFalse(self.add("/bin/zsh"))
        self.assertEqual((self.dir / ".zshrc").read_text(), before)

    def test_existing_file_is_kept_and_extended(self):
        rc = self.dir / ".zshrc"
        rc.write_text("alias ll='ls -l'")                  # no newline at the end
        self.add("/bin/zsh")
        text = rc.read_text()
        self.assertTrue(text.startswith("alias ll='ls -l'\n# added by codepad setup\n"))
        self.assertEqual(text.count("export PATH"), 1)

    def test_already_mentioned_folder_is_left_alone(self):
        rc = self.dir / ".zshrc"
        rc.write_text(f'export PATH="{self.folder}:$PATH"\n')
        self.assertFalse(self.add("/bin/zsh"))
        self.assertEqual(rc.read_text().count(self.folder), 1)

    def test_this_terminal_sees_it_at_once(self):
        self.add("/bin/zsh")
        self.assertEqual(os.environ["PATH"].split(os.pathsep)[0], self.folder)
        self.assertIn("/usr/bin", os.environ["PATH"])


class PathOnWindows(Base):
    def setUp(self):
        super().setUp()
        self.patch(bootstrap, "WINDOWS", True)
        self.notify = self.patch(bootstrap.ctypes, "windll", create=True)
        self.folder = r"C:\Users\me\AppData\Roaming\Python\Scripts"

    def add(self, registry):
        with mock.patch.dict(sys.modules, {"winreg": registry}):
            return bootstrap.add_to_path(self.folder, self.ui)

    def test_appended_to_the_user_path(self):
        registry = FakeWinreg(r"C:\Windows;C:\tools")
        self.assertTrue(self.add(registry))
        self.assertEqual(registry.values["Path"], (r"C:\Windows;C:\tools;" + self.folder, FakeWinreg.REG_EXPAND_SZ))

    def test_trailing_semicolon_is_not_doubled(self):
        registry = FakeWinreg(r"C:\Windows;")
        self.add(registry)
        self.assertEqual(registry.values["Path"][0], r"C:\Windows;" + self.folder)

    def test_no_path_value_yet(self):
        registry = FakeWinreg()
        self.assertTrue(self.add(registry))
        self.assertEqual(registry.values["Path"], (self.folder, FakeWinreg.REG_EXPAND_SZ))

    def test_already_there_in_any_case_or_with_a_trailing_backslash(self):
        for existing in (self.folder, self.folder.upper(), self.folder + "\\"):
            with self.subTest(existing):
                registry = FakeWinreg(f"C:\\Windows;{existing}")
                self.assertFalse(self.add(registry))
                self.assertEqual(registry.values["Path"][0], f"C:\\Windows;{existing}")

    def test_open_programs_are_told_and_this_terminal_sees_it(self):
        self.add(FakeWinreg(r"C:\Windows"))
        self.notify.user32.SendMessageTimeoutW.assert_called_once()
        self.assertEqual(os.environ["PATH"].split(os.pathsep)[0], self.folder)

    def test_no_notice_when_nothing_changed(self):
        self.add(FakeWinreg(self.folder))
        self.notify.user32.SendMessageTimeoutW.assert_not_called()


class CodepadFolder(Base):
    def setUp(self):
        super().setUp()
        home = mock.patch("pathlib.Path.home", return_value=self.dir)
        home.start()
        self.addCleanup(home.stop)
        self.scripts = self.dir / "venv" / "bin"
        self.patch(bootstrap.sysconfig, "get_path", return_value=str(self.scripts))
        self.patch(bootstrap, "WINDOWS", False)

    def test_pipx_folder(self):
        (self.dir / ".local" / "bin").mkdir(parents=True)
        (self.dir / ".local" / "bin" / "codepad").write_text("")
        self.assertEqual(bootstrap.codepad_folder(), self.dir / ".local" / "bin")

    def test_pip_scripts_folder(self):
        self.scripts.mkdir(parents=True)
        (self.scripts / "codepad").write_text("")
        self.assertEqual(bootstrap.codepad_folder(), self.scripts)

    def test_windows_looks_for_the_exe(self):
        self.patch(bootstrap, "WINDOWS", True)
        self.scripts.mkdir(parents=True)
        (self.scripts / "codepad").write_text("")
        self.assertIsNone(bootstrap.codepad_folder())
        (self.scripts / "codepad.exe").write_text("")
        self.assertEqual(bootstrap.codepad_folder(), self.scripts)

    def test_not_found(self):
        self.assertIsNone(bootstrap.codepad_folder())


class Run(Base):
    """The whole sequence, with every step replaced, to check the order and what is skipped."""

    def setUp(self):
        super().setUp()
        self.ollama = self.dir / "ollama"
        self.calls = []

        def step(name, result=None):
            def call(*args, **kwargs):
                self.calls.append(name)
                return result
            return self.patch(bootstrap, name, side_effect=call)
        self.find = step("find_ollama", self.ollama)
        self.install = step("install_ollama", self.ollama)
        self.start = step("start_server")
        self.pull = step("set_up_models", [])
        self.add = step("add_to_path", True)
        self.folder = step("codepad_folder", self.dir / "scripts")
        self.found = {"ollama": True, "codepad": True}
        self.patch(bootstrap, "on_path", side_effect=lambda name: self.found[name])

    def test_everything_already_in_place(self):
        self.assertEqual(bootstrap.run(self.ui), 0)
        self.assertEqual(self.calls, ["find_ollama", "start_server", "set_up_models"])
        self.assertIn("codepad .", self.ui.shown)
        self.assertIn("/model", self.ui.shown)

    def test_installs_ollama_only_when_missing(self):
        self.find.side_effect = lambda: None
        self.assertEqual(bootstrap.run(self.ui), 0)
        self.install.assert_called_once()

    def test_install_failure_stops_before_anything_else(self):
        self.find.side_effect = lambda: None
        self.install.side_effect = ToolError("no")
        with self.assertRaises(ToolError):
            bootstrap.run(self.ui)
        self.start.assert_not_called()
        self.pull.assert_not_called()

    def test_ollama_folder_goes_on_path_when_not_there(self):
        self.found["ollama"] = False
        bootstrap.run(self.ui)
        self.add.assert_called_once_with(self.ollama.parent, self.ui)

    def test_codepad_folder_goes_on_path_when_not_there(self):
        self.found["codepad"] = False
        bootstrap.run(self.ui)
        self.add.assert_called_once_with(self.dir / "scripts", self.ui)
        self.assertIn("Open a new terminal", self.ui.shown)

    def test_both_missing_from_path(self):
        self.found.update(ollama=False, codepad=False)
        bootstrap.run(self.ui)
        self.assertEqual(self.add.call_count, 2)

    def test_path_unchanged_means_no_new_terminal_needed(self):
        self.found["codepad"] = False
        self.add.side_effect = lambda *a: False
        bootstrap.run(self.ui)
        self.assertNotIn("Open a new terminal", self.ui.shown)

    def test_codepad_command_not_found_warns_but_succeeds(self):
        self.found["codepad"] = False
        self.folder.side_effect = lambda: None
        self.assertEqual(bootstrap.run(self.ui), 0)
        self.add.assert_not_called()
        self.assertIn("Could not find the codepad command", self.ui.shown)

    def test_failed_models_give_exit_code_1_and_are_named(self):
        self.pull.side_effect = lambda *a: [MEDIUM]
        self.assertEqual(bootstrap.run(self.ui), 1)
        self.assertIn(MEDIUM, self.ui.shown)
        self.assertIn("codepad setup", self.ui.shown)
        self.assertNotIn("Ready.", self.ui.shown)

    def test_order_is_install_then_server_then_models(self):
        self.find.side_effect = lambda: self.calls.append("find_ollama")
        bootstrap.run(self.ui)
        self.assertEqual(self.calls, ["find_ollama", "install_ollama", "start_server", "set_up_models"])


class CommandLine(Base):
    def test_setup_is_routed_to_bootstrap(self):
        with mock.patch.object(bootstrap, "run", return_value=0) as run:
            self.assertEqual(main.sub_command(["setup"], "the ui"), 0)
        run.assert_called_once_with("the ui")

    def test_exit_code_is_passed_on(self):
        with mock.patch.object(bootstrap, "run", return_value=1):
            self.assertEqual(main.sub_command(["setup"], None), 1)

    def test_setup_with_other_words_is_a_normal_message(self):
        with mock.patch.object(bootstrap, "run") as run:
            self.assertIsNone(main.sub_command(["setup", "my", "project"], None))
        run.assert_not_called()

    def test_errors_end_as_one_line_not_a_traceback(self):
        err = io.StringIO()
        with mock.patch.object(bootstrap, "run", side_effect=ToolError("Ollama does not answer.")), \
                mock.patch.object(main, "open_utf8_console"), mock.patch.object(main.Path, "cwd", return_value=self.dir), \
                mock.patch("sys.stderr", err):
            self.assertEqual(main.main(["setup"]), 1)
        self.assertEqual(err.getvalue().strip(), "Error: Ollama does not answer.")

    def test_help_mentions_setup(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out), self.assertRaises(SystemExit):
            main.parse(["--help"])
        self.assertIn("codepad setup", " ".join(out.getvalue().split()))   # the help text may wrap

    def test_python_dash_m_codepad_starts_main(self):
        with mock.patch.object(main, "main", return_value=7) as start, self.assertRaises(SystemExit) as stop:
            runpy.run_module("codepad", run_name="__main__")
        self.assertEqual(stop.exception.code, 7)
        start.assert_called_once_with()


class Documents(unittest.TestCase):
    """The install commands in the documentation must match the commands that exist."""

    def test_installation_commands_end_with_setup(self):
        text = (HERE.parent / "INSTALLATION.md").read_text(encoding="utf-8")
        commands = [line for line in text.splitlines() if "git+ssh://" in line and line.lstrip().startswith(("py ", "sudo ", "brew "))]
        self.assertEqual(len(commands), 3)
        for line in commands:
            with self.subTest(line):
                self.assertIn("git@github.com/VikasPrajapati1998/Codepad-CLI.git", line)
                self.assertTrue(line.endswith(" setup"))
        self.assertIn("py -m codepad setup", commands[0])

    def test_new_files_are_in_the_architecture_and_the_package(self):
        architecture = (HERE.parent / "ARCHITECTURE.md").read_text(encoding="utf-8")
        for name in ("codepad/bootstrap.py", "codepad/model_file.py", "codepad/__main__.py"):
            with self.subTest(name):
                self.assertIn(name, architecture)
                self.assertTrue((HERE.parent / name).is_file())


if __name__ == "__main__":
    unittest.main()
