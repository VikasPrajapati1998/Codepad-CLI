"""For your own tools. Put a .py file in .codepad/tools or ~/.codepad/tools:

    from codepad.toolkit import tool

    @tool
    def word_count(path: str) -> str:
        "Count the words in a text file."
        return str(len(open(path, encoding="utf-8").read().split()))

Use @tool(read_only=True) for a tool that changes nothing, so that Codepad-CLI doesn't ask each time.
"""
import inspect
import typing

FOUND = []
TYPES = {str: "string", int: "integer", float: "number", bool: "boolean", list: "array", dict: "object"}


def _type(annotation):
    origin = typing.get_origin(annotation)
    if origin is typing.Union:
        rest = [a for a in typing.get_args(annotation) if a is not type(None)]
        return _type(rest[0]) if rest else {"type": "string"}
    if (origin or annotation) is list:
        args = typing.get_args(annotation)
        return {"type": "array", "items": _type(args[0]) if args else {"type": "string"}}
    if origin is typing.Literal:
        return {"type": "string", "enum": [str(a) for a in typing.get_args(annotation)]}
    return {"type": TYPES.get(origin or annotation, "string")}


def schema_for(fn):
    """JSON Schema from a function's parameters and type hints."""
    try:
        hints = typing.get_type_hints(fn)
    except Exception:
        hints = {}
    props, required = {}, []
    for name, p in inspect.signature(fn).parameters.items():
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        props[name] = _type(hints.get(name, str))
        if p.default is p.empty:
            required.append(name)
    return {"type": "object", "properties": props, "required": required}


def tool(fn=None, *, name=None, description=None, read_only=False):
    def register(f):
        FOUND.append({"name": name or f.__name__, "description": description or inspect.getdoc(f) or f.__name__,
                      "parameters": schema_for(f), "fn": f, "read_only": read_only})
        return f
    return register(fn) if callable(fn) else register
