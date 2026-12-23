# Installation

Each section below has one command that fetches Codepad-CLI straight from
`git@github.com:VikasPrajapati1998/Codepad-CLI.git` over SSH and installs it. The `codepad` command is then available
in any folder. For other install routes (npm, ZIP download, no install), see [README.md](README.md#install).

## Requirements

| Needed | Why |
|---|---|
| [Git](https://git-scm.com/downloads) | the install command clones the repository |
| An SSH key added to your GitHub account | the repository address uses SSH. Test it with `ssh -T git@github.com` |
| Python 3.9 or later | Codepad-CLI is a Python program |
| [Homebrew](https://brew.sh) (macOS only) | installs `git`, `pipx` and, if it is missing, Ollama |

You don't need to install [Ollama](https://ollama.com) or any models first: the command does it.

## What the command does

Each command below installs Codepad-CLI and then runs `codepad setup`, which:

1. looks for Ollama and, if it is missing, downloads and installs it (the installer from ollama.com on Windows, the
   official install script on Linux, Homebrew on macOS);
2. starts the Ollama server if it is not running;
3. asks which model you want. Type a name such as `qwen3:4b` to use that one for everything, type `recommended` for the
   suggested set (several GB), or press Enter to download none now;
4. puts `codepad` (and `ollama`, if needed) on your Path, so it works in every new Command Prompt or terminal.

Run `codepad setup` again at any time; it only does what is still missing.

## Choose the models later

Your choice is in `models.yaml` in your `.codepad` folder (`C:\Users\<you>\.codepad` on Windows, `~/.codepad` on Linux
and macOS). Every line may stay empty or be `null`:

```yaml
small:
medium: qwen3:4b
large:
embed:
```

With one model set, that model does everything. Add others later, then run `codepad setup` to download them. Inside
Codepad-CLI, `/model large=<name>` changes the same file and `/models` lists what is installed.

## Windows (Command Prompt)

```bat
py -m pip install "codepad-cli[full] @ git+ssh://git@github.com/VikasPrajapati1998/Codepad-CLI.git" && py -m codepad setup
```

If `py` is not recognized, use `python` in its place.

## Linux (terminal)

Plain pip refuses to install programs on current Linux distributions, so this uses `pipx`.

```sh
sudo apt install -y git pipx && pipx install "codepad-cli[full] @ git+ssh://git@github.com/VikasPrajapati1998/Codepad-CLI.git" && ~/.local/bin/codepad setup
```

On a distribution without apt, install `git` and `pipx` with its package manager first. Ollama's installer asks for your
password (sudo).

## macOS (Terminal)

```sh
brew install git pipx && pipx install "codepad-cli[full] @ git+ssh://git@github.com/VikasPrajapati1998/Codepad-CLI.git" && ~/.local/bin/codepad setup
```

## Start it

Open a new terminal (so the Path change is seen), go to your project folder and run:

```sh
codepad .
```

`codepad doctor` checks the setup.

## Update

Run the same install command again, adding `--force-reinstall --no-cache-dir` for pip, or `--force` for pipx.

## Remove

| Installed with | Command |
|---|---|
| pip (Windows) | `py -m pip uninstall codepad-cli` |
| pipx (Linux, macOS) | `pipx uninstall codepad-cli` |

Your settings in `.codepad` in your user folder stay.
