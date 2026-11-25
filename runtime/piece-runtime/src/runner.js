// One piece action, in a fresh worker thread (ADR 0009 §2).
//
// The main thread hands over the verified bundle source, the action, its auth and
// props. This thread:
//   1. keeps TLS verification on: Activepieces' HTTP client sets
//      NODE_TLS_REJECT_UNAUTHORIZED=0 on every request, which would turn off
//      certificate checks for the whole process;
//   2. limits the network to the connector's declared hosts (or, for conformance
//      tests, to scripted responses), and in a sandbox sends every TLS connection
//      through the sandbox's egress proxy;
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
import { Duplex, Readable, Writable } from 'node:stream';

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
const traffic = { sent: 0, retryAfter: null, closed: false };

// The provider's first answer is final when retrying it isn't the library's call to
// make (ADR 0009 §6): the workflow retries, durably, honouring Retry-After.
//   * 429 (or a 403 that says it's a rate limit), on any request: the call ends as
//     rate_limited, with the Retry-After. Client
//     libraries would otherwise sleep and retry inside the call (Slack's for up to
//     half an hour), past the runtime's timeout, losing the answer.
//   * 5xx on a request that changes something, in a write action: the call ends, so
//     a library never sends the write again (Slack's client retries chat.postMessage).
const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);
let finishEarly = null;

// A 403 that is a rate limit (GitHub's primary limit: no requests left until a reset
// time; its secondary limits: a Retry-After).
function limitedBy403(headers) {
  if (headers?.get?.('retry-after')) return retryAfterOf(headers);
  if (headers?.get?.('x-ratelimit-remaining') !== '0') return undefined;
  const reset = Number(headers.get('x-ratelimit-reset'));
  return Number.isFinite(reset) ? Math.max(0, reset - Date.now() / 1000) : null;
}

function answered(method, status, headers, writes, readBody) {
  if (status === 429 || status === 503) traffic.retryAfter = retryAfterOf(headers);
  if (!finishEarly) return;
  let error;
  if (status === 403) {
    const wait = limitedBy403(headers);
    if (wait === undefined) return;
    traffic.retryAfter = wait;
    error = { code: 'rate_limited', message: 'the provider returned 403 (rate limited)' };
  } else if (status === 429) {
    error = { code: 'rate_limited', message: 'the provider returned 429' };
  } else if (status >= 500 && writes && !SAFE_METHODS.has(method)) {
    error = { code: 'connector_error', message: `the provider returned ${status}` };
  } else {
    return;
  }
  traffic.closed = true; // nothing more leaves: not a retry, not anything else
  const retryAfter = traffic.retryAfter;
  let resolveFinal;
  traffic.final = new Promise((resolve) => (resolveFinal = resolve));
  const end = (text) => {
    let detail = '';
    try {
      detail = summary(JSON.parse(text));
    } catch {
      detail = summary(text);
    }
    if (detail) error.message += `: ${detail}`;
    const final = { ...error, retryable: true, status, retry_after: retryAfter };
    resolveFinal(final);
    finishEarly(final); // without waiting for the action, which may be sleeping
  };
  // The provider's message, if it arrives soon; the answer stands either way.
  const timer = setTimeout(() => end(''), 2000);
  Promise.resolve()
    .then(readBody)
    .then(
      (text) => (clearTimeout(timer), end(String(text ?? ''))),
      () => (clearTimeout(timer), end('')),
    );
}

function readStream(res) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    res.on('data', (c) => chunks.push(Buffer.from(c)));
    res.on('end', () => resolve(Buffer.concat(chunks).toString('utf8').slice(0, 4000)));
    res.on('error', reject);
  });
}

function retryAfterOf(headers) {
  const value = headers?.get?.('retry-after');
  if (!value) return null;
  const seconds = Number(value);
  if (Number.isFinite(seconds)) return Math.max(0, seconds);
  const date = Date.parse(value);
  return Number.isNaN(date) ? null : Math.max(0, (date - Date.now()) / 1000);
}

// In a sandbox, a TLS connection goes through the egress proxy: a CONNECT, then TLS
// over the tunnel, end to end with the provider. It's done here, under every HTTP
// library, because libraries differ: axios with `proxy: false` (Slack's client)
// deliberately skips Node's own proxy support. The proxy checks the destination again.
const connectDirect = net.connect;

function tunnel(proxy, host, port) {
  const raw = connectDirect({ host: proxy.host, port: proxy.port });
  let open = false;
  let head = Buffer.alloc(0);
  const queued = [];
  const stream = new Duplex({
    write(chunk, encoding, callback) {
      if (open) raw.write(chunk, encoding, callback);
      else queued.push([chunk, encoding, callback]);
    },
    read() {
      raw.resume();
    },
    final(callback) {
      raw.end();
      callback();
    },
    destroy(error, callback) {
      raw.destroy();
      callback(error);
    },
  });
  raw.setNoDelay(true);
  raw.once('connect', () => raw.write(`CONNECT ${host}:${port} HTTP/1.1\r\nHost: ${host}:${port}\r\n\r\n`));
  raw.on('data', (data) => {
    if (open) {
      if (!stream.push(data)) raw.pause();
      return;
    }
    head = Buffer.concat([head, data]);
    const end = head.indexOf('\r\n\r\n');
    if (end < 0) {
      if (head.length > 16_384) stream.destroy(new RunnerError('egress_denied', 'the egress proxy sent no answer'));
      return;
    }
    const status = head.subarray(0, head.indexOf('\r\n')).toString('latin1').split(' ')[1];
    if (status !== '200') {
      stream.destroy(new RunnerError('egress_denied', `the sandbox's egress proxy refused ${host} (${status})`));
      return;
    }
    open = true;
    const rest = head.subarray(end + 4);
    if (rest.length) stream.push(rest);
    for (const [chunk, encoding, callback] of queued.splice(0)) raw.write(chunk, encoding, callback);
  });
  raw.on('end', () => stream.push(null));
  raw.on('error', (error) => stream.destroy(error));
  return stream;
}

// tls.connect(options[, cb]) or tls.connect(port[, host][, options][, cb])
function tlsArguments(args) {
  const callback = typeof args.at(-1) === 'function' ? args.at(-1) : undefined;
  const rest = callback ? args.slice(0, -1) : args;
  if (typeof rest[0] === 'object' && rest[0] !== null) return [{ ...rest[0] }, callback];
  const [port, host, options] = rest;
  const extra = typeof host === 'object' && host !== null ? host : options ?? {};
  return [{ ...extra, port, host: typeof host === 'string' ? host : extra.host }, callback];
}

function guardNetwork({ egress, fake, writes, proxy = null }) {
  const denied = (what) => {
    throw new RunnerError('egress_denied', `network access to ${what} is not allowed`);
  };
  const check = (host) => {
    if (traffic.closed) denied(`${host}: the call already has the provider's answer`);
    if (fake) denied(`${host} outside the conformance script`);
    if (!hostAllowed(host, egress)) denied(host);
  };
  const requests = [];
  for (const mod of [http, https]) {
    for (const fn of ['request', 'get']) {
      const original = mod[fn];
      mod[fn] = function guardedRequest(...args) {
        if (traffic.closed) denied("the provider again: the call already has its answer");
        if (fake) {
          const req = fakeHttpRequest(fake, requests, mod === https ? 'https:' : 'http:', args, writes);
          if (fn === 'get') req.end();
          return req;
        }
        check(hostOfOptions(args));
        traffic.sent += 1;
        const req = original.apply(this, args);
        const method = String((args.find((a) => a && typeof a === 'object' && !(a instanceof URL)) ?? {}).method ?? 'GET').toUpperCase();
        req.prependListener('response', (res) =>
          answered(
            method,
            res.statusCode,
            new Headers(Object.entries(res.headers).filter(([, v]) => typeof v === 'string')),
            writes,
            () => readStream(res),
          ),
        );
        return req;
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
        if (proxy && mod === net) denied(`${host}: a sandbox connects over TLS only, through its proxy`);
        check(host ?? 'localhost');
        traffic.sent += 1;
        if (proxy) {
          const [options, callback] = tlsArguments(args);
          if (!options.socket) {
            const port = Number(options.port ?? 443);
            if (port !== 443) denied(`${host}:${port} (https on port 443 only)`);
            // Only a hostname goes in the CONNECT line: nothing else can be written there.
            if (!/^[a-z0-9.-]{1,253}$/i.test(host)) denied('that host name');
            if (!options.servername && !net.isIP(host)) options.servername = host;
            options.socket = tunnel(proxy, host, port);
          }
          return original.call(this, options, callback);
        }
        return original.apply(this, args);
      };
    }
  }
  const realFetch = globalThis.fetch;
  globalThis.fetch = async function guardedFetch(input, init = {}) {
    const url = urlOf(input);
    if (traffic.closed) denied(`${url.hostname} again: the call already has its answer`);
    let response;
    if (fake) {
      response = await fakeResponse(fake, requests, url, input, init);
    } else {
      if (url.protocol !== 'https:') denied(`${url.protocol}//${url.hostname} (https only)`);
      if (!hostAllowed(url.hostname, egress)) denied(url.hostname);
      traffic.sent += 1;
      response = await realFetch(input, init);
    }
    answered((init.method ?? input?.method ?? 'GET').toUpperCase(), response.status, response.headers, writes, () =>
      response.clone().text(),
    );
    return response;
  };
  return requests;
}

// Conformance: the next scripted response, for the request the piece sent (recorded,
// with the credential masked).
function scripted(script, requests, { method, url, headers, body }) {
  const masked = Object.fromEntries(
    // "Bearer xyz" keeps its scheme; a bare key (Linear's) keeps nothing (#218).
    Object.entries(headers).map(([k, v]) => [
      k,
      k === 'authorization' ? (v.trim().includes(' ') ? `<${v.trim().split(' ')[0]}>` : '<credential>') : v,
    ]),
  );
  if (typeof body === 'string' && /x-www-form-urlencoded/.test(headers['content-type'] ?? '')) {
    body = Object.fromEntries(new URLSearchParams(body));
  } else if (typeof body === 'string') {
    try {
      body = JSON.parse(body);
    } catch {
      // keep the text
    }
  }
  requests.push({ method, url, headers: masked, body });
  traffic.sent += 1;
  const next = script.shift();
  if (!next) throw new RunnerError('egress_denied', `unexpected request ${method} ${url}`);
  if (next.method.toUpperCase() !== method || next.url !== url) {
    throw new RunnerError('egress_denied', `expected ${next.method} ${next.url}, the piece sent ${method} ${url}`);
  }
  const status = next.status ?? 200;
  return {
    status,
    headers: { 'content-type': 'application/json', ...(next.headers ?? {}) },
    payload: status === 204 || next.body === undefined ? '' : JSON.stringify(next.body),
  };
}

async function fakeResponse(script, requests, url, input, init) {
  const headers = Object.fromEntries(new Headers(init.headers ?? input?.headers ?? {}).entries());
  let body = init.body;
  if (body !== undefined && body !== null && typeof body !== 'string') {
    body = `<${body.constructor?.name ?? typeof body}>`;
  }
  const method = (init.method ?? input?.method ?? 'GET').toUpperCase();
  const reply = scripted(script, requests, { method, url: url.toString(), headers, body });
  return new Response(reply.status === 204 ? null : reply.payload, { status: reply.status, headers: reply.headers });
}

// The same, for libraries that use http(s).request (node-fetch, under gaxios): a
// request that collects the body and answers from the script, without a socket.
function fakeHttpRequest(script, requests, protocol, args, writes) {
  let url;
  let options = {};
  let callback;
  for (const arg of args) {
    if (typeof arg === 'function') callback = arg;
    else if (typeof arg === 'string' || arg instanceof URL) url = new URL(arg);
    else if (arg && typeof arg === 'object') options = arg;
  }
  if (!url) {
    const host = options.hostname ?? options.host ?? 'localhost';
    const port = options.port ? `:${options.port}` : '';
    url = new URL(`${options.protocol ?? protocol}//${host}${port}${options.path ?? '/'}`);
  }
  const headers = {};
  for (const [k, v] of Object.entries(options.headers ?? {})) {
    headers[k.toLowerCase()] = Array.isArray(v) ? v.join(', ') : String(v);
  }
  const chunks = [];
  const req = new Writable({
    autoDestroy: false, // a real request stays open for its response (axios checks)
    write(chunk, encoding, done) {
      chunks.push(Buffer.from(chunk, encoding));
      done();
    },
    final(done) {
      let reply;
      try {
        reply = scripted(script, requests, {
          method: (options.method ?? 'GET').toUpperCase(),
          url: url.toString(),
          headers,
          body: chunks.length ? Buffer.concat(chunks).toString('utf8') : undefined,
        });
      } catch (error) {
        done();
        process.nextTick(() => req.emit('error', error));
        return;
      }
      const res = Readable.from(reply.payload ? [Buffer.from(reply.payload)] : []);
      res.statusCode = reply.status;
      res.statusMessage = http.STATUS_CODES[reply.status] ?? '';
      res.headers = Object.fromEntries(Object.entries(reply.headers).map(([k, v]) => [k.toLowerCase(), v]));
      res.rawHeaders = Object.entries(res.headers).flat();
      res.httpVersion = '1.1';
      done();
      answered((options.method ?? 'GET').toUpperCase(), reply.status, new Headers(res.headers), writes, () => reply.payload);
      process.nextTick(() => {
        if (callback) callback(res);
        req.emit('response', res);
      });
    },
  });
  Object.assign(req, {
    setHeader: (k, v) => (headers[k.toLowerCase()] = String(v)),
    getHeader: (k) => headers[k.toLowerCase()],
    removeHeader: (k) => delete headers[k.toLowerCase()],
    setTimeout: () => req,
    setNoDelay: () => {},
    setSocketKeepAlive: () => {},
    abort: () => req.destroy(),
    flushHeaders: () => {},
  });
  return req;
}

// --- 3. The bundle ---------------------------------------------------------------------

function deniedModule(id) {
  const refuse = () => {
    throw new RunnerError('connector_error', `the piece may not use '${id}'`);
  };
  return new Proxy(function denied() {}, {
    get(_, key) {
      if (key === '__esModule' || typeof key === 'symbol') return undefined;
      return refuse;
    },
    apply: refuse,
    construct: refuse,
    set: () => true,
  });
}

function load(source, filename) {
  const realRequire = createRequire(filename);
  const require = (id) => {
    const bare = id.replace(/^node:/, '');
    if (DENIED_MODULES.has(bare) || DENIED_MODULES.has(bare.split('/')[0])) {
      // Libraries import some of these for code paths a piece never takes (e.g.
      // google-auth-library and child_process, for gcloud). The import succeeds;
      // any use throws. The Node permission model refuses them as well.
      return deniedModule(id);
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

// What a piece offers, for the catalog's checks and for drafting entries (#217): plain
// data only. Dynamic dropdowns' options come from a call, so only static ones are listed.
function describe(piece) {
  const text = (v) => (typeof v === 'string' && v.trim() ? v.trim() : null);
  const authOf = (a) =>
    a && {
      type: a.type ?? null,
      authUrl: text(a.authUrl),
      tokenUrl: text(a.tokenUrl),
      scope: Array.isArray(a.scope) ? a.scope.filter((s) => typeof s === 'string') : [],
      pkce: typeof a.pkce === 'boolean' ? a.pkce : null,
      authorizationMethod: text(a.authorizationMethod),
      extra: a.extra && typeof a.extra === 'object' ? a.extra : null,
    };
  const options = (p) =>
    Array.isArray(p.options?.options)
      ? p.options.options.map((o) => ({ label: String(o.label ?? o.value), value: o.value }))
      : null;
  return {
    displayName: piece.displayName,
    description: text(piece.description),
    auth: Array.isArray(piece.auth) ? piece.auth.map((a) => a?.type) : piece.auth?.type ?? null,
    authDetails: Array.isArray(piece.auth) ? piece.auth.map(authOf) : piece.auth ? [authOf(piece.auth)] : [],
    actions: Object.values(piece.actions()).map((a) => ({
      name: a.name,
      displayName: text(a.displayName),
      description: text(a.aiMetadata?.description) ?? text(a.description),
      classification: a.classification ?? null,
      requireAuth: a.requireAuth,
      idempotent: a.aiMetadata?.idempotent ?? null,
      outputFields: Array.isArray(a.outputSchema?.fields)
        ? a.outputSchema.fields.map((f) => ({
            key: String(f.key),
            label: text(f.label),
            description: text(f.description),
            format: text(f.format),
            list: Array.isArray(f.listItems),
          }))
        : [],
      props: Object.fromEntries(
        Object.entries(a.props ?? {}).map(([k, p]) => [
          k,
          {
            type: p.type,
            required: !!p.required,
            displayName: text(p.displayName),
            description: text(p.description),
            options: options(p),
          },
        ]),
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

// A run's file, as the worker sends it (ADR 0019 §5, #244): its bytes in the call, since
// a sandbox never reads storage. Pieces take files as Activepieces' ApFile: a name, an
// extension, and the bytes as base64 and as a Buffer. Only values the worker marked are
// files: nothing the agent's data says can make one.
const FILE = '__agent_builder_file';

function files(value) {
  if (Array.isArray(value)) return value.map(files);
  if (value && typeof value === 'object') {
    if (value[FILE] === true) {
      const data = Buffer.from(String(value.base64 ?? ''), 'base64');
      return { filename: String(value.filename ?? 'file'), extension: String(value.extension ?? ''),
               base64: data.toString('base64'), data };
    }
    return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, files(v)]));
  }
  return value;
}

function withDefaults(action, props) {
  const out = files({ ...props });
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
  // axios and gaxios put the status on error.response; other clients (Notion's) on the
  // error itself, with the body beside it (#218).
  const own = Number.isInteger(error?.status) && error.status >= 400 && error.status < 600;
  const status = error?.response?.status ?? (own ? error.status : undefined);
  if (typeof status === 'number') {
    const body = error.response ? error.response.data ?? error.response.body : error.body;
    const detail = summary(typeof body === 'string' ? parsed(body) : body); // gaxios: data, axios: body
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

function parsed(text) {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

// The provider's own message, short. Never the request: it may hold the input's data.
function summary(body) {
  if (body === null || body === undefined) return '';
  if (typeof body === 'string') return body.slice(0, 200);
  const text = body.message ?? body.error?.message ?? body.error ?? body.name;
  return typeof text === 'string' ? text.slice(0, 200) : '';
}

// --- main -----------------------------------------------------------------------------

// One answer per call: the action's result, or the provider's final answer (above).
let settled = false;
let recorded = null; // conformance: the requests sent, and the script left

function settle(result) {
  if (settled) return;
  settled = true;
  if (recorded) Object.assign(result, { requests: recorded.requests, unused: recorded.fake.length });
  parentPort.postMessage(result);
}

async function main() {
  const job = workerData;
  keepTlsVerified();
  const fake = job.network ? [...job.network] : null;
  const requests = guardNetwork({
    egress: job.egress ?? [],
    fake,
    writes: job.writes === true,
    proxy: job.proxy ?? null,
  });
  if (fake) recorded = { requests, fake };
  finishEarly = (error) => settle({ ok: false, error: { ...error, sent: true }, files: [] });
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
    return { ok: true, output: output === undefined ? null : JSON.parse(JSON.stringify(output)), files };
  } catch (error) {
    return { ok: false, error: { ...normalise(error), sent: traffic.sent > 0 }, files: [] };
  }
}

// If the provider's answer was final, it's the call's answer, whatever the action
// made of it afterwards.
const finalOr = (result) =>
  traffic.final ? traffic.final.then((error) => settle({ ok: false, error: { ...error, sent: true }, files: [] })) : settle(result);
main().then(finalOr, (error) => finalOr({ ok: false, error: normalise(error) }));
