"""Reading files of many kinds, walking folders, and @ mentions."""
import base64
import fnmatch
import html.parser
import json
import os
import re
import subprocess
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from . import net
from .util import SKIP_DIRS, WINDOWS, Cancelled, ToolError, clip, find_program, is_link

IMAGES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
DOCS = {".docx", ".xlsx", ".pptx", ".pdf", ".ipynb"}
MAX_FILE = 5_000_000


def read_text(p):
    """Return (text with \\n endings, original line ending, encoding)."""
    if not p.is_file():
        raise ToolError(f"{p.name} is not a regular file")
    if p.stat().st_size > MAX_FILE:
        raise ToolError(f"{p.name} is larger than {MAX_FILE // 1_000_000} MB")
    raw = p.read_bytes()
    encoding = "utf-8"
    if raw.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"
    elif raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
    elif b"\0" in raw[:8000]:
        raise ToolError(f"{p.name} is a binary file")
    try:
        text = raw.decode(encoding)
    except UnicodeDecodeError:
        encoding = "cp1252"
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            raise ToolError(f"{p.name} is not a text file")
    crlf = text.count("\r\n")
    newline = "\r\n" if crlf and crlf >= text.count("\n") - crlf else "\n"
    return text.replace("\r\n", "\n"), newline, encoding


def encode_text(text, newline, encoding):
    text = text.replace("\r\n", "\n")
    try:
        return text.replace("\n", newline).encode(encoding)
    except UnicodeEncodeError:                 # a new character that the old encoding lacks
        return text.replace("\n", newline).encode("utf-8")


def _xml(z, name):
    data = z.read(name)
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ToolError("The document has unsafe XML")
    return ElementTree.fromstring(data)


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def read_document(p):
    """Text of Word, Excel, PowerPoint, PDF and notebook files."""
    kind = p.suffix.lower()
    if p.stat().st_size > 50_000_000:
        raise ToolError(f"{p.name} is too large")
    try:
        if kind == ".ipynb":
            cells = json.loads(p.read_text("utf-8")).get("cells") or []
            return "\n\n".join(f"[cell {i} {c.get('cell_type')}]\n{''.join(c.get('source') or [])}"
                               for i, c in enumerate(cells, 1))
        if kind == ".pdf":
            try:
                from pypdf import PdfReader
            except ImportError:
                raise ToolError("Reading PDF files needs a free extra package: pip install pypdf")
            pages = PdfReader(str(p)).pages
            text = "\n\n".join(f"[page {i}]\n{page.extract_text() or ''}" for i, page in enumerate(pages, 1))
            if not re.sub(r"\[page \d+\]|\s", "", text):
                raise ToolError(f"{p.name} has no text layer (it may be a scan)")
            return text
        with zipfile.ZipFile(p) as z:
            if sum(i.file_size for i in z.infolist()) > 300_000_000:
                raise ToolError(f"{p.name} is too large when unpacked")
            names = z.namelist()
            if kind == ".docx":
                out = []
                for para in _xml(z, "word/document.xml").iter():
                    if _local(para.tag) == "p":
                        out.append("".join(t.text or "" if _local(t.tag) == "t" else "\t" if _local(t.tag) == "tab"
                                           else "" for t in para.iter()))
                return "\n".join(out)
            if kind == ".pptx":
                slides = sorted((n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                                key=lambda n: int(re.search(r"\d+", n).group()))
                return "\n\n".join(f"[slide {i}]\n" + "\n".join(
                    "".join(t.text or "" for t in para.iter() if _local(t.tag) == "t")
                    for para in _xml(z, n).iter() if _local(para.tag) == "p") for i, n in enumerate(slides, 1))
            shared = []
            if "xl/sharedStrings.xml" in names:
                shared = ["".join(t.text or "" for t in si.iter() if _local(t.tag) == "t")
                          for si in _xml(z, "xl/sharedStrings.xml") if _local(si.tag) == "si"]
            titles = [s.get("name") for s in _xml(z, "xl/workbook.xml").iter() if _local(s.tag) == "sheet"]
            sheets = sorted((n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)),
                            key=lambda n: int(re.search(r"\d+", n).group()))
            out = []
            for i, n in enumerate(sheets):
                out.append(f"[sheet {titles[i] if i < len(titles) else i + 1}]")
                for row in _xml(z, n).iter():
                    if _local(row.tag) != "row":
                        continue
                    cells, at = [], 0
                    for c in row:
                        ref = re.match(r"[A-Z]+", c.get("r") or "")
                        if ref:
                            col = 0
                            for ch in ref.group():
                                col = col * 26 + ord(ch) - 64
                            cells += [""] * min(col - 1 - at, 200)
                            at = max(col - 1, at)
                        v = "".join(t.text or "" for t in c.iter() if _local(t.tag) in ("v", "t"))
                        if c.get("t") == "s" and v.isdigit() and int(v) < len(shared):
                            v = shared[int(v)]
                        cells.append(v.replace("\n", " "))
                        at += 1
                    out.append(" | ".join(cells))
            return "\n".join(out)
    except ToolError:
        raise
    except Exception as e:
        raise ToolError(f"Could not read {p.name}: {type(e).__name__}: {e}")


def read_any(p):
    return read_document(p) if p.suffix.lower() in DOCS else read_text(p)[0]


def read_image(p):
    if p.stat().st_size > 10_000_000:
        raise ToolError(f"{p.name} is larger than 10 MB")
    return base64.b64encode(p.read_bytes()).decode()


def walk(top, limit=20_000):
    """Files under a folder, without dependency folders, .gitignore'd files or links to elsewhere."""
    top = Path(top)
    if top.is_file():
        return [top]
    tracked, git = None, find_program("git", top)
    try:
        r = subprocess.run([git, "-c", "core.fsmonitor=false", "-C", str(top), "ls-files", "-z", "--cached",
                            "--others", "--exclude-standard"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           stdin=subprocess.DEVNULL, timeout=15) if git else None
        if r and r.returncode == 0:
            tracked = {os.path.normcase(n) for n in r.stdout.decode("utf-8", "replace").split("\0") if n}
    except (OSError, subprocess.SubprocessError):
        pass
    out = []
    for base, dirs, names in os.walk(top):
        dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP_DIRS and not is_link(Path(base) / d))
        for n in sorted(names):
            p = Path(base) / n
            if is_link(p):
                continue
            if tracked is not None and os.path.normcase(p.relative_to(top).as_posix()) not in tracked:
                continue
            out.append(p)
            if len(out) >= limit:
                return out
    return out


def glob_match(rel, pattern):
    """`**` spans folders, `*` stays inside one. A pattern without `/` matches the file name anywhere."""
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    if "/" not in pattern:
        return fnmatch.fnmatch(rel.rsplit("/", 1)[-1], pattern)
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:[^/]+/)*", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.fullmatch(out, rel, re.I if WINDOWS else 0) is not None


class _Text(html.parser.HTMLParser):
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "pre", "table"}
    HIDE = {"script", "style", "noscript", "svg", "template", "head"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.hidden = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.HIDE:
            self.hidden += 1
        elif tag in self.BLOCK:
            self.out.append("\n" + ("#" * int(tag[1]) + " " if re.fullmatch(r"h[1-6]", tag) else
                                    "- " if tag == "li" else ""))

    def handle_endtag(self, tag):
        if tag in self.HIDE:
            self.hidden = max(0, self.hidden - 1)
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.out.append(data)


def page_text(kind, body):
    m = re.search(r"charset=([\w-]+)", kind)
    try:
        text = body.decode(m.group(1) if m else "utf-8", "replace")
    except LookupError:
        text = body.decode("utf-8", "replace")
    if "html" in kind or text.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
        parser = _Text()
        parser.feed(text)
        text = re.sub(r"[ \t]+", " ", "".join(parser.out))
        text = re.sub(r"\n\s*\n+", "\n\n", text)
    elif kind and not re.search(r"text|json|xml|javascript|yaml", kind):
        raise ToolError(f"This address is not a text page ({kind})")
    return text.strip()


MENTION = re.compile(r'(?<![\w@./\\])@(?:"([^"\n]+)"|([^\s"\'`<>|]+))')


def expand_mentions(app, text, limit):
    """Attach every @file, @folder, @glob, @image, @https://, @server:resource and @agent in the text.

    Returns (blocks of text, images, names of agents asked for).
    """
    ui, blocks, images, agents, seen = app.ui, [], [], [], set()
    room = [limit]

    def add(name, body, whole=True):
        if room[0] < 200:
            ui.warn(f"Attachment limit reached; left out: {name}")
            return False
        full = len(body) <= room[0]
        if not full:
            body = clip(body, room[0], "read the rest with read_file")
            ui.warn(f"Only part of {name} fits; the model can read the rest itself.")
        room[0] -= len(body)
        blocks.append(f"<attached name=\"{name}\">\n{body}\n</attached>")
        ui.info(f"  attached {name}")
        return full and whole

    for m in MENTION.finditer(text):
        quoted, plain = m.group(1), m.group(2)
        target = quoted or plain.rstrip(",.;:!?)]}")
        if not target or target in seen:
            continue
        seen.add(target)
        try:
            if re.match(r"https?://", target):
                final, kind, body, redirect = net.fetch_page(target, app.cancel)
                if redirect:
                    final, kind, body, redirect = net.fetch_page(redirect, app.cancel)
                add(target, page_text(kind, body))
                continue
            name = target[6:] if target.startswith("agent-") else target
            if name in app.ext.agents and not (app.root / target).exists():
                agents.append(name)
                continue
            server, colon, uri = target.partition(":")
            if colon and server in app.mcp.servers and app.mcp.servers[server].state == "connected":
                add(target, app.mcp.read_resource(app.mcp.servers[server], uri, app.cancel))
                app.session.outside = True
                continue
            span = re.search(r"#L?(\d+)(?:-L?(\d+))?$", target)
            path = target[:span.start()] if span else target
            if any(c in path for c in "*?") and not Path(path).is_absolute():
                hits = [f for f in walk(app.root) if glob_match(f.relative_to(app.root).as_posix(), path)]
                if not hits:
                    ui.warn(f"Nothing matches {path}")
                for f in hits:
                    _attach_file(app, f, add, images)
                continue
            looks = quoted or re.search(r"[./\\]", plain)
            try:
                p = app.perms.resolve(path)
            except ToolError as e:
                if looks:
                    ui.warn(str(e))
                continue
            if not p.exists():
                if looks:
                    ui.warn(f"Not found: {path}{app.suggest_path(path)}")
                continue
            if p.is_dir():
                files = walk(p)
                add(app.perms.rel(p) + "/ (list of files)", "\n".join(
                    f.relative_to(p).as_posix() for f in files[:500]) or "(empty folder)")
                for n, f in enumerate(files):
                    if room[0] < 200:
                        ui.warn(f"Attachment limit reached; {len(files) - n} files were only listed.")
                        break
                    _attach_file(app, f, add, images, quiet=True)
            elif span:
                if app.perms.read_denied(p):
                    ui.warn(f"A deny rule protects {path}")
                    continue
                a, b = int(span.group(1)), int(span.group(2) or span.group(1))
                lines = read_any(p).split("\n")
                add(f"{app.perms.rel(p)} lines {a}-{b}", "\n".join(
                    f"{i}\t{l}" for i, l in enumerate(lines, 1) if a <= i <= b))
            else:
                _attach_file(app, p, add, images)
        except Cancelled:
            raise
        except (ToolError, net.HttpError, OSError) as e:
            ui.warn(f"Could not attach {target}: {e}")
        except Exception as e:                       # for example from an MCP server
            ui.warn(f"Could not attach {target}: {type(e).__name__}: {e}")
    return blocks, images, agents


def _attach_file(app, p, add, images, quiet=False):
    name = app.perms.rel(p)
    if app.perms.read_denied(p):
        app.ui.warn(f"A deny rule protects {name}")
        return
    if p.suffix.lower() in IMAGES:
        if len(images) >= 8:
            app.ui.warn(f"At most 8 images per message; left out: {name}")
            return
        images.append(read_image(p))
        app.ui.info(f"  attached image {name}")
        return
    try:
        body = read_any(p)
    except (ToolError, OSError) as e:
        if quiet:
            app.ui.info(f"  skipped {name}: {e}")
            return
        raise
    if add(name, body) and p.suffix.lower() not in DOCS:
        st = p.stat()
        app.main.read_state[str(p)] = (st.st_mtime_ns, st.st_size)
