'use strict';
// Pretend computers, so that every system and the "no Python" case are covered anywhere.
const assert = require('assert');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { which, findPython, getPython } = require('../bin/codepad.js');
const runtime = require('../bin/runtime.js');

function computer(platform, files, more = {}) {
  const sys = {
    platform, env: { PATH: platform === 'win32' ? '.;C:\\proj;C:\\tools' : '.::/proj:/usr/bin' },
    cwd: platform === 'win32' ? 'C:\\proj' : '/proj', said: [], installs: 0,
    files: new Set(files),
    exists: (f) => sys.files.has(f), list: () => [], works: (c) => sys.files.has(c[0]) && !/old|WindowsApps/.test(c[0]),
    say: (t) => sys.said.push(t), privatePython: () => '/own/python',
    install: async () => { sys.installs += 1; return '/own/python'; },
  };
  return Object.assign(sys, more);
}

(async () => {
  // a python in the current folder, or in "." on PATH, is never used
  let c = computer('win32', ['C:\\proj\\python.exe', 'python.exe', 'C:\\tools\\python.exe']);
  assert.strictEqual(which('python', c), 'C:\\tools\\python.exe');
  c = computer('linux', ['/proj/python3', 'python3']);
  assert.strictEqual(which('python3', c), null);
  c = computer('linux', ['/usr/bin/python3']);
  assert.deepStrictEqual(findPython(c), ['/usr/bin/python3']);
  c = computer('win32', ['C:\\tools\\py.exe']);
  assert.deepStrictEqual(findPython(c), ['C:\\tools\\py.exe', '-3']);
  c = computer('darwin', ['/opt/homebrew/bin/python3']);
  assert.deepStrictEqual(findPython(c), ['/opt/homebrew/bin/python3']);
  c = computer('win32', ['C:\\L\\Programs\\Python\\Python312\\python.exe'],
    { list: (d) => (d.endsWith('Python') ? ['Python39', 'Python312', 'Launcher'] : []) });
  c.env.LOCALAPPDATA = 'C:\\L';
  assert.ok(findPython(c)[0].includes('Python312'));

  // no Python: a private one is fetched; a Python on the computer is preferred over it
  for (const platform of ['win32', 'linux', 'darwin']) {
    c = computer(platform, []);
    assert.deepStrictEqual(await getPython(c), ['/own/python']);
    assert.strictEqual(c.installs, 1);
  }
  c = computer('linux', ['/own/python']);                       // fetched earlier: no second download
  assert.deepStrictEqual(await getPython(c), ['/own/python']);
  assert.strictEqual(c.installs, 0);
  c = computer('linux', ['/own/python', '/usr/bin/python3']);
  assert.deepStrictEqual(await getPython(c), ['/usr/bin/python3']);
  c = computer('linux', ['/usr/bin/python3'], { works: (x) => x[0] === '/own/python' });   // too old
  assert.deepStrictEqual(await getPython(c), ['/own/python']);
  c = computer('linux', [], { install: async () => { throw new Error('offline'); } });
  assert.strictEqual(await getPython(c), null);
  assert.ok(c.said.join(' ').includes('offline'));
  for (const env of [{ CODEPAD_NO_DOWNLOAD: '1' }, { CODEPAD_PYTHON: '/bad' }]) {
    c = computer('linux', []);
    Object.assign(c.env, env);
    assert.strictEqual(await getPython(c), null);
    assert.strictEqual(c.installs, 0);
  }

  // every system has a download with a checksum
  for (const platform of ['win32', 'darwin', 'linux']) {
    for (const arch of ['x64', 'arm64']) {
      const pick = runtime.build(platform, arch, false);
      assert.match(pick.sha256, /^[0-9a-f]{64}$/);
      assert.ok(pick.file.endsWith('.tar.gz'));
    }
  }
  assert.ok(runtime.build('linux', 'x64', true).file.includes('musl'));
  assert.strictEqual(runtime.build('linux', 'ia32', false), null);
  assert.ok(!runtime.folder({}, 'linux', '/home/u').split(path.sep).includes('.codepad'));

  // a download that does not match its checksum installs nothing
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'codepad-rt-'));
  const bin = path.join(root, 'fake.tar.gz');
  fs.writeFileSync(bin, 'not python');
  process.env.CODEPAD_PYTHON_MIRROR = 'https://127.0.0.1:1';
  await assert.rejects(runtime.install({ root: path.join(root, 'rt'), say: () => {}, which: () => null,
    works: () => false, pick: { file: 'x.tar.gz', sha256: '0'.repeat(64) } }));
  assert.deepStrictEqual(fs.readdirSync(path.join(root, 'rt')), []);
  assert.strictEqual(runtime.sha256(bin), require('crypto').createHash('sha256').update('not python').digest('hex'));
  fs.rmSync(root, { recursive: true, force: true });
  console.log('launcher ok');
})().catch((e) => { console.error(e); process.exit(1); });
