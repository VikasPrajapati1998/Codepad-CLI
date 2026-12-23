"""Terminal output, prompts and the input line."""
import inspect
import os
import queue
import re
import shutil
import sys
import threading
import time

from . import theme, util
from .util import Cancelled, clean


class UI:
    def __init__(self, quiet=False, interactive=None):
        self.quiet = quiet                       # headless: only the answer goes to stdout
        self.tty = sys.stdout.isatty()
        self.color = self.tty and util.ANSI and "NO_COLOR" not in os.environ
        self.depth = theme.depth()
        self.interactive = (sys.stdin.isatty() and not quiet) if interactive is None else interactive
        self.lock = threading.RLock()
        self.requests = queue.Queue()
        self._spin = None
        self._spin_shown = False
        self._start = 0.0
        self._stop = threading.Event()
        self._thread = None
        self.at_line_start = True
        self.local = threading.local()           # .log: a background agent writes here, not on the screen

    # -- output ----------------------------------------------------------
    def style(self, text, *names):
        if not self.color or not names:
            return text
        return f"\x1b[{';'.join(theme.sgr(n, self.depth) for n in names)}m{text}\x1b[0m"

    def raw(self, text):
        """Cursor movements and ready-made colours, as they are."""
        with self.lock:
            sys.stdout.write(text)
            sys.stdout.flush()

    def _clear_spin(self):
        if self._spin_shown:
            sys.stdout.write("\r\x1b[2K")
            self._spin_shown = False

    def print(self, text="", *names):
        text = clean(text)
        log = getattr(self.local, "log", None)
        if log is not None:
            log.append(text)
            del log[:-2000]
            return
        with self.lock:
            if self.quiet:
                print(text, file=sys.stderr)
                return
            self._clear_spin()
            if not self.at_line_start:
                sys.stdout.write("\n")
            sys.stdout.write("\n".join(self.style(line, *names) for line in text.split("\n")) + "\n")
            sys.stdout.flush()
            self.at_line_start = True

    def write(self, text):
        """Write text that is already styled and cleaned, without a line break."""
        if not text or self.quiet:
            return
        with self.lock:
            self._clear_spin()
            sys.stdout.write(text)
            sys.stdout.flush()
            plain = re.sub(r"\x1b\[[0-9;]*m", "", text)
            if plain:
                self.at_line_start = plain.endswith("\n")

    def info(self, text):
        self.print(text, "dim")

    def echo(self, text):
        """What the user sent, kept on the screen with a coloured bar."""
        lines = clean(text).split("\n")
        if not self.color:
            self.print("\n> " + "\n  ".join(lines))
            return
        with self.lock:
            self._clear_spin()
            if not self.at_line_start:
                sys.stdout.write("\n")
            bar = self.style("▌ ", "magenta")
            sys.stdout.write("\n" + "".join(bar + self.style(line, "bold") + "\n" for line in lines))
            sys.stdout.flush()
            self.at_line_start = True

    def tool(self, tag, name, shown):
        """One line for each tool the model uses."""
        if not self.color or getattr(self.local, "log", None) is not None:
            self.print(f"{tag}* {name}{'(' + shown + ')' if shown else ''}", "cyan")
            return
        with self.lock:
            self._clear_spin()
            if not self.at_line_start:
                sys.stdout.write("\n")
            sys.stdout.write((self.style(clean(tag), "magenta") if tag else "") + self.style("● ", "cyan") +
                             self.style(name, "cyan", "bold") +
                             (self.style("(" + clean(shown) + ")", "dim") if shown else "") + "\n")
            sys.stdout.flush()
            self.at_line_start = True

    def warn(self, text):
        self.print("! " + str(text), "yellow")

    def error(self, text):
        self.print("x " + str(text), "red")

    def diff(self, lines):
        for line in lines:
            tone = {"+": ["green"], "-": ["red"], "@": ["cyan"]}.get(line[:1], ["dim"])
            self.print("    " + util.visible(line), *tone)

    # -- spinner ---------------------------------------------------------
    def spin(self, text):
        if not self.tty or self.quiet:
            return
        with self.lock:
            if self._spin is None:
                self._start = time.monotonic()
            self._spin = clean(text)
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._spin_loop, daemon=True)
            self._thread.start()

    def _spin_loop(self):
        frames, n = ("●··", "·●·", "··●", "·●·"), 0
        while not self._stop.wait(0.12):
            with self.lock:
                if self._spin and self.at_line_start:
                    width = shutil.get_terminal_size().columns - 1
                    secs = int(time.monotonic() - self._start)
                    note = f" ({secs}s, Ctrl+C to stop)"
                    text = self._spin[:max(width - len(note) - 4, 0)]
                    sys.stdout.write("\r\x1b[2K" + self.style(frames[n % 4], "magenta") + " " +
                                     self.style(text, "cyan") + self.style(note[:width], "dim"))
                    sys.stdout.flush()
                    self._spin_shown = True
            n += 1

    def spin_off(self):
        with self.lock:
            self._spin = None
            self._clear_spin()
            if self.tty and not self.quiet:
                sys.stdout.flush()

    # -- questions -------------------------------------------------------
    def on_main(self, fn, cancel=None):
        """Run fn on the main thread. Sub-agents use this, so only one question shows at a time."""
        if threading.current_thread() is threading.main_thread():
            with self.lock:
                saved, self._spin = self._spin, None
                self._clear_spin()
                try:
                    return fn()
                finally:
                    self._spin = saved
        done, box = threading.Event(), {}
        self.requests.put((fn, done, box))       # answered by pump()
        while not done.wait(0.2):
            if cancel is not None and cancel.is_set():
                box["skip"] = True
                raise Cancelled()
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def pump(self):
        """Main thread, while it waits for sub-agents: answer their questions."""
        while True:
            try:
                fn, done, box = self.requests.get_nowait()
            except queue.Empty:
                return
            if box.get("skip"):
                continue
            try:
                box["value"] = self.on_main(fn)
            except KeyboardInterrupt:
                box["error"] = Cancelled()
                done.set()
                raise
            except Exception as e:
                box["error"] = e
            done.set()

    def ask(self, question):
        """Ask on the main thread. Returns None when nobody can answer."""
        if not self.interactive:
            return None
        self._clear_spin()
        if not self.at_line_start:
            sys.stdout.write("\n")
        self.at_line_start = True
        try:
            return input(self.style(clean(question), "bold")).strip()
        except EOFError:
            return None

    def confirm(self, question):
        return (self.ask(f"{question} [y/N] ") or "").lower() in ("y", "yes")

    def table(self, rows, indent=2):
        rows = [[clean(c) for c in r] for r in rows]
        if not rows:
            return
        widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]) - 1)]
        for r in rows:
            left = "  ".join(c.ljust(w) for c, w in zip(r, widths))
            with self.lock:
                self.print(" " * indent + left + "  " + r[-1])


class Markdown:
    """Styles Markdown while it streams in. Unfinished markers are held back until they are clear."""

    def __init__(self, ui):
        self.ui, self.buf, self.fence, self.code, self.bold = ui, "", False, False, False
        self.head, self.start, self.prev = False, True, ""

    def _tone(self):
        if self.fence or self.code:
            return ["cyan"]
        if self.head:
            return ["magenta", "bold"]
        return ["bold"] if self.bold else []

    def feed(self, text, final=False):
        self.buf += clean(text)
        out, run = [], ""

        def flush():
            nonlocal run
            if run:
                out.append(self.ui.style(run, *self._tone()))
                run = ""

        while self.buf:
            if self.start:
                stripped = self.buf.lstrip(" \t")
                if not final and (len(stripped) < 3 and not stripped.startswith("\n") and
                                  (not stripped or stripped[0] in "`#")):
                    break
                if stripped.startswith("```"):
                    if "\n" not in self.buf and not final:
                        break
                    line, nl, rest = self.buf.partition("\n")
                    flush()
                    out.append(self.ui.style(line + nl, "dim"))
                    self.fence, self.code, self.bold, self.buf = not self.fence, False, False, rest
                    continue
                self.head = not self.fence and bool(re.match(r"#{1,6}(\s|$)", stripped))
                self.start = False
            ch = self.buf[0]
            if ch == "\n":
                flush()
                out.append("\n")
                self.code = self.bold = self.head = False
                self.start, self.prev, self.buf = True, "\n", self.buf[1:]
                continue
            if not self.fence and ch == "`":
                flush()
                self.code, self.buf, self.prev = not self.code, self.buf[1:], ch
                continue
            if not self.fence and not self.code and ch == "*":
                if len(self.buf) < 3 and not final:
                    break
                opens = not self.bold and not self.prev.isalnum() and self.buf[2:3].strip()
                if self.buf.startswith("**") and (self.bold or opens):
                    flush()
                    self.bold, self.buf, self.prev = not self.bold, self.buf[2:], " "
                    continue
            run += ch
            self.prev, self.buf = ch, self.buf[1:]
        flush()
        self.ui.write("".join(out))

    def end(self):
        self.feed("", final=True)
        if not self.ui.at_line_start:
            self.ui.write("\n")


class LineInput:
    """The prompt. Uses prompt_toolkit for menus and history if it is installed."""

    def __init__(self, app, history_file):
        self.app, self.session, self.framed = app, None, False
        if not app.ui.interactive or not app.ui.tty:
            return
        try:
            from prompt_toolkit import PromptSession
            from prompt_toolkit.completion import Completer, Completion
            from prompt_toolkit.filters import to_filter
            from prompt_toolkit.history import FileHistory, InMemoryHistory
            from prompt_toolkit.key_binding import KeyBindings
        except ImportError:
            return
        outer = self

        class Complete(Completer):
            def get_completions(self, document, event):
                for text, start, note in outer.candidates(document.text_before_cursor):
                    yield Completion(text, start_position=start, display_meta=note[:70])

        keys = KeyBindings()

        @keys.add("s-tab")
        def _(event):
            app.perms.cycle()
            event.app.invalidate()

        @keys.add("escape", "enter")
        @keys.add("c-j")
        def _(event):
            event.current_buffer.insert_text("\n")

        try:
            options = dict(history=FileHistory(str(history_file)) if util.can_append(history_file) else InMemoryHistory(), completer=Complete(), complete_while_typing=True,
                           key_bindings=keys, bottom_toolbar=self._toolbar, erase_when_done=True,
                           prompt_continuation="  ")
            if app.ui.color:
                options.update(self._look())
            self.framed = "show_frame" in inspect.signature(PromptSession.__init__).parameters   # 3.0.52 and later
            if self.framed:
                options["show_frame"] = True
            self.session = PromptSession(**options)
            if self.framed:                  # the box is as high as the text, not as high as the window
                for window in self.session.layout.find_all_windows():
                    if not window.char:      # (the sides of the box have one, and must stretch)
                        window.dont_extend_height = to_filter(True)

            def room_for_menu(buffer):       # empty lines inside the box only while a menu is wanted
                wanted = buffer.text.startswith("/") or re.search(r"(^|\s)@", buffer.text)
                self.session.reserve_space_for_menu = 8 if wanted else 0
            self.session.reserve_space_for_menu = 0
            self.session.default_buffer.on_text_changed += room_for_menu
        except Exception as e:                       # e.g. a terminal it can't drive
            app.ui.info(f"Simple input line in use ({type(e).__name__}).")

    def _look(self):
        from prompt_toolkit.output import ColorDepth
        from prompt_toolkit.styles import Style
        teal, violet, slate = (theme.hex_colour(n) for n in ("teal", "violet", "slate"))
        bits = {24: ColorDepth.TRUE_COLOR, 256: ColorDepth.DEPTH_8_BIT, 16: ColorDepth.DEPTH_4_BIT}
        rules = {"frame.border": teal, "prompt": violet + " bold", "placeholder": slate,
                 "bottom-toolbar": "noreverse", "bottom-toolbar.text": "noreverse",
                 "completion-menu": "bg:#1e293b #cbd5e1", "completion-menu.completion.current": f"bg:{teal} #0f172a",
                 "completion-menu.meta.completion": "bg:#0f172a " + slate,
                 "completion-menu.meta.completion.current": "bg:#334155 #f1f5f9"}
        rules.update({n: theme.hex_colour(n) for n in theme.PALETTE})
        return {"style": Style.from_dict(rules), "color_depth": bits[self.app.ui.depth]}

    def _toolbar(self):
        parts = theme.toolbar_parts(self.app.status_line())
        folder = self.app.prompt_text()
        return [("class:slate", " ")] + [(f"class:{name}", text) for name, text in parts] + \
               [("class:slate", f"  ·  {folder}")]

    def candidates(self, before):
        if before.startswith("/") and " " not in before:
            for name, note in self.app.command_names():
                if name.startswith(before[1:].lower()):
                    yield "/" + name, -len(before), note
            return
        m = re.search(r'(?:^|\s)@("?)([^"\s]*|(?<=")[^"]*)$', before)
        if m:
            for path, note in self.app.mention_names(m.group(2)):
                quoted = f'"{path}"' if " " in path else path
                yield "@" + quoted, -len(m.group(2)) - len(m.group(1)) - 1, note

    def read(self):
        ui = self.app.ui
        if self.session:
            if not self.framed:
                ui.raw("\n" + ui.style("─" * (theme.width() - 1), "cyan") + "\n")
            text = self.session.prompt([("class:prompt", "› ")],
                                       placeholder=[("class:placeholder", theme.PLACEHOLDER)])
        elif ui.color:
            text = theme.box_read(ui, self.app.prompt_text(), self.app.status_line())
        else:
            text = input(f"\n{self.app.prompt_text()}> ")
        if text.strip() == '"""':                    # multi-line block for the simple prompt
            lines = []
            while True:
                line = input("... ")
                if line.strip() == '"""':
                    return "\n".join(lines)
                lines.append(line)
        while text.endswith(" \\"):                  # continue on the next line
            text = text[:-2] + "\n" + input("... ")
        if (self.session or ui.color) and text.strip():     # the box is gone: keep what was sent
            ui.echo(text.strip())
        return text
