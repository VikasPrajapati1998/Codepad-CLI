"""MCP client: local servers (stdio) and remote ones (Streamable HTTP). Speaks the 2025 and 2026 protocols."""
import contextlib
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import __version__, net, providers
from .extensions import Tool
from .util import HOME, Cancelled, ToolError, find_program, kill_tree, load_json, node_program, popen_flags, update_json

RESTARTS, PERIOD = 3, 600      # a server that stops by itself is started again this often in this many seconds
LEGACY, MODERN = "2025-11-25", "2026-07-28"
CLIENT = {"name": "Codepad-CLI", "version": __version__}


class McpError(Exception):
    def __init__(self, message, code=0, data=None):
        super().__init__(message)
        self.code, self.data = code, data


def expand(value, missing):
    """Fill in ${NAME} and ${NAME:-default} from the environment."""
    def sub(m):
        if m.group(1) in os.environ:
            return os.environ[m.group(1)]
        if m.group(2) is None:
            missing.append(m.group(1))
        return m.group(2) or ""
    return re.sub(r"\$\{(\w+)(?::-([^}]*))?\}", sub, str(value))


def valid_spec(spec):
    if not isinstance(spec, dict) or not isinstance(spec.get("command") or spec.get("url"), str):
        return False
    return isinstance(spec.get("args") or [], list) and all(isinstance(spec.get(k) or {}, dict) for k in ("env", "headers"))


class Server:
    def __init__(self, manager, name, spec, source):
        self.manager, self.name, self.spec, self.source = manager, name, spec, source
        self.state, self.error = "connecting", ""
        self.tools, self.prompts, self.resources = [], [], []
        self.modern, self.session, self.version = False, None, LEGACY
        self.proc, self.pending, self.next_id = None, {}, 0
        self.lock, self.write_lock, self.revive_lock = threading.Lock(), threading.Lock(), threading.Lock()
        self.log, self.stopping = [], False
        self.was_up, self.starts, self.mark = False, [], None
        self.instructions = ""
        missing = []
        self.url = expand(spec.get("url", ""), missing)
        self.headers = {str(k): expand(v, missing) for k, v in (spec.get("headers") or {}).items()}
        self.command = [expand(spec.get("command", ""), missing)] + [expand(a, missing) for a in spec.get("args") or []]
        self.env = {str(k): expand(v, missing) for k, v in (spec.get("env") or {}).items()}
        self.missing = missing

    # -- connection ---------------------------------------------------------
    def connect(self):
        try:
            if self.missing:
                raise McpError("these environment variables are not set: " + ", ".join(sorted(set(self.missing))))
            if self.spec.get("type") == "sse":
                raise McpError("the old SSE transport is not supported; use the server's Streamable HTTP address "
                               "with \"type\": \"http\"")
            if not self.url:
                self._start()
            limit = float(self.spec.get("startupTimeout", 60))
            caps = self._handshake(limit)
            if "tools" in caps:
                self.tools = self._list("tools", limit)
            for kind in ("prompts", "resources"):
                if kind in caps:
                    try:
                        setattr(self, kind, self._list(kind, 20))
                    except (McpError, net.HttpError, TypeError, AttributeError) as e:
                        self.log.append(f"(no {kind}: {e})")
            if self.stopping:
                return
            self.was_up, self.error, self.state = True, "", "connected"
        except Cancelled:
            self.state = "stopped"
        except (McpError, net.HttpError, OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            body = getattr(e, "body", "")
            self.error = f"{e}{': ' + body[:200] if body else ''}"
            if getattr(e, "status", 0) in (401, 403):
                self.error += " (add an Authorization header; browser sign-in is not supported)"
            self._stop_process()
            self.state = "failed"

    # -- starting again -----------------------------------------------------
    def down(self):
        """It worked before and then stopped by itself."""
        proc = self.proc
        return self.was_up and not self.stopping and (
            self.state == "failed" or (self.state == "connected" and proc is not None and proc.poll() is not None))

    def _programs(self):
        """The program files in its command, to notice that one was edited."""
        out = []
        for word in self.command:
            if not word.lower().endswith((".py", ".js", ".mjs", ".cjs", ".ts", ".sh", ".bat", ".cmd", ".ps1", ".exe")):
                continue                             # a database or a folder changes all the time
            try:
                info = Path(self.spec.get("cwd") or self.manager.app.root, word).stat()
                out.append((word, info.st_mtime_ns, info.st_size))
            except (OSError, ValueError):
                pass
        return out

    def _blocked(self):
        """Why it should not be started again without the user, or None."""
        again = f"Start it with /mcp reconnect {self.name}"
        if len([t for t in self.starts if time.monotonic() - t < PERIOD]) >= RESTARTS:
            return f"It keeps stopping, so it is not started again by itself. {again}"
        if self.mark != self._programs() or (self.source == "project" and not self.manager.app.config.current()):
            return f"Its files changed since it was started. {again}"
        return None

    def revive(self):
        """Start a stopped server again, on its own thread. Returns the reason if that isn't done."""
        with self.revive_lock:
            if not self.down():
                return None
            why = self._blocked()
            if why:
                return why
            self.starts.append(time.monotonic())
            self.state = "connecting"
        threading.Thread(target=self._revive, daemon=True).start()
        return None

    def _revive(self):
        self._stop_process()
        self._drop(self._why_stopped())
        self.modern, self.session, self.version = False, None, LEGACY
        self.connect()
        self.manager.changed = True
        if self.state == "connected":
            self.manager.app.ui.info(f"MCP server {self.name} had stopped and was started again.")

    def ask(self, method, params, timeout, cancel=None):
        """A request for a tool, prompt or resource. A stopped server is started first, but a request that was
        already sent is never sent again: the server may have done the work."""
        why = self.revive()
        if why:
            raise McpError(f"{self.error or self._why_stopped()}. {why}")
        while self.state == "connecting" and not self.stopping:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            time.sleep(0.05)
        if self.state != "connected":
            raise McpError(self.error or "the server is not running")
        try:
            return self.request(method, params, timeout, cancel)
        except McpError as e:
            if e.code == 0 and self.down():
                raise McpError(f"{e}. This happened during the call, so its work may be done, half done or not done: "
                               "check that before you call it again")
            raise

    def _handshake(self, limit):
        """Most servers still use `initialize`. One that only knows the 2026 protocol refuses it."""
        try:
            r = self.request("initialize", {"protocolVersion": LEGACY, "capabilities": {"roots": {}},
                                            "clientInfo": CLIENT}, limit)
            self.version = r.get("protocolVersion") or LEGACY
            self.instructions = str(r.get("instructions") or "")
            self.notify("notifications/initialized")
            return r.get("capabilities") or {}
        except McpError as e:
            if e.code == 0:                  # the program stopped or didn't answer
                raise
            first = e
        except net.HttpError as e:
            if e.status not in (400, 404, 405, 422):
                raise
            first = e
        self.modern, self.session, self.version = True, None, MODERN
        try:
            r = self.request("server/discover", {}, limit)
        except McpError as e:
            if e.code == -32022:
                raise McpError(f"no common protocol version (server supports {(e.data or {}).get('supported')})")
            raise McpError(f"{first}; {e}")
        self.instructions = str(r.get("instructions") or "")
        return r.get("capabilities") or {}

    def _start(self):
        root = self.manager.app.root
        exe = find_program(self.command[0], root, self.env.get("PATH")) or find_program(self.command[0], root)
        if not exe:
            raise McpError(f"program not found: {self.command[0]}")
        cwd = self.spec.get("cwd") or str(self.manager.app.root)
        self.mark = self._programs()
        self.proc = subprocess.Popen([exe] + self.command[1:], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, env=dict(os.environ, **self.env), cwd=cwd,
                                     **popen_flags())
        if self.stopping:                            # closed while it was starting
            self.close()
            raise Cancelled()
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()
        threading.Thread(target=self._read_log, args=(self.proc,), daemon=True).start()

    def _read_log(self, proc):
        with proc.stderr:                            # the thread that reads a pipe also closes it
            for line in proc.stderr:
                self.log = (self.log + [line.decode("utf-8", "replace").rstrip()])[-100:]

    def _read(self, proc):
        with proc.stdout:
            for line in proc.stdout:
                try:
                    messages = json.loads(line)
                except ValueError:
                    self.log = (self.log + ["(not JSON) " + line.decode("utf-8", "replace").strip()[:300]])[-100:]
                    continue
                for m in messages if isinstance(messages, list) else [messages]:
                    try:
                        self._incoming(m)
                    except Exception as e:           # one odd message must not end the connection
                        self.log = (self.log + [f"(not understood: {type(e).__name__}: {e}) {str(m)[:300]}"])[-100:]
        time.sleep(0.05)
        if self.proc is not proc:                    # it was closed, or a new one runs already
            return
        error = self._why_stopped()
        self._drop(error)
        if self.state == "connected" and not self.stopping:
            self.state, self.error = "failed", error

    def _drop(self, error):
        """Nobody waits for an answer that can't come any more."""
        with self.lock:
            waiting, self.pending = self.pending, {}
        for q in waiting.values():
            q.put({"error": {"code": 0, "message": error}})

    def _why_stopped(self):
        """With the last lines that the server wrote."""
        said = [line[:200] for line in self.log if line.strip() and not line.startswith(("npm warn", "npm notice"))]
        return "the server stopped" + (": " + " | ".join(said[-3:]) if said else "")

    def _incoming(self, m):
        if "method" in m and "id" in m:              # the server asks us something
            if m["method"] == "ping":
                answer = {"result": {}}
            elif m["method"] == "roots/list":
                root = self.manager.app.root
                answer = {"result": {"roots": [{"uri": root.as_uri(), "name": root.name}]}}
            else:
                answer = {"error": {"code": -32601, "message": f"Codepad-CLI does not support {m['method']}"}}
            try:
                self._send(dict({"jsonrpc": "2.0", "id": m["id"]}, **answer))
            except (OSError, McpError, net.HttpError):
                pass
        elif m.get("method") == "notifications/tools/list_changed":
            threading.Thread(target=self._refresh, daemon=True).start()
        elif "id" in m:
            with self.lock:
                q = self.pending.pop(m["id"], None)
            if q:
                q.put(m)

    def _refresh(self):
        try:
            self.tools = self._list("tools", 30)
            self.manager.changed = True
        except (McpError, net.HttpError, Cancelled, TypeError, AttributeError) as e:
            self.log.append(f"(the new list of tools could not be read: {e})")

    # -- requests -------------------------------------------------------------
    def _send(self, message):
        if self.url:
            net.Stream(self.url, message, self._http_headers(message), 30).text()
            return
        data = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8", "replace")
        with self.write_lock:
            if self.proc is None:
                raise McpError("the server is not running")
            if self.proc.poll() is not None:
                time.sleep(0.1)                  # its last words may still be on the way
                raise McpError(self._why_stopped())
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except OSError as e:                 # it stopped between the check above and the write
                time.sleep(0.1)
                raise McpError(self._why_stopped()) from e

    def _http_headers(self, message):
        head = {"Accept": "application/json, text/event-stream", **self.headers}
        if self.session:
            head["Mcp-Session-Id"] = self.session
        method = message.get("method", "")
        if method != "initialize":
            head["MCP-Protocol-Version"] = self.version
        if self.modern and method:
            head["Mcp-Method"] = method
            params = message.get("params") or {}
            target = params.get("name") or params.get("uri")
            if target and method in ("tools/call", "prompts/get", "resources/read"):
                head["Mcp-Name"] = str(target).encode("ascii", "ignore").decode()
        return head

    def _meta(self):
        return {"io.modelcontextprotocol/protocolVersion": self.version,
                "io.modelcontextprotocol/clientInfo": CLIENT,
                "io.modelcontextprotocol/clientCapabilities": {}}

    def notify(self, method, params=None):
        message = {"jsonrpc": "2.0", "method": method}
        params = dict(params or {})
        if self.modern:
            params["_meta"] = self._meta()
        if params:
            message["params"] = params
        try:
            self._send(message)
        except (OSError, McpError, net.HttpError):
            pass

    def request(self, method, params, timeout, cancel=None):
        with self.lock:
            self.next_id += 1
            rid = self.next_id
        params = dict(params)
        if self.modern:
            params["_meta"] = self._meta()
        message = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
        reply = (self._ask_http if self.url else self._ask_stdio)(message, timeout, cancel)
        if "error" in reply:
            err = reply["error"] or {}
            raise McpError(str(err.get("message") or "unknown error"), err.get("code", 0) or 0, err.get("data"))
        return reply.get("result") or {}

    def _ask_stdio(self, message, timeout, cancel):
        q, rid = queue.Queue(), message["id"]
        with self.lock:
            self.pending[rid] = q
        try:
            self._send(message)
        except (OSError, McpError) as e:
            with self.lock:
                self.pending.pop(rid, None)
            try:
                return q.get(timeout=0.3)            # the reader may know why it stopped
            except queue.Empty:
                raise McpError(str(e) or "the server is not running")
        end = time.monotonic() + timeout
        while True:
            try:
                return q.get(timeout=0.1)
            except queue.Empty:
                stopped = cancel is not None and cancel.is_set()
                if stopped or time.monotonic() > end or self.stopping:
                    with self.lock:
                        self.pending.pop(rid, None)
                    self.notify("notifications/cancelled", {"requestId": rid, "reason": "cancelled"})
                    if stopped or self.stopping:
                        raise Cancelled()
                    raise McpError(f"no answer after {int(timeout)} seconds")

    def _ask_http(self, message, timeout, cancel, tries=0):
        stop = threading.Event()
        timer = threading.Timer(timeout, stop.set)
        timer.daemon = True
        timer.start()

        class Either:
            @staticmethod
            def is_set():
                return stop.is_set() or self.stopping or (cancel is not None and cancel.is_set())
        stream = net.Stream(self.url, message, self._http_headers(message), timeout + 5, Either)
        try:
            text, first = [], None
            for raw in stream.lines():
                if first is None:
                    first = (stream.headers.get("Content-Type") or "").lower()
                    self.session = stream.headers.get("Mcp-Session-Id") or self.session
                line = raw.decode("utf-8", "replace")
                if "event-stream" not in first:
                    text.append(line)
                    continue
                if line.startswith("data:"):
                    text.append(line[5:].strip())
                elif not line.strip() and text:
                    try:
                        m = json.loads("\n".join(text))
                    except ValueError:
                        m = {}
                    text = []
                    if m.get("id") == message["id"] and "method" not in m:
                        return m
                    if m:
                        self._incoming(m)
            if text:
                m = json.loads("\n".join(text) if "event-stream" in (first or "") else "".join(text))
                if isinstance(m, dict) and m.get("id") in (message["id"], None):
                    return m
            raise McpError("the server closed the connection without an answer")
        except net.HttpError as e:
            try:
                m = json.loads(e.body)
            except ValueError:
                m = None
            if isinstance(m, dict) and isinstance(m.get("error"), dict) and (
                    self.modern or m["error"].get("code") in (-32020, -32021, -32022)):
                return m
            if e.unsent and self.state == "connected" and tries < 2:       # it never got there, so this is no repeat
                providers.pause(1 + tries, cancel)
                return self._ask_http(message, timeout, cancel, tries + 1)
            if e.status == 404 and self.session and message["method"] != "initialize":
                self.session = None                  # the server forgot us: start again once
                self._handshake(30)
                return self._ask_http(message, timeout, cancel)
            raise
        except Cancelled:
            if stop.is_set():
                raise McpError(f"no answer after {int(timeout)} seconds")
            raise
        finally:
            timer.cancel()
            stream.close()

    def _list(self, kind, timeout):
        items, cursor = [], None
        for _ in range(50):
            r = self.request(f"{kind}/list", {"cursor": cursor} if cursor else {}, timeout)
            items += [i for i in r.get(kind) or [] if isinstance(i, dict)]
            cursor = r.get("nextCursor")
            if not cursor:
                break
        return items

    def close(self):
        self.stopping = True
        self._stop_process()

    def _stop_process(self):
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            proc.stdin.close()
            proc.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            pass
        kill_tree(proc)


def render(result):
    """MCP content blocks as text for the model."""
    if result.get("resultType") == "input_required":
        raise ToolError("The server asked for extra input, which Codepad-CLI does not support.")
    out = []
    for c in result.get("content") or []:
        kind = c.get("type")
        if kind == "text":
            out.append(str(c.get("text", "")))
        elif kind == "resource":
            r = c.get("resource") or {}
            out.append(f"[{r.get('uri')}]\n{r.get('text', '(binary data)')}")
        elif kind == "resource_link":
            out.append(f"[link] {c.get('name', '')} {c.get('uri', '')}")
        else:
            out.append(f"[{kind} not shown]")
    if not out and "structuredContent" in result:
        out.append(json.dumps(result["structuredContent"], ensure_ascii=False))
    text = "\n".join(out) or "(no output)"
    if result.get("isError"):
        raise ToolError(text)
    return text


class McpManager:
    def __init__(self, app):
        self.files = {}
        self.app, self.servers, self.changed, self.extra, self.strict = app, {}, False, {}, False

    def configured(self):
        """{name: (spec, source)}"""
        out = {}
        ui, cfg = self.app.ui, self.app.config
        places = []                                  # (a folder that may have mcp/, its JSON file, source)
        if not cfg.bare and not self.strict:
            places = [(HOME, HOME / "mcp.json", "user"), (None, cfg.data_dir / "mcp.json", "private")]
            places += [(p["path"], p["path"] / "mcp.json", f"plugin {n}")
                       for n, p in self.app.ext.plugins.items() if p["enabled"]]
            if cfg.current():
                places += [(None, cfg.root / ".mcp.json", "project")]
                if cfg.has_own_folder:
                    places += [(cfg.project_dir, cfg.project_dir / "mcp.json", "project")]
        self.files = {}                              # servers that are a file in an mcp folder
        for folder, path, source in places:
            servers = {}
            for name, spec, file in self._folder(folder / "mcp") if folder else []:
                servers[name], self.files[name] = spec, file
            listed = load_json(path, {}, ui.warn).get("mcpServers") or {}
            for name, spec in listed.items() if isinstance(listed, dict) else []:
                servers[name] = spec
                self.files.pop(name, None)
            for name, spec in servers.items():
                if valid_spec(spec):
                    out[name] = (spec, source)
                else:
                    ui.warn(f"MCP server {name} ({source}) needs \"command\" or \"url\"")
        for name, spec in self.extra.items():
            out[name] = (spec, "command line")
        return out

    def _folder(self, folder):
        """One server per file in an mcp folder: a program in Python or JavaScript, or its settings as JSON."""
        for path in sorted(folder.glob("*")) if folder.is_dir() else []:
            name, kind = path.stem, path.suffix.lower()
            if path.name.startswith("_") or path.name in ("package.json", "package-lock.json") or not path.is_file():
                continue
            if kind not in (".json", ".py", ".js", ".mjs", ".cjs"):
                continue
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", name):
                self.app.ui.warn(f"{path.name}: use only letters, digits, - and _ in the name of an MCP file")
                continue
            if kind == ".json":
                spec = load_json(path, {}, self.app.ui.warn)
                spec = json.loads(json.dumps(spec).replace("${SERVER_DIR}", json.dumps(str(folder))[1:-1]))
                if "mcpServers" in spec:             # a file copied from another program's settings
                    for other, inner in spec["mcpServers"].items() if isinstance(spec["mcpServers"], dict) else []:
                        yield other, inner, path
                    continue
            elif kind == ".py":
                # Compiled helpers go to our own folder, and any that lie next to the server are not used.
                spec = {"command": sys.executable, "args": [str(path)],
                        "env": {"PYTHONPYCACHEPREFIX": str(HOME / "pycache")}}
            else:
                node = node_program(self.app.root)
                if not node:
                    self.app.ui.warn(f"{path.name} not started: JavaScript servers need Node.js")
                    continue
                spec = {"command": node, "args": [str(path)]}
            yield name, spec, path

    def start(self):
        for name, (spec, source) in self.configured().items():
            if name in self.servers:
                continue
            s = Server(self, name, spec, source)
            self.servers[name] = s
            if name in self.app.config["disabledMcp"] or spec.get("disabled") is True:
                s.state = "disabled"
                continue
            threading.Thread(target=self._connect, args=(s,), daemon=True).start()

    def _connect(self, server):
        server.connect()
        self.changed = True

    def wait(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end and any(s.state == "connecting" for s in self.servers.values()):
            time.sleep(0.05)

    def revive(self):
        for s in list(self.servers.values()):
            s.revive()

    def restart(self, name=None):
        for n in [name] if name else list(self.servers):
            s = self.servers.pop(n, None)
            if s:
                s.close()
        self.changed = True
        self.start()

    def close(self):
        threads = [threading.Thread(target=s.close, daemon=True) for s in self.servers.values()]
        for t in threads:
            t.start()
        for t in threads:
            t.join(4)

    def tools(self):
        out, seen = [], set()
        for s in self.servers.values():
            if s.state != "connected":
                continue
            only, off = s.spec.get("tools"), s.spec.get("disabledTools") or []
            for t in s.tools:
                real = str(t.get("name") or "")
                if not real or real in off or (isinstance(only, list) and real not in only):
                    continue
                name = f"mcp__{re.sub(r'[^A-Za-z0-9-]', '_', s.name)}__{re.sub(r'[^A-Za-z0-9_-]', '_', real)}"[:64]
                base, n = name, 2
                while name in seen:
                    name, n = f"{base[:60]}_{n}", n + 1
                seen.add(name)
                schema = t.get("inputSchema")
                schema = schema if isinstance(schema, dict) and schema.get("type") == "object" else {
                    "type": "object", "properties": {}}
                # The hint comes from the server itself, so it only affects plan mode's list, never permission.
                out.append(Tool(name, str(t.get("description") or real)[:1000], schema, self._caller(s, real),
                                kind="mcp", source=f"mcp {s.name}"))
        return out

    @staticmethod
    def _caller(server, real):
        def call(agent, **args):
            try:
                limit = float(server.spec.get("timeout", 300))
                return render(server.ask("tools/call", {"name": real, "arguments": args}, limit, agent.cancel))
            except McpError as e:
                raise ToolError(f"MCP server {server.name}: {e}")
            except net.HttpError as e:
                raise ToolError(f"MCP server {server.name}: {e} {e.body[:300]}")
        return call

    def prompts(self):
        """{command name: (server, prompt)}"""
        return {f"mcp__{s.name}__{p['name']}".lower(): (s, p) for s in self.servers.values()
                if s.state == "connected" for p in s.prompts if p.get("name")}

    def get_prompt(self, server, prompt, words):
        args = {a["name"]: w for a, w in zip(prompt.get("arguments") or [], words)}
        need = [a["name"] for a in (prompt.get("arguments") or []) if a.get("required") and a["name"] not in args]
        if need:
            raise ToolError("Missing: " + ", ".join(need))
        r = server.ask("prompts/get", {"name": prompt["name"], "arguments": args}, 60)
        out = []
        for m in r.get("messages") or []:
            blocks = m.get("content")
            for c in blocks if isinstance(blocks, list) else [blocks or {}]:
                out.append(str(c.get("text") or (c.get("resource") or {}).get("text") or ""))
        return "\n\n".join(o for o in out if o)

    def read_resource(self, server, uri, cancel=None):
        r = server.ask("resources/read", {"uri": uri}, 60, cancel)
        return "\n".join(str(c.get("text", "(binary data)")) for c in r.get("contents") or [])


def config_path(app, scope):
    return {"user": HOME / "mcp.json", "private": app.config.data_dir / "mcp.json",
            "project": Path(app.root) / ".mcp.json"}[scope]


def add_server(app, name, spec, scope):
    def change(d):
        servers = d.setdefault("mcpServers", {})
        if name in servers:
            raise ToolError(f"There is already an MCP server called {name}. Remove it first: /mcp remove {name}")
        servers[name] = spec
    if scope == "project":
        with app.config.own_change():
            update_json(config_path(app, scope), change)
    else:
        update_json(config_path(app, scope), change)


def remove_server(app, name):
    file = app.mcp.files.get(name)
    if file:
        raise ToolError(f"{name} comes from the file {file}. Delete the file, then /reload-skills.")
    for scope in ("private", "project", "user"):
        path = config_path(app, scope)
        if name in (load_json(path, {}).get("mcpServers") or {}):
            with app.config.own_change() if scope == "project" else contextlib.nullcontext():
                update_json(path, lambda d: d["mcpServers"].pop(name))
            return scope
    raise ToolError(f"No MCP server called {name}")


def parse_add(words):
    """add [--scope user|private|project] [--env K=V] [--header 'K: V'] name command args... | name https://url"""
    scope, env, headers = "user", {}, {}
    words = list(words)
    while words and words[0].startswith("-"):
        flag = words.pop(0)
        if flag == "--":
            break
        if flag in ("--transport", "-t"):
            words[:1] = []
            continue
        if not words:
            raise ToolError(f"{flag} needs a value")
        value = words.pop(0)
        if flag in ("--scope", "-s"):
            scope = {"local": "private"}.get(value, value)
        elif flag in ("--env", "-e") and "=" in value:
            env.update([value.split("=", 1)])
        elif flag in ("--header", "-H") and ":" in value:
            k, v = value.split(":", 1)
            headers[k.strip()] = v.strip()
        else:
            raise ToolError(f"Unknown option {flag} {value}")
    if scope not in ("user", "private", "project"):
        raise ToolError("--scope must be user, private or project")
    if len(words) > 1 and words[1] == "--":
        del words[1]
    if len(words) < 2:
        raise ToolError("Use: mcp add <name> <command> [args...]   or   mcp add <name> https://address")
    name, target = words[0], words[1]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", name):
        raise ToolError("Use letters, digits, - and _ for the name")
    if re.match(r"https?://", target):
        spec = {"type": "http", "url": target}
        if headers:
            spec["headers"] = headers
    else:
        spec = {"command": target, "args": words[2:]}
        if env:
            spec["env"] = env
    return name, spec, scope
