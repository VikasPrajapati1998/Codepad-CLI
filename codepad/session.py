"""Saved conversations, and checkpoints that can undo file changes."""
import json
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from .util import HOME, ToolError, load_json, save_json


def usable(m):
    """Whether a saved message is whole. A damaged file must not stop the program or a request."""
    if not isinstance(m, dict) or m.get("role") not in ("user", "assistant", "tool") or \
            not isinstance(m.get("content"), str):
        return False
    calls = m.get("tool_calls") or []
    return (m["role"] != "tool" or "id" in m and "name" in m) and isinstance(calls, list) and all(
        isinstance(c, dict) and {"id", "name", "arguments"} <= set(c) for c in calls)


def read_session(path):
    """A saved conversation as a dict, or None."""
    d = load_json(path, {})
    if not isinstance(d.get("messages"), list):
        return None
    d["messages"] = [m for m in d["messages"] if usable(m)]
    for k, kind, empty in (("name", str, ""), ("goal", str, ""), ("todos", list, []), ("updated", (int, float), 0),
                           ("created", (int, float), 0)):
        if not isinstance(d.get(k), kind):
            d[k] = empty
    d["todos"] = [t for t in d["todos"] if isinstance(t, dict) and t.get("status") in ("pending", "in_progress", "done") and "task" in t]
    return d


class Session:
    warn = staticmethod(lambda text: None)       # the app puts its own here
    def __init__(self, folder, root, sid=None):
        self.folder, self.root = Path(folder), str(root)
        self.id = sid or time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        self.name, self.created, self.todos, self.goal = "", time.time(), [], ""
        self.messages, self.model, self.persist = [], "auto", True
        self.outside = False       # text from web pages or MCP servers was read: ask before remembering

    @property
    def dir(self):
        return self.folder / self.id

    def save(self, messages):
        self.messages = messages
        if not self.persist or not any(m["role"] == "user" for m in messages):
            return
        try:
            save_json(self.dir / "session.json", {
                "id": self.id, "name": self.name, "root": self.root, "created": self.created, "updated": time.time(),
                "model": self.model, "todos": self.todos, "goal": self.goal, "outside": self.outside,
                "messages": messages})
        except OSError as e:                     # a full disk must not cost the answer
            self.warn(f"This conversation was not saved: {e}")

    @classmethod
    def load(cls, folder, sid):
        d = read_session(Path(folder) / sid / "session.json")
        if d is None:
            raise ToolError(f"No session {sid}")
        s = cls(folder, d.get("root", ""), sid)
        s.name, s.created, s.todos = d.get("name", ""), d.get("created", 0), d.get("todos") or []
        s.goal, s.messages, s.model = d.get("goal", ""), d["messages"], d.get("model", "auto")
        s.outside = bool(d.get("outside")) or any(m["role"] == "tool" and m["name"].startswith(("web_", "mcp__"))
                                                  for m in d["messages"])
        return s


def first_prompt(messages):
    for m in messages:
        if m["role"] == "user":
            text = re.sub(r"<attached .*?</attached>|<note>.*?</note>", "", m["content"], flags=re.S).strip()
            return " ".join(text.split())[:80]
    return ""


def list_sessions(folder):
    """Newest first: {"id", "name", "title", "updated", "count"}"""
    out = []
    folder = Path(folder)
    for p in folder.glob("*/session.json") if folder.is_dir() else []:
        d = read_session(p)
        if d and d["messages"]:
            out.append({"id": p.parent.name, "name": d.get("name", ""), "title": first_prompt(d["messages"]),
                        "updated": d.get("updated", 0), "count": len(d["messages"])})
    return sorted(out, key=lambda s: -s["updated"])


def find_session(folder, key):
    rows = list_sessions(folder)
    if key.isdigit() and 0 < int(key) <= len(rows) and len(key) < 4:
        return rows[int(key) - 1]["id"]
    exact = [s["id"] for s in rows if key in (s["id"], s["name"])]
    if exact:
        return exact[0]
    part = [s["id"] for s in rows if key.lower() in s["name"].lower() or s["id"].startswith(key)]
    if len(part) == 1:
        return part[0]
    raise ToolError(f"{'Several sessions match' if part else 'No session matches'} '{key}'. See /resume")


class Checkpoints:
    """Before each change, the old version is kept outside the project, in the session's folder.

    Every turn has a list of steps; undoing runs them backwards.
    """

    def __init__(self, folder):
        self.folder, self.lock = Path(folder), threading.RLock()
        data = load_json(self.folder / "turns.json", [])
        self.turns = [t for t in data if isinstance(t, dict) and isinstance(t.get("steps"), list) and all(
            isinstance(t.get(k), (int, float)) for k in ("index", "epoch", "time")) and isinstance(t.get("prompt"), str)]

    def _write(self):
        save_json(self.folder / "turns.json", self.turns)

    def begin(self, prompt, index, epoch):
        with self.lock:
            self.turns.append({"prompt": " ".join(prompt.split())[:100], "index": index, "epoch": epoch,
                               "time": time.time(), "steps": []})

    def _steps(self):
        if not self.turns:
            self.begin("(before the first message)", 0, 0)
        return self.turns[-1]["steps"]

    def _slot(self):
        slot = self.folder / "files" / uuid.uuid4().hex
        slot.parent.mkdir(parents=True, exist_ok=True)
        return slot

    def record(self, path):
        """Call before a file is written or created."""
        with self.lock:
            steps = self._steps()
            path = str(path)
            for s in reversed(steps):                  # already kept in this turn, and not moved since
                if s["op"] != "file":
                    break
                if s["path"] == path:
                    return
            step = {"op": "file", "path": path, "backup": None}
            if Path(path).is_file():
                slot = self._slot()
                shutil.copy2(path, slot)
                step["backup"] = slot.name
            steps.append(step)
            self._write()

    def moved(self, src, dst):
        with self.lock:
            self._steps().append({"op": "move", "path": str(src), "to": str(dst)})
            self._write()

    def delete(self, path):
        with self.lock:
            slot = self._slot()
            shutil.move(str(path), str(slot))
            self._steps().append({"op": "delete", "path": str(path), "backup": slot.name})
            self._write()

    def changed(self, since=0):
        """{path: backup of the first version or None} for turns from `since` on."""
        out = {}
        for t in self.turns[since:]:
            for s in t["steps"]:
                if s["op"] != "move":
                    out.setdefault(s["path"], s.get("backup") and self.folder / "files" / s["backup"])
                else:
                    out.setdefault(s["to"], None)
        return out

    def undo_to(self, number):
        """Undo the file changes of turn `number` and every later one. Returns what was done."""
        done = []
        with self.lock:
            while len(self.turns) > number:
                steps = self.turns[-1]["steps"]
                while steps:
                    s = steps[-1]
                    path = Path(s["path"])
                    source = self.folder / "files" / (s.get("backup") or "")
                    if s["op"] != "move" and s["backup"] and not source.exists():
                        done.append(f"NOT restored: {path.name} (its backup is gone, so the file stays as it is)")
                    elif s["op"] == "move":
                        if Path(s["to"]).exists() and not path.exists():
                            path.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(s["to"], str(path))
                            done.append(f"moved back {path.name}")
                    else:
                        if path.exists():              # keep what is there now, in case it is still wanted
                            shutil.move(str(path), str(self._slot()))
                        if s["backup"]:
                            path.parent.mkdir(parents=True, exist_ok=True)
                            (shutil.move if s["op"] == "delete" else shutil.copy2)(str(source), str(path))
                            done.append(f"restored {path.name}")
                        else:
                            done.append(f"removed {path.name}")
                    steps.pop()
                    self._write()
                self.turns.pop()
            self._write()
        return done


def purge(folder):
    folder = Path(folder).resolve()
    if (HOME / "projects").resolve() not in folder.parents:
        raise ToolError("Refusing to delete a folder outside Codepad-CLI's own data")
    shutil.rmtree(folder, ignore_errors=True)


def to_text(messages, tools=True):
    out = []
    for m in messages:
        if m["role"] == "user":
            out.append(f"## You\n\n{m['content']}")
        elif m["role"] == "assistant":
            if m.get("content"):
                out.append(f"## Codepad-CLI\n\n{m['content']}")
            for c in m.get("tool_calls") or [] if tools else []:
                out.append(f"`{c['name']}` {json.dumps(c['arguments'], ensure_ascii=False)[:500]}")
        elif m["role"] == "tool" and tools:
            out.append("```\n" + m["content"][:2000] + "\n```")
    return "\n\n".join(out) + "\n"
