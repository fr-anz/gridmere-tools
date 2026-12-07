/**
 * Gridmere Fisher 1-time-use license Worker (Cloudflare Workers + D1 + Ed25519).
 *
 * Public endpoints:
 *   GET  /health         -> { ok: true }
 *   POST /api/activate   -> { key, hwid, nonce } -> atomic 1-time redemption + HWID bind + Ed25519 signature
 *   POST /api/verify     -> { key, hwid, nonce } -> checks bound HWID & non-revoked + fresh Ed25519 signature
 *
 * Admin endpoints (Header: Authorization: Bearer <ADMIN_SECRET>):
 *   POST /api/admin/generate -> { count?: 1..100, note?: string } -> { ok, keys }
 *   GET  /api/admin/list     -> ?status=unused|redeemed|revoked&limit=100
 *   POST /api/admin/revoke   -> { key } or { key_hash }
 *   POST /api/admin/reset    -> { key } or { key_hash }  (unbinds HWID -> unused)
 */

const ALPHABET = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ'; // 32 chars, no 0/O/1/I
const TOKEN_TTL_SECONDS = 86400; // 24 hours
const HWID_RE = /^[0-9a-f]{64}$/;
const NONCE_RE = /^[0-9a-zA-Z_-]{16,128}$/;
const VERSION_RE = /^\d+\.\d+\.\d+$/;
const SHA256_RE = /^[0-9a-f]{64}$/;

const encoder = new TextEncoder();

export function normalizeKey(raw) {
  return String(raw || '').trim().toUpperCase().replace(/\s+/g, '');
}

export function keyPrefix(normalized) {
  const parts = normalized.split('-');
  if (parts.length >= 2) {
    return `${parts[0]}-${parts[1]}-****`;
  }
  return `${normalized.slice(0, 8)}****`;
}

export function generateKey() {
  const bytes = new Uint8Array(12);
  crypto.getRandomValues(bytes);
  let chars = '';
  for (let i = 0; i < bytes.length; i++) {
    chars += ALPHABET[bytes[i] & 31];
  }
  return `GMF-${chars.slice(0, 4)}-${chars.slice(4, 8)}-${chars.slice(8, 12)}`;
}

function toHex(buf) {
  return Array.from(new Uint8Array(buf), (b) => b.toString(16).padStart(2, '0')).join('');
}

export async function sha256Hex(text) {
  return toHex(await crypto.subtle.digest('SHA-256', encoder.encode(text)));
}

export function b64urlEncode(bytes) {
  const arr = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  let bin = '';
  for (let i = 0; i < arr.length; i++) {
    bin += String.fromCharCode(arr[i]);
  }
  return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

export function b64urlDecode(str) {
  const padded = str.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (str.length % 4)) % 4);
  const bin = atob(padded);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) {
    out[i] = bin.charCodeAt(i);
  }
  return out;
}

async function importPrivateKey(pkcs8B64Url) {
  const der = b64urlDecode(pkcs8B64Url.trim());
  return crypto.subtle.importKey('pkcs8', der, { name: 'Ed25519' }, false, ['sign']);
}

async function signAssertion(env, data) {
  if (!env.SIGNING_PRIVATE_KEY) {
    throw new Error('SIGNING_PRIVATE_KEY secret is not configured');
  }
  const key = await importPrivateKey(env.SIGNING_PRIVATE_KEY);
  const payloadBytes = encoder.encode(JSON.stringify(data));
  const sigBuf = await crypto.subtle.sign('Ed25519', key, payloadBytes);
  return {
    payload: b64urlEncode(payloadBytes),
    sig: b64urlEncode(new Uint8Array(sigBuf)),
  };
}

async function constantTimeEqual(a, b) {
  const ha = new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(a)));
  const hb = new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(b)));
  let diff = 0;
  for (let i = 0; i < ha.length; i++) {
    diff |= ha[i] ^ hb[i];
  }
  return diff === 0;
}

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      'content-type': 'application/json; charset=utf-8',
      'cache-control': 'no-store',
    },
  });
}

async function readJson(request) {
  try {
    const data = await request.json();
    return data && typeof data === 'object' ? data : null;
  } catch {
    return null;
  }
}

async function checkAdmin(request, env) {
  if (!env.ADMIN_SECRET) {
    return false;
  }
  const auth = request.headers.get('authorization') || '';
  if (!auth.startsWith('Bearer ')) {
    return false;
  }
  return constantTimeEqual(auth.slice(7), env.ADMIN_SECRET);
}

function validateClientPayload(body) {
  if (!body) {
    return { error: 'Invalid JSON request body.' };
  }
  const key = normalizeKey(body.key);
  const hwid = String(body.hwid || '').trim().toLowerCase();
  const nonce = String(body.nonce || '').trim();
  if (!key || key.length < 8 || key.length > 64) {
    return { error: 'Invalid license key format.' };
  }
  if (!HWID_RE.test(hwid)) {
    return { error: 'Invalid machine identifier.' };
  }
  if (!NONCE_RE.test(nonce)) {
    return { error: 'Invalid nonce.' };
  }
  return { key, hwid, nonce };
}

async function handleActivate(request, env) {
  const parsed = validateClientPayload(await readJson(request));
  if (parsed.error) {
    return json({ ok: false, error: parsed.error }, 400);
  }
  const { key, hwid, nonce } = parsed;
  const hash = await sha256Hex(key);
  const now = Math.floor(Date.now() / 1000);

  // Atomic 1-time redemption: only succeeds if status is still 'unused'.
  const redeem = await env.DB.prepare(
    `UPDATE licenses
        SET status = 'redeemed', hwid = ?, activated_at = ?, last_seen_at = ?
      WHERE key_hash = ? AND status = 'unused'`
  )
    .bind(hwid, now, now, hash)
    .run();

  const redeemedNow = (redeem.meta?.changes || 0) === 1;
  if (!redeemedNow) {
    const row = await env.DB.prepare(
      'SELECT status, hwid FROM licenses WHERE key_hash = ?'
    )
      .bind(hash)
      .first();

    if (!row) {
      return json({ ok: false, error: 'Invalid license key.' }, 404);
    }
    if (row.status === 'revoked') {
      return json({ ok: false, error: 'This license key has been revoked.' }, 403);
    }
    if (row.status === 'redeemed' && row.hwid !== hwid) {
      return json(
        { ok: false, error: 'This license key has already been redeemed on another machine.' },
        403
      );
    }
    if (row.status !== 'redeemed') {
      return json({ ok: false, error: 'License key could not be redeemed. Try again.' }, 409);
    }
    await env.DB.prepare('UPDATE licenses SET last_seen_at = ? WHERE key_hash = ?')
      .bind(now, hash)
      .run();
  }

  const signed = await signAssertion(env, {
    key_hash: hash,
    hwid,
    nonce,
    iat: now,
    exp: now + TOKEN_TTL_SECONDS,
  });
  return json({ ok: true, redeemed_now: redeemedNow, ...signed }, 200);
}

async function handleVerify(request, env) {
  const parsed = validateClientPayload(await readJson(request));
  if (parsed.error) {
    return json({ ok: false, error: parsed.error }, 400);
  }
  const { key, hwid, nonce } = parsed;
  const hash = await sha256Hex(key);
  const row = await env.DB.prepare(
    'SELECT status, hwid FROM licenses WHERE key_hash = ?'
  )
    .bind(hash)
    .first();

  if (!row) {
    return json({ ok: false, error: 'Invalid license key.' }, 404);
  }
  if (row.status === 'revoked') {
    return json({ ok: false, error: 'This license key has been revoked.' }, 403);
  }
  if (row.status !== 'redeemed') {
    return json({ ok: false, error: 'License key has not been activated yet.' }, 403);
  }
  if (row.hwid !== hwid) {
    return json({ ok: false, error: 'License key is bound to another machine.' }, 403);
  }

  const now = Math.floor(Date.now() / 1000);
  await env.DB.prepare('UPDATE licenses SET last_seen_at = ? WHERE key_hash = ?')
    .bind(now, hash)
    .run();

  const signed = await signAssertion(env, {
    key_hash: hash,
    hwid,
    nonce,
    iat: now,
    exp: now + TOKEN_TTL_SECONDS,
  });
  return json({ ok: true, ...signed }, 200);
}

async function handleAdminGenerate(request, env) {
  const body = (await readJson(request)) || {};
  const count = Math.min(100, Math.max(1, Number.parseInt(body.count ?? 1, 10) || 1));
  const note = String(body.note || '').slice(0, 200);
  const now = Math.floor(Date.now() / 1000);

  const keys = [];
  const statements = [];
  for (let i = 0; i < count; i++) {
    const key = generateKey();
    const hash = await sha256Hex(key);
    keys.push(key);
    statements.push(
      env.DB.prepare(
        `INSERT INTO licenses (key_hash, key_prefix, status, note, created_at)
         VALUES (?, ?, 'unused', ?, ?)`
      ).bind(hash, keyPrefix(key), note, now)
    );
  }
  await env.DB.batch(statements);
  return json({ ok: true, count: keys.length, keys }, 201);
}

async function resolveAdminTargetHash(body) {
  if (!body) {
    return null;
  }
  if (body.key_hash && /^[0-9a-f]{64}$/i.test(String(body.key_hash))) {
    return String(body.key_hash).toLowerCase();
  }
  if (body.key) {
    return sha256Hex(normalizeKey(body.key));
  }
  return null;
}

async function handleAdminRevoke(request, env) {
  const hash = await resolveAdminTargetHash(await readJson(request));
  if (!hash) {
    return json({ ok: false, error: 'Provide key or key_hash.' }, 400);
  }
  const res = await env.DB.prepare(
    `UPDATE licenses SET status = 'revoked' WHERE key_hash = ?`
  )
    .bind(hash)
    .run();
  if ((res.meta?.changes || 0) === 0) {
    return json({ ok: false, error: 'License key not found.' }, 404);
  }
  return json({ ok: true, status: 'revoked', key_hash: hash });
}

async function handleAdminReset(request, env) {
  const hash = await resolveAdminTargetHash(await readJson(request));
  if (!hash) {
    return json({ ok: false, error: 'Provide key or key_hash.' }, 400);
  }
  const res = await env.DB.prepare(
    `UPDATE licenses SET status = 'unused', hwid = NULL, activated_at = NULL WHERE key_hash = ?`
  )
    .bind(hash)
    .run();
  if ((res.meta?.changes || 0) === 0) {
    return json({ ok: false, error: 'License key not found.' }, 404);
  }
  return json({ ok: true, status: 'unused', key_hash: hash });
}

async function handleAdminList(request, env) {
  const url = new URL(request.url);
  const status = url.searchParams.get('status');
  const limit = Math.min(500, Math.max(1, Number.parseInt(url.searchParams.get('limit') || '100', 10) || 100));

  let res;
  if (status && ['unused', 'redeemed', 'revoked'].includes(status)) {
    res = await env.DB.prepare(
      `SELECT key_hash, key_prefix, status, hwid, note, created_at, activated_at, last_seen_at
         FROM licenses WHERE status = ? ORDER BY created_at DESC LIMIT ?`
    )
      .bind(status, limit)
      .all();
  } else {
    res = await env.DB.prepare(
      `SELECT key_hash, key_prefix, status, hwid, note, created_at, activated_at, last_seen_at
         FROM licenses ORDER BY created_at DESC LIMIT ?`
    )
      .bind(limit)
      .all();
  }

  const licenses = (res.results || []).map((r) => ({
    ...r,
    hwid: r.hwid ? `${r.hwid.slice(0, 12)}...` : null,
  }));
  return json({ ok: true, licenses });
}

async function handleGetUpdate(env) {
  const row = await env.DB.prepare(
    `SELECT version, download_url, sha256, notes, mandatory, published_at
       FROM releases ORDER BY published_at DESC, id DESC LIMIT 1`
  ).first();
  if (!row) {
    return json({ ok: true, available: false });
  }
  const signed = await signAssertion(env, {
    version: row.version,
    download_url: row.download_url,
    sha256: row.sha256,
    notes: row.notes || '',
    mandatory: Boolean(row.mandatory),
    published_at: row.published_at,
  });
  return json({ ok: true, available: true, ...signed });
}

async function handleAdminRelease(request, env) {
  const body = await readJson(request);
  if (!body) {
    return json({ ok: false, error: 'Invalid JSON request body.' }, 400);
  }
  const version = String(body.version || '').trim().replace(/^v/i, '');
  const downloadUrl = String(body.download_url || '').trim();
  const sha256 = String(body.sha256 || '').trim().toLowerCase();
  const notes = String(body.notes || '').slice(0, 2000);
  const mandatory = body.mandatory ? 1 : 0;

  if (!VERSION_RE.test(version)) {
    return json({ ok: false, error: 'Version must use X.Y.Z format (e.g. 1.0.1).' }, 400);
  }
  if (!downloadUrl.startsWith('https://') || downloadUrl.length > 1000) {
    return json({ ok: false, error: 'download_url must be an https:// URL.' }, 400);
  }
  if (!SHA256_RE.test(sha256)) {
    return json({ ok: false, error: 'sha256 must be a 64-character hex digest.' }, 400);
  }

  const now = Math.floor(Date.now() / 1000);
  await env.DB.prepare(
    `INSERT INTO releases (version, download_url, sha256, notes, mandatory, published_at)
     VALUES (?, ?, ?, ?, ?, ?)
     ON CONFLICT(version) DO UPDATE SET
       download_url = excluded.download_url,
       sha256 = excluded.sha256,
       notes = excluded.notes,
       mandatory = excluded.mandatory,
       published_at = excluded.published_at`
  )
    .bind(version, downloadUrl, sha256, notes, mandatory, now)
    .run();

  return json({ ok: true, version, download_url: downloadUrl, sha256, mandatory: Boolean(mandatory) }, 201);
}

async function handleAdminReleases(env) {
  const res = await env.DB.prepare(
    `SELECT version, download_url, sha256, notes, mandatory, published_at
       FROM releases ORDER BY published_at DESC, id DESC LIMIT 20`
  ).all();
  const releases = (res.results || []).map((r) => ({ ...r, mandatory: Boolean(r.mandatory) }));
  return json({ ok: true, releases });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const { pathname } = url;
    const method = request.method.toUpperCase();

    try {
      if (method === 'GET' && pathname === '/health') {
        return json({ ok: true });
      }
      if (method === 'GET' && pathname === '/api/update') {
        return await handleGetUpdate(env);
      }
      if (method === 'POST' && pathname === '/api/activate') {
        return await handleActivate(request, env);
      }
      if (method === 'POST' && pathname === '/api/verify') {
        return await handleVerify(request, env);
      }

      if (pathname.startsWith('/api/admin/')) {
        if (!(await checkAdmin(request, env))) {
          return json({ ok: false, error: 'Unauthorized.' }, 401);
        }
        if (method === 'POST' && pathname === '/api/admin/generate') {
          return await handleAdminGenerate(request, env);
        }
        if (method === 'POST' && pathname === '/api/admin/revoke') {
          return await handleAdminRevoke(request, env);
        }
        if (method === 'POST' && pathname === '/api/admin/reset') {
          return await handleAdminReset(request, env);
        }
        if (method === 'GET' && pathname === '/api/admin/list') {
          return await handleAdminList(request, env);
        }
        if (method === 'POST' && pathname === '/api/admin/release') {
          return await handleAdminRelease(request, env);
        }
        if (method === 'GET' && pathname === '/api/admin/releases') {
          return await handleAdminReleases(env);
        }
      }

      return json({ ok: false, error: 'Not found.' }, 404);
    } catch (err) {
      return json({ ok: false, error: 'Internal server error.' }, 500);
    }
  },
};
