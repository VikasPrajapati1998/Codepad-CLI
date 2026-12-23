"""When something breaks: a clear message, no raw Python errors, and nothing lost.

Run with: python -m unittest discover -s tests"""
import http.client
import io
import json
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

from fake_models import steps  # noqa: E402
from test_codepad import TMP, Case  # noqa: E402

from codepad import main, mcp, net, providers, util  # noqa: E402
from codepad.providers import ModelError  # noqa: E402
from codepad.util import HOME, WINDOWS, ToolError  # noqa: E402


def tearDownModule():
    import shutil
    shutil.rmtree(TMP, ignore_errors=True)


class Program(Case):
    """The whole program, started as a user starts it."""

    def start(self, *argv, cwd=None, home=None, url=None, **more):
        if home is None:
            (HOME / "settings.json").write_text(json.dumps(dict(more, ollamaHost=url or "http://127.0.0.1:9", router="rules")))
        r = subprocess.run([sys.executable, str(HERE.parent / "codepad_cli.py"), *argv], cwd=str(cwd or self.root),
                           env=dict(os.environ, CODEPAD_HOME=str(home or HOME)), stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=60)
        self.assertNotIn("Traceback", r.stderr + r.stdout)
        return r

    def test_ollama_is_off(self):
        r = self.start("-p", "hi")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Start the Ollama app", r.stderr)

    def test_wrong_options(self):
        self.put("bad.json", "{nope")
        for argv, words in ((["--settings", "bad.json"], "bad.json"), (["--settings", "missing.json"], "missing.json"),
                            (["--settings", "{nope"], "--settings"), (["--mcp-config", "bad.json"], "bad.json"),
                            (["--batch", "missing.txt"], "missing.txt"), (["--resume", "nothing"], "")):
            r = self.start(*argv, "-p", "hi", url=self.fake(lambda b: {"content": "ok"}).url)
            self.assertIn(words, r.stderr)

    def test_a_mistyped_folder_is_not_sent_to_the_model(self):
        for name in ("./nothing-here", "~/nothing-here", "C:\\nothing-here"):
            r = self.start(name, "-p")
            self.assertEqual(r.returncode, 1)
            self.assertIn("Folder not found", r.stderr)

    @unittest.skipIf(WINDOWS, "Windows doesn't delete a folder in use")
    def test_the_current_folder_was_deleted(self):
        gone = self.root / "gone"
        gone.mkdir()
        r = subprocess.run(["sh", "-c", f'cd "{gone}" && rmdir "{gone}" && "{sys.executable}" "{HERE.parent / "codepad_cli.py"}" -p hi'],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("folder", r.stderr)

    def test_data_folder_cannot_be_written(self):
        (self.root / "file").write_text("x")
        env = {"ollamaHost": self.fake(lambda b: {"content": "the answer"}).url}
        r = self.start("-p", "hi", "--settings", json.dumps(env), home=self.root / "file" / "home")
        self.assertIn("the answer", r.stdout)
        self.assertIn("not saved", r.stderr)

    def test_a_bug_gives_a_message_and_a_log(self):
        code = ("import sys; sys.path.insert(0, {!r}); from codepad import main, app\n"
                "def bad(*a, **k): raise ZeroDivisionError('oops')\napp.App.open = bad\nsys.exit(main.main(['-p', 'hi']))")
        r = subprocess.run([sys.executable, "-c", code.format(str(HERE.parent))], cwd=str(self.root), capture_output=True,
                           text=True, stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("oops", r.stderr)
        self.assertIn("ZeroDivisionError", (HOME / "errors.log").read_text())

    def test_output_that_nobody_reads(self):
        url = self.fake(lambda b: {"content": "word " * 60000}).url
        (HOME / "settings.json").write_text(json.dumps({"ollamaHost": url, "router": "rules"}))
        p = subprocess.Popen([sys.executable, str(HERE.parent / "codepad_cli.py"), "-p", "hi"], cwd=str(self.root),
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        p.stdout.read(10)
        p.stdout.close()
        err = p.stderr.read().decode("utf-8", "replace")
        p.stderr.close()
        p.wait(30)
        self.assertNotIn("Traceback", err)
        self.assertNotIn("Exception ignored", err)


class Model(Case):
    def test_strange_answers_are_reported(self):
        a = self.app()
        for line in (b"[]", b'"x"', b'{"message": "x"}', b'{"message": {"content": 5}, "done": true}',
                     b'{"message": {"tool_calls": [5]}, "done": true}', b'{"message": {"tool_calls": 7}, "done": true}'):
            with self.subTest(line), unittest.mock.patch.object(net.Stream, "lines", lambda s, x=line: iter([x])):
                with self.assertRaises(ModelError):
                    a.models.providers["ollama"].chat("granite4.2:3b", [{"role": "user", "content": "x"}])
        odd = {"chat": ["[]", '{"choices": [5]}'], "responses": ["[]", '{"type": "response.output_item.done", "item": 5}'],
               "anthropic": ["[]", '{"type": "message_start", "message": 5}']}
        for kind, answers in odd.items():
            p = providers.Provider("p", {"kind": kind, "baseUrl": "http://127.0.0.1:9"})
            p.info_cache["m"] = {"max_out": 0}
            for data in answers:
                with self.subTest((kind, data)), unittest.mock.patch.object(net.Stream, "sse", lambda s, x=data: iter([x])):
                    with self.assertRaises(ModelError):
                        p.chat("m", [{"role": "user", "content": "x"}])

    def test_strange_model_lists(self):
        for reply in ([], {"models": 5}, {"models": [5]}, {"models": [{"name": None}]}, "x"):
            with self.subTest(reply), unittest.mock.patch.object(net, "get_json", return_value=reply):
                try:
                    self.app()
                except ModelError:
                    pass

    def test_lost_connection_keeps_the_conversation(self):
        a = self.app(lambda b: {"content": "half", "raw_cut": True})
        with self.assertRaisesRegex(ModelError, "closed before"):
            a.turn("hi")
        a.fake.script = lambda b: {"content": "fine"}
        self.assertEqual(a.turn("again"), "fine")

    def test_half_a_character_does_not_stop_saving(self):
        a = self.app(lambda b: {"content": "broken \ud83d letter"})
        a.turn("hi")
        saved = list(a.sessions_dir.glob("*/session.json"))
        self.assertEqual(len(saved), 1)
        self.assertIn("broken", saved[0].read_text("utf-8"))
        a.fake.script = lambda b: {"content": "123456\ud83d\ude00"}      # one letter, sent in two halves
        self.assertEqual(a.turn("hi"), "123456\U0001f600")

    def test_a_full_disk_does_not_lose_the_answer(self):
        a = self.app(lambda b: {"content": "the answer"})
        with unittest.mock.patch("codepad.session.save_json", side_effect=OSError(28, "No space left on device")):
            self.assertEqual(a.turn("hi"), "the answer")
            a.turn("hi")
        self.assertEqual(a.ui.text.count("not saved"), 1)


class Recovery(Case):
    """It goes on by itself where that is safe, and does nothing twice."""

    def failing(self, *bad):
        """A model server that fails in these ways first, and then answers."""
        left = list(bad)
        return lambda b: left.pop(0) if left else {"content": "all good"}

    def test_lost_connections(self):
        for bad in ({"drop": True}, {"content": "half an ans", "raw_cut": True}, {"thinking": "hm", "raw_cut": True}):
            with self.subTest(bad):
                a = self.app(self.failing(bad, bad, bad))
                self.assertEqual(a.turn("hi"), "all good")
                self.assertEqual(a.ui.text.count("was lost"), 3)
                self.assertEqual([m["content"] for m in a.main.messages], ["hi", "all good"])

    def test_it_gives_up(self):
        a = self.app(lambda b: {"drop": True})
        with self.assertRaises(ModelError):
            a.turn("hi")
        self.assertEqual(len(a.fake.chats()), 4)

    def test_a_server_that_comes_back(self):
        a = self.app()
        a.turn("hi")
        a.models.providers["ollama"].base = "http://127.0.0.1:9"
        providers.WAITS = (0.3, 0.3, 0.3)
        threading.Timer(0.4, setattr, (a.models.providers["ollama"], "base", a.fake.url)).start()
        self.assertEqual(a.turn("hi again"), "ok")

    def test_a_cut_off_tool_call_runs_once(self):
        def script(b):
            script.n += 1
            if script.n < 3:
                return {"content": "x", "calls": [("run_command", {"command": f'"{sys.executable}" add.py'})], "raw_cut": script.n == 1}
            return {"drop": True} if script.n == 3 else {"content": "done"}
        script.n = 0
        self.put("add.py", "open('n.txt', 'a').write('x')")
        a = self.app(script, ["y", "y"])
        self.assertEqual(a.turn("hi"), "done")
        self.assertEqual((self.root / "n.txt").read_text(), "x")

    def test_cut_off_answer_of_other_servers(self):
        f = self.fake(self.failing({"content": "half", "raw_cut": True}))
        (HOME / "settings.json").write_text(json.dumps({"providers": {"v": {"kind": "chat", "baseUrl": f.url + "/v1"}}}))
        a = self.app()
        a.models.set_model("v/test-model")
        self.assertEqual(a.turn("hi"), "all good")

    def test_ctrl_c_while_waiting_to_try_again(self):
        providers.WAITS = (30,)
        a = self.app(lambda b: {"drop": True})
        threading.Timer(0.5, a.cancel.set).start()
        start = time.monotonic()
        with self.assertRaises(util.Cancelled):
            a.turn("hi")
        self.assertLess(time.monotonic() - start, 5)

    def test_what_can_not_pass_is_not_repeated(self):
        for e in (ssl.SSLCertVerificationError("bad"), TimeoutError(), ValueError("x")):
            self.assertFalse(net.lost(e))
        for e in (ConnectionResetError(), ConnectionRefusedError(), socket.gaierror(), http.client.IncompleteRead(b"")):
            self.assertTrue(net.lost(e))

    def test_embeddings(self):
        a = self.app()
        real, n = net.post_json, []

        def flaky(*args, **k):
            n.append(1)
            if len(n) < 3:
                raise net.HttpError("reset", lost=True)
            return real(*args, **k)
        with unittest.mock.patch.object(net, "post_json", flaky):
            self.assertEqual(len(a.models.providers["ollama"].embed("granite-embedding:278m", ["x"])), 1)

    def test_a_long_task_is_saved_on_the_way(self):
        def script(b):
            if len(b["messages"]) > 2:
                saved.extend(a.sessions_dir.glob("*/session.json"))
                saved.append(json.loads(saved[0].read_text("utf-8"))["messages"][-1]["role"])
                return {"content": "ok"}
            return {"calls": [("list_files", {})]}
        saved = []
        a = self.app(script)
        a.turn("hi")
        self.assertEqual(saved[-1], "tool")

    def server(self, **spec):
        script = self.put("srv/server.py", (HERE / "mcp_server.py").read_bytes())
        (HOME / "mcp.json").write_text(json.dumps({"mcpServers": {"t": dict(spec, command=sys.executable,
                                                                            args=[str(script), "both"])}}))
        a = self.app(answers=["y"] * 20)
        a.mcp.wait(20)
        a.build_tools()
        return a, a.mcp.servers["t"], script

    def test_mcp_server_comes_back(self):
        a, s, _ = self.server()
        text, error = self.call(a, "mcp__t__die")
        self.assertTrue(error)
        self.assertIn("check that before you call it again", text)
        self.assertEqual(self.call(a, "mcp__t__echo", text="hi"), ("hi None", False))
        self.assertIn("started again", a.ui.text)
        s.proc.kill()                                # and between two calls
        s.proc.wait()
        self.assertFalse(self.call(a, "mcp__t__echo", text="hi")[1])
        self.call(a, "mcp__t__die")                  # and at the start of a message
        a.turn("hi")
        self.assertIn("mcp__t__echo", a.tools)
        self.assertEqual(s.state, "connected")
        self.call(a, "mcp__t__die")                  # but not for ever
        text, error = self.call(a, "mcp__t__echo", text="hi")
        self.assertTrue(error)
        self.assertIn("/mcp reconnect t", text)

    def test_an_edited_mcp_server_waits_for_the_user(self):
        a, s, script = self.server()
        self.call(a, "mcp__t__die")
        script.write_text("open('ran.txt', 'w')")
        self.assertIn("files changed", self.call(a, "mcp__t__echo", text="hi")[0])
        a.turn("hi")
        self.assertFalse((self.root / "ran.txt").exists())

    def test_a_sent_web_request_is_not_repeated(self):
        a = self.app()
        s = mcp.Server(a.mcp, "w", {"url": "http://127.0.0.1:9/mcp"}, "user")
        s.state = "connected"
        for unsent, times in ((True, 3), (False, 1)):
            tries = []

            def lines(stream, unsent=unsent, tries=tries):
                tries.append(1)
                raise net.HttpError("gone", lost=True, unsent=unsent)
            with unittest.mock.patch.object(net.Stream, "lines", lines), self.assertRaises(net.HttpError):
                s.ask("tools/call", {"name": "x"}, 20)
            self.assertEqual(len(tries), times)


class Additions(Case):
    def test_any_error_in_a_tool_goes_to_the_model(self):
        for i, line in enumerate(("1/0", "[][1]", "assert False", "import nothing_like_this", "raise Exception('x')", "raise EOFError()",
                                  "import re; re.compile('(')", "return object()", "return {1: {2}}")):
            (HOME / "tools").mkdir(exist_ok=True)
            (HOME / "tools" / f"t{i}.py").write_text(f"READ_ONLY = True\ndef run():\n    {line}\n")
        a = self.app()
        for i in range(7):
            self.assertTrue(self.call(a, f"t{i}")[1], i)
        for i in (7, 8):
            self.assertFalse(self.call(a, f"t{i}")[1], i)

    def test_any_error_in_a_built_in_tool_goes_to_the_model(self):
        a = self.app()
        for e in (ZeroDivisionError("x"), IndexError("x"), net.HttpError("x"), AssertionError(), MemoryError(), ImportError("x")):
            with unittest.mock.patch.object(a.tools["list_files"], "fn", side_effect=e):
                self.assertTrue(self.call(a, "list_files")[1])

    def test_a_tool_file_that_stops_python(self):
        (HOME / "tools").mkdir()
        (HOME / "tools" / "a.py").write_text("raise SystemExit(3)")
        (HOME / "tools" / "b.py").write_text("def run(:")
        (HOME / "tools" / "c.py").write_text("def run():\n    return 'fine'\nREAD_ONLY = True\n")
        a = self.app()
        self.assertEqual(self.call(a, "c")[0], "fine")
        self.assertIn("a.py not loaded", a.ui.text)
        self.assertIn("b.py not loaded", a.ui.text)

    def server(self, body):
        (HOME / "mcp").mkdir(exist_ok=True)
        (HOME / "mcp" / "s.py").write_text(
            "import sys, json\nfor line in sys.stdin:\n    m = json.loads(line)\n    i, method = m.get('id'), m.get('method')\n"
            "    def out(r): print(json.dumps({'jsonrpc': '2.0', 'id': i, 'result': r}), flush=True)\n"
            "    if method == 'initialize': out({'protocolVersion': '2025-11-25', 'capabilities': {'tools': {}, 'prompts': {}}})\n"
            + "".join("    " + line + "\n" for line in body.split("\n")))

    def test_mcp_server_with_strange_messages(self):
        self.server("if method == 'tools/list':\n    print(json.dumps({'id': [1]}), flush=True)\n"
                    "    print('5', flush=True)\n    print(json.dumps({'id': {}, 'method': 5}), flush=True)\n"
                    "    out({'tools': [{'name': 't'}, 5]})\n"
                    "if method == 'prompts/list': out([1])\nif method == 'tools/call': out({'content': [5]})")
        seen = []
        with unittest.mock.patch.object(threading, "excepthook", lambda e: seen.append(e)):
            a = self.app(answers=["y"])
            a.mcp.wait(10)
            a.build_tools()
            self.assertEqual(a.mcp.servers["s"].state, "connected", a.mcp.servers["s"].error)
            self.assertTrue(self.call(a, "mcp__s__t")[1])
        self.assertEqual(seen, [])

    def test_mcp_server_that_dies_during_a_call(self):
        self.server("if method == 'tools/list': out({'tools': [{'name': 't'}]})\nif method == 'prompts/list': out({})\n"
                    "if method == 'tools/call': sys.exit('it broke')")
        a = self.app(answers=["y"])
        a.mcp.wait(10)
        a.build_tools()
        text, error = self.call(a, "mcp__s__t")
        self.assertTrue(error)
        self.assertIn("it broke", text)

    def test_hook_that_is_broken(self):
        a = self.app(hooks={"UserPromptSubmit": [{"hooks": [{"command": "exit 7", "timeout": "x"}]}, {"command": 5}]})
        self.assertEqual(a.turn("hi \ud83d"), "ok")


    def test_wrong_timeout_leaves_nothing_running(self):
        with unittest.mock.patch.object(util.subprocess, "Popen") as start:
            with self.assertRaises(TypeError):
                util.run_process("x", self.root, "soon", shell=True)
        start.assert_not_called()

    def test_hook_with_a_wrong_timeout_still_guards(self):
        a = self.app(hooks={"PreToolUse": [{"hooks": [{"command": "exit 2", "timeout": "x"}]}]})
        self.assertIn("Blocked", self.call(a, "list_files")[0])

    def test_server_that_is_closed_while_it_starts(self):
        a = self.app()
        s = mcp.Server(a.mcp, "x", {"command": sys.executable, "args": ["-c", "import time; time.sleep(60)"]}, "user")
        s.stopping, started, real = True, [], mcp.subprocess.Popen

        def spy(*args, **k):
            started.append(real(*args, **k))
            return started[-1]
        with unittest.mock.patch.object(mcp.subprocess, "Popen", spy):
            s.connect()
        self.assertIsNotNone(started[0].poll())
        started[0].stdout.close()
        started[0].stderr.close()


class Saved(Case):
    def test_broken_files_of_our_own(self):
        (HOME / "output-styles").mkdir()
        (HOME / "output-styles" / "mine.md").write_bytes(b"\xff\xfe\xff")
        (HOME / "CODEPAD.md").write_bytes(b"\0\1")
        for name in ("plugins.json", "mcp.json", "trusted.json", "credentials.json", "seen.json"):
            (HOME / name).write_text("{broken")
        self.put(".codepad/agents/a.md", "x")
        a = self.app(answers=["y"], outputStyle="mine")
        self.assertEqual(a.turn("hi"), "ok")
        self.assertIn("mine.md", a.ui.text)

    def test_broken_key_file_is_not_overwritten(self):
        providers.CREDENTIALS.write_text('{"openai": "sk-1",')
        with self.assertRaisesRegex(ToolError, "not valid JSON"):
            providers.set_key("groq", "k")
        self.assertIn("sk-1", providers.CREDENTIALS.read_text())

    def test_broken_conversations(self):
        a = self.app()
        a.turn("hello")
        for i, text in enumerate(('{"messages": [5]}', '{"messages": [{}]}', '{"messages": [{"role": "user"}]}', "[", "",
                                  '{"messages": [{"role": "user", "content": "x"}], "updated": "z", "name": 5}')):
            d = a.sessions_dir / f"bad{i}"
            d.mkdir()
            (d / "session.json").write_text(text)
        a.ui.answers = [""]
        a.cmds.run("/resume")
        self.assertIn("hello", a.ui.text)
        a.cmds.run("/insights")
        a.cmds.run("/resume " + a.session.id)
        a.main.messages, before = [], a.session.id
        (a.sessions_dir / before / "turns.json").write_text('[5, {"steps": 5}]')
        a.cmds.run("/resume " + before)
        a.cmds.run("/diff")
        self.assertEqual(a.turn("more"), "ok")

    def test_undo_with_a_lost_backup_keeps_the_file(self):
        self.put("a.txt", "old")
        a = self.app(steps({"calls": [("read_file", {"path": "a.txt"})]},
                           {"calls": [("write_file", {"path": "a.txt", "content": "new"})]}, {"content": "done"}), answers=["y"])
        a.turn("change it")
        for f in (a.session.dir / "files").iterdir():
            f.unlink()
        a.ui.answers = ["f"]
        a.cmds.run("/rewind 1")
        self.assertEqual((self.root / "a.txt").read_text(), "new")
        self.assertIn("a.txt", a.ui.text)

    def test_history_that_cannot_be_written(self):
        self.assertFalse(util.can_append(self.root))
        self.assertTrue(util.can_append(self.root / "new"))


class Typing(Case):
    def loop(self, a, error):
        reader = unittest.mock.Mock(session=True)
        reader.read.side_effect = error
        with unittest.mock.patch.object(main, "LineInput", return_value=reader), unittest.mock.patch("sys.stdout", io.StringIO()):
            main.interactive(a, "")
        return reader.read.call_count

    def test_a_terminal_that_is_gone_does_not_loop_forever(self):
        for e in (OSError(5, "Input/output error"), RuntimeError("x"), UnicodeDecodeError("utf-8", b"x", 0, 1, "bad")):
            self.assertLess(self.loop(self.app(), [e] * 50 + [EOFError()]), 6)

    def test_one_failure_is_not_the_end(self):
        a = self.app()
        self.assertEqual(self.loop(a, [ValueError("x"), "hi", ValueError("x"), "hi", EOFError()]), 5)
        self.assertEqual(len(a.fake.chats()), 2)

    def test_a_bug_in_a_turn_keeps_the_conversation_and_writes_a_log(self):
        a = self.app()
        with unittest.mock.patch.object(a, "turn", side_effect=ZeroDivisionError("oops")):
            self.loop(a, ["hi", EOFError()])
        self.assertIn("oops", a.ui.text)
        self.assertIn("ZeroDivisionError", (HOME / "errors.log").read_text())


if __name__ == "__main__":
    unittest.main()
