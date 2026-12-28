/* SPECRI control-plane load test. Copyright (C) 2026 darshseraphic. SPDX-License-Identifier: AGPL-3.0-only */
'use strict';

// Dependency-free control-plane smoke test. It creates synthetic room members,
// opens one SSE stream per member, broadcasts one chat event, and checks fanout.
// It does NOT test browser rendering or audio/video/SFU throughput.

const http = require('node:http');
const https = require('node:https');

const base = new URL(process.env.SPECRI_URL || 'https://127.0.0.1:9393');
const transport = base.protocol === 'https:' ? https : http;
const adminUsername = process.env.SPECRI_ADMIN_USERNAME;
const adminPassword = process.env.SPECRI_ADMIN_PASSWORD;
const adminTotpSecret = process.env.SPECRI_ADMIN_TOTP_SECRET;
const clientCount = Math.max(1, Math.min(2000, Number(process.env.SPECRI_TEST_USERS || 1000)));
const batchSize = Math.max(1, Math.min(250, Number(process.env.SPECRI_TEST_BATCH || 100)));
const timeoutMs = Math.max(3000, Number(process.env.SPECRI_TEST_TIMEOUT_MS || 15000));
const agent = new transport.Agent({ keepAlive: true, maxSockets: Infinity });

if (!adminUsername || !adminPassword || !adminTotpSecret) {
  console.error('Set SPECRI_ADMIN_USERNAME, SPECRI_ADMIN_PASSWORD and SPECRI_ADMIN_TOTP_SECRET before running this test.');
  process.exit(2);
}

function decodeBase32(value) {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
  let bits = 0;
  let buffer = 0;
  const output = [];
  for (const character of String(value).toUpperCase().replace(/=+$/g, '').replace(/[\s-]/g, '')) {
    const index = alphabet.indexOf(character);
    if (index < 0) throw new Error('SPECRI_ADMIN_TOTP_SECRET must be a valid Base32 TOTP secret.');
    buffer = (buffer << 5) | index;
    bits += 5;
    if (bits >= 8) { output.push((buffer >>> (bits - 8)) & 255); bits -= 8; }
  }
  return Buffer.from(output);
}

function createTotp(secret, timestamp = Date.now()) {
  const counter = BigInt(Math.floor(timestamp / 30_000));
  const message = Buffer.alloc(8);
  message.writeBigUInt64BE(counter);
  const digest = require('node:crypto').createHmac('sha1', decodeBase32(secret)).update(message).digest();
  const offset = digest[digest.length - 1] & 0x0f;
  const binary = ((digest[offset] & 0x7f) << 24)
    | ((digest[offset + 1] & 0xff) << 16)
    | ((digest[offset + 2] & 0xff) << 8)
    | (digest[offset + 3] & 0xff);
  return String(binary % 1_000_000).padStart(6, '0');
}

async function postJson(path, payload, headers = {}) {
  const response = await fetch(new URL(path, base), {
    method: 'POST',
    headers: { 'content-type': 'application/json', ...headers },
    body: JSON.stringify(payload),
  });
  let data = {};
  try { data = await response.json(); } catch { /* ignore */ }
  if (!response.ok) throw new Error(`${path} returned ${response.status}: ${data.error || 'request failed'}`);
  return { data, response };
}

function openEventStream(roomToken) {
  let resolveOpen;
  let rejectOpen;
  let resolveChat;
  let rejectChat;
  let opened = false;
  let settled = false;
  let buffer = '';
  const openedPromise = new Promise((resolve, reject) => { resolveOpen = resolve; rejectOpen = reject; });
  const chatPromise = new Promise((resolve, reject) => { resolveChat = resolve; rejectChat = reject; });
  const request = transport.get(new URL('/api/room/events', base), {
    agent,
    headers: { 'x-room-token': roomToken, accept: 'text/event-stream' },
  }, (response) => {
    if (response.statusCode !== 200) {
      const err = new Error(`SSE returned ${response.statusCode}`);
      rejectOpen(err);
      rejectChat(err);
      response.resume();
      return;
    }
    opened = true;
    resolveOpen();
    response.setEncoding('utf8');
    response.on('data', (chunk) => {
      buffer += chunk;
      if (buffer.includes('event: chat\n')) {
        if (!settled) {
          settled = true;
          resolveChat();
        }
      }
    });
    response.on('error', (error) => {
      if (!settled) rejectChat(error);
    });
    response.on('end', () => {
      if (!settled) rejectChat(new Error('SSE stream closed before the chat event arrived.'));
    });
  });
  request.on('error', (error) => {
    if (!opened) rejectOpen(error);
    if (!settled) rejectChat(error);
  });
  return { request, opened: openedPromise, receivedChat: chatPromise };
}

async function main() {
  const login = await postJson('/api/login', { username: adminUsername, password: adminPassword, code: createTotp(adminTotpSecret) });
  const cookie = login.response.headers.get('set-cookie')?.split(';')[0];
  if (!cookie) throw new Error('Login succeeded but no administrator session cookie was returned.');
  if (login.data.totpSetupRequired) throw new Error('Authenticator setup is incomplete; enroll TOTP before running the load test.');

  const created = await postJson('/api/rooms', {
    name: `Specri load test · ${clientCount} synthetic users`,
    type: 'classroom',
  }, { cookie });
  const { room, roomToken: hostToken } = created.data;
  console.log(`Created test room ${room.code}. Adding ${clientCount.toLocaleString()} synthetic participants…`);

  const tokens = [hostToken];
  for (let start = 0; start < clientCount; start += batchSize) {
    const jobs = [];
    const end = Math.min(clientCount, start + batchSize);
    for (let i = start; i < end; i += 1) {
      jobs.push(postJson('/api/join', { code: room.code, name: `Load user ${i + 1}` }));
    }
    const results = await Promise.all(jobs);
    for (const result of results) tokens.push(result.data.roomToken);
    console.log(`  Joined ${end.toLocaleString()} / ${clientCount.toLocaleString()}`);
  }

  const stateResponse = await fetch(new URL('/api/room/state', base), { headers: { 'x-room-token': hostToken } });
  const state = await stateResponse.json();
  console.log(`Room snapshot: ${state.participantTotal} participants; ${state.participants.length} names returned in bounded preview.`);

  console.log(`Opening ${tokens.length.toLocaleString()} realtime SSE streams…`);
  const streams = tokens.map(openEventStream);
  try {
    await Promise.race([
      Promise.all(streams.map((stream) => stream.opened)),
      new Promise((_, reject) => setTimeout(() => reject(new Error('Timed out while opening SSE streams.')), timeoutMs)),
    ]);
    console.log('All realtime streams are connected. Broadcasting a chat event…');
    await postJson('/api/room/chat', { text: 'SPECRI synthetic load-test fanout' }, { 'x-room-token': hostToken });
    const outcomes = await Promise.allSettled(streams.map((stream) => Promise.race([
      stream.receivedChat,
      new Promise((_, reject) => setTimeout(() => reject(new Error('chat fanout timeout')), timeoutMs)),
    ])));
    const received = outcomes.filter((result) => result.status === 'fulfilled').length;
    console.log(`Chat event received by ${received.toLocaleString()} / ${tokens.length.toLocaleString()} streams.`);
    console.log('NOTE: this is a control-plane test only; it does not load-test SFU media.');
    if (state.participantTotal !== tokens.length || state.participants.length > 50 || received !== tokens.length) process.exitCode = 1;
  } finally {
    for (const stream of streams) stream.request.destroy();
    try { await postJson('/api/room/close', {}, { 'x-room-token': hostToken }); } catch { /* room may already be gone */ }
    agent.destroy();
  }
}

main().catch((error) => {
  console.error(`Load test failed: ${error.message}`);
  agent.destroy();
  process.exitCode = 1;
});
