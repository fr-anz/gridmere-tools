#!/usr/bin/env node
/**
 * Generate an Ed25519 signing keypair and a random ADMIN_SECRET for the Worker.
 * Usage: node scripts/keygen.mjs
 */
import { b64urlEncode } from '../src/worker.js';

const keypair = await crypto.subtle.generateKey('Ed25519', true, ['sign', 'verify']);
const pkcs8 = new Uint8Array(await crypto.subtle.exportKey('pkcs8', keypair.privateKey));
const rawPub = new Uint8Array(await crypto.subtle.exportKey('raw', keypair.publicKey));
const adminBytes = new Uint8Array(32);
crypto.getRandomValues(adminBytes);
const adminSecret = Array.from(adminBytes, (b) => b.toString(16).padStart(2, '0')).join('');

console.log('=== Cloudflare Worker Secrets (keep PRIVATE) ===');
console.log(`SIGNING_PRIVATE_KEY=${b64urlEncode(pkcs8)}`);
console.log(`ADMIN_SECRET=${adminSecret}`);
console.log('');
console.log('=== Client Build Public Key (safe to embed in .exe) ===');
console.log(`LICENSE_PUBLIC_KEY=${b64urlEncode(rawPub)}`);
console.log('');
console.log('Next steps inside license-worker/:');
console.log('  npx wrangler secret put SIGNING_PRIVATE_KEY');
console.log('  npx wrangler secret put ADMIN_SECRET');
