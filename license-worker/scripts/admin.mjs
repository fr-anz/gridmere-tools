#!/usr/bin/env node
/**
 * Admin CLI for managing Gridmere Fisher licenses & releases on your Cloudflare Worker.
 *
 * Set env vars first:
 *   LICENSE_API_URL=https://gridmere-fisher-license.<subdomain>.workers.dev
 *   ADMIN_SECRET=<your admin secret>
 *
 * Commands:
 *   node scripts/admin.mjs generate [count] [note]
 *   node scripts/admin.mjs list [unused|redeemed|revoked]
 *   node scripts/admin.mjs revoke <KEY_OR_HASH>
 *   node scripts/admin.mjs reset <KEY_OR_HASH>
 *   node scripts/admin.mjs release <version> <download_url> <sha256_or_exe_file> [--mandatory] [notes...]
 *   node scripts/admin.mjs releases
 */
import { createHash } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';

const apiUrl = (process.env.LICENSE_API_URL || '').replace(/\/+$/, '');
const secret = process.env.ADMIN_SECRET || '';

if (!apiUrl || !secret) {
  console.error('Set LICENSE_API_URL and ADMIN_SECRET environment variables first.');
  process.exit(1);
}

const [cmd, arg1, arg2, arg3, ...rest] = process.argv.slice(2);

async function call(path, method = 'GET', body = null) {
  const res = await fetch(`${apiUrl}${path}`, {
    method,
    headers: {
      authorization: `Bearer ${secret}`,
      ...(body ? { 'content-type': 'application/json' } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json();
  if (!res.ok) {
    console.error(`HTTP ${res.status}:`, data.error || data);
    process.exit(1);
  }
  return data;
}

if (cmd === 'generate') {
  const count = Number.parseInt(arg1 || '1', 10) || 1;
  const note = [arg2, arg3, ...rest].filter(Boolean).join(' ');
  const data = await call('/api/admin/generate', 'POST', { count, note });
  for (const k of data.keys) {
    console.log(k);
  }
} else if (cmd === 'list') {
  const qs = arg1 ? `?status=${encodeURIComponent(arg1)}` : '';
  const data = await call(`/api/admin/list${qs}`);
  for (const row of data.licenses) {
    const activated = row.activated_at ? new Date(row.activated_at * 1000).toISOString() : '-';
    console.log(`${row.key_prefix}  ${row.status.padEnd(8)}  hwid=${row.hwid || '-'}  activated=${activated}  note=${row.note}`);
  }
} else if (cmd === 'revoke' && arg1) {
  const payload = /^[0-9a-f]{64}$/i.test(arg1) ? { key_hash: arg1 } : { key: arg1 };
  console.log(await call('/api/admin/revoke', 'POST', payload));
} else if (cmd === 'reset' && arg1) {
  const payload = /^[0-9a-f]{64}$/i.test(arg1) ? { key_hash: arg1 } : { key: arg1 };
  console.log(await call('/api/admin/reset', 'POST', payload));
} else if (cmd === 'release' && arg1 && arg2 && arg3) {
  let sha256 = arg3;
  if (!/^[0-9a-f]{64}$/i.test(arg3) && existsSync(arg3)) {
    sha256 = createHash('sha256').update(readFileSync(arg3)).digest('hex');
    console.log(`Computed SHA-256 of ${arg3}: ${sha256}`);
  }
  const mandatory = rest.includes('--mandatory');
  const notes = rest.filter((part) => part !== '--mandatory').join(' ');
  console.log(await call('/api/admin/release', 'POST', {
    version: arg1,
    download_url: arg2,
    sha256,
    notes,
    mandatory,
  }));
} else if (cmd === 'releases') {
  const data = await call('/api/admin/releases');
  for (const r of data.releases) {
    const when = new Date(r.published_at * 1000).toISOString();
    const flag = r.mandatory ? ' [MANDATORY]' : '';
    console.log(`v${r.version}${flag}  ${when}  sha256=${r.sha256.slice(0, 12)}...  ${r.download_url}`);
    if (r.notes) console.log(`  notes: ${r.notes}`);
  }
} else {
  console.error('Usage: node scripts/admin.mjs <generate|list|revoke|reset|release|releases> [args]');
  process.exit(1);
}
