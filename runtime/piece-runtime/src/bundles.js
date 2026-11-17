// Vetted piece bundles: only those in connectors/pieces.lock, with a matching SHA-256
// (ADR 0009 §3, acceptance #36). The bytes are hashed once, at load, and the same
// bytes are what every call runs: nothing re-reads the file afterwards.

import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

export class BundleRefused extends Error {}

export function loadBundles({ lockPath, dir, only } = {}) {
  const lock = JSON.parse(readFileSync(lockPath, 'utf8'));
  const bundles = new Map();
  const refused = [];
  for (const [name, entry] of Object.entries(lock.pieces ?? {})) {
    if (only && !only.includes(name)) continue;
    let source;
    try {
      source = readFileSync(join(dir, entry.bundle));
    } catch (error) {
      refused.push({ name, reason: `missing bundle ${entry.bundle}` });
      continue;
    }
    const sha256 = createHash('sha256').update(source).digest('hex');
    if (sha256 !== entry.sha256) {
      refused.push({ name, reason: `sha256 ${sha256} does not match the lock (${entry.sha256})` });
      continue;
    }
    bundles.set(name, { name, entry, source: source.toString('utf8'), sha256 });
  }
  return { bundles, refused };
}
