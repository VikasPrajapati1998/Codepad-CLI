'use strict';
// Loads one JavaScript tool file for Codepad-CLI. It says what the tool is ("describe") or runs it ("call").
const fs = require('fs');
const path = require('path');
const { pathToFileURL } = require('url');

const [mode, file, answer] = process.argv.slice(2);

// parameters: { path: 'string', times: 'number?' } ("?" means optional), or a full JSON Schema.
function schema(parameters) {
  const p = parameters || {};
  if (p.type === 'object') return p;
  const properties = {};
  const required = [];
  for (const [name, value] of Object.entries(p)) {
    const one = typeof value === 'string' ? { type: value.replace(/\?$/, '') } : { ...value };
    const optional = typeof value === 'string' ? value.endsWith('?') : !!one.optional;
    delete one.optional;
    one.type = one.type || 'string';
    properties[name] = one;
    if (!optional) required.push(name);
  }
  return { type: 'object', properties, required };
}

async function main() {
  const loaded = await import(pathToFileURL(file).href);
  let tool = loaded.default !== undefined ? loaded.default : loaded;
  if (typeof tool === 'function') tool = { run: tool, description: tool.description };
  if (!tool || typeof tool.run !== 'function') throw new Error('the file must export a "run" function');
  if (mode === 'describe') {
    return {
      name: tool.name && tool.name !== 'run' ? String(tool.name) : path.basename(file).replace(/\.[^.]+$/, '').replace(/-/g, '_'),
      description: String(tool.description || ''),
      parameters: schema(tool.parameters),
      readOnly: tool.readOnly === true,
      timeout: Number(tool.timeout) || 0,
    };
  }
  const result = await tool.run(JSON.parse(fs.readFileSync(0, 'utf8') || '{}'), { cwd: process.cwd() });
  return typeof result === 'string' ? result : JSON.stringify(result === undefined ? 'Done.' : result, null, 2);
}

// The answer goes to its own file, so that anything the tool prints can't get mixed into it.
function finish(body, code) {
  fs.writeFileSync(answer, JSON.stringify(body));
  process.exit(code);
}

main().then((value) => finish({ value }, 0), (e) => finish({ error: String((e && e.stack) || e) }, 1));
