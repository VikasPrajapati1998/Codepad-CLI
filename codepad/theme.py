"""Colours, the large CODEPAD name, the start screen and the typing box."""
import os
import shutil

# role: (true colour, 256 colours, 16 colours). Teal, sky and violet on slate.
PALETTE = {
    "teal": ((45, 212, 191), 43, 36), "sky": ((56, 189, 248), 39, 36), "violet": ((167, 139, 250), 141, 35),
    "green": ((74, 222, 128), 78, 32), "amber": ((251, 191, 36), 214, 33), "rose": ((251, 113, 133), 204, 31),
    "slate": ((125, 139, 161), 103, 90),
}
ROLES = {"cyan": "teal", "blue": "sky", "magenta": "violet", "green": "green", "yellow": "amber", "red": "rose",
         "dim": "slate"}
ATTRIBUTES = {"bold": "1", "italic": "3"}
GRADIENT = ("teal", "sky", "violet")

LOGO = (
    " ██████╗ ██████╗ ██████╗ ███████╗██████╗  █████╗ ██████╗ ",
    "██╔════╝██╔═══██╗██╔══██╗██╔════╝██╔══██╗██╔══██╗██╔══██╗",
    "██║     ██║   ██║██║  ██║█████╗  ██████╔╝███████║██║  ██║",
    "██║     ██║   ██║██║  ██║██╔══╝  ██╔═══╝ ██╔══██║██║  ██║",
    "╚██████╗╚██████╔╝██████╔╝███████╗██║     ██║  ██║██████╔╝",
    " ╚═════╝ ╚═════╝ ╚═════╝ ╚══════╝╚═╝     ╚═╝  ╚═╝╚═════╝ ",
)
PLACEHOLDER = "Ask anything, / for commands, @ for files"


def depth(env=os.environ, windows=os.name == "nt"):
    """How many colours the terminal shows: 24 (bits), 256 or 16."""
    if env.get("COLORTERM", "").lower() in ("truecolor", "24bit") or env.get("WT_SESSION") or windows:
        return 24                          # the Windows 10 console shows all colours, and says nothing about it
    return 256 if "256" in env.get("TERM", "") else 16


def sgr(name, bits):
    """The escape code numbers for a colour or attribute."""
    if name in ATTRIBUTES:
        return ATTRIBUTES[name]
    rgb, index, basic = PALETTE[ROLES.get(name, name)]
    if bits == 24:
        return "38;2;%d;%d;%d" % rgb
    return f"38;5;{index}" if bits == 256 else str(basic)


def hex_colour(name):
    return "#%02x%02x%02x" % PALETTE[ROLES.get(name, name)][0]


def width():
    return shutil.get_terminal_size().columns


def _mix(position, bits):
    """A colour part of the way along the gradient (0 to 1)."""
    x = min(max(position, 0.0), 1.0) * (len(GRADIENT) - 1)
    i = min(int(x), len(GRADIENT) - 2)
    if bits != 24:
        return sgr(GRADIENT[round(x)], bits)
    a, b, f = PALETTE[GRADIENT[i]][0], PALETTE[GRADIENT[i + 1]][0], x - i
    return "38;2;%d;%d;%d" % tuple(round(p + (q - p) * f) for p, q in zip(a, b))


def gradient(line, bits, span=None):
    span = max((span or len(line)) - 1, 1)
    out, last = [], None
    for column, ch in enumerate(line):
        if ch != " ":
            code = _mix(column / span, bits)
            if code != last:
                out.append(f"\x1b[{code}m")
                last = code
        out.append(ch)
    return "".join(out) + "\x1b[0m"


def logo(ui, columns):
    """The name in large letters, or one line when the window is too narrow."""
    if columns >= len(LOGO[0]) + 4:
        rows = LOGO
    else:
        rows = ("◆ C O D E P A D",)
    return ["  " + (gradient(r, ui.depth, len(rows[0])) if ui.color else r) for r in rows]


def _cut(text, room):
    """Keep the end of a long path, and the start of other long text."""
    if len(text) <= room:
        return text
    return "..." + text[-(room - 3):] if os.sep in text else text[:room - 3] + "..."


def panel(ui, rows, columns):
    """A frame around rows of (label, text, colour)."""
    inner = min(columns - 5, 74)
    edge = lambda text: ui.style(text, "dim")                            # noqa: E731
    out = [edge("  ┌" + "─" * inner + "┐")]
    for label, text, colour in rows:
        text = _cut(text, max(inner - 12, 8))
        gap = " " * max(inner - 11 - len(text), 0)
        out.append(edge("  │ ") + ui.style(f"{label:<9} ", "dim") + ui.style(text, colour) + gap + edge("│"))
    out.append(edge("  └" + "─" * inner + "┘"))
    return out


def box_top(ui, title, columns):
    inner = columns - 3                  # one column stays free, so no line wraps by itself
    title = _cut(title, max(inner - 6, 8))
    return (ui.style("┌─ ", "cyan") + ui.style(title, "cyan", "bold") +
            ui.style(" " + "─" * max(inner - len(title) - 3, 0) + "┐", "cyan"))


def toolbar_parts(status):
    """The status line as (colour, text) pieces."""
    colours = ("amber", "violet", "teal", "rose")
    parts = []
    for i, piece in enumerate(status.strip().split(" | ")):
        if i:
            parts.append(("slate", "  ·  "))
        parts.append((colours[min(i, 3)], piece))
    return parts


def box_read(ui, title, status):
    """The typing box without extra packages: draw it, then put the cursor inside."""
    columns = max(width(), 30)
    line = ui.style("│", "cyan")
    foot = "".join(ui.style(text, name) for name, text in toolbar_parts(status[:columns - 2]))
    ui.raw("\n" + box_top(ui, title, columns) + "\n" +
           line + " " * (columns - 3) + line + "\n" +
           ui.style("└" + "─" * (columns - 3) + "┘", "cyan") + "\n " + foot +
           "\x1b[2A\r" + line + " " + ui.style("›", "magenta", "bold") + " ")
    try:
        text = input()
    except BaseException:
        ui.raw("\x1b[J\n")
        raise
    rows = max(1, -(-(len(text) + 4) // columns))          # lines that the typed text covered
    ui.raw(f"\x1b[{rows + 1}A\r\x1b[J")                   # take the box away again
    return text
