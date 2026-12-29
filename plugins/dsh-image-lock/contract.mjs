// Offline integration test only. Caller supplies a temporary copy of a lock and synthetic PNGs.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { createRequire, registerHooks } from 'node:module';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import * as guard from './index.mjs';

const host = pathToFileURL(process.env.DSH_PACKAGE_JSON);
const plugin = pathToFileURL(process.env.CODEX_IMAGE_MODULE).href;
const require = createRequire(host);
const { Context } = require('@deepseek-ai/cordis');
const { ToolRuntime } = require('@deepseek-ai/dsh-tools');
globalThis.fetch = () => { throw Error('ordinary fetch is disabled in this test'); };
// The installed subscription package gets its peer dependencies from the DSH loader.
const hook = registerHooks({ resolve(id, ctx, next) {
  if (ctx.parentURL === plugin && id.startsWith('@')) return next(id, { ...ctx, parentURL: host.href });
  return next(id, ctx);
} });
const { createCodexImageTool } = await import(plugin);
hook.deregister();

const fixture = JSON.parse(readFileSync(0, 'utf8'));
const hash = bytes => createHash('sha256').update(bytes).digest('hex');
const pin = fixture.config;
assert.equal(pin.sessionId, 'offline-fixture');
const refs = new Map(fixture.refs.map(({ path, ...ref }) => {
  const data = readFileSync(path);
  assert.equal('sha256:' + hash(data), ref.attachmentId);
  return [ref.attachmentId, { data, ref }];
}));
const ctx = new Context();
ctx.provide('systemPrompt', { tools() {} });
await ctx.plugin(ToolRuntime, { mode: 'native' });
await ctx.plugin(guard, pin);
let current, calls = 0;
const messages = [...refs.values()].map(({ ref }) => ({ role: 'tool', content: [{ type: 'image', attachment: ref }] }));
const describe = data => ({ mediaType: 'image/png', bytes: data.byteLength, name: 'mock.png', width: 1672, height: 941 });
ctx.tools.register(createCodexImageTool({
  resolveSession: id => ({ id }), getSessionMessages: () => messages,
  getAuth: () => ({ auth: { apiKey: 'offline' } }),
  readCredential: () => ({ type: 'oauth', access: 'offline', accountId: 'offline' }),
  attachments: {
    imageLimits: { mediaTypes: ['image/jpeg', 'image/png'], maxMessageImageBytes: 32 << 20, maxImageBytes: 16 << 20 },
    readImage: ref => refs.get(ref.attachmentId),
    saveImage: ({ data }) => ({ ...describe(data), attachmentId: 'sha256:' + hash(data) }),
  },
  originalImages: {
    save: (_, data) => ({ ...describe(data), assetId: current.id, sha256: hash(data) }),
    originalPath: () => current.path,
  },
  fetch(_url, options) {
    ++calls;
    const { images, ...fields } = JSON.parse(options.body);
    const { referenceImages, ...expected } = current.args;
    assert.deepEqual(fields, { quality: 'auto', ...expected }); // An omitted quality inherits the test default.
    assert.deepEqual(images.map(({ image_url }) => {
      const base64 = image_url.split(',')[1];
      return { attachmentId: 'sha256:' + hash(Buffer.from(base64, 'base64')) };
    }), referenceImages);
    return Response.json({ data: [{ b64_json: readFileSync(current.path).toString('base64') }] });
  },
}));
const call = args => ctx.tools.execute({ name: 'codex_image_generate', agent: { id: pin.sessionId },
  arguments: args, callId: current.id, signal: new AbortController().signal });
try {
  current = fixture.takes[0];
  const missing = messages.pop();
  const result = await call(current.args);
  assert.equal(result.isError, true);
  assert.match(result.error.message, /attachment cannot be found/);
  assert.equal(calls, 0);
  messages.push(missing);
  for (const take of fixture.takes) {
    current = take;
    assert.equal((await call({ ...take.args, prompt: take.args.prompt + '!' })).isError, true);
    const good = await call(take.args);
    assert.equal(good.isError, false, good.error?.message);
    assert.equal(good.value.original.assetId, take.id);
    assert.equal(good.value.size, '1672x941');
    const row = JSON.parse(readFileSync(join(fixture.receipts, take.id + '.json')));
    assert.equal(row.beat, take.beat);
  }
  assert.equal(calls, fixture.takes.length);
} finally {
  await ctx.fiber.dispose();
}
