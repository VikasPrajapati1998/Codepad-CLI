#!/usr/bin/env node
'use strict';
// Starts Codepad-CLI, which is written in Python, for people who installed it with npm.
const fs = require('fs');
const path = require('path');
const { spawn, spawnSync } = require('child_process');
const runtime = require('./runtime');

const SCRIPT = path.join(__dirname, '..', 'codepad_cli.py');
const CHECK = 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)';

function isFile(file) {
  try { return fs.statSync(file).isFile(); } catch (e) {
    try { return fs.lstatSync(file).isSymbolicLink(); } catch (e2) { return false; }   // Windows app aliases
  }
}

// Always a full path, and never from the current folder: a project must not be able to
// bring its own "python.exe" and have it started.
function which(name, sys) {
  const p = sys.platform === 'win32' ? path.win32 : path.posix;
  const here = p.resolve(sys.cwd);
  const value = sys.env.PATH || sys.env.Path || '';
  for (let dir of value.split(p.delimiter)) {
    dir = dir.replace(/^"|"$/g, '');
    if (!dir || !p.isAbsolute(dir) || p.resolve(dir) === here) continue;
    const file = p.join(dir, sys.platform === 'win32' ? name + '.exe' : name);
    if (sys.exists(file)) return file;
  }
  return null;
}

function candidates(sys) {
  if (sys.env.CODEPAD_PYTHON) return [[sys.env.CODEPAD_PYTHON]];
  const out = [];
  const add = (file, ...args) => { if (file) out.push([file, ...args]); };
  if (sys.platform === 'win32') {
    add(which('py', sys), '-3');
    add(which('python', sys));
    add(which('python3', sys));
    // Where the installers put it, for a window that was opened before Python was installed.
    const local = sys.env.LOCALAPPDATA;
    for (const base of [local && path.win32.join(local, 'Programs', 'Python'), sys.env.ProgramFiles]) {
      if (!base) continue;
      const found = sys.list(base).filter((n) => /^Python3\d+/.test(n))
        .sort((a, b) => parseInt(b.slice(7), 10) - parseInt(a.slice(7), 10));
      for (const n of found) {
        const file = path.win32.join(base, n, 'python.exe');
        if (sys.exists(file)) add(file);
      }
    }
  } else {
    add(which('python3', sys));
    add(which('python', sys));
    for (const file of ['/opt/homebrew/bin/python3', '/usr/local/bin/python3', '/usr/bin/python3']) {
      if (sys.exists(file)) add(file);
    }
  }
  return out;
}

function findPython(sys) {
  return candidates(sys).find((c) => sys.works(c)) || null;
}

async function getPython(sys) {
  // A Python on the computer is used first; then the private copy; only then is one downloaded.
  const python = findPython(sys);
  if (python) return python;
  if (sys.env.CODEPAD_PYTHON) {
    sys.say(`CODEPAD_PYTHON is "${sys.env.CODEPAD_PYTHON}", which is not a working Python 3.9 or later.`);
    return null;
  }
  const own = sys.privatePython();
  if (own && sys.works([own])) return [own];
  if (!sys.env.CODEPAD_NO_DOWNLOAD) {
    try {
      return [await sys.install()];
    } catch (e) {
      sys.say(`Codepad-CLI could not get Python: ${e.message}.`);
      sys.say('Check the internet connection and run codepad again.');
    }
  }
  sys.say('Or install Python 3.9 or later yourself from https://www.python.org/downloads/');
  return null;
}

function realSystem() {
  const sys = {
    platform: process.platform,
    env: process.env,
    cwd: process.cwd(),
    exists: isFile,
    list: (dir) => { try { return fs.readdirSync(dir); } catch (e) { return []; } },
    works: ([file, ...args]) =>
      spawnSync(file, [...args, '-c', CHECK], { stdio: 'ignore', timeout: 20000 }).status === 0,
    say: (text) => process.stderr.write(text + '\n'),
    privatePython: () => runtime.program(runtime.target(runtime.folder())),
    install: () => runtime.install({ say: sys.say, works: sys.works, which: (name) => which(name, sys) }),
  };
  return sys;
}

async function main() {
  const python = await getPython(realSystem());
  if (!python) { process.exitCode = 1; return; }
  const [file, ...first] = python;
  process.env.CODEPAD_NODE = process.env.CODEPAD_NODE || process.execPath;     // for your .js tools
  const child = spawn(file, [...first, SCRIPT, ...process.argv.slice(2)], { stdio: 'inherit' });
  // Ctrl+C reaches Python by itself and stops the model there. Node must not leave first.
  process.on('SIGINT', () => {});
  for (const name of ['SIGTERM', 'SIGHUP']) process.on(name, () => child.kill(name));
  child.on('error', (e) => { process.stderr.write(`Could not start ${file}: ${e.message}\n`); process.exitCode = 1; });
  child.on('exit', (code, signal) => process.exit(signal ? 1 : code));
}

module.exports = { which, candidates, findPython, getPython };
if (require.main === module) {
  main().catch((e) => { process.stderr.write(`Codepad-CLI could not start: ${e.message}\n`); process.exitCode = 1; });
}
