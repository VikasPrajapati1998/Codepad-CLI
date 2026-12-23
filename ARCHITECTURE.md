# How Codepad-CLI works

Codepad-CLI is one program written in Python (3.9 or newer). It runs on the standard library alone; `prompt_toolkit` (installed with
pip, for the menus) and `pypdf` (optional, for PDF files) add to it. npm is a second way to install the same program, not a second program.

## From `codepad .` to an answer

```
pip install:  codepad ─────────────────────────────┐
npm install:  codepad (bin/codepad.js) finds or     ├─> codepad/main.py ─> App ─> Agent ─> Models ─> Provider
              downloads a Python, then starts it ───┘       options        setup    loop      tiers      HTTP
                                                                                     │
                                                                                     └─> tools ─> Permissions
```

1. `main.py` reads the options, creates the `App` and runs one prompt (`-p`) or the interactive screen.
2. `App` checks folder trust, loads the settings, loads your commands, skills, agents and tools, starts the MCP
   servers and finds the models.
3. A line starting with `/` goes to `commands.py`. Anything else goes to `App.turn`, which attaches the `@` files,
   runs the hooks and picks a model.
4. `Agent.run` repeats: make room in the context, ask the model, run the tools it asked for, until it answers.
5. The conversation is saved after every turn.

## The files

| File | What is in it |
|---|---|
| `bin/codepad.js`, `bin/runtime.js` | The npm launcher: find Python, or download a pinned private copy and check its SHA-256 |
| `codepad_cli.py` | Start point for running from a downloaded folder |
| `codepad/main.py` | Command line options, one-shot mode, the interactive loop |
| `codepad/bootstrap.py` | `codepad setup`: installs Ollama if missing, pulls the models you chose, puts `codepad` and `ollama` on Path |
| `codepad/model_file.py` | Reads and writes `models.yaml`, which says what model each tier uses |
| `codepad/__main__.py` | Lets `python -m codepad` start the program before `codepad` is on Path |
| `codepad/app.py` | Ties everything together: a turn, sub-agents, `/batch`, background agents |
| `codepad/agent.py` | The agent loop, used by the main chat and by every sub-agent |
| `codepad/models.py` | Model tiers, automatic routing, stepping up, token counts |
| `codepad/providers.py` | Ollama, OpenAI-style (vLLM and others), OpenAI Responses and Anthropic requests |
| `codepad/net.py` | HTTP and streaming |
| `codepad/tools.py` | The built-in tools: files, search, commands, web, to-do list, sub-agents |
| `codepad/toolkit.py` | `@tool` and the parameter description made from a Python function |
| `codepad/extensions.py` | Your commands, skills, agents, tools, plugins and hooks |
| `codepad/js_tool.js` | Loads and runs one JavaScript tool in Node.js |
| `codepad/mcp.py` | MCP client, for local programs and web servers |
| `codepad/permissions.py` | What may run without asking, and what is refused |
| `codepad/config.py` | Settings and folder trust |
| `codepad/session.py` | Saved conversations and `/rewind` checkpoints |
| `codepad/memory.py` | What is remembered about a project and about you |
| `codepad/files.py` | `@` mentions, images, PDFs, file search |
| `codepad/commands.py` | The `/` commands |
| `codepad/prompts.py` | The instructions sent to the model |
| `codepad/ui.py`, `codepad/util.py` | Screen input and output; shared helpers |
| `codepad/theme.py` | Colours, the large name, the start screen and the typing box |

## Choosing a model

There are three tiers: `small`, `medium` and `large`. `models.route` scores the request with simple rules. When the
rules are not sure, the small local model judges it. A short follow-up ("continue") keeps the last tier. During a turn,
`Agent` moves one tier up when tool calls keep failing, the model repeats itself or it answers with nothing. A tier
that doesn't work on your computer is skipped. `/model` pins one model and switches all of this off.

## Sub-agents, batch and background work

A sub-agent is another `Agent` with its own conversation, tool list and tier. It can't start more sub-agents.
`App.run_agents` runs several in threads (the `maxParallel` setting); their permission questions are asked on the main
screen, one at a time. `/batch` first studies the project, asks a model to split the work into units with their
files, then runs units in parallel unless they share a file.

## Keeping the context small

Before each request `Agent.fit` estimates the size. Past the `autoCompact` share of the context it first removes old
tool output, then replaces older messages with a summary.

## Where your own additions come from

`Extensions.folders()` returns, in order, the enabled plugins, `~/.codepad` and the trusted project's `.codepad`.

| Folder | Loaded by | Becomes |
|---|---|---|
| `tools/*.py` | imported into Codepad-CLI's Python | a tool per `@tool` function, or one from `run` |
| `tools/*.js`, `.mjs`, `.cjs` | `js_tool.js`, once to describe it and once for each call | a tool |
| `tools/*.json` | its `command`, with the arguments on standard input | a tool in any language |
| `mcp/*` and `mcp.json` | `mcp.py` | the server's tools, named `mcp__server__tool` |
| `agents/*.md`, `commands/*.md`, `skills/*/SKILL.md` | read as text | sub-agents, `/` commands, skills |

A JavaScript tool gets its arguments as JSON on standard input and writes its result to a temporary file, so anything
it prints can't be mistaken for the result. Scripts that a `.json` tool names with `${TOOL_DIR}` are not loaded as
tools of their own, and neither are files starting with `_`.

## Safety

- **Folder trust** (`config.py`): a project's `.codepad` and `.mcp.json` can run programs, so they are loaded only
  after you say yes, and asked about again when any file in them changes, also while Codepad-CLI runs (`current`).
  Codepad-CLI's own changes to them go through `own_change`, which never approves anything else that changed.
- **Programs** (`util.find_program`, `util.shell_env`): Windows looks for a program in the current folder first, so
  programs are started by their full path and never from the project.
- **Questions** show text through `util.visible`, which writes hidden characters as codes. Other output uses `clean`.
- **Permissions** (`permissions.py`): deny rules come first; reading is free; changes, commands, web pages and paths
  outside the project are asked about, depending on the permission mode. Dangerous commands and protected paths are
  asked about even when a general rule would allow them.
- A tool of yours is asked about unless it says it only reads (`READ_ONLY`, `readOnly`, `read_only`). That is its own
  claim, so only add tools you have read.
- Your tool code itself is a normal program on your computer. The permission question is about whether to run it, not
  about what it does once running.
- Sending data to a model that is not on your computer or network needs your approval.

## Data

Everything of yours is in `~/.codepad` (or the folder in `CODEPAD_HOME`): settings, trust, keys, sessions and
checkpoints, plugins and the folders above. `memory.py` looks after what is kept between
sessions: `.codepad/CODEPAD.md` and `.codepad/memory.md` in a project, and `CODEPAD.md` and `memory.md` in your own
folder. They are sent with every request, cut to 12,000 and 4,000 characters. The model writes the project's files only
through two tools, `save_project_notes` (asks like any edit) and `remember` (shown; it asks first for all-project facts,
and after web pages or MCP results were read). Sub-agents have neither tool. Text that looks like a password or key is
refused, and nothing is read from or written to a `.codepad` folder that is not trusted.

## Errors

`ToolError`, `ModelError`, `McpError` and `HttpError` carry a message for the user. An error in a tool goes back to the
model as the tool's result. Any other error is a bug: `main` shows one line and `util.log_error` keeps the details.

Only what can't do harm twice is repeated. `Provider.chat` asks the model again after a lost connection (`HttpError.lost`),
because tools run after the complete answer. A tool call is never repeated: `mcp.Server.ask` starts a stopped server
again *before* it sends a request, and only an HTTP request that never reached the server (`HttpError.unsent`) goes out again.

## Tests

`python -m unittest discover -s tests`. `tests/test_security.py` holds one test for each way
around the user that was found. `tests/test_errors.py` breaks things on purpose. `tests/test_bootstrap.py` covers `codepad setup` with every install, download and Path change replaced by a stand-in. The tests use stand-in model and MCP servers, so they need no models and no
internet. Tests for JavaScript tools are skipped when Node.js is not installed.
