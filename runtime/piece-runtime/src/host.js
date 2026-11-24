// Runs one action in a fresh, limited worker thread, and waits for it with a timeout.

import { Worker } from 'node:worker_threads';

// Pieces run in UTC whatever the host's time zone. Some format times in local time and
// label them UTC (Google Calendar's 'YYYY-MM-DDTHH:mm:ssZ', #218); in UTC they're right.
// The process's zone is shared by its worker threads.
process.env.TZ = 'UTC';

const RUNNER = new URL('./runner.js', import.meta.url);

// In a sandbox (ADR 0010 §6) nothing leaves except through the sandbox's egress proxy,
// EGRESS_PROXY=http://egress:4750; the runner tunnels every TLS connection through it.
export function egressProxy(value = process.env.EGRESS_PROXY) {
  if (!value) return null;
  const url = new URL(value);
  if (url.protocol !== 'http:' || !url.port || url.pathname !== '/' || url.username) {
    throw new Error('EGRESS_PROXY must be http://host:port');
  }
  return { host: url.hostname, port: Number(url.port) };
}

const PROXY = egressProxy();

export function runInWorker(bundle, job, { timeoutMs = 60_000, memoryMb = 256 } = {}) {
  return new Promise((resolve) => {
    const worker = new Worker(RUNNER, {
      // (The server builds `job` field by field, so a caller can't choose `proxy`.)
      workerData: {
        proxy: PROXY,
        ...job,
        source: bundle.source,
        filename: `/pieces/${bundle.entry.bundle}`,
      },
      // The piece sees no environment: not the runtime's token, not the host's settings.
      env: {},
      // Pieces' own logging could include what they were given; it isn't kept.
      stdout: true,
      stderr: true,
      resourceLimits: { maxOldGenerationSizeMb: memoryMb, maxYoungGenerationSizeMb: 32 },
    });
    worker.stdout.resume();
    worker.stderr.resume();
    let settled = false;
    const finish = (result) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      worker.terminate();
      resolve(result);
    };
    const timer = setTimeout(
      () =>
        finish({
          ok: false,
          error: {
            code: 'execution_timed_out',
            message: `the action took longer than ${timeoutMs} ms`,
            retryable: true,
            sent: null, // unknown: it may have reached the provider
          },
        }),
      timeoutMs,
    );
    worker.on('message', finish);
    worker.on('error', (error) =>
      finish({
        ok: false,
        error: {
          code: 'connector_error',
          message:
            error?.code === 'ERR_WORKER_OUT_OF_MEMORY'
              ? 'the action ran out of memory'
              : `the action crashed: ${String(error?.message ?? error).slice(0, 200)}`,
          retryable: false,
        },
      }),
    );
    worker.on('exit', (code) =>
      finish({
        ok: false,
        error: { code: 'connector_error', message: `the action exited (${code})`, retryable: false },
      }),
    );
  });
}
