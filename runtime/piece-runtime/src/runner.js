// One piece action, in a fresh worker thread (ADR 0009 §2).
//
// The main thread hands over the verified bundle source, the action, its auth and
// props. This thread:
//   1. keeps TLS verification on: Activepieces' HTTP client sets
//      NODE_TLS_REJECT_UNAUTHORIZED=0 on every request, which would turn off
//      certificate checks for the whole process;
//   2. limits the network to the connector's declared hosts (or, for conformance
//      tests, to scripted responses);
//   3. refuses dangerous built-ins (child processes, workers, the inspector);
//   4. gives the action only the context we support, and refuses the rest.
// A fresh thread per call means no module state is shared between calls or tenants.

import { createRequire, builtinModules } from 'node:module';
import { parentPort, workerData } from 'node:worker_threads';
import vm from 'node:vm';
import http from 'node:http';
import https from 'node:https';
import net from 'node:net';
import tls from 'node:tls';

const UNSUPPORTED_CONTEXT = [
  'server', 'flows', 'connections', 'project', 'tags', 'agent', 'step', 'generateResumeUrl',
];
const DENIED_MODULES = new Set([
  'child_process', 'cluster', 'worker_threads', 'inspector', 'inspector/promises', 'repl',
  'trace_events', 'v8', 'vm', 'module', 'wasi',
]);

class RunnerError extends Error {
  constructor(code, message, { retryable = false, status } = {}) {
    super(message);
    this.code = code;
    this.retryable = retryable;
    this.status = status;
  }
}

// --- 1. TLS stays verified --------------------------------------------------------------

function keepTlsVerified() {
  const env = { ...process.env };
  delete env.NODE_TLS_REJECT_UNAUTHORIZED;
  const guarded = new Proxy(env, {
    set(target, key, value) {
      if (key !== 'NODE_TLS_REJECT_UNAUTHORIZED') target[key] = String(value);
      return true;
    },
    defineProperty(target, key, descriptor) {
      if (key !== 'NODE_TLS_REJECT_UNAUTHORIZED') Object.defineProperty(target, key, descriptor);
      return true;
    },
  });
  Object.defineProperty(process, 'env', { value: guarded, writable: false, configurable: false });
}

// --- 2. The network -----------------------------------------------------------------------

function hostAllowed(hostname, egress) {
  const host = String(hostname).toLowerCase().replace(/\.$/, '');
  return egress.some((rule) => {
    const r = rule.toLowerCase();
    return r.startsWith('*.') ? host.endsWith(r.slice(1)) && host !== r.slice(2) : host === r;
  });
}

function urlOf(input) {
  if (typeof input === 'string' || input instanceof URL) return new URL(input);
  return new URL(input.url);
}

function hostOfOptions(args) {
  const [first, second] = args;
  if (typeof first === 'string' || first instanceof URL) return new URL(first).hostname;
  const options = first ?? second ?? {};
  return options.hostname ?? options.host ?? 'localhost';
}

// What the network guard saw: whether anything left the process (so the caller can
// tell "the provider never heard of it" from "it may have acted"), and the last
// Retry-After a provider sent.
const traffic = { sent: 0, retryAfter: null };

function retryAfterOf(headers) {
  const value = headers?.get?.('retry-after');
  if (!value) return null;
  const seconds = Number(value);
  if (Number.isFinite(seconds)) return Math.max(0, seconds);
  const date = Date.parse(value);
  return Number.isNaN(date) ? null : Math.max(0, (date - Date.now()) / 1000);
}

function guardNetwork({ egress, fake }) {
  const denied = (what) => {
    throw new RunnerError('egress_denied', `network access to ${what} is not allowed`);
  };
  const check = (host) => {
    if (fake) denied(`${host} outside the conformance script`);
    if (!hostAllowed(host, egress)) denied(host);
  };
  for (const mod of [http, https]) {
    for (const fn of ['request', 'get']) {
      const original = mod[fn];
      mod[fn] = function guardedRequest(...args) {
        check(hostOfOptions(args));
        traffic.sent += 1;
        return original.apply(this, args);
      };
    }
  }
  for (const [mod, fns] of [[net, ['connect', 'createConnection']], [tls, ['connect']]]) {
    for (const fn of fns) {
      const original = mod[fn];
      mod[fn] = function guardedConnect(...args) {
        const [first, second] = args;
        const host = typeof first === 'object' && first !== null ? first.host : second;
        if (typeof first === 'object' && first?.path) denied('a local socket');
        check(host ?? 'localhost');
        traffic.sent += 1;
        return original.apply(this, args);
      };
    }
  }
  const realFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async function guardedFetch(input, init = {}) {
    const url = urlOf(input);
    let response;
    if (fake) {
      response = await fakeResponse(fake, requests, url, input, init);
    } else {
      if (url.protocol !== 'https:') denied(`${url.protocol}//${url.hostname} (https only)`);
      if (!hostAllowed(url.hostname, egress)) denied(url.hostname);
      traffic.sent += 1;
      response = await realFetch(input, init);
    }
    if (response.status === 429 || response.status === 503) traffic.retryAfter = retryAfterOf(response.headers);
    return response;
  };
  return requests;
}

async function fakeResponse(script, requests, url, input, init) {
  const method = (init.method ?? input?.method ?? 'GET').toUpperCase();
  const headers = Object.fromEntries(
    [...new Headers(init.headers ?? input?.headers ?? {}).entries()].map(([k, v]) => [
      k,
      k === 'authorization' ? `<${v.split(' ')[0]}>` : v,
    ]),
  );
  let body = init.body;
  if (typeof body === 'string') {
    try {
      body = JSON.parse(body);
    } catch {
      // keep the text
    }
  } else if (body !== undefined && body !== null) {
    body = `<${body.constructor?.name ?? typeof body}>`;
  }
  const request = { method, url: url.toString(), headers, body };
  requests.push(request);
  traffic.sent += 1;
  const next = script.shift();
  if (!next) throw new RunnerError('egress_denied', `unexpected request ${method} ${url}`);
  if (next.method.toUpperCase() !== method || next.url !== url.toString()) {
    throw new RunnerError(
      'egress_denied',
      `expected ${next.method} ${next.url}, the piece sent ${method} ${url}`,
    );
  }
  const status = next.status ?? 200;
  const payload = next.body === undefined ? '' : JSON.stringify(next.body);
  return new Response(status === 204 ? null : payload, {
    status,
    headers: { 'content-type': 'application/json', ...(next.headers ?? {}) },
  });
}

// --- 3. The bundle ---------------------------------------------------------------------

function load(source, filename) {
  const realRequire = createRequire(filename);
  const require = (id) => {
    const bare = id.replace(/^node:/, '');
    if (DENIED_MODULES.has(bare) || DENIED_MODULES.has(bare.split('/')[0])) {
      throw new RunnerError('connector_error', `the piece may not use '${id}'`);
    }
    if (!builtinModules.includes(bare)) {
      throw new RunnerError('connector_error', `the bundle requires '${id}', which isn't bundled`);
    }
    return realRequire(id);
  };
  const module = { exports: {} };
  const fn = vm.compileFunction(source, ['exports', 'require', 'module', '__filename', '__dirname'], {
    filename,
  });
  fn(module.exports, require, module, filename, '/');
  const piece = Object.values(module.exports).find(
    (v) => v && typeof v === 'object' && typeof v.actions === 'function' && '_actions' in v,
  );
  if (!piece) throw new RunnerError('connector_error', 'the bundle exports no piece');
  return piece;
}

function describe(piece) {
  return {
    displayName: piece.displayName,
    auth: Array.isArray(piece.auth) ? piece.auth.map((a) => a?.type) : piece.auth?.type ?? null,
    actions: Object.values(piece.actions()).map((a) => ({
      name: a.name,
      classification: a.classification ?? null,
      requireAuth: a.requireAuth,
      idempotent: a.aiMetadata?.idempotent ?? null,
      props: Object.fromEntries(
        Object.entries(a.props ?? {}).map(([k, p]) => [k, { type: p.type, required: !!p.required }]),
      ),
    })),
  };
}

// --- 4. The context ---------------------------------------------------------------------

// Our credential, in the shape the piece's auth property expects.
function pieceAuth(piece, credential) {
  const type = Array.isArray(piece.auth) ? piece.auth[0]?.type : piece.auth?.type;
  if (!type) return undefined;
  const c = credential ?? {};
  const mismatch = () => {
    throw new RunnerError('not_authenticated', `the piece needs ${type} auth, the connection is ${c.type ?? 'missing'}`);
  };
  switch (type) {
    case 'SECRET_TEXT':
      if (c.type !== 'api_key' || !c.api_key) mismatch();
      return { type: 'SECRET_TEXT', secret_text: c.api_key };
    case 'BASIC_AUTH':
      if (c.type !== 'basic' || !c.username) mismatch();
      return { type: 'BASIC_AUTH', username: c.username, password: c.password };
    case 'OAUTH2':
      if (c.type !== 'oauth2' || !c.access_token) mismatch();
      return {
        type: 'OAUTH2',
        access_token: c.access_token,
        token_type: c.token_type ?? 'Bearer',
        data: {},
        props: c.props ?? {},
      };
    case 'CUSTOM_AUTH':
      if (c.type !== 'custom' || typeof c.props !== 'object') mismatch();
      return { type: 'CUSTOM_AUTH', props: c.props };
    default:
      throw new RunnerError('connector_error', `the piece uses ${type} auth, which isn't supported`);
  }
}

function context({ auth, props, call }, files) {
  const store = new Map();
  const base = {
    auth,
    propsValue: props,
    executionType: 'BEGIN',
    store: {
      async put(key, value) {
        store.set(key, value);
        return value;
      },
      async get(key) {
        return store.has(key) ? store.get(key) : null;
      },
      async delete(key) {
        store.delete(key);
      },
    },
    files: {
      async write({ fileName, data }) {
        const buffer = Buffer.isBuffer(data) ? data : Buffer.from(await streamToBuffer(data));
        files.push({ name: String(fileName), data: buffer.toString('base64') });
        return `agent-builder-file://${files.length - 1}/${encodeURIComponent(fileName)}`;
      },
      async upload() {
        throw new RunnerError('connector_error', "the piece uses files.upload, which isn't supported");
      },
    },
    run: {
      id: call?.execution_id ?? 'run',
      isTest: false,
      stop() {},
      respond() {},
      pause() {
        throw new RunnerError('connector_error', 'pausing is the workflow’s job (wait and approval nodes)');
      },
      createWaitpoint() {
        throw new RunnerError('connector_error', 'waitpoints are the workflow’s job');
      },
      waitForWaitpoint() {
        throw new RunnerError('connector_error', 'waitpoints are the workflow’s job');
      },
    },
  };
  return new Proxy(base, {
    get(target, key) {
      if (key in target) return target[key];
      if (UNSUPPORTED_CONTEXT.includes(key)) {
        throw new RunnerError(
          'connector_error',
          `the piece uses context.${String(key)}, which the runtime doesn't provide`,
        );
      }
      return undefined;
    },
  });
}

async function streamToBuffer(stream) {
  const chunks = [];
  for await (const chunk of stream) chunks.push(Buffer.from(chunk));
  return Buffer.concat(chunks);
}

function withDefaults(action, props) {
  const out = { ...props };
  for (const [key, prop] of Object.entries(action.props ?? {})) {
    if (out[key] === undefined && prop.defaultValue !== undefined) out[key] = prop.defaultValue;
  }
  return out;
}

// --- errors -----------------------------------------------------------------------------

function normalise(error) {
  if (error instanceof RunnerError) {
    const code = error.code === 'egress_denied' ? 'connector_error' : error.code;
    return { code, message: error.message, retryable: error.retryable, kind: error.code };
  }
  const status = error?.response?.status;
  if (typeof status === 'number') {
    const detail = summary(error.response.body);
    const message = `the provider returned ${status}${detail ? `: ${detail}` : ''}`;
    if (status === 401) return { code: 'not_authenticated', message, retryable: false, status };
    if (status === 403) return { code: 'not_authorized', message, retryable: false, status };
    if (status === 429) {
      return { code: 'rate_limited', message, retryable: true, status, retry_after: traffic.retryAfter };
    }
    if (status === 408) return { code: 'connector_error', message, retryable: true, status };
    if (status >= 400 && status < 500) {
      return { code: 'invalid_input', message, retryable: false, status };
    }
    return { code: 'connector_error', message, retryable: true, status, retry_after: traffic.retryAfter };
  }
  const cause = error?.cause?.code ?? error?.code;
  if (['ECONNRESET', 'ECONNREFUSED', 'ETIMEDOUT', 'EAI_AGAIN', 'UND_ERR_SOCKET'].includes(cause)) {
    return { code: 'connector_error', message: `network error (${cause})`, retryable: true };
  }
  const message = String(error?.message ?? error).slice(0, 300);
  return {
    code: 'connector_error',
    message: cause && !message.includes(cause) ? `${message} (${cause})` : message,
    retryable: false,
  };
}

// The provider's own message, short. Never the request: it may hold the input's data.
function summary(body) {
  if (body === null || body === undefined) return '';
  if (typeof body === 'string') return body.slice(0, 200);
  const text = body.message ?? body.error?.message ?? body.error ?? body.name;
  return typeof text === 'string' ? text.slice(0, 200) : '';
}

// --- main -----------------------------------------------------------------------------

async function main() {
  const job = workerData;
  keepTlsVerified();
  const fake = job.network ? [...job.network] : null;
  const requests = guardNetwork({ egress: job.egress ?? [], fake });
  const files = [];
  try {
    const piece = load(job.source, job.filename);
    if (job.mode === 'describe') return { ok: true, description: describe(piece) };
    const action = piece.actions()[job.action];
    if (!action) {
      return {
        ok: false,
        error: { code: 'invalid_input', message: `no action '${job.action}'`, retryable: false },
      };
    }
    const auth = action.requireAuth === false ? undefined : pieceAuth(piece, job.credential);
    const ctx = context({ auth, props: withDefaults(action, job.props), call: job.call }, files);
    const output = await action.run(ctx);
    const result = { ok: true, output: output === undefined ? null : JSON.parse(JSON.stringify(output)), files };
    if (fake) Object.assign(result, { requests, unused: fake.length });
    return result;
  } catch (error) {
    const result = { ok: false, error: { ...normalise(error), sent: traffic.sent > 0 }, files: [] };
    if (fake) Object.assign(result, { requests, unused: fake.length });
    return result;
  }
}

main().then(
  (result) => parentPort.postMessage(result),
  (error) => parentPort.postMessage({ ok: false, error: normalise(error) }),
);
