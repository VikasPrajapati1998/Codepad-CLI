# Changes

## 2.7.0 (23 December 2026)
- `codepad setup` installs Ollama if it is missing, starts it, and puts `codepad` on your Path. It asks which model to
  download; you can also skip that. It only does what is still missing.
- Choose your own models in `models.yaml` in your `.codepad` folder. With only one set, it does everything; an empty tier
  uses the nearest one that is set. `/model small=<name>` now saves there, and `/model small=` empties a tier.
- `INSTALLATION.md` has one command each for Windows, Linux and macOS that installs Codepad-CLI and runs the setup.
- `python -m codepad` starts Codepad-CLI, also before `codepad` is on your Path.
- An MCP server that stops right after its start is now always reported with its own last words.

## 2.6.0
- Codepad-CLI remembers a project. `/init` saves notes in `.codepad/CODEPAD.md`, the model saves lasting facts in
  `.codepad/memory.md`, and every new session reads them. Facts for all projects go to your own `.codepad` folder.
- `/memory forget` deletes saved facts, and the `autoMemory` setting turns automatic saving off.

## 2.5.0
- When the connection to a model is lost, also in the middle of an answer, Codepad-CLI asks again up to three times. A tool
  only runs after the whole answer has arrived, so none runs twice.
- An answer that was cut off by a server like vLLM is no longer taken for a complete one.
- An MCP server that stops by itself is started again when it is needed. A call that was already sent is not repeated.
- A long task is saved after every step, so `codepad -c` can go on after a closed window or a power cut.

## 2.4.4
- A hook with a wrong `timeout` now runs with 60 seconds instead of being left running and ignored.
- An MCP server that is closed while it starts no longer keeps running.
- The tests print less.

## 2.4.3
- On Windows, searches no longer follow folder junctions out of the project without asking.

## 2.4.2
Better handling of errors.
- Every error ends in a clear message. Technical details of an unexpected one go to `errors.log` in Codepad-CLI's folder.
- A full disk no longer costs you the answer, and you are told when a conversation could not be saved.
- Undo keeps your file as it is when its backup is missing. A damaged key file is no longer overwritten.
- Damaged conversations, styles and settings are skipped instead of stopping the start.
- Any error in your own tools, and odd messages from MCP servers or models, are reported and the work goes on.
- A mistyped folder such as `codepad ./projct` gives an error instead of going to the model as a question.

## 2.4.1
A security check of the whole program. If you use an earlier version, update.
- A project folder can no longer run its own code without your yes: linked folders, compiled Python files, and files
  that arrive later (for example with `git pull`) are now noticed. The trust question shows what the settings allow.
- On Windows, a `git.exe`, `python.exe` or similar inside a project is no longer started in place of the real one.
  To run a program that lies in the project folder, the model writes `.\name`.
- Permission questions show hidden characters, so what you read is what runs.
- Permission rules: `web_fetch(site)` can't be fooled by a trick address, `*` stays in one folder, `Read(./.env)` and
  `**/.env` work, and a file you deny can't be moved, edited or shown by a failed edit.
- Start-up files such as `.bashrc` and `.npmrc` are protected. The file tools can't read saved API keys.
- Piped text is only text: `@` and `!` inside it do nothing.
- Files in `~/.codepad` are private to your user on Linux and macOS.
- Wrong values in a settings file give a warning instead of a crash.

## 2.4.0
- A colourful screen: a large CODEPAD name at the start, a panel with the folder and models, coloured tool lines
  and questions.
- A typing box with a hint line under it, with or without `prompt_toolkit`.
- `prompt_toolkit` is now installed with pip, for the menus.

## 2.3.0
- Your own tools as one plain `.py` or `.js` file.
- MCP servers as files in an `mcp` folder.
- `ARCHITECTURE.md` describes how the code works.

## 2.2.0 (23 December 2026)
First release.
- Install with pip (needs no Node.js) or with npm (needs no Python: a private copy is fetched), on Windows, Linux
  and macOS. `codepad .` starts in the current folder.
- Three model tiers with automatic switching, and a step up when a model is stuck.
- Sub-agents, parallel batches and background work.
- The slash commands of Claude Code, and your own commands, skills, agents, tools, hooks and plugins.
- MCP servers (local programs and web addresses).
- Runs commands, edits files with a preview, reads PDF, Word, Excel, PowerPoint and images, searches by meaning.
- Permission rules, plan mode, undo with `/rewind`, saved conversations.
- Optional providers: vLLM, LM Studio, llama.cpp, Anthropic, OpenAI, Gemini, OpenRouter, Groq, Mistral, DeepSeek.

## 2.1.0 (23 December 2026)
- Renamed from Arjun-CLI to Codepad-CLI. The command is `codepad`; `codepad .` starts in the current folder.
- Settings, conversations and your own commands and tools move over by themselves. Old project folders (`.arjun`),
  notes (`ARJUN.md`) and tool files keep working.

## 2.0.0 (22 December 2026)
- Three model tiers with automatic switching, and a step up when a model is stuck.
- Sub-agents, parallel batches and background work.
- The slash commands of Claude Code, and your own commands, skills, agents, tools, hooks and plugins.
- MCP servers (local programs and web addresses).
- Runs commands, edits files with a preview, reads PDF, Word, Excel, PowerPoint and images, searches by meaning.
- Permission rules, plan mode, undo with `/rewind`, saved conversations.
- Optional providers: vLLM, LM Studio, llama.cpp, Anthropic, OpenAI, Gemini, OpenRouter, Groq, Mistral, DeepSeek.

## 1.0
- First version: one model, file tools, `@` attachments.
