import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { DatabaseSync } from 'node:sqlite';
import { describe, it } from 'node:test';
import worker, { b64urlDecode, b64urlEncode, sha256Hex } from '../src/worker.js';

const schemaSql = readFileSync(new URL('../schema.sql', import.meta.url), 'utf8');

/** Minimal Cloudflare D1 adapter backed by real in-memory SQLite. */
function makeD1() {
  const db = new DatabaseSync(':memory:');
  db.exec(schemaSql);

  function wrapStmt(sql, params = []) {
    return {
      bind(...args) {
        return wrapStmt(sql, args);
      },
      async run() {
        const res = db.prepare(sql).run(...params);
        return { success: true, meta: { changes: Number(res.changes) } };
      },
      async first() {
        const row = db.prepare(sql).get(...params);
        return row ?? null;
      },
      async all() {
        const results = db.prepare(sql).all(...params);
        return { success: true, results };
      },
      _sql: sql,
      _params: params,
    };
  }

  return {
    prepare(sql) {
      return wrapStmt(sql);
    },
    async batch(stmts) {
      const out = [];
      for (const st of stmts) {
        out.push(await st.run());
      }
      return out;
    },
  };
}

async function makeEnv() {
  const kp = await crypto.subtle.generateKey('Ed25519', true, ['sign', 'verify']);
  const pkcs8 = new Uint8Array(await crypto.subtle.exportKey('pkcs8', kp.privateKey));
  return {
    env: {
      DB: makeD1(),
      ADMIN_SECRET: 'super-secret-admin-token-for-tests',
      SIGNING_PRIVATE_KEY: b64urlEncode(pkcs8),
    },
    publicKey: kp.publicKey,
  };
}

async function req(env, path, { method = 'POST', body = null, auth = null } = {}) {
  const headers = {};
  if (body !== null) headers['content-type'] = 'application/json';
  if (auth) headers['authorization'] = `Bearer ${auth}`;
  const request = new Request(`https://license.example.com${path}`, {
    method,
    headers,
    body: body !== null ? JSON.stringify(body) : undefined,
  });
  const response = await worker.fetch(request, env);
  return { status: response.status, data: await response.json() };
}

const HWID_A = 'a'.repeat(64);
const HWID_B = 'b'.repeat(64);

describe('Gridmere Fisher Cloudflare Worker', () => {
  it('generates keys, redeems once atomically, binds HWID, verifies Ed25519 signature, and rejects second PC', async () => {
    const { env, publicKey } = await makeEnv();

    // Unauthorized admin request rejected
    const unauth = await req(env, '/api/admin/generate', { body: { count: 1 } });
    assert.equal(unauth.status, 401);

    // Generate 2 one-time keys
    const gen = await req(env, '/api/admin/generate', {
      body: { count: 2, note: 'launch batch' },
      auth: env.ADMIN_SECRET,
    });
    assert.equal(gen.status, 201);
    assert.equal(gen.data.keys.length, 2);
    const key = gen.data.keys[0];
    assert.match(key, /^GMF-[2-9A-HJ-NP-Z]{4}-[2-9A-HJ-NP-Z]{4}-[2-9A-HJ-NP-Z]{4}$/);

    // Verify before activation fails
    const preVerify = await req(env, '/api/verify', {
      body: { key, hwid: HWID_A, nonce: 'nonce_before_activate_1234' },
    });
    assert.equal(preVerify.status, 403);

    // First activation on PC A redeems and binds to HWID_A
    const nonce1 = 'nonce_pc_a_first_123456';
    const act1 = await req(env, '/api/activate', {
      body: { key, hwid: HWID_A, nonce: nonce1 },
    });
    assert.equal(act1.status, 200);
    assert.equal(act1.data.ok, true);
    assert.equal(act1.data.redeemed_now, true);

    // Verify Ed25519 signature matches payload bytes
    const payloadBytes = b64urlDecode(act1.data.payload);
    const sigBytes = b64urlDecode(act1.data.sig);
    const sigOk = await crypto.subtle.verify('Ed25519', publicKey, sigBytes, payloadBytes);
    assert.equal(sigOk, true);

    const claims = JSON.parse(new TextDecoder().decode(payloadBytes));
    assert.equal(claims.key_hash, await sha256Hex(key));
    assert.equal(claims.hwid, HWID_A);
    assert.equal(claims.nonce, nonce1);

    // Re-activating on the SAME PC A succeeds with redeemed_now = false
    const actSame = await req(env, '/api/activate', {
      body: { key, hwid: HWID_A, nonce: 'nonce_pc_a_again_999999' },
    });
    assert.equal(actSame.status, 200);
    assert.equal(actSame.data.redeemed_now, false);

    // Attempting to redeem the same key on PC B is REJECTED
    const actOther = await req(env, '/api/activate', {
      body: { key, hwid: HWID_B, nonce: 'nonce_pc_b_blocked_1234' },
    });
    assert.equal(actOther.status, 403);
    assert.match(actOther.data.error, /another machine/i);

    // Verify succeeds on PC A and fails on PC B
    const verA = await req(env, '/api/verify', {
      body: { key, hwid: HWID_A, nonce: 'nonce_verify_a_12345678' },
    });
    assert.equal(verA.status, 200);

    const verB = await req(env, '/api/verify', {
      body: { key, hwid: HWID_B, nonce: 'nonce_verify_b_12345678' },
    });
    assert.equal(verB.status, 403);
  });

  it('supports admin list, revoke, and reset (HWID unbind)', async () => {
    const { env } = await makeEnv();
    const gen = await req(env, '/api/admin/generate', {
      body: { count: 1, note: 'buyer #1' },
      auth: env.ADMIN_SECRET,
    });
    const key = gen.data.keys[0];

    // Activate on PC A
    assert.equal(
      (await req(env, '/api/activate', { body: { key, hwid: HWID_A, nonce: 'nonce_activate_12345678' } })).status,
      200
    );

    // List shows redeemed key with masked HWID
    const list = await req(env, '/api/admin/list?status=redeemed', {
      method: 'GET',
      auth: env.ADMIN_SECRET,
    });
    assert.equal(list.status, 200);
    assert.equal(list.data.licenses.length, 1);
    assert.equal(list.data.licenses[0].status, 'redeemed');
    assert.equal(list.data.licenses[0].hwid, `${HWID_A.slice(0, 12)}...`);

    // Revoke immediately blocks verify and activate on PC A
    const rev = await req(env, '/api/admin/revoke', { body: { key }, auth: env.ADMIN_SECRET });
    assert.equal(rev.status, 200);
    const verRevoked = await req(env, '/api/verify', {
      body: { key, hwid: HWID_A, nonce: 'nonce_after_revoke_1234' },
    });
    assert.equal(verRevoked.status, 403);
    assert.match(verRevoked.data.error, /revoked/i);

    // Reset unbinds HWID so PC B can now redeem it
    const rst = await req(env, '/api/admin/reset', { body: { key }, auth: env.ADMIN_SECRET });
    assert.equal(rst.status, 200);
    const actB = await req(env, '/api/activate', {
      body: { key, hwid: HWID_B, nonce: 'nonce_pc_b_after_reset1' },
    });
    assert.equal(actB.status, 200);
    assert.equal(actB.data.redeemed_now, true);
  });

  it('rejects unknown keys and malformed inputs', async () => {
    const { env } = await makeEnv();
    const missing = await req(env, '/api/activate', {
      body: { key: 'GMF-FAKE-FAKE-FAKE', hwid: HWID_A, nonce: 'nonce_missing_123456789' },
    });
    assert.equal(missing.status, 404);

    const badHwid = await req(env, '/api/activate', {
      body: { key: 'GMF-FAKE-FAKE-FAKE', hwid: 'short', nonce: 'nonce_missing_123456789' },
    });
    assert.equal(badHwid.status, 400);

    const health = await req(env, '/health', { method: 'GET' });
    assert.equal(health.status, 200);
    assert.equal(health.data.ok, true);
  });

  it('publishes and serves Ed25519-signed update manifests and validates release metadata', async () => {
    const { env, publicKey } = await makeEnv();

    // No releases published yet
    const none = await req(env, '/api/update', { method: 'GET' });
    assert.equal(none.status, 200);
    assert.equal(none.data.ok, true);
    assert.equal(none.data.available, false);

    // Reject bad version / non-HTTPS URL / bad sha256
    const sha = 'f'.repeat(64);
    assert.equal(
      (await req(env, '/api/admin/release', {
        body: { version: 'bad', download_url: 'https://cdn.example.com/app.exe', sha256: sha },
        auth: env.ADMIN_SECRET,
      })).status,
      400
    );
    assert.equal(
      (await req(env, '/api/admin/release', {
        body: { version: '1.1.0', download_url: 'http://cdn.example.com/app.exe', sha256: sha },
        auth: env.ADMIN_SECRET,
      })).status,
      400
    );
    assert.equal(
      (await req(env, '/api/admin/release', {
        body: { version: '1.1.0', download_url: 'https://cdn.example.com/app.exe', sha256: 'short' },
        auth: env.ADMIN_SECRET,
      })).status,
      400
    );

    // Publish valid release
    const pub = await req(env, '/api/admin/release', {
      body: {
        version: '1.1.0',
        download_url: 'https://cdn.example.com/GridmereFisher-1.1.0.exe',
        sha256: sha,
        notes: 'Faster Quick Check solver',
        mandatory: true,
      },
      auth: env.ADMIN_SECRET,
    });
    assert.equal(pub.status, 201);

    // Public /api/update returns Ed25519-signed manifest
    const upd = await req(env, '/api/update', { method: 'GET' });
    assert.equal(upd.status, 200);
    assert.equal(upd.data.available, true);
    const payloadBytes = b64urlDecode(upd.data.payload);
    const sigBytes = b64urlDecode(upd.data.sig);
    assert.equal(await crypto.subtle.verify('Ed25519', publicKey, sigBytes, payloadBytes), true);

    const manifest = JSON.parse(new TextDecoder().decode(payloadBytes));
    assert.equal(manifest.version, '1.1.0');
    assert.equal(manifest.sha256, sha);
    assert.equal(manifest.mandatory, true);
    assert.equal(manifest.notes, 'Faster Quick Check solver');

    // Admin list releases
    const list = await req(env, '/api/admin/releases', { method: 'GET', auth: env.ADMIN_SECRET });
    assert.equal(list.status, 200);
    assert.equal(list.data.releases.length, 1);
    assert.equal(list.data.releases[0].version, '1.1.0');
  });
});
