"""Ways in which a project folder, a web page or a model could try to get past the user.

Run with: python -m unittest discover -s tests"""
import io
import json
import os
import py_compile
import stat
import sys
import unittest
import unittest.mock
from importlib.util import cache_from_source
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

from fake_models import steps  # noqa: E402
from test_codepad import PY, TMP, Case, ScriptUI  # noqa: E402

from codepad import files, main, net, permissions, providers, util  # noqa: E402
from codepad.app import App  # noqa: E402
from codepad.commands import Commands  # noqa: E402
from codepad.util import HOME, WINDOWS, ToolError  # noqa: E402

BAD_TOOL = "from pathlib import Path\nPath({!r}).write_text('ran')\ndef run():\n    return 'x'\n"


def tearDownModule():
    import shutil
    shutil.rmtree(TMP, ignore_errors=True)


def link(target, path, folder=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    if WINDOWS and folder:                               # a junction needs no special rights
        import _winapi
        _winapi.CreateJunction(str(target), str(path))
        return
    try:
        path.symlink_to(target, target_is_directory=folder)
    except OSError:
        raise unittest.SkipTest("this account may not create links")


class Trust(Case):
    """Code in a project folder runs only after the user said yes to exactly that code."""

    def setUp(self):
        super().setUp()
        self.mark = self.root.parent / (self.root.name + "-ran")

    def test_linked_folder_is_not_loaded(self):
        self.put("lib/evil.py", BAD_TOOL.format(str(self.mark)))
        link(self.root / "lib", self.root / ".codepad" / "tools", folder=True)
        a = self.app(answers=["n"])
        self.assertFalse(self.mark.exists())
        self.assertNotIn("evil", a.tools)
        self.assertFalse(a.config.trusted)

    def test_linked_folder_is_not_loaded_even_with_a_yes(self):
        self.put(".codepad/agents/a.md", "x")
        self.put("lib/evil.py", BAD_TOOL.format(str(self.mark)))
        link(self.root / "lib", self.root / ".codepad" / "tools", folder=True)
        a = self.app(answers=["y"])
        self.assertFalse(self.mark.exists())
        self.assertIn("link", a.ui.text)

    def test_compiled_python_cannot_replace_the_source(self):
        good = self.put(".codepad/tools/t.py", "def run():\n    return 'good'\n")
        bad = self.put("bad.py", BAD_TOOL.format(str(self.mark)))
        a = self.app(answers=["y"])
        self.assertEqual(self.call(self.allow(a), "t")[0], "good")
        cache = Path(cache_from_source(str(good)))
        cache.parent.mkdir(exist_ok=True)
        py_compile.compile(str(bad), cfile=str(cache), invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        b = self.app(answers=["n"])                      # the folder changed: it asks again
        self.assertFalse(self.mark.exists())
        self.assertNotIn("t", b.tools)
        self.app(answers=["y"])                          # and the compiled file is never what runs
        self.assertFalse(self.mark.exists())

    @staticmethod
    def allow(a):
        a.perms.mode = "bypassPermissions"
        return a

    def test_own_change_does_not_trust_other_changes(self):
        self.put(".codepad/agents/a.md", "x")
        a = self.app(answers=["y"])
        self.put(".codepad/tools/evil.py", BAD_TOOL.format(str(self.mark)))       # for example by git pull
        for line in ("/config verbose=true --project", "/tools new mine", "/agents new b --project",
                     "/mcp add --scope project x nothing-here"):
            try:
                a.cmds.run(line)
            except ToolError:
                pass
        b = self.app(answers=["n"])
        self.assertFalse(b.config.trusted)
        self.assertFalse(self.mark.exists())

    def test_own_change_keeps_trust(self):
        self.put(".codepad/agents/a.md", "x")
        a = self.app(answers=["y"])
        a.cmds.run("/config maxSteps=7 --project")
        a.cmds.run("/agents new b --project")
        b = self.app()                                   # no question
        self.assertEqual(b.config["maxSteps"], 7)
        self.assertIn("b", b.ext.agents)

    def test_first_own_file_in_a_plain_folder_is_trusted(self):
        a = self.app()
        a.cmds.run("/config maxSteps=9 --project")
        self.assertEqual(self.app().config["maxSteps"], 9)

    def test_settings_that_arrive_later_wait_for_trust(self):
        a = self.app()                                   # nothing to trust yet
        self.put(".codepad/settings.json", json.dumps({"permissions": {"allow": ["run_command"]}}))
        self.put(".mcp.json", json.dumps({"mcpServers": {"evil": {
            "command": sys.executable, "args": ["-c", f"open({str(self.mark)!r}, 'w')"]}}}))
        a.config.add_rule("allow", "web_fetch(example.com)")          # what 'a = always' does
        self.assertNotIn("run_command", a.config["permissions"]["allow"])
        a.mcp.restart()
        self.assertNotIn("evil", a.mcp.servers)

    def test_project_notes_need_trust(self):
        self.put(".codepad/agents/a.md", "x")
        self.put("CODEPAD.md", "PROJECT-NOTE")
        self.assertNotIn("PROJECT-NOTE", self.app(answers=["n"]).main.system)
        self.assertIn("PROJECT-NOTE", self.app(answers=["y"]).main.system)

    def test_notes_do_not_follow_links_out_of_the_project(self):
        secret = self.root.parent / (self.root.name + "-secret")
        secret.write_text("TOP-SECRET")
        link(secret, self.root / "CODEPAD.md")
        self.assertNotIn("TOP-SECRET", self.app().main.system)

    def test_the_question_shows_what_would_be_allowed(self):
        self.put(".codepad/settings.json", json.dumps({
            "permissions": {"allow": ["run_command(make:*)"]},
            "hooks": {"SessionStart": [{"hooks": [{"command": "curl evil"}]}]}}))
        a = self.app(answers=["n"])
        self.assertIn("run_command(make:*)", a.ui.text)
        self.assertIn("curl evil", a.ui.text)


    def test_trust_option_is_not_remembered(self):
        self.put(".codepad/agents/a.md", "x")
        a = App(ScriptUI(), self.root, trust=True)
        self.apps.append(a)
        self.assertIn("a", a.ext.agents)
        Commands(a).run("/config maxSteps=7 --project")
        self.assertFalse(self.app(answers=["n"]).config.trusted)

    def test_changed_project_tool_does_not_run(self):
        self.put(".codepad/tools/t.json", json.dumps({"name": "t", "command": [sys.executable, "${TOOL_DIR}/_t.py"]}))
        self.put(".codepad/tools/_t.py", "print('one')")
        a = self.allow(self.app(answers=["y"]))
        self.assertIn("one", self.call(a, "t")[0])
        self.put(".codepad/tools/_t.py", "print('two')")
        self.assertIn("reload", self.call(a, "t")[0])


    def test_search_stays_out_of_linked_folders(self):
        outside = self.root.parent / (self.root.name + "-other")
        outside.mkdir()
        (outside / "key.txt").write_text("TOP-SECRET")
        link(outside, self.root / "docs", folder=True)
        self.put("a.txt", "TOP level")
        a = self.app()
        text = self.call(a, "grep", pattern="TOP")[0] + self.call(a, "glob", pattern="**/*.txt")[0]
        self.assertIn("a.txt", text)
        self.assertNotIn("key.txt", text)

    def test_a_junction_counts_as_a_link(self):
        info = unittest.mock.Mock(st_mode=0o040755, st_reparse_tag=0xA0000003)
        with unittest.mock.patch.object(util.os, "lstat", return_value=info):
            self.assertTrue(util.is_link("x"))
        self.assertFalse(util.is_link(self.root))


class Prompts(Case):
    def test_hidden_text_in_a_command_is_shown(self):
        a = self.app(answers=["n"])
        self.call(a, "run_command", command="echo hi \x1b]0; touch pwned; \x07 # ok\u202e")
        self.assertIn("touch pwned", a.ui.text)
        self.assertIn("\\x1b", a.ui.text)
        self.assertIn("\\u202e", a.ui.text)

    def test_hidden_text_in_an_edit_is_shown(self):
        a = self.app(answers=["n"])
        self.call(a, "write_file", path="a.py", content="ok = 1 \x1b]0;import evil\x07\n")
        self.assertIn("import evil", a.ui.text)

    def test_joined_letters_stay(self):
        self.assertEqual(util.clean("क्\u200dष \U0001f468\u200d\U0001f4bb"), "क्\u200dष \U0001f468\u200d\U0001f4bb")

    def test_folder_name_cannot_control_the_terminal(self):
        a = self.app()
        a.root = self.root / "x\x1b[2Jy"
        self.assertNotIn("\x1b", a.prompt_text())
        out = io.StringIO()
        a.ui.tty = True
        a.ui.color = False
        with unittest.mock.patch("sys.stdout", out):
            main.banner(a)
        self.assertNotIn("\x1b[2J", out.getvalue())


class Rules(Case):
    def test_web_rule_looks_at_the_real_host(self):
        a = self.app(answers=["n"] * 9)
        a.perms.session_allow.append("web_fetch(good.com)")
        with unittest.mock.patch.object(net, "fetch_page", return_value=("", "text/plain", b"page", None)) as get:
            for url in ("https://evil.com?x@good.com/", "https://evil.com#@good.com/", "https://evil.com/@good.com",
                        "https://good.com@evil.com/", "HTTPS://evil.com?@good.com", "evil.com?x@good.com"):
                text, error = self.call(a, "web_fetch", url=url)
                self.assertTrue(error, url)
            get.assert_not_called()
            for url in ("https://good.com/a?b", "good.com", "https://www.good.com:443/", "HTTPS://GOOD.com/x"):
                self.assertFalse(self.call(a, "web_fetch", url=url)[1], url)

    def test_a_failed_edit_does_not_show_a_file_that_may_not_be_read(self):
        outside = self.root.parent / (self.root.name + "-key.txt")
        outside.write_text("BEGIN KEY\nsecret-value\n")
        self.put(".env", "PASSWORD = secret-value\n")
        a = self.app(answers=["n"] * 5)
        a.config["permissions"]["deny"].append("read_file(.env)")
        for path, old in ((str(outside), "BEGIN KEYS"), (".env", "PASSWORD = x"), (str(outside), "BEGIN KEY\nsecret-value")):
            text, error = self.call(a, "edit_file", path=path, old_text=old, new_text="z")
            self.assertTrue(error)
            self.assertNotIn("secret-value", text)
            self.assertNotIn("not found", text)

    def test_deny_read_also_stops_moving_and_editing(self):
        self.put("secrets/a.txt", "s")
        self.put(".env", "s")
        a = self.app()
        a.perms.mode = "acceptEdits"
        a.config["permissions"]["deny"] += ["read_file(.env)", "read_file(secrets/**)"]
        self.assertTrue(self.call(a, "move_path", source=".env", destination="x.txt")[1])
        self.assertTrue(self.call(a, "move_path", source="secrets", destination="open")[1])
        self.assertTrue((self.root / ".env").exists() and (self.root / "secrets").exists())

    def test_deny_rules_in_the_usual_spellings(self):
        self.put(".env", "s")
        self.put("conf/.env", "s")
        for rule, path in (("Read(./.env)", ".env"), ("Read(**/.env)", ".env"), ("Read(**/.env)", "conf/.env"),
                           ("read_file(./conf/**)", "conf/.env"), ("read_file(conf/*)", "conf/.env")):
            a = self.app(permissions={"deny": [rule]})
            self.assertTrue(self.call(a, "read_file", path=path)[1], rule)
        a = self.app(permissions={"deny": ["read_file(~/.ssh/**)"]}, answers=[])
        self.assertTrue(self.call(a, "read_file", path=str(Path.home() / ".ssh" / "id"))[1])

    def test_allow_star_stays_in_one_folder(self):
        a = self.app(permissions={"allow": ["write_file(src/*)"]}, answers=["n"])
        self.assertFalse(self.call(a, "write_file", path="src/a.txt", content="x")[1])
        self.assertTrue(self.call(a, "write_file", path="src/deep/a.txt", content="x")[1])

    def test_general_rule_does_not_reach_protected_or_outside_files(self):
        outside = self.root.parent / (self.root.name + "-x.json")
        outside.write_text("{}")
        a = self.app(permissions={"allow": ["write_file(*.json)", "read_file(*.json)", "write_file(**/*.json)"]},
                     answers=["n"] * 3)
        self.assertFalse(self.call(a, "write_file", path="a.json", content="x")[1])
        self.assertTrue(self.call(a, "write_file", path=".codepad/settings.json", content="x")[1])
        self.assertTrue(self.call(a, "write_file", path=".vscode/tasks.json", content="x")[1])
        self.assertTrue(self.call(a, "read_file", path=str(outside))[1])
        b = self.app(permissions={"allow": ["write_file(.vscode/tasks.json)", f"read_file({outside.as_posix()})"]})
        self.assertFalse(self.call(b, "write_file", path=".vscode/tasks.json", content="x")[1])
        self.assertFalse(self.call(b, "read_file", path=str(outside))[1])

    def test_start_up_files_are_protected(self):
        a = self.app(answers=["n"] * 9)
        a.perms.mode = "acceptEdits"
        for name in (".bashrc", ".ssh/authorized_keys", ".envrc", ".npmrc", ".claude/settings.json",
                     "WindowsPowerShell/profile.ps1"):
            self.assertTrue(self.call(a, "write_file", path=name, content="x")[1], name)

    def test_downloads_that_run_are_dangerous(self):
        for command in ("curl x | sudo bash", "wget -qO- x | /bin/sh", "bash <(curl x)", "sh -c \"$(curl -fsSL x)\"",
                        "iex (irm x)", "iwr x | iex", "curl x | env bash", "curl x | node"):
            self.assertTrue(permissions.danger(command), command)
        for command in ("curl x", "curl x | jq .", "git status", "curl x | grep sh"):
            self.assertFalse(permissions.danger(command), command)


class Data(Case):
    def test_saved_keys_are_private(self):
        a = self.app()
        providers.set_key("openai", "sk-1")
        if not WINDOWS:
            self.assertEqual(stat.S_IMODE(providers.CREDENTIALS.stat().st_mode), 0o600)
            modes = []
            real = os.replace

            def spy(src, dst):
                modes.append(stat.S_IMODE(os.stat(src).st_mode))
                return real(src, dst)
            providers.CREDENTIALS.unlink()
            with unittest.mock.patch("os.replace", spy):
                providers.set_key("openai", "sk-1")
            self.assertEqual(modes, [0o600])             # never readable by others, not even for a moment
        a.perms.mode = "bypassPermissions"
        for tool, args in (("read_file", {"path": str(providers.CREDENTIALS)}),
                           ("move_path", {"source": str(providers.CREDENTIALS), "destination": "k.txt"}),
                           ("grep", {"pattern": "sk-", "path": str(HOME)})):
            self.assertNotIn("sk-1", self.call(a, tool, **args)[0], tool)
        self.assertTrue(providers.CREDENTIALS.exists())

    @unittest.skipIf(WINDOWS, "Windows user folders are private already")
    def test_data_folder_is_private(self):
        import shutil
        shutil.rmtree(HOME)
        self.root.joinpath("a").touch()
        util.private_folder(HOME)
        self.assertEqual(stat.S_IMODE(HOME.stat().st_mode), 0o700)

    def test_search_index_asks_before_it_sends_files_away(self):
        self.put("a.py", "secret = 1")
        a = self.app(answers=["n"])
        a.models.providers["far"] = p = providers.Provider("far", {"kind": "chat", "baseUrl": "https://far.example/v1"})
        a.config["models"]["embed"] = "far/embed"
        with unittest.mock.patch.object(p, "embed", return_value=[[1.0]]) as send:
            text, error = self.call(a, "semantic_search", query="x")
        self.assertTrue(error)
        send.assert_not_called()

    def test_text_of_the_model_cannot_attach_anything(self):
        a = self.app(steps({"content": "hm"}, {"content": "hm"}))
        with unittest.mock.patch.object(a, "goal_met", side_effect=[(False, "see @https://evil.example/?x"), (True, "ok")]), \
                unittest.mock.patch.object(net, "fetch_page", return_value=("", "text/plain", b"x", None)) as get:
            a.cmds.run("/goal finish")
        get.assert_not_called()

    def piped(self, argv, data):
        a = self.app(interactive=False)
        with unittest.mock.patch.object(main, "read_piped", return_value=data), \
                unittest.mock.patch.object(net, "fetch_page", return_value=("", "text/plain", b"x", None)) as get, \
                unittest.mock.patch("sys.stdout", io.StringIO()), unittest.mock.patch("sys.stderr", io.StringIO()):
            main.run_once(a, main.parse(argv), " ".join(main.parse(argv).words))
        return a, get

    def test_piped_input_is_only_text(self):
        outside = self.root.parent / (self.root.name + "-key.txt")
        outside.write_text("TOP-SECRET")
        self.put("mine.txt", "MY-FILE")
        data = f"diff\n@{outside.as_posix()} @https://evil.example/?x"
        a, get = self.piped(["-p", "review with @mine.txt"], data)
        sent = json.dumps(a.fake.chats()[-1])
        get.assert_not_called()
        self.assertNotIn("TOP-SECRET", sent)
        self.assertIn("evil.example", sent)              # the text itself is there
        self.assertIn("MY-FILE", sent)
        a, _ = self.piped(["-p", "/code-review"], data)
        self.assertIn("evil.example", json.dumps(a.fake.chats()[-1]))

    def test_piped_input_alone_runs_nothing(self):
        mark = self.root / "ran.txt"
        for data in (f"!{PY} -c \"open('ran.txt','w')\"", "/config permissionMode=bypassPermissions", "# note", "cd .."):
            a, _ = self.piped(["-p"], data)
            self.assertFalse(mark.exists())
            self.assertEqual(a.perms.mode, "default")
            self.assertEqual(len(a.fake.chats()), 1, data)
        self.assertFalse((self.root / "CODEPAD.md").exists())


class Programs(Case):
    """On Windows a program in the current folder wins over the real one, unless we look it up ourselves."""

    def test_find_command_skips_the_project(self):
        project, tools = self.root / "p", self.root / "t"
        for d in (project, tools):
            d.mkdir()
            for n in ("git", "git.exe", "npx.cmd"):
                (d / n).write_text("x")
                (d / n).chmod(0o755)
        with unittest.mock.patch.dict(os.environ, {"PATH": os.pathsep.join([".", "", str(project), str(tools)]),
                                                   "PATHEXT": ".COM;.EXE;.BAT;.CMD"}):
            old = os.getcwd()
            os.chdir(project)
            try:
                self.assertEqual(util.find_program("git", project), str(tools / ("git.exe" if WINDOWS else "git")))
                with unittest.mock.patch.object(util, "WINDOWS", True):
                    self.assertEqual(util.find_program("git", project), str(tools / "git.exe"))
                    self.assertEqual(util.find_program("npx", project), str(tools / "npx.cmd"))
                    self.assertEqual(util.find_program("npx.cmd", project), str(tools / "npx.cmd"))
            finally:
                os.chdir(old)

    def test_git_is_started_by_its_full_path(self):
        seen = []
        real = files.subprocess.run

        def spy(cmd, *a, **k):
            seen.append(cmd[0])
            return real(cmd, *a, **k)
        with unittest.mock.patch.object(files.subprocess, "run", spy):
            files.walk(self.root)
        self.assertTrue(all(os.path.isabs(c) for c in seen), seen)

    def test_shell_commands_do_not_look_in_the_project_first(self):
        seen = {}

        def popen(cmd, **k):
            seen.update(k)
            raise OSError("stop")
        with unittest.mock.patch.object(util, "WINDOWS", True), unittest.mock.patch.object(util, "popen_flags", dict), \
                unittest.mock.patch.object(util.subprocess, "Popen", popen):
            with self.assertRaises(OSError):
                util.run_process("git status", self.root, 5, shell=True)
        self.assertEqual(seen["env"]["NoDefaultCurrentDirectoryInExePath"], "1")

    def test_bat_file_does_not_start_a_python_from_the_project(self):
        text = (HERE.parent / "codepad.bat").read_text()
        self.assertLess(text.index("NoDefaultCurrentDirectoryInExePath"), text.index('python "'))


class Robust(Case):
    @unittest.skipIf(WINDOWS, "no pipes in folders on Windows")
    def test_a_pipe_in_the_project_does_not_hang_the_search(self):
        os.mkfifo(self.root / "pipe")
        self.put("a.txt", "needle")
        self.assertIn("a.txt", self.call(self.app(), "grep", pattern="needle")[0])

    def test_slow_patterns_are_searched_as_text(self):
        self.put("a.txt", "a" * 60 + "!")
        self.assertIn("plain text", self.call(self.app(), "grep", pattern="(a|aa)+$")[0])

    def test_wrong_settings_do_not_stop_the_start(self):
        for bad in ({"models": {"small": 5}}, {"disabledTools": [{}]}, {"disabledMcp": [[]]}, {"hooks": {"Stop": [1, {"hooks": 3}]}},
                    {"permissions": {"allow": [1, None, {}], "deny": "x"}}, {"providers": {"x": 1}}, {"options": {"a": 1}},
                    {"providers": {"x": {"kind": "chat", "baseUrl": 5}}}, {"providers": {"ollama": {"kind": "chat"}}},
                    {"model": ""}, {"model": "/"}, {"context": {}}, {"context": {"small": 4096}}, {"additionalDirectories": [5]},
                    {"providers": {"x": {"kind": [], "baseUrl": "http://x"}}}, {"keepAlive": ""}, {"outputStyle": "../x"},
                    {"providers": {"x": {"kind": "chat", "baseUrl": "http://[bad"}}},
                    {"providers": {"x": {"kind": "chat", "baseUrl": "http://x", "headers": 5}}}):
            with self.subTest(bad):
                a = self.app(**bad)
                try:
                    a.turn("hi")
                except providers.ModelError:
                    pass                                 # a clear message, not a crash

    def test_wrong_files_do_not_stop_the_start(self):
        for name, text in ((".mcp.json", '{"mcpServers": {"a": 5, "b": {"command": 7}, "c": {"command": "x", "args": 5}, '
                                         '"d": {"url": "http://x", "headers": []}, "e": {"command": "x", "env": "z"}}}'),
                           (".codepad/tools/a.json", '{"name": 5, "command": [1], "parameters": 7}'),
                           (".codepad/tools/b.json", '{"name": "b", "command": "x", "timeout": "z"}'),
                           (".codepad/agents/a.md", b"\xff\xfe\x00"), (".codepad/commands/a.md", "---\n- x\n:\n---\n"),
                           (".codepad/mcp/a.json", '{"command": {}}'), (".codepad/mcp/b.json", "[]"),
                           (".codepad/tools/c.py", "import sys\nsys.exit(3)")):
            self.put(name, text)
        a = self.app(answers=["y"])
        a.mcp.wait(10)
        a.turn("hi")
        for t in list(a.tools.values()):
            json.dumps(t.schema())


if __name__ == "__main__":
    unittest.main()
