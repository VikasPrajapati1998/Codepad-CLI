# Codepad-CLI

A coding agent for your terminal that works like Claude Code and runs on your own Ollama models.
Free and open source (MIT). Needs Ollama, plus either Python or Node.js.

## Install
Codepad-CLI is a Python program. Install it with **npm** if you have Node.js, or with **pip** if you have Python. You
never need both, and either way you get the same `codepad` command on Windows, Linux and macOS. Install
[Ollama](https://ollama.com) and your models first (see the table below). Use one route, not both.

These install straight from [this repository](https://github.com/VikasPrajapati1998/Codepad-CLI). Git is not needed.
To install over SSH with git instead, see [INSTALLATION.md](INSTALLATION.md).

### With npm (you have Node.js 14.14 or later)
```sh
npm install -g https://github.com/VikasPrajapati1998/Codepad-CLI/archive/refs/heads/main.tar.gz
```
Python is not needed: if none is found, the first `codepad` downloads a private copy. On Linux or macOS, if npm reports
a permission error, put `sudo` in front.

### With pip (you have Python 3.9 or later)
Node.js is not needed.

Windows:
```bat
py -m pip install "codepad-cli[full] @ https://github.com/VikasPrajapati1998/Codepad-CLI/archive/refs/heads/main.zip"
```
If Windows then says `codepad` is not recognized, see [If `codepad` is not found](#if-codepad-is-not-found).

Linux (Ubuntu) and macOS don't let plain pip install programs, so use `pipx`:
```sh
sudo apt install pipx      # Ubuntu. On macOS: brew install pipx
pipx ensurepath            # then open a new terminal
pipx install "codepad-cli[full] @ https://github.com/VikasPrajapati1998/Codepad-CLI/archive/refs/heads/main.zip"
```

### From a downloaded ZIP
On GitHub, click **Code > Download ZIP**, extract it, and open a terminal in the extracted folder. Then use one of:

| You have | Commands |
|---|---|
| Node.js | `npm pack`, then `npm install -g ./codepad-cli-2.7.0.tgz` |
| Python, Windows | `py -m pip install ".[full]"` |
| Python, Linux or macOS | `pipx install ".[full]"` |
| Windows, to run it without installing | double-click `start-codepad.bat`, or add the folder to your Path and run `codepad .` (needs Python) |

### Start it
Go to your project folder and run `codepad .` (or just `codepad`). `codepad doctor` checks the setup. `codepad setup` installs Ollama if it is missing, downloads the models
you choose (or none) and puts `codepad` on your Path; it is safe to run again.

**Update:** run the install command again; add `--force-reinstall --no-cache-dir` for pip, or `--force` for pipx.
**Remove:** `npm uninstall -g codepad-cli`, `py -m pip uninstall codepad-cli` or `pipx uninstall codepad-cli`.
Your settings in `.codepad` in your user folder stay.

**What happens to Python with npm.** If the computer has Python 3.9 or later, `codepad` uses it. If not, the first
start downloads a private copy just for Codepad-CLI (20 to 35 MB, checked against a fixed checksum, from the free
[python-build-standalone](https://github.com/astral-sh/python-build-standalone) project) and adds menus, history and
PDF reading. It needs internet once and no administrator rights, and it changes nothing else on the computer. It is
kept in `%LOCALAPPDATA%\codepad-cli` on Windows and `~/.codepad-runtime` on Linux and macOS; delete that folder to
remove it. Set `CODEPAD_NO_DOWNLOAD=1` to forbid the download, `CODEPAD_PYTHON` to choose a Python yourself, or
`CODEPAD_PYTHON_MIRROR` to download from a copy inside your company. Behind a company proxy, set `HTTPS_PROXY` first.

If `codepad` uses a Python you already had, the colours and the typing box work as they are. Menus, history and PDF
reading need two free packages:
`py -m pip install prompt_toolkit pypdf` (Windows), `sudo apt install python3-prompt-toolkit python3-pypdf` (Ubuntu),
or `python3 -m pip install --user --break-system-packages prompt_toolkit pypdf` (macOS with Homebrew).

**Using the folder without installing?** If you later install with npm or pip, take the folder out of your Path, so that
only one `codepad` is found.

## If `codepad` is not found
"`codepad` is not recognized" (Windows) or "command not found" (Linux, macOS) means the terminal doesn't look in the
folder that holds `codepad`. That list of folders is called Path. After npm or pipx it is usually set already.

**First:** close the terminal and open a new one. An open window doesn't see a new Path. If it still fails, find your
system and install route below.

### Windows (Command Prompt or PowerShell)
Find the folder:

| Installed with | How to find the folder |
|---|---|
| npm | run `npm prefix -g`. It is usually `C:\Users\<you>\AppData\Roaming\npm` |
| pip | run `py -c "import sysconfig as s; print(s.get_path('scripts')); print(s.get_path('scripts','nt_user'))"` and use the one of the two folders that contains `codepad.exe` |
| pipx | run `py -m pipx ensurepath`. It adds the folder for you, so you can skip the steps below |
| no install | the extracted `Codepad-CLI` folder, the one that contains `codepad.bat` |

Add it to Path:
1. Press the Windows key, type `environment variables`, and open **Edit environment variables for your account**.
2. Under **User variables**, select **Path** and click **Edit**.
3. Click **New**, paste the folder, and click **OK** on both windows.
4. Open a new terminal and run `where codepad`. It should print one file.

**PowerShell says "running scripts is disabled on this system"** (npm installs): type `codepad.cmd .` instead. Or allow
local scripts for your user, which is a Windows security setting:
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

**`py` is not recognized:** use `python` in its place. If that fails too, install Python again and tick
**Add python.exe to PATH**.

### Linux (bash)
| Installed with | Run once |
|---|---|
| npm | `echo "export PATH=\"$(npm prefix -g)/bin:\$PATH\"" >> ~/.bashrc` |
| pipx | `pipx ensurepath` |
| pip inside a virtual environment | activate it before you use `codepad`: `source <folder>/bin/activate` |
| no install | in the extracted folder: `echo "alias codepad='python3 \"$PWD/codepad_cli.py\"'" >> ~/.bashrc` |

Then open a new terminal and check with `command -v codepad`.

### macOS (Terminal, zsh)
The same as Linux, with `~/.zshrc` in place of `~/.bashrc`:

| Installed with | Run once |
|---|---|
| npm | `echo "export PATH=\"$(npm prefix -g)/bin:\$PATH\"" >> ~/.zshrc` |
| pipx | `pipx ensurepath` |
| no install | in the extracted folder: `echo "alias codepad='python3 \"$PWD/codepad_cli.py\"'" >> ~/.zshrc` |

**Two copies installed?** `where codepad` (Windows) or `which -a codepad` (Linux, macOS) should list only one. Remove the
others, or take the extracted folder out of your Path.

## Which model does what
| Tier | Same idea as | Suggested model | Used for |
|---|---|---|---|
| small | Haiku | `granite4.2:3b` | questions, tiny edits, searching |
| medium | Sonnet | `nemotron-3.5-bolt:e2b` | normal coding |
| large | Opus | `nemotron-3.5-bolt:e4b` | many files, design, hard debugging, images |
| search | | `embeddinggemma-2:740m` | search by meaning (falls back to `granite-embedding:278m`) |

Codepad-CLI picks a tier for each message and shows its choice and the reason. When the wording is unclear, the small model
decides. If a model gets stuck, Codepad-CLI moves one tier up. If a model doesn't fit in memory, it uses a smaller one.

- `/model` shows the choice; `/model large` (or `opus`) fixes it; `/model auto` goes back to automatic.
- `/model small=qwen3:4b` changes the model of a tier (install it first with `ollama pull`); `/model small=` empties it.
- `/router rules` decides without asking the small model. This is faster when only one model fits in memory.

### Choose your own models
You don't need the suggested models. Name yours in `models.yaml` in your `.codepad` folder
(`C:\Users\<you>\.codepad\models.yaml`, or `~/.codepad/models.yaml`). `codepad setup` creates it:
```yaml
small:
medium: qwen3:4b
large: null
embed:
```
- **One model set:** it does everything, as above.
- **Some set:** an empty tier uses the nearest one that is set, a smaller one first.
- **None set:** Codepad-CLI picks from the models that Ollama has.

Add others whenever you like. `codepad setup` downloads the ones that are missing, and `/models` reads the file again
without a restart. `/model small=<name>` changes the same file.

Memory: the large model alone needs about 8 GB or more. With 16 GB, Codepad-CLI unloads the models it loaded when the large
one doesn't fit, so switching tiers can take a while. `/config maxParallel=1` helps if parallel agents fail.

## Everyday use
`codepad .` opens with the CODEPAD name, your folder and models, and a box to type in. The line under the box shows
the permission mode, the model and how full the context is. Set `NO_COLOR=1` for no colours.

| Type | Result |
|---|---|
| `explain @app.py` | attach a file; also `@folder`, `@src/*.py`, `@app.py#L10-40`, `@"my file.txt"`, images, PDF, Word, Excel, PowerPoint |
| `@explore where is the login?` | use a sub-agent |
| `@server:uri` | attach a resource from an MCP server |
| `/` | see all commands |
| `!dir` | run a command yourself |
| `# use tabs` | add a note to the project's `CODEPAD.md`, which is read at every start |
| `"""` | start and end a message with several lines |
| Ctrl+C | stop the model |

Commands to know: `/help`, `/init`, `/plan`, `/diff`, `/rewind` (undo files and messages), `/resume`, `/compact`,
`/code-review`, `/debug`, `/commit`, `/goal`, `/loop`, `/config`, `/doctor`.

## What Codepad-CLI remembers
A model starts every session empty. Codepad-CLI gives it what it saved before, so it doesn't have to study the whole
project again. It still reads a file when it works on it.

| File | What is in it | Who writes it |
|---|---|---|
| `.codepad/CODEPAD.md` in the project | what the project is, its main files, how to run and test it | `/init` (it shows you the text first) and `# note` |
| `.codepad/memory.md` in the project | facts learned while working | the model, and each one is shown |
| `CODEPAD.md` in your `.codepad` folder | your notes for all projects | you, with `#! note` |
| `memory.md` in your `.codepad` folder | how you like to work, in all projects | the model, only after you say yes |

Run `/init` once in a project. `/memory` shows what is read at the start, `/memory forget` deletes this project's saved
facts and `/memory forget all` also those for all projects. `/config autoMemory=false` stops the model saving facts.
Small local models don't always save a fact by themselves; `/init` and `# note` always work. Scripts (`-p`) don't
save facts, and after a web page or an MCP server was read, Codepad-CLI asks before it saves one. Text that looks like
a password or key is refused, but check the files yourself: not every secret can be recognised.

If the project already has a `CODEPAD.md` in its main folder, that file stays in use. `.codepad/.gitignore` keeps
`memory.md` out of git; `CODEPAD.md` can be shared, so read it before you push. If you edit these files yourself, or get
someone else's, Codepad-CLI asks whether you trust the folder before it reads them.

## Sub-agents and batch
- The model starts sub-agents itself (`explore`, `plan`, `review`, `general`), each on a tier that fits its task.
- `/batch <big task>` studies the project, splits the work, shows you the parts, then runs them in parallel. Parts that
  change the same file run one after the other.
- `/batch run tasks.txt` or `codepad --batch tasks.txt` runs one task per line.
- `/background <task>` works while you keep typing. `/tasks` shows it.
- Two agents run at once. `/config maxParallel=4` changes that. Ollama may still queue them if memory is short.

## Other models (optional)
Ollama is the default. Nothing is sent outside your computer unless you choose another provider, and Codepad-CLI asks first.
Paid providers charge you directly.

| Provider | How |
|---|---|
| vLLM | `/model vllm/<model>` (server at `http://127.0.0.1:8000/v1`) |
| LM Studio, llama.cpp | `/model lmstudio/<model>`, `/model llamacpp/<model>` |
| Anthropic | `/login anthropic`, then `/model anthropic/claude-sonnet-5-6` |
| OpenAI | `/login openai`, then `/model openai/<model>` |
| Gemini, OpenRouter, Groq, Mistral, DeepSeek | `/login <name>`, then `/model <name>/<model>` |

`/models <provider>` lists its models. You can mix them: `/model large=anthropic/claude-opus-5-6`.
Keys are stored as plain text in `credentials.json` in Codepad-CLI's folder. You can use environment variables such as
`ANTHROPIC_API_KEY` instead.

vLLM must be started with tool calling: `--enable-auto-tool-choice --tool-call-parser <parser for your model>`.

Any other OpenAI-compatible server goes in `C:\Users\<you>\.codepad\settings.json`:
```json
{"providers": {"office": {"kind": "chat", "baseUrl": "http://192.168.1.5:8000/v1", "apiKeyEnv": "OFFICE_KEY"}}}
```

How the code is organised and how a request flows through it is in [ARCHITECTURE.md](ARCHITECTURE.md).

## Add your own
Save one file in the right folder, then type `/reload-skills` (or start `codepad` again).

The folders are in `C:\Users\<you>\.codepad` on Windows and `~/.codepad` on Linux and macOS (for all your projects),
or in `.codepad` inside a project (for that project only). Codepad-CLI creates the ones in your home folder.

| To add | Folder | File to save | Or let Codepad write an example |
|---|---|---|---|
| Tool | `tools/` | `name.py` or `name.js` | `/tools new name` (add `--js` for JavaScript) |
| MCP server | `mcp/` | `name.py`, `name.js` or `name.json` | `/mcp add ...` writes to `mcp.json` instead |
| Sub-agent | `agents/` | `name.md` | `/agents new name` |
| `/` command | `commands/` | `name.md` | `/commands new name` |
| Skill | `skills/name/` | `SKILL.md` | `/skills new name` |
| Plugin (several of the above) | `plugins/` | a folder | `/plugin install <folder or git address>` |

Add `--project` to a `new` command to put the file in the project.

### A tool in Python
`tools/word_count.py`. The file name is the tool name, and the function must be called `run`:
```python
"""Count the words in a text file."""
READ_ONLY = True      # it changes nothing, so Codepad doesn't ask before using it


def run(path: str) -> str:
    return str(len(open(path, encoding="utf-8").read().split()))
```
For several tools in one file, mark each function with `@tool` (`from codepad.toolkit import tool`).

### A tool in Node.js
`tools/word_count.js`. It needs Node.js, and no `.json` file:
```js
const fs = require('fs');

module.exports = {
  description: 'Count the words in a text file.',
  parameters: { path: 'string' },     // end a type with ? to make it optional
  readOnly: true,
  async run({ path }) {
    return String(fs.readFileSync(path, 'utf8').split(/\s+/).filter(Boolean).length);
  },
};
```
`.mjs` files and `export default` work too. `parameters` can also be a full JSON schema. A tool may use npm packages:
run `npm install <package>` in the `.codepad` folder. A tool is stopped after 120 seconds; `timeout: 600` changes that.

A tool in any other language is a `.json` file with `name`, `description`, `parameters` and `command`. It gets its
arguments as JSON on standard input. Files starting with `_` are helpers and are not loaded as tools.

### An MCP server
Put the server program in `mcp/` (`weather.py` or `weather.js`) and it starts with Codepad-CLI. For a server you don't
have as a file, or one that needs its own program or settings, save `mcp/weather.json`:
```json
{"command": "npx", "args": ["-y", "some-mcp-server"], "env": {"API_KEY": "${WEATHER_KEY}"}}
```
or `{"url": "https://host/mcp", "headers": {"Authorization": "Bearer ${WEATHER_KEY}"}}` for a web server.
`${SERVER_DIR}` means the `mcp` folder. A `.py` server runs with the same Python as Codepad-CLI, so if it needs
packages you installed somewhere else, use a `.json` file that names that Python. `/mcp` lists the servers. To remove
one that is a file, delete the file. `mcp.json` and `.mcp.json` still work, and `/mcp add` writes to them:
```
/mcp add files npx -y @modelcontextprotocol/server-filesystem D:\Data
/mcp add --header "Authorization: Bearer KEY" name https://host/mcp
```

Files in a project's `.codepad` run code on your computer, so Codepad-CLI loads them only after you say you trust that
folder, and asks again when they change.

### Commands and more
A command is a text file. `$ARGUMENTS` is what you type after it:
```markdown
---
description: Explain a file simply
model: small
---
Explain this file for a beginner: @$ARGUMENTS
```

`/import claude` brings over your `CLAUDE.md`, commands, skills, agents and MCP servers from Claude Code.

Hooks run a command at set moments (`SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `Stop`,
`SessionEnd`). Exit code 2 blocks the action:
```json
{"hooks": {"PreToolUse": [{"matcher": "run_command", "hooks": [{"type": "command", "command": "python check.py"}]}]}}
```

## Permissions
Codepad-CLI asks before it changes a file, runs a command, opens a web page or leaves the project folder.
- Shift+Tab or `/mode`: ask, accept edits, or plan (change nothing).
- `/permissions allow run_command(git status:*)` stops the question for that command. `deny` always wins.
- A new project's own settings, tools, servers and `CODEPAD.md` load only after you say that you trust the folder. If
  those files change later, Codepad-CLI asks again. Links that lead out of `.codepad` are not followed.
- `deny read_file(.env)` hides a file from the file tools and searches. `*` stays inside one folder, `**` spans folders.
- Files that run by themselves (`.git`, `.vscode`, `.bashrc` and similar) are always asked about.
- On Windows, a program in the project folder runs only when it is written as `.\name`, never in place of a real one.
- Commands run with your own Windows rights; there is no sandbox. A `deny` rule on a file doesn't stop a command you
  approve from reading it. Read a command before you say yes.

## In scripts
```bat
codepad -p "summarise @README.md"
git diff | codepad -p "review this"
codepad -p "fix the tests" --permission-mode acceptEdits --allowed-tools "run_command(pytest:*)"
codepad -p "list the functions" --output-format json
codepad -c
```
Piped input is only read as text: commands and `@` files inside it do nothing. `codepad --help` lists all options.

## Claude Code commands that work differently
These need Anthropic's accounts, cloud or apps. Codepad-CLI answers each one with the reason and what to use instead.

| Command | Use instead |
|---|---|
| `/chrome`, `/claude-in-chrome` | `/mcp add playwright npx -y @playwright/mcp` |
| `/schedule` | `/loop`, or Windows Task Scheduler with `codepad -p "..."` |
| `/ultrareview`, `/ultraplan` | `/code-review`, `/plan` |
| `/big-bets`, `/workflows`, `/workflow-authoring` | `/batch` |
| `/artifacts`, `/artifact-capabilities`, `/artifact-diagramming`, `/design-sync`, `/design-login` | `/design`, `/slides`, `/whiteboard`, `/dataviz` (local HTML files) |
| `/ide` | run Codepad-CLI in your editor's terminal |
| `/voice` | Windows dictation (Win+H) |
| `/install-github-app` | `/ship`, `/autofix-pr` with the free `gh` program |
| `/install-slack-app` | a Slack MCP server |
| `/auto-mode-setup`, `/claude-approvals` | `/permissions` |
| `/setup-bedrock`, `/setup-vertex` | `/login` |
| `/teleport`, `/desktop` | `/resume`, `/export` |
| `/project`, `/access`, `/eval-builder`, `/advisor` | `/cd`, `/status`, `/code-review`, `/model large` |
| `/upgrade`, `/usage-credits`, `/rate-limit-options`, `/passes`, `/tags` | not needed: Codepad-CLI is free |
| `/heapdump`, `/powerup` | `/doctor`, `/help` |
| `/remote-control`, `/remote-env`, `/web-setup`, `/mobile`, `/tui`, `/vim`, `/scroll-speed`, `/radio`, `/stickers`, `/buddy` | nothing |

## Limits
- Small local models make more mistakes than Claude. Check each change. `/rewind` undoes what the file tools did, but
  not what commands did.
- No web search is built in. `web_fetch` reads an address you give; a search MCP server adds searching.
- MCP servers that need a browser sign-in (OAuth) or the old SSE transport don't work.
- The context is 16,384 tokens by default. `/config context=32768` raises it and needs more memory.

## When something fails
- **The model server is gone or the answer is cut off:** Codepad-CLI asks again after 1, 3 and 6 seconds. If that doesn't help,
  it stops with a message. The conversation is kept: type `continue` when the server is back.
- **An MCP server stops:** it is started again when it is needed, at most 3 times in 10 minutes, and not if its files
  changed. A call that was already sent is not repeated, because it may have done its work.
- **The window is closed in the middle of a task:** `codepad -c` goes on from the last finished step.

## Problems
| Problem | Fix |
|---|---|
| `python` is not recognized | Install Python and tick "Add to PATH", or put the full path in the `.bat` files |
| Cannot reach Ollama | Open the Ollama app |
| "Unexpected problem" | The details are in `errors.log` in Codepad-CLI's folder (`.codepad` in your user folder) |
| Slow start of each answer | Models are being swapped in memory: `/router rules`, or `/model medium` |
| An answer forgets the beginning | `/context`, then `/compact` or a larger context |

Tests: `python -m unittest discover -s tests`

To build the two install files yourself: `python -m pip wheel . --no-deps -w dist` and `npm pack`. They can be attached to a release on the
repository's Releases page.
