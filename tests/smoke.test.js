/*
 * SPECRI integration smoke tests.
 * Copyright (C) 2026 darshseraphic
 * SPDX-License-Identifier: AGPL-3.0-only
 */
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { spawn, execFileSync } = require('node:child_process');
const http = require('node:http');
const https = require('node:https');
const net = require('node:net');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const crypto = require('node:crypto');

const PROJECT_ROOT = path.resolve(__dirname, '..');
const SERVER_PATH = path.join(PROJECT_ROOT, 'src', 'server.js');

function testHostDataEnvironment(home) {
  return { HOME: home, LOCALAPPDATA: home, XDG_DATA_HOME: home };
}

function testHostDataDirectory(home) {
  if (process.platform === 'win32') return path.join(home, 'SPECRI', 'data');
  if (process.platform === 'darwin') return path.join(home, 'Library', 'Application Support', 'SPECRI', 'data');
  return path.join(home, 'specri', 'data');
}

function decodeBase32(value) {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
  let bits = 0;
  let buffer = 0;
  const output = [];
  for (const character of String(value).toUpperCase().replace(/=+$/g, '')) {
    const index = alphabet.indexOf(character);
    assert.notEqual(index, -1, 'TOTP secret should be Base32');
    buffer = (buffer << 5) | index;
    bits += 5;
    if (bits >= 8) { output.push((buffer >>> (bits - 8)) & 255); bits -= 8; }
  }
  return Buffer.from(output);
}

function makeTotp(secret, timestampMs = Date.now()) {
  const counter = BigInt(Math.floor(timestampMs / 1000 / 30));
  const message = Buffer.alloc(8);
  message.writeBigUInt64BE(counter);
  const digest = crypto.createHmac('sha1', decodeBase32(secret)).update(message).digest();
  const offset = digest[digest.length - 1] & 0x0f;
  const binary = ((digest[offset] & 0x7f) << 24) | ((digest[offset + 1] & 0xff) << 16)
    | ((digest[offset + 2] & 0xff) << 8) | (digest[offset + 3] & 0xff);
  return String(binary % 1_000_000).padStart(6, '0');
}

async function waitForServer(child, getOutput, timeoutMs = 10_000) {
  const startedAt = Date.now();
  while (Date.now() - startedAt < timeoutMs) {
    const match = getOutput().match(/This computer:\s+http:\/\/127\.0\.0\.1:(\d+)/);
    if (match) {
      const port = Number(match[1]);
      try {
        const response = await fetch(`http://127.0.0.1:${port}/api/health`);
        if (response.ok) return port;
      } catch {
        // Wait for the listener to accept connections.
      }
    }
    if (child.exitCode !== null) throw new Error(`SPECRI exited before startup.\n${getOutput()}`);
    await new Promise((resolve) => setTimeout(resolve, 80));
  }
  throw new Error(`Timed out waiting for SPECRI to start.\n${getOutput()}`);
}

async function readUntil(reader, needle, timeoutMs = 5_000) {
  const decoder = new TextDecoder();
  let buffer = '';
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const remaining = Math.max(1, deadline - Date.now());
    let timer;
    const timeout = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(`Timed out waiting for SSE event: ${needle}`)), remaining);
    });
    let result;
    try { result = await Promise.race([reader.read(), timeout]); }
    finally { clearTimeout(timer); }
    if (result.done) break;
    buffer += decoder.decode(result.value, { stream: true });
    if (buffer.includes(needle)) return buffer;
  }
  throw new Error(`SSE stream did not contain ${needle}. Received: ${buffer}`);
}

test('SPECRI server, authentication, room APIs, SSE and static files', async (t) => {
  const dataHome = fs.mkdtempSync(path.join(os.tmpdir(), 'specri-test-data-home-'));
  const dataDirectory = testHostDataDirectory(dataHome);
  let output = '';
  const child = spawn(process.execPath, [SERVER_PATH], {
    cwd: PROJECT_ROOT,
    env: {
      ...process.env,
      SPECRI_HOST: '127.0.0.1',
      ...testHostDataEnvironment(dataHome),
      PORT: '0',
      NO_OPEN: '1',
      SPECRI_DATA_DIR: '',
      XDG_DATA_HOME: dataHome,
      SPECRI_MDNS: '0',
      SPECRI_HTTPS: '0',
      SPECRI_LIVEKIT_ENABLED: '0',
      SPECRI_SOURCE_URL: 'https://github.com/darshseraphic/specri',
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.setEncoding('utf8');
  child.stderr.setEncoding('utf8');
  child.stdout.on('data', (chunk) => { output += chunk; });
  child.stderr.on('data', (chunk) => { output += chunk; });

  let baseUrl;
  let cookie;
  let hostRoomToken;
  let participantRoomToken;
  let roomCode;
  let eventReader;

  t.after(async () => {
    try { await eventReader?.cancel(); } catch { /* stream may already be closed */ }
    if (child.exitCode === null) {
      child.kill('SIGTERM');
      await Promise.race([
        new Promise((resolve) => child.once('exit', resolve)),
        new Promise((resolve) => setTimeout(resolve, 2_500)),
      ]);
      if (child.exitCode === null) child.kill('SIGKILL');
    }
    fs.rmSync(dataHome, { recursive: true, force: true });
  });

  const port = await waitForServer(child, () => output);
  baseUrl = `http://127.0.0.1:${port}`;
  const origin = baseUrl;
  const json = (value) => ({
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Origin: origin },
    body: JSON.stringify(value),
  });
  const adminFetch = (route, options = {}) => fetch(`${baseUrl}${route}`, {
    ...options,
    headers: { ...(options.headers || {}), ...(cookie ? { Cookie: cookie } : {}) },
  });

  const health = await fetch(`${baseUrl}/api/health`);
  assert.equal(health.status, 200);
  const healthPayload = await health.json();
  assert.equal(healthPayload.appName, 'SPECRI');
  assert.equal(healthPayload.hostName, 'specri.local');
  assert.equal(healthPayload.protocol, 'http', 'test mode explicitly disables local TLS');
  assert.equal(healthPayload.mediaMode, 'peer-to-peer-up-to-6');
  assert.ok(health.headers.get('content-security-policy'));
  assert.equal(health.headers.get('x-content-type-options'), 'nosniff');

  const homepage = await fetch(`${baseUrl}/`);
  assert.equal(homepage.status, 200);
  assert.match(await homepage.text(), /SPECRI/);
  const licenseText = await fetch(`${baseUrl}/AGPL-3.0.txt`);
  assert.equal(licenseText.status, 200);
  assert.match(licenseText.headers.get('content-type'), /text\/plain/);
  const appScript = await fetch(`${baseUrl}/app.js`);
  assert.equal(appScript.status, 200);
  const appSource = await appScript.text();
  assert.match(appSource, /function escapeHtml/);
  assert.match(appSource, /sourceUrl/);
  assert.match(appSource, /const order = \['light', 'dark', 'system'\]/, 'theme cycle should remain Light → Dark → System');
  assert.match(appSource, /name=\"username\"/, 'setup and sign-in forms should collect an administrator username');
  assert.match(appSource, /auth-theme-control/, 'setup and sign-in screens should expose a theme control');
  assert.match(appSource, /renderTotpEnrollmentPage/, 'administrator setup should include authenticator enrollment');
  assert.match(appSource, /renderPasswordRecoveryPage/, 'administrator login should include password recovery');
  assert.match(appSource, /recovery-code-grid/, 'authenticator setup should show one-time recovery codes');
  assert.match(appSource, /function getLanConnectionOptions/, 'LAN join links should be assembled by the shared network-link helper');
  assert.match(appSource, /Direct LAN IPv4/, 'direct LAN IPv4 links should be clearly labelled');
  assert.match(appSource, /numeric IPv4 URL/, 'the UI should direct phone users to a numeric LAN address');
  assert.match(appSource, /api\/lan-qr\.svg/, 'the UI should show a direct-IP QR code for phones');
  assert.match(appSource, /function renderRoleChooser/, 'the root entry should show the role chooser before administrator sign-in');
  assert.match(appSource, /Who are you\?/, 'the role chooser should ask visitors who they are');
  assert.match(appSource, /choose-administrator/, 'the role chooser should offer administrator access');
  assert.match(appSource, /choose-participant/, 'the role chooser should offer participant access');
  assert.match(appSource, /function renderJoinPage\(code\)/, 'participants should have a direct join flow');
  assert.match(appSource, /id=\"join-code\"/, 'the participant landing flow should collect a session code');
  assert.match(appSource, /specri_display_name/, 'participant display names should be remembered locally for convenience');

  const stylesheet = await fetch(`${baseUrl}/styles.css`);
  assert.equal(stylesheet.status, 200);
  assert.match(stylesheet.headers.get('content-type'), /text\/css/);
  const cssSource = await stylesheet.text();
  assert.match(cssSource, /:root\[data-theme=\"dark\"\]/, 'dark theme rules should be present');
  assert.match(cssSource, /auth-theme-control/, 'setup and sign-in screens should have a theme control layout');
  assert.match(cssSource, /@media \(max-width: 800px\)/, 'mobile/tablet responsive rules should be present');
  assert.match(cssSource, /\.mobile-nav/, 'mobile navigation styles should be present');
  assert.match(cssSource, /100svh/, 'mobile layouts should account for dynamic mobile browser viewport height');
  assert.match(cssSource, /safe-area-inset-bottom/, 'mobile layouts should respect device safe areas');
  assert.match(cssSource, /position: fixed;[\s\S]{0,180}mobile-nav|mobile-nav[\s\S]{0,900}position: fixed;/, 'mobile dashboard should use thumb-reachable fixed navigation');
  assert.match(cssSource, /max-width: 360px/, 'very narrow phone layouts should have a dedicated breakpoint');

  const traversal = await fetch(`${baseUrl}/..%2Fsrc%2Fserver.js`);
  assert.ok([403, 404].includes(traversal.status), `unexpected traversal response ${traversal.status}`);

  const bootstrap = await (await fetch(`${baseUrl}/api/bootstrap`)).json();
  assert.equal(bootstrap.setupRequired, true);
  assert.equal(bootstrap.hostName, 'specri.local');
  assert.equal(bootstrap.hostUrl, '', 'mDNS must be disabled by default; numeric IPs/QR are the default phone path');
  assert.ok(Array.isArray(bootstrap.lanAddresses));
  for (const entry of bootstrap.lanAddresses) {
    assert.match(entry.address, /^\d{1,3}(?:\.\d{1,3}){3}$/);
    assert.equal(entry.url, `http://${entry.address}:${port}`);
    assert.equal(entry.preferred, bootstrap.lanAddresses[0]?.address === entry.address);
  }
  if (bootstrap.lanAddresses.length) {
    const lanAddress = bootstrap.lanAddresses[0].address;
    const qr = await fetch(`${baseUrl}/api/lan-qr.svg?address=${encodeURIComponent(lanAddress)}&path=%2Fjoin%2FAB12CD`);
    assert.equal(qr.status, 200);
    assert.match(qr.headers.get('content-type'), /image\/svg\+xml/);
    assert.match(await qr.text(), /<svg/);
    const invalidQr = await fetch(`${baseUrl}/api/lan-qr.svg?address=203.0.113.15&path=%2F`);
    assert.equal(invalidQr.status, 400);
  }
  const invalidQrPath = await fetch(`${baseUrl}/api/lan-qr.svg?address=${encodeURIComponent(bootstrap.lanAddresses[0]?.address || '127.0.0.1')}&path=%2Fapi%2Fhealth`);
  assert.equal(invalidQrPath.status, 400);
  assert.equal(bootstrap.sourceUrl, 'https://github.com/darshseraphic/specri');
  assert.equal(bootstrap.protocol, 'http');
  assert.equal(bootstrap.secureContext, false);

  const unauthorized = await fetch(`${baseUrl}/api/dashboard`);
  assert.equal(unauthorized.status, 401);
  const unauthorizedQr = await fetch(`${baseUrl}/api/totp/enrollment-qr.svg`);
  assert.equal(unauthorizedQr.status, 401, 'the enrollment QR must not be publicly readable');
  const crossOrigin = await fetch(`${baseUrl}/api/login`, {
    ...json({ password: 'not-used' }),
    headers: { 'Content-Type': 'application/json', Origin: 'https://attacker.example' },
  });
  assert.equal(crossOrigin.status, 403);

  const unsupportedContentType = await fetch(`${baseUrl}/api/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'text/plain', Origin: origin },
    body: 'not-json',
  });
  assert.equal(unsupportedContentType.status, 415);
  const crossSiteMetadata = await fetch(`${baseUrl}/api/logout`, {
    method: 'POST',
    headers: { 'Sec-Fetch-Site': 'cross-site' },
  });
  assert.equal(crossSiteMetadata.status, 403);

  const invalidSetup = await fetch(`${baseUrl}/api/setup`, json({ username: 'x', password: 'test-password-123', confirm: 'test-password-123' }));
  assert.equal(invalidSetup.status, 400, 'first-run setup must require a valid administrator username');

  const setup = await fetch(`${baseUrl}/api/setup`, json({ username: 'Darshan', password: 'test-password-123', confirm: 'test-password-123' }));
  assert.equal(setup.status, 200);
  assert.equal((await setup.json()).totpSetupRequired, true, 'creating an administrator account must require authenticator enrollment');
  const setCookie = setup.headers.get('set-cookie');
  assert.match(setCookie, /HttpOnly/i);
  assert.match(setCookie, /SameSite=Strict/i);
  cookie = setCookie.split(';')[0];
  const enrollmentResponse = await adminFetch('/api/totp/enrollment');
  assert.equal(enrollmentResponse.status, 200);
  const enrollment = await enrollmentResponse.json();
  assert.match(enrollment.secret, /^[A-Z2-7]{32}$/);
  assert.match(enrollment.otpauthUri, /^otpauth:\/\/totp\/SPECRI%3Adarshan\?/);
  const qrResponse = await adminFetch('/api/totp/enrollment-qr.svg');
  assert.equal(qrResponse.status, 200);
  assert.match(qrResponse.headers.get('content-type'), /image\/svg\+xml/);
  assert.match(await qrResponse.text(), /<svg[\s\S]*<path/);
  const pendingDashboard = await adminFetch('/api/dashboard');
  assert.equal(pendingDashboard.status, 401, 'an enrollment-only session must not have dashboard privileges');
  const enabled = await adminFetch('/api/totp/enable', json({ code: makeTotp(enrollment.secret) }));
  assert.equal(enabled.status, 200);
  const recoveryCodes = (await enabled.json()).recoveryCodes;
  assert.equal(recoveryCodes.length, 10, 'enabling 2FA should generate one-time recovery codes');
  assert.ok(recoveryCodes.every((code) => /^[A-F0-9]{5}(?:-[A-F0-9]{5}){3}$/.test(code)));
  const completeEnrollment = await adminFetch('/api/totp/complete', json({}));
  assert.equal(completeEnrollment.status, 200);
  const storedConfig = fs.readFileSync(path.join(dataDirectory, 'config.json'), 'utf8');
  assert.doesNotMatch(storedConfig, /test-password-123/);
  assert.doesNotMatch(storedConfig, new RegExp(recoveryCodes[0].replace(/-/g, '')));
  assert.match(storedConfig, /passwordSalt/);
  assert.match(storedConfig, /passwordHash/);
  assert.match(storedConfig, /\"adminUsername\": \"darshan\"/);
  assert.match(storedConfig, /\"totpEnabled\": true/);
  assert.match(output, /PHONE \/ TABLET ADDRESS/);
  assert.match(output, /mDNS hostname discovery is disabled by default/);
  assert.match(output, /Setup-Firewall\.bat/);
  assert.match(output, /Persistent host data:/);

  // Start a second server process against the same host data directory to verify
  // that the administrator password survives a server restart.
  let restartOutput = '';
  const restartChild = spawn(process.execPath, [SERVER_PATH], {
    cwd: PROJECT_ROOT,
    env: { ...process.env, ...testHostDataEnvironment(dataHome), SPECRI_HOST: '127.0.0.1', PORT: '0', NO_OPEN: '1', SPECRI_MDNS: '0', SPECRI_HTTPS: '0', SPECRI_LIVEKIT_ENABLED: '0', SPECRI_DATA_DIR: '' },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  restartChild.stdout.setEncoding('utf8');
  restartChild.stderr.setEncoding('utf8');
  restartChild.stdout.on('data', (chunk) => { restartOutput += chunk; });
  restartChild.stderr.on('data', (chunk) => { restartOutput += chunk; });
  const restartPort = await waitForServer(restartChild, () => restartOutput);
  try {
    const restartBase = `http://127.0.0.1:${restartPort}`;
    const restartBootstrap = await (await fetch(`${restartBase}/api/bootstrap`)).json();
    assert.equal(restartBootstrap.setupRequired, false, 'host password setup must persist after restart');
    assert.equal(restartBootstrap.totpEnabled, true, 'authenticator 2FA state must persist after restart');
    const repeatedSetup = await fetch(`${restartBase}/api/setup`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', Origin: restartBase },
      body: JSON.stringify({ username: 'other-admin', password: 'another-password-123', confirm: 'another-password-123' }),
    });
    assert.equal(repeatedSetup.status, 409, 'first-run password setup must not become available again after restart');
    const missingSecondFactor = await fetch(`${restartBase}/api/login`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', Origin: restartBase },
      body: JSON.stringify({ username: 'darshan', password: 'test-password-123' }),
    });
    assert.equal(missingSecondFactor.status, 401, 'password alone must not unlock an account with 2FA enabled');
    const invalidSecondFactor = await fetch(`${restartBase}/api/login`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', Origin: restartBase },
      body: JSON.stringify({ username: 'darshan', password: 'test-password-123', code: '000000' }),
    });
    assert.equal(invalidSecondFactor.status, 401, 'an invalid authenticator code must be rejected');
    const persistedLogin = await fetch(`${restartBase}/api/login`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', Origin: restartBase },
      body: JSON.stringify({ username: 'DARSHAN', password: 'test-password-123', code: makeTotp(enrollment.secret, Date.now() + 30_000) }),
    });
    assert.equal(persistedLogin.status, 200, 'the original host password plus authenticator code must authenticate after restart');
    const resetPassword = await fetch(`${restartBase}/api/password-reset`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', Origin: restartBase },
      body: JSON.stringify({ username: 'darshan', code: recoveryCodes[0], password: 'updated-host-password-456', confirm: 'updated-host-password-456' }),
    });
    assert.equal(resetPassword.status, 200, 'an unused recovery code should be accepted for password reset');
    const reusedRecoveryLogin = await fetch(`${restartBase}/api/login`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', Origin: restartBase },
      body: JSON.stringify({ username: 'darshan', password: 'updated-host-password-456', code: recoveryCodes[0] }),
    });
    assert.equal(reusedRecoveryLogin.status, 401, 'a recovery code must work only once');
    const resetLogin = await fetch(`${restartBase}/api/login`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', Origin: restartBase },
      body: JSON.stringify({ username: 'darshan', password: 'updated-host-password-456', code: recoveryCodes[1] }),
    });
    assert.equal(resetLogin.status, 200, 'the new password and authenticator code should sign in');
    const badUsername = await fetch(`${restartBase}/api/login`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', Origin: restartBase },
      body: JSON.stringify({ username: 'not-darshan', password: 'test-password-123' }),
    });
    assert.equal(badUsername.status, 401, 'a non-matching administrator username must be rejected');
    assert.match((await badUsername.json()).error, /username or password/i);
  } finally {
    if (restartChild.exitCode === null) {
      restartChild.kill('SIGTERM');
      await Promise.race([new Promise((resolve) => restartChild.once('exit', resolve)), new Promise((resolve) => setTimeout(resolve, 2500))]);
      if (restartChild.exitCode === null) restartChild.kill('SIGKILL');
    }
  }
  const auth = await adminFetch('/api/auth');
  assert.equal((await auth.json()).authenticated, true);

  const dashboardBefore = await adminFetch('/api/dashboard');
  assert.equal(dashboardBefore.status, 200);
  assert.equal((await dashboardBefore.json()).activeLocalSessionCount, 0);

  const createRoom = await adminFetch('/api/rooms', json({ name: 'CI classroom', type: 'classroom', password: '' }));
  assert.equal(createRoom.status, 201);
  const created = await createRoom.json();
  roomCode = created.room.code;
  hostRoomToken = created.roomToken;
  assert.equal(created.room.participantCount, 1);

  const join = await fetch(`${baseUrl}/api/join`, json({ code: roomCode, name: 'Test Participant', password: '' }));
  assert.equal(join.status, 200);
  const joined = await join.json();
  participantRoomToken = joined.roomToken;

  const state = await fetch(`${baseUrl}/api/room/state`, { headers: { 'X-Room-Token': participantRoomToken } });
  assert.equal(state.status, 200);
  assert.equal((await state.json()).participantTotal, 2);

  const eventStream = await fetch(`${baseUrl}/api/room/events`, { headers: { 'X-Room-Token': participantRoomToken, Accept: 'text/event-stream' } });
  assert.equal(eventStream.status, 200);
  eventReader = eventStream.body.getReader();
  await readUntil(eventReader, 'realtime stream connected');

  const chat = await fetch(`${baseUrl}/api/room/chat`, {
    ...json({ text: '<img src=x onerror=alert(1)>' }),
    headers: { 'Content-Type': 'application/json', Origin: origin, 'X-Room-Token': participantRoomToken },
  });
  assert.equal(chat.status, 201);
  const eventFrame = await readUntil(eventReader, 'onerror=alert(1)');
  assert.match(eventFrame, /event: chat/);

  const notHost = await fetch(`${baseUrl}/api/room/close`, {
    ...json({}),
    headers: { 'Content-Type': 'application/json', Origin: origin, 'X-Room-Token': participantRoomToken },
  });
  assert.equal(notHost.status, 403);

  const closeRoom = await fetch(`${baseUrl}/api/room/close`, {
    ...json({}),
    headers: { 'Content-Type': 'application/json', Origin: origin, 'X-Room-Token': hostRoomToken },
  });
  assert.equal(closeRoom.status, 200);

  const expiredToken = await fetch(`${baseUrl}/api/room/state`, { headers: { 'X-Room-Token': participantRoomToken } });
  assert.equal(expiredToken.status, 401);

  const invalidLoginAttempts = [];
  for (let index = 0; index < 8; index += 1) {
    invalidLoginAttempts.push(await fetch(`${baseUrl}/api/login`, json({ username: 'darshan', password: 'incorrect-password' })));
  }
  assert.ok(invalidLoginAttempts.every((response) => response.status === 401));
  const rateLimited = await fetch(`${baseUrl}/api/login`, json({ username: 'darshan', password: 'incorrect-password' }));
  assert.equal(rateLimited.status, 429);
  assert.ok(rateLimited.headers.get('retry-after'));

  const protectedRoomResponse = await adminFetch('/api/rooms', json({ name: 'Protected classroom', type: 'classroom', password: 'room-password-123' }));
  assert.equal(protectedRoomResponse.status, 201);
  const protectedRoom = (await protectedRoomResponse.json()).room;
  for (let index = 0; index < 8; index += 1) {
    const wrongPassword = await fetch(`${baseUrl}/api/join`, json({ code: protectedRoom.code, name: `Wrong ${index}`, password: 'incorrect' }));
    assert.equal(wrongPassword.status, 401);
  }
  const roomJoinLimited = await fetch(`${baseUrl}/api/join`, json({ code: protectedRoom.code, name: 'Blocked attempt', password: 'incorrect' }));
  assert.equal(roomJoinLimited.status, 429);
  assert.ok(roomJoinLimited.headers.get('retry-after'));
});

test('SPECRI supports TOTP-based password reset and rejects replayed authenticator steps', async (t) => {
  const dataDirectory = fs.mkdtempSync(path.join(os.tmpdir(), 'specri-totp-reset-'));
  let output = '';
  const child = spawn(process.execPath, [SERVER_PATH], {
    cwd: PROJECT_ROOT,
    env: { ...process.env, SPECRI_HOST: '127.0.0.1', PORT: '0', NO_OPEN: '1', SPECRI_MDNS: '0', SPECRI_HTTPS: '0', SPECRI_LIVEKIT_ENABLED: '0', SPECRI_DATA_DIR: dataDirectory },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.setEncoding('utf8');
  child.stderr.setEncoding('utf8');
  child.stdout.on('data', (chunk) => { output += chunk; });
  child.stderr.on('data', (chunk) => { output += chunk; });
  t.after(async () => {
    if (child.exitCode === null) {
      child.kill('SIGTERM');
      await Promise.race([new Promise((resolve) => child.once('exit', resolve)), new Promise((resolve) => setTimeout(resolve, 2500))]);
      if (child.exitCode === null) child.kill('SIGKILL');
    }
    fs.rmSync(dataDirectory, { recursive: true, force: true });
  });

  const port = await waitForServer(child, () => output);
  const baseUrl = `http://127.0.0.1:${port}`;
  const post = (body) => ({ method: 'POST', headers: { 'Content-Type': 'application/json', Origin: baseUrl }, body: JSON.stringify(body) });
  const setup = await fetch(`${baseUrl}/api/setup`, post({ username: 'owner', password: 'initial-password-123', confirm: 'initial-password-123' }));
  assert.equal(setup.status, 200);
  const cookie = setup.headers.get('set-cookie').split(';')[0];
  const enrollment = await fetch(`${baseUrl}/api/totp/enrollment`, { headers: { Cookie: cookie } }).then((response) => response.json());
  const initialCode = makeTotp(enrollment.secret);
  const enabled = await fetch(`${baseUrl}/api/totp/enable`, { ...post({ code: initialCode }), headers: { 'Content-Type': 'application/json', Origin: baseUrl, Cookie: cookie } });
  assert.equal(enabled.status, 200);
  const recoveryCodes = (await enabled.json()).recoveryCodes;

  const replayedCodeReset = await fetch(`${baseUrl}/api/password-reset`, post({
    username: 'owner', code: initialCode, password: 'should-not-work-123', confirm: 'should-not-work-123',
  }));
  assert.equal(replayedCodeReset.status, 400, 'the time-step code used to enable 2FA must not be reusable');

  const totpPasswordReset = await fetch(`${baseUrl}/api/password-reset`, post({
    username: 'owner', code: makeTotp(enrollment.secret, Date.now() + 30_000),
    password: 'new-owner-password-456', confirm: 'new-owner-password-456',
  }));
  assert.equal(totpPasswordReset.status, 200, 'a fresh authenticator code should authorize password reset');

  const loginWithRecovery = await fetch(`${baseUrl}/api/login`, post({
    username: 'owner', password: 'new-owner-password-456', code: recoveryCodes[0],
  }));
  assert.equal(loginWithRecovery.status, 200, 'the new password should work with an unused recovery code');
});



test('SPECRI serves the app over HTTPS and exposes only the public CA through the onboarding portal', async (t) => {
  try { execFileSync('openssl', ['version'], { stdio: 'ignore' }); }
  catch { t.skip('OpenSSL is not available in this test environment; Windows certificate provisioning is validated on Windows hosts.'); return; }

  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'specri-tls-test-'));
  const certs = path.join(temp, 'certs');
  const dataDirectory = path.join(temp, 'data');
  fs.mkdirSync(certs, { recursive: true });
  fs.mkdirSync(dataDirectory, { recursive: true });
  const caKey = path.join(certs, 'ca.key');
  const caPem = path.join(certs, 'ca.pem');
  const serverKey = path.join(certs, 'server.key');
  const serverCsr = path.join(certs, 'server.csr');
  const serverPem = path.join(certs, 'server.pem');
  const serverPfx = path.join(certs, 'server.pfx');
  const rootDer = path.join(certs, 'root.cer');
  const passwordFile = path.join(certs, 'password.txt');
  const extensions = path.join(certs, 'server-ext.cnf');

  execFileSync('openssl', ['req', '-x509', '-newkey', 'rsa:3072', '-nodes', '-keyout', caKey, '-out', caPem, '-subj', '/CN=SPECRI Test Root CA', '-days', '365', '-addext', 'basicConstraints=critical,CA:TRUE', '-addext', 'keyUsage=critical,keyCertSign,cRLSign'], { stdio: 'ignore' });
  execFileSync('openssl', ['req', '-newkey', 'rsa:2048', '-nodes', '-keyout', serverKey, '-out', serverCsr, '-subj', '/CN=SPECRI Test Server'], { stdio: 'ignore' });
  fs.writeFileSync(extensions, 'subjectAltName=IP:127.0.0.1,DNS:localhost\nextendedKeyUsage=serverAuth\nkeyUsage=digitalSignature,keyEncipherment\n');
  execFileSync('openssl', ['x509', '-req', '-in', serverCsr, '-CA', caPem, '-CAkey', caKey, '-CAcreateserial', '-out', serverPem, '-days', '120', '-extfile', extensions], { stdio: 'ignore' });
  execFileSync('openssl', ['pkcs12', '-export', '-out', serverPfx, '-inkey', serverKey, '-in', serverPem, '-certfile', caPem, '-passout', 'pass:testpass'], { stdio: 'ignore' });
  execFileSync('openssl', ['x509', '-in', caPem, '-outform', 'DER', '-out', rootDer], { stdio: 'ignore' });
  fs.writeFileSync(passwordFile, 'testpass');

  let output = '';
  const child = spawn(process.execPath, [SERVER_PATH], {
    cwd: PROJECT_ROOT,
    env: {
      ...process.env,
      SPECRI_HOST: '127.0.0.1',
      PORT: '0',
      NO_OPEN: '1',
      SPECRI_MDNS: '0',
      SPECRI_HTTPS: '1',
      SPECRI_BOOTSTRAP_PORT: '0',
      SPECRI_LIVEKIT_ENABLED: '0',
      SPECRI_TLS_PFX: serverPfx,
      SPECRI_TLS_PASSWORD_FILE: passwordFile,
      SPECRI_TLS_ROOT_CERT_FILE: rootDer,
      SPECRI_DATA_DIR: dataDirectory,
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.setEncoding('utf8');
  child.stderr.setEncoding('utf8');
  child.stdout.on('data', (chunk) => { output += chunk; });
  child.stderr.on('data', (chunk) => { output += chunk; });
  t.after(async () => {
    if (child.exitCode === null) {
      child.kill('SIGTERM');
      await Promise.race([new Promise((resolve) => child.once('exit', resolve)), new Promise((resolve) => setTimeout(resolve, 2500))]);
      if (child.exitCode === null) child.kill('SIGKILL');
    }
    fs.rmSync(temp, { recursive: true, force: true });
  });

  const startedAt = Date.now();
  let port = 0;
  while (Date.now() - startedAt < 12000) {
    const match = output.match(/This computer:\s+https:\/\/127\.0\.0\.1:(\d+)/);
    if (match) {
      port = Number(match[1]);
      try {
        await new Promise((resolve, reject) => {
          const request = https.get({ hostname: '127.0.0.1', port, path: '/api/health', rejectUnauthorized: false, timeout: 1000 }, (response) => {
            response.resume(); response.on('end', () => response.statusCode === 200 ? resolve() : reject(new Error(`TLS health returned ${response.statusCode}`)));
          });
          request.on('error', reject);
          request.on('timeout', () => request.destroy(new Error('TLS health timeout')));
        });
        break;
      } catch { /* wait for HTTPS listener */ }
    }
    if (child.exitCode !== null) throw new Error(`TLS SPECRI server exited early.\n${output}`);
    await new Promise((resolve) => setTimeout(resolve, 80));
  }
  assert.ok(port > 0, `TLS SPECRI server did not start.\n${output}`);

  const bootstrapMatch = output.match(/Phone certificate setup: http:\/\/[^:]+:(\d+)/);
  assert.ok(bootstrapMatch, `Certificate portal did not start.\n${output}`);
  const bootstrapPort = Number(bootstrapMatch[1]);
  const health = await new Promise((resolve, reject) => {
    https.get({ hostname: '127.0.0.1', port, path: '/api/health', rejectUnauthorized: false }, (response) => {
      let body = ''; response.setEncoding('utf8'); response.on('data', (chunk) => { body += chunk; }); response.on('end', () => resolve(JSON.parse(body)));
    }).on('error', reject);
  });
  assert.equal(health.protocol, 'https');

  const portal = await new Promise((resolve, reject) => {
    http.get({ hostname: '127.0.0.1', port: bootstrapPort, path: '/' }, (response) => {
      let body = ''; response.setEncoding('utf8'); response.on('data', (chunk) => { body += chunk; }); response.on('end', () => resolve({ status: response.statusCode, body }));
    }).on('error', reject);
  });
  assert.equal(portal.status, 200);
  assert.match(portal.body, /Download SPECRI root certificate/);
  assert.match(portal.body, /SHA-256 fingerprint/);
  assert.match(portal.body, new RegExp(`https://127\\.0\\.0\\.1:${port}`));

  const downloadedRoot = await new Promise((resolve, reject) => {
    http.get({ hostname: '127.0.0.1', port: bootstrapPort, path: '/specri-root-ca.cer' }, (response) => {
      const chunks = []; response.on('data', (chunk) => chunks.push(chunk)); response.on('end', () => resolve({ status: response.statusCode, body: Buffer.concat(chunks) }));
    }).on('error', reject);
  });
  assert.equal(downloadedRoot.status, 200);
  assert.deepEqual(downloadedRoot.body, fs.readFileSync(rootDer));
});


test('SPECRI proxies same-origin LiveKit WebSocket upgrade requests to the host-local SFU listener', async (t) => {
  let upstreamRequest = '';
  const upstream = net.createServer((socket) => {
    socket.once('data', (chunk) => {
      upstreamRequest += chunk.toString('utf8');
      socket.write('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n');
    });
  });
  await new Promise((resolve) => upstream.listen(0, '127.0.0.1', resolve));
  const upstreamPort = upstream.address().port;
  const dataDirectory = fs.mkdtempSync(path.join(os.tmpdir(), 'specri-livekit-proxy-'));
  let output = '';
  const child = spawn(process.execPath, [SERVER_PATH], {
    cwd: PROJECT_ROOT,
    env: {
      ...process.env,
      SPECRI_HOST: '127.0.0.1',
      PORT: '0',
      NO_OPEN: '1',
      SPECRI_MDNS: '0',
      SPECRI_HTTPS: '0',
      SPECRI_LIVEKIT_ENABLED: '1',
      SPECRI_LIVEKIT_API_KEY: 'proxy-test-key',
      SPECRI_LIVEKIT_API_SECRET: 'proxy-test-secret-that-is-long-enough-to-sign-a-jwt',
      SPECRI_LIVEKIT_HOST: '127.0.0.1',
      SPECRI_LIVEKIT_PORT: String(upstreamPort),
      SPECRI_DATA_DIR: dataDirectory,
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.setEncoding('utf8');
  child.stderr.setEncoding('utf8');
  child.stdout.on('data', (chunk) => { output += chunk; });
  child.stderr.on('data', (chunk) => { output += chunk; });
  t.after(async () => {
    upstream.close();
    if (child.exitCode === null) {
      child.kill('SIGTERM');
      await Promise.race([new Promise((resolve) => child.once('exit', resolve)), new Promise((resolve) => setTimeout(resolve, 2500))]);
      if (child.exitCode === null) child.kill('SIGKILL');
    }
    fs.rmSync(dataDirectory, { recursive: true, force: true });
  });

  const port = await waitForServer(child, () => output);
  const response = await new Promise((resolve, reject) => {
    const socket = net.connect(port, '127.0.0.1', () => {
      socket.write([
        'GET /rtc?access_token=test-token HTTP/1.1',
        `Host: 127.0.0.1:${port}`,
        `Origin: http://127.0.0.1:${port}`,
        'Upgrade: websocket',
        'Connection: Upgrade',
        'Sec-WebSocket-Version: 13',
        'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==',
        '\r\n',
      ].join('\r\n'));
    });
    let received = '';
    const timeout = setTimeout(() => { socket.destroy(); reject(new Error(`WebSocket proxy did not answer. Received: ${received}\nUpstream: ${upstreamRequest}`)); }, 4000);
    socket.on('data', (chunk) => {
      received += chunk.toString('utf8');
      if (received.includes('101 Switching Protocols')) {
        clearTimeout(timeout);
        socket.destroy();
        resolve(received);
      }
    });
    socket.on('error', (error) => { clearTimeout(timeout); reject(error); });
  });
  assert.match(response, /101 Switching Protocols/);
  assert.match(upstreamRequest, /GET \/rtc\?access_token=test-token HTTP\/1\.1/);
  assert.match(upstreamRequest, new RegExp(`Host: 127\\.0\\.0\\.1:${upstreamPort}`, 'i'));
});

test('SPECRI issues signed LiveKit tokens only to admitted room participants when SFU mode is enabled', async (t) => {
  const dataDirectory = fs.mkdtempSync(path.join(os.tmpdir(), 'specri-livekit-token-'));
  let output = '';
  const apiKey = 'specri-test-key';
  const apiSecret = 'test-only-livekit-secret-with-more-than-32-bytes';
  const child = spawn(process.execPath, [SERVER_PATH], {
    cwd: PROJECT_ROOT,
    env: {
      ...process.env,
      SPECRI_HOST: '127.0.0.1',
      PORT: '0',
      NO_OPEN: '1',
      SPECRI_MDNS: '0',
      SPECRI_HTTPS: '0',
      SPECRI_LIVEKIT_ENABLED: '1',
      SPECRI_LIVEKIT_API_KEY: apiKey,
      SPECRI_LIVEKIT_API_SECRET: apiSecret,
      SPECRI_DATA_DIR: dataDirectory,
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.setEncoding('utf8');
  child.stderr.setEncoding('utf8');
  child.stdout.on('data', (chunk) => { output += chunk; });
  child.stderr.on('data', (chunk) => { output += chunk; });
  t.after(async () => {
    if (child.exitCode === null) {
      child.kill('SIGTERM');
      await Promise.race([new Promise((resolve) => child.once('exit', resolve)), new Promise((resolve) => setTimeout(resolve, 2500))]);
      if (child.exitCode === null) child.kill('SIGKILL');
    }
    fs.rmSync(dataDirectory, { recursive: true, force: true });
  });

  const port = await waitForServer(child, () => output);
  const baseUrl = `http://127.0.0.1:${port}`;
  const post = (route, body, headers = {}) => fetch(`${baseUrl}${route}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Origin: baseUrl, ...headers },
    body: JSON.stringify(body),
  });
  const setup = await post('/api/setup', { username: 'sfu-admin', password: 'test-sfu-password-123', confirm: 'test-sfu-password-123' });
  assert.equal(setup.status, 200);
  const cookie = setup.headers.get('set-cookie').split(';')[0];
  const enrollment = await fetch(`${baseUrl}/api/totp/enrollment`, { headers: { Cookie: cookie } }).then((response) => response.json());
  const enabled = await post('/api/totp/enable', { code: makeTotp(enrollment.secret) }, { Cookie: cookie });
  assert.equal(enabled.status, 200);
  const complete = await post('/api/totp/complete', {}, { Cookie: cookie });
  assert.equal(complete.status, 200);
  const created = await fetch(`${baseUrl}/api/rooms`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Origin: baseUrl, Cookie: cookie },
    body: JSON.stringify({ name: 'SFU token test', type: 'classroom' }),
  });
  assert.equal(created.status, 201);
  const roomInfo = await created.json();
  const hostMedia = await fetch(`${baseUrl}/api/room/media-token`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', Origin: baseUrl, 'X-Room-Token': roomInfo.roomToken }, body: '{}',
  });
  assert.equal(hostMedia.status, 200);
  const hostMediaPayload = await hostMedia.json();
  assert.equal(hostMediaPayload.canPublish, true, 'the classroom host is allowed to publish screen/audio/video');
  const hostClaims = JSON.parse(Buffer.from(hostMediaPayload.token.split('.')[1], 'base64url').toString('utf8'));
  assert.equal(hostClaims.video.canPublish, true);
  const joined = await fetch(`${baseUrl}/api/join`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', Origin: baseUrl },
    body: JSON.stringify({ code: roomInfo.room.code, name: 'SFU participant' }),
  });
  assert.equal(joined.status, 200);
  const participant = await joined.json();
  const tokenResponse = await fetch(`${baseUrl}/api/room/media-token`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Origin: baseUrl, 'X-Room-Token': participant.roomToken },
    body: '{}',
  });
  assert.equal(tokenResponse.status, 200);
  const media = await tokenResponse.json();
  assert.equal(media.enabled, true);
  assert.equal(media.mediaMode, 'livekit-sfu');
  assert.equal(media.url, `wss://127.0.0.1:${port}`);
  const [encodedHeader, encodedPayload, encodedSignature] = media.token.split('.');
  const payload = JSON.parse(Buffer.from(encodedPayload, 'base64url').toString('utf8'));
  const expected = crypto.createHmac('sha256', apiSecret).update(`${encodedHeader}.${encodedPayload}`).digest('base64url');
  assert.equal(encodedSignature, expected, 'the media token must be signed with the host-only LiveKit secret');
  assert.equal(payload.iss, apiKey);
  assert.equal(payload.sub, participant.participantId);
  assert.equal(payload.video.roomJoin, true);
  assert.equal(payload.video.room, `specri-${roomInfo.room.id}`);
  assert.equal(payload.video.canPublish, false, 'a classroom participant is subscribed as a viewer, not an automatic publisher');
  assert.equal(media.canPublish, false);
  assert.ok(payload.exp > Math.floor(Date.now() / 1000));
});

test('SPECRI migrates a legacy in-project admin password into the persistent host data directory', async (t) => {
  const temporaryRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'specri-migration-project-'));
  const dataHome = fs.mkdtempSync(path.join(os.tmpdir(), 'specri-migration-data-home-'));
  const projectSrc = path.join(temporaryRoot, 'src');
  const projectPublic = path.join(temporaryRoot, 'public');
  const projectData = path.join(temporaryRoot, 'data');
  fs.mkdirSync(projectSrc, { recursive: true });
  fs.mkdirSync(projectPublic, { recursive: true });
  fs.mkdirSync(projectData, { recursive: true });
  fs.copyFileSync(SERVER_PATH, path.join(projectSrc, 'server.js'));
  fs.cpSync(path.join(PROJECT_ROOT, 'src', 'vendor'), path.join(projectSrc, 'vendor'), { recursive: true });
  fs.cpSync(path.join(PROJECT_ROOT, 'public'), projectPublic, { recursive: true });

  const legacyPassword = 'legacy-host-password-123';
  const salt = crypto.randomBytes(16).toString('hex');
  const hash = crypto.scryptSync(legacyPassword, salt, 64).toString('hex');
  fs.writeFileSync(path.join(projectData, 'config.json'), JSON.stringify({
    passwordSalt: salt,
    passwordHash: hash,
    createdAt: new Date().toISOString(),
  }, null, 2));

  let output = '';
  const child = spawn(process.execPath, [path.join(projectSrc, 'server.js')], {
    cwd: temporaryRoot,
    env: { ...process.env, ...testHostDataEnvironment(dataHome), SPECRI_HOST: '127.0.0.1', PORT: '0', NO_OPEN: '1', SPECRI_MDNS: '0', SPECRI_HTTPS: '0', SPECRI_LIVEKIT_ENABLED: '0', SPECRI_DATA_DIR: '' },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.setEncoding('utf8');
  child.stderr.setEncoding('utf8');
  child.stdout.on('data', (chunk) => { output += chunk; });
  child.stderr.on('data', (chunk) => { output += chunk; });
  t.after(async () => {
    if (child.exitCode === null) {
      child.kill('SIGTERM');
      await Promise.race([new Promise((resolve) => child.once('exit', resolve)), new Promise((resolve) => setTimeout(resolve, 2500))]);
      if (child.exitCode === null) child.kill('SIGKILL');
    }
    fs.rmSync(temporaryRoot, { recursive: true, force: true });
    fs.rmSync(dataHome, { recursive: true, force: true });
  });

  const port = await waitForServer(child, () => output);
  const baseUrl = `http://127.0.0.1:${port}`;
  const migratedConfig = path.join(testHostDataDirectory(dataHome), 'config.json');
  assert.equal(fs.existsSync(migratedConfig), true, 'legacy host config should be copied into OS application data');
  assert.match(output, /Migrated existing administrator settings/);
  const bootstrap = await (await fetch(`${baseUrl}/api/bootstrap`)).json();
  assert.equal(bootstrap.setupRequired, false, 'migration must not re-open first-time password setup');
  const configAfterMigration = JSON.parse(fs.readFileSync(migratedConfig, 'utf8'));
  assert.equal(configAfterMigration.adminUsername, 'admin', 'legacy password-only settings should receive the compatibility username');
  const login = await fetch(`${baseUrl}/api/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Origin: baseUrl },
    body: JSON.stringify({ username: 'admin', password: legacyPassword }),
  });
  assert.equal(login.status, 200, 'the pre-upgrade administrator password should remain valid after migration');
  assert.equal((await login.json()).totpSetupRequired, true, 'legacy accounts should be prompted to enroll an authenticator before dashboard access');
  const legacyCookie = login.headers.get('set-cookie').split(';')[0];
  const enrollment = await fetch(`${baseUrl}/api/totp/enrollment`, { headers: { Cookie: legacyCookie } });
  assert.equal(enrollment.status, 200, 'legacy account should be able to resume authenticator enrollment');
});

test('SPECRI handles SIGTERM and exits cleanly', { skip: process.platform === 'win32' ? 'Windows process termination does not deliver POSIX SIGTERM' : false }, async (t) => {
  const dataDirectory = fs.mkdtempSync(path.join(os.tmpdir(), 'specri-shutdown-data-'));
  let output = '';
  const child = spawn(process.execPath, [SERVER_PATH], {
    cwd: PROJECT_ROOT,
    env: {
      ...process.env,
      SPECRI_HOST: '127.0.0.1',
      PORT: '0',
      NO_OPEN: '1',
      SPECRI_DATA_DIR: dataDirectory,
      SPECRI_MDNS: '0',
      SPECRI_HTTPS: '0',
      SPECRI_LIVEKIT_ENABLED: '0',
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.setEncoding('utf8');
  child.stderr.setEncoding('utf8');
  child.stdout.on('data', (chunk) => { output += chunk; });
  child.stderr.on('data', (chunk) => { output += chunk; });

  t.after(() => fs.rmSync(dataDirectory, { recursive: true, force: true }));
  await waitForServer(child, () => output);
  child.kill('SIGTERM');
  const exitCode = await Promise.race([
    new Promise((resolve) => child.once('exit', resolve)),
    new Promise((_, reject) => setTimeout(() => reject(new Error(`Server did not stop cleanly. Output: ${output}`)), 5_000)),
  ]);
  assert.equal(exitCode, 0);
  assert.match(output, /Stopping SPECRI/);
});
