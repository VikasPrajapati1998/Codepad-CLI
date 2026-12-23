'use strict';
// A private copy of Python for computers that have none. It comes from the python-build-standalone
// project (free, open source), needs no administrator rights and changes nothing else on the computer.
const crypto = require('crypto');
const fs = require('fs');
const https = require('https');
const os = require('os');
const path = require('path');
const { spawnSync } = require('child_process');

const TAG = '20261215';
const VERSION = '3.12.16';
const BASE = `https://github.com/astral-sh/python-build-standalone/releases/download/${TAG}`;
// The download is only used when it matches the checksum written here.
const BUILDS = {
  'win32-x64': ['x86_64-pc-windows-msvc', '51ce1061f62891598a63d3adefd55d4e6381ac82f2d2dbc7fe352511789831da'],
  'win32-arm64': ['aarch64-pc-windows-msvc', '64477f2573a4acc1c61310ea50e5d02320da04c0529a61e1f93bc52325b53fcc'],
  'darwin-x64': ['x86_64-apple-darwin', 'c6383b7e07bfda82bde259e716b1a66b57e794601bc883c4a60a14d5685fa995'],
  'darwin-arm64': ['aarch64-apple-darwin', '608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255'],
  'linux-x64': ['x86_64-unknown-linux-gnu', '482ab7e324d42b0701f9ae88a8a86e9591b84a9a89d69e91d760796474609aad'],
  'linux-arm64': ['aarch64-unknown-linux-gnu', '377068f63325422b75679c9c1b3f9a73d5630ea545b289cfe4bc6b969dfd1c20'],
  'linux-x64-musl': ['x86_64-unknown-linux-musl', '0bc65be3823c51ce2d078b2c78dde841df212459401ce25a693ae7a61e1256ce'],
  'linux-arm64-musl': ['aarch64-unknown-linux-musl', '0525034afb43d2d55d1b56c6b8067c3d9a56f66998d16112f9063ca44e220a4c'],
};
const EXTRAS = ['prompt_toolkit', 'pypdf'];          // menus, history and PDF reading

function isMusl() {
  if (process.platform !== 'linux') return false;
  if (process.report) return !process.report.getReport().header.glibcVersionRuntime;
  return fs.existsSync('/etc/alpine-release');
}

function build(platform = process.platform, arch = process.arch, musl = isMusl()) {
  const found = BUILDS[`${platform}-${arch}${platform === 'linux' && musl ? '-musl' : ''}`];
  if (!found) return null;
  const file = `cpython-${VERSION}+${TAG}-${found[0]}-install_only_stripped.tar.gz`;
  return { file, sha256: found[1] };
}

// Kept apart from .codepad, so deleting this copy never touches settings or conversations.
function folder(env = process.env, platform = process.platform, home = os.homedir()) {
  if (env.CODEPAD_RUNTIME) return path.resolve(env.CODEPAD_RUNTIME);
  if (platform === 'win32' && env.LOCALAPPDATA) return path.join(env.LOCALAPPDATA, 'codepad-cli', 'python');
  return path.join(home, '.codepad-runtime');
}

const target = (root) => path.join(root, `cpython-${VERSION}-${TAG}`);
const program = (dir) => (process.platform === 'win32' ? path.join(dir, 'python.exe') : path.join(dir, 'bin', 'python3'));

function sha256(file) {
  const hash = crypto.createHash('sha256');
  const buffer = Buffer.alloc(1 << 20);
  const fd = fs.openSync(file, 'r');
  try {
    for (let n; (n = fs.readSync(fd, buffer, 0, buffer.length, null)) > 0;) hash.update(buffer.subarray(0, n));
  } finally { fs.closeSync(fd); }
  return hash.digest('hex');
}

function fetch(url, file, redirects = 5) {
  return new Promise((done, fail) => {
    https.get(url, { headers: { 'User-Agent': 'codepad-cli' }, timeout: 60000 }, (res) => {
      const next = res.headers.location;
      if (res.statusCode >= 300 && res.statusCode < 400 && next && redirects) {
        res.resume();
        const to = new URL(next, url);
        if (to.protocol !== 'https:') return fail(new Error('redirected away from https'));
        return fetch(to.href, file, redirects - 1).then(done, fail);
      }
      if (res.statusCode !== 200) { res.resume(); return fail(new Error(`the server answered ${res.statusCode}`)); }
      const out = fs.createWriteStream(file);
      res.on('error', fail).on('aborted', () => fail(new Error('the connection broke off'))).pipe(out);
      out.on('error', fail).on('finish', () => out.close(() => done()));
    }).on('timeout', function () { this.destroy(new Error('no answer from the server')); }).on('error', fail);
  });
}

async function download(url, file, which) {
  // curl comes with Windows 10 and later and with macOS, and it follows the system's proxy variables.
  const curl = process.platform === 'win32'
    ? path.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'curl.exe') : which('curl');
  if (curl && fs.existsSync(curl)) {
    const bar = process.stderr.isTTY ? '--progress-bar' : '-sS';
    const r = spawnSync(curl, ['-fL', '--proto', '=https', '--retry', '3', bar, '-o', file, url], { stdio: ['ignore', 'ignore', 'inherit'] });
    if (r.status === 0) return;
  }
  await fetch(url, file);
}

// Returns the path of the private Python, installing it first when needed.
async function install({ root = folder(), say, which, works, extras = true, pick = build() }) {
  const dir = target(root);
  if (works([program(dir)])) return program(dir);
  if (!pick) throw new Error(`there is no ready-made Python for ${process.platform} on ${process.arch}`);
  say(`No Python was found, so Codepad-CLI is getting its own private copy (Python ${VERSION}, one time only).`);
  say(`It goes to ${dir} and needs no administrator rights.`);
  fs.mkdirSync(root, { recursive: true });
  const work = fs.mkdtempSync(path.join(root, 'part-'));
  try {
    const archive = path.join(work, 'python.tar.gz');
    const base = process.env.CODEPAD_PYTHON_MIRROR || BASE;
    await download(`${base.replace(/\/$/, '')}/${pick.file.replace('+', '%2B')}`, archive, which);
    if (sha256(archive) !== pick.sha256) throw new Error('the downloaded file is damaged or was changed; nothing was installed');
    const tar = process.platform === 'win32'
      ? path.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'tar.exe') : which('tar') || '/bin/tar';
    // A relative name: tar would read "C:" as the name of another computer.
    const r = spawnSync(tar, ['-xzf', 'python.tar.gz'], { cwd: work, stdio: ['ignore', 'ignore', 'inherit'] });
    if (r.status !== 0) throw new Error(`could not unpack the download${r.error ? `: ${r.error.message}` : ''}`);
    if (!works([program(path.join(work, 'python'))])) throw new Error('the downloaded Python does not run on this computer');
    fs.rmSync(dir, { recursive: true, force: true });       // only an unusable earlier copy can be here
    try { fs.renameSync(path.join(work, 'python'), dir); } catch (e) {
      if (!works([program(dir)])) throw e;                  // else: another window was quicker
    }
  } finally {
    fs.rmSync(work, { recursive: true, force: true });
  }
  if (extras) {
    say('Adding menus, history and PDF reading...');
    const r = spawnSync(program(dir), ['-m', 'pip', 'install', '-q', '--disable-pip-version-check',
      '--no-warn-script-location', ...EXTRAS],
      { cwd: dir, stdio: ['ignore', 'ignore', 'inherit'], env: { ...process.env, PIP_ROOT_USER_ACTION: 'ignore' } });
    if (r.status !== 0) say(`That did not work; Codepad-CLI runs without them. Later: "${program(dir)}" -m pip install ${EXTRAS.join(' ')}`);
  }
  say('Done.');
  return program(dir);
}

module.exports = { build, folder, install, program, target, sha256, BUILDS };
