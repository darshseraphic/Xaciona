/*
 * SPECRI — local-first collaboration workspace.
 * Copyright (C) 2026 darshseraphic
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * This program is free software: you can redistribute it and/or modify it under
 * the terms of the GNU Affero General Public License as published by the Free
 * Software Foundation, version 3. See the LICENSE file for details.
 * This program is distributed in the hope that it will be useful, but WITHOUT
 * ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or
 * FITNESS FOR A PARTICULAR PURPOSE.
 */
'use strict';

const http = require('node:http');
const https = require('node:https');
const net = require('node:net');
const dgram = require('node:dgram');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const crypto = require('node:crypto');
const QRCode = require('./vendor/qrcode');
const QRErrorCorrectLevel = require('./vendor/qrcode/QRErrorCorrectLevel');

const REQUESTED_PORT = process.env.PORT === '0' ? 0 : Number(process.env.PORT || 9393);
if (!Number.isInteger(REQUESTED_PORT) || REQUESTED_PORT < 0 || REQUESTED_PORT > 65535) {
  throw new Error('PORT must be an integer from 0 through 65535.');
}
let PORT = REQUESTED_PORT;
const PORT_FALLBACK_ENABLED = !process.env.PORT || process.env.AUTO_PORT_FALLBACK === '1';
const MAX_PORT_ATTEMPTS = 12;
const HOST = process.env.SPECRI_HOST || '0.0.0.0';
const ROOT = path.resolve(__dirname, '..');
const PUBLIC_DIR = path.join(ROOT, 'public');
const configuredDataDir = String(process.env.SPECRI_DATA_DIR || '').trim();
const legacyRelativeDataDir = /^(?:\.\/|\.\\)?data[\\/]*$/i.test(configuredDataDir);
const CUSTOM_DATA_DIR = Boolean(configuredDataDir) && !legacyRelativeDataDir;
const DATA_DIR = CUSTOM_DATA_DIR
  ? path.resolve(ROOT, configuredDataDir)
  : getDefaultDataDirectory();
const CONFIG_FILE = path.join(DATA_DIR, 'config.json');
const LEGACY_CONFIG_FILE = path.join(ROOT, 'data', 'config.json');
// Hostname discovery is opt-in: mobile browsers/networks do not consistently resolve .local.
const MDNS_ENABLED = process.env.SPECRI_MDNS === '1';
const HTTPS_ENABLED = process.env.SPECRI_HTTPS !== '0';
const TLS_DIR = path.join(DATA_DIR, 'certs');
const TLS_PFX_FILE = path.resolve(process.env.SPECRI_TLS_PFX || path.join(TLS_DIR, 'server.pfx'));
const TLS_PASSWORD_FILE = path.resolve(process.env.SPECRI_TLS_PASSWORD_FILE || path.join(TLS_DIR, 'server-password.txt'));
const TLS_ROOT_CERT_FILE = path.resolve(process.env.SPECRI_TLS_ROOT_CERT_FILE || path.join(TLS_DIR, 'root-ca.cer'));
const LIVEKIT_ENABLED = process.env.SPECRI_LIVEKIT_ENABLED === '1';
const LIVEKIT_HOST = process.env.SPECRI_LIVEKIT_HOST || '127.0.0.1';
const LIVEKIT_PORT = Number(process.env.SPECRI_LIVEKIT_PORT || 7880);
const LIVEKIT_API_KEY = process.env.SPECRI_LIVEKIT_API_KEY || '';
const LIVEKIT_API_SECRET = process.env.SPECRI_LIVEKIT_API_SECRET || '';
let BOOTSTRAP_PORT = null;
const MDNS_HOST_LABEL = normalizeMdnsHost(process.env.SPECRI_MDNS_HOST || 'specri');
const MDNS_HOSTNAME = `${MDNS_HOST_LABEL}.local`;
const MDNS_GROUP = '224.0.0.251';
let mdnsSocket = null;
let mdnsReady = false;
const MAX_BODY = 12 * 1024 * 1024;
const MAX_SIGNAL_BYTES = 64 * 1024;
const AUTH_FAILURE_LIMIT = 8;
const TOTP_ISSUER = 'SPECRI';
const TOTP_PERIOD_SECONDS = 30;
const TOTP_DIGITS = 6;
const RECOVERY_CODE_COUNT = 10;
const AUTH_FAILURE_WINDOW_MS = 15 * 60 * 1000;
const SOURCE_URL = process.env.SPECRI_SOURCE_URL || 'https://github.com/darshseraphic/specri';
const PRESENCE_TTL = 45_000;
const requestedParticipantLimit = Number(process.env.MAX_PARTICIPANTS_PER_ROOM || 2000);
const MAX_PARTICIPANTS_PER_ROOM = Number.isSafeInteger(requestedParticipantLimit)
  ? Math.min(50_000, Math.max(100, requestedParticipantLimit))
  : 2000;
const PARTICIPANT_LIST_LIMIT = 50;
const roomEventStreams = new Map();
const authFailures = new Map();

fs.mkdirSync(DATA_DIR, { recursive: true, mode: 0o700 });
try { fs.chmodSync(DATA_DIR, 0o700); } catch { /* Windows ACLs are managed by the OS. */ }
migrateLegacyConfig();

let config = loadConfig();

// Password-only configurations from pre-2.18 releases are upgraded without
// discarding the existing password. The documented compatibility username is
// `admin`; new hosts choose their own username during first-run setup.
if (config.passwordSalt && config.passwordHash && !config.adminUsername) {
  config = {
    ...config,
    adminUsername: 'admin',
    adminUsernameMigratedAt: new Date().toISOString(),
  };
  writeConfigFile(CONFIG_FILE, config);
  console.log('  Existing administrator credentials migrated. Sign in with username "admin" and your existing password.');
}

const adminSessions = new Map();
const participantTokens = new Map();
const rooms = new Map();

function getDefaultDataDirectory() {
  if (process.platform === 'win32') {
    const localAppData = process.env.LOCALAPPDATA || path.join(os.homedir(), 'AppData', 'Local');
    return path.join(localAppData, 'SPECRI', 'data');
  }
  if (process.platform === 'darwin') {
    return path.join(os.homedir(), 'Library', 'Application Support', 'SPECRI', 'data');
  }
  const dataHome = process.env.XDG_DATA_HOME || path.join(os.homedir(), '.local', 'share');
  return path.join(dataHome, 'specri', 'data');
}

function normalizeMdnsHost(value) {
  const normalized = String(value || 'specri').toLowerCase()
    .replace(/[^a-z0-9-]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 63);
  return normalized || 'specri';
}

function parseConfigFile(filePath) {
  const raw = fs.readFileSync(filePath, 'utf8');
  let parsed;
  try { parsed = JSON.parse(raw); }
  catch { throw new Error(`The SPECRI configuration file is not valid JSON: ${filePath}. The server will not reset the administrator password automatically. Restore a valid backup or move the damaged file aside after backing it up.`); }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error(`The SPECRI configuration file has an invalid format: ${filePath}. The server will not reset the administrator password automatically.`);
  }
  const hasSalt = typeof parsed.passwordSalt === 'string' && parsed.passwordSalt.length > 0;
  const hasHash = typeof parsed.passwordHash === 'string' && parsed.passwordHash.length > 0;
  if (hasSalt !== hasHash) {
    throw new Error(`The SPECRI configuration file contains an incomplete administrator credential record: ${filePath}. Restore a valid backup; SPECRI will not start a new password setup over it.`);
  }
  return parsed;
}

function writeConfigFile(filePath, value) {
  fs.mkdirSync(path.dirname(filePath), { recursive: true, mode: 0o700 });
  const temporaryFile = `${filePath}.${process.pid}.${crypto.randomBytes(4).toString('hex')}.tmp`;
  let descriptor;
  try {
    descriptor = fs.openSync(temporaryFile, 'wx', 0o600);
    fs.writeFileSync(descriptor, JSON.stringify(value, null, 2), 'utf8');
    fs.fsyncSync(descriptor);
  } finally {
    if (descriptor !== undefined) fs.closeSync(descriptor);
  }
  fs.renameSync(temporaryFile, filePath);
  try { fs.chmodSync(filePath, 0o600); } catch { /* Windows ACLs are managed by the OS. */ }
  try {
    const directoryDescriptor = fs.openSync(path.dirname(filePath), 'r');
    try { fs.fsyncSync(directoryDescriptor); } finally { fs.closeSync(directoryDescriptor); }
  } catch { /* Directory fsync is not available on every platform. */ }
}

function migrateLegacyConfig() {
  if (CUSTOM_DATA_DIR || fs.existsSync(CONFIG_FILE) || !fs.existsSync(LEGACY_CONFIG_FILE)) return;
  const legacyConfig = parseConfigFile(LEGACY_CONFIG_FILE);
  writeConfigFile(CONFIG_FILE, legacyConfig);
  console.log('  Migrated existing administrator settings into the persistent host data directory.');
  console.log(`  Host data: ${DATA_DIR}`);
}

function loadConfig() {
  try {
    return parseConfigFile(CONFIG_FILE);
  } catch (error) {
    if (error.code === 'ENOENT') return {};
    throw error;
  }
}

function normalizeAdminUsername(value) {
  const candidate = String(value ?? '').trim();
  if (candidate.length < 3 || candidate.length > 32 || !/^[a-zA-Z0-9][a-zA-Z0-9._-]*$/.test(candidate)) return null;
  return candidate.toLowerCase();
}

function saveConfig(next) {
  writeConfigFile(CONFIG_FILE, next);
  config = next;
}

class HttpError extends Error {
  constructor(statusCode, message) {
    super(message);
    this.statusCode = statusCode;
  }
}

function clientAddress(req) {
  return req.socket?.remoteAddress || 'unknown';
}

function isLoopbackRequest(req) {
  const address = String(req.socket?.remoteAddress || '').toLowerCase();
  return address === '127.0.0.1' || address === '::1' || address === '::ffff:127.0.0.1'
    || address.startsWith('127.');
}

function isAuthRateLimited(req, res, scope) {
  const key = `${scope}:${clientAddress(req)}`;
  const now = Date.now();
  let attempt = authFailures.get(key);
  if (!attempt || now - attempt.startedAt >= AUTH_FAILURE_WINDOW_MS) {
    attempt = { startedAt: now, failures: 0 };
    authFailures.set(key, attempt);
  }
  if (attempt.failures < AUTH_FAILURE_LIMIT) return false;
  const retryAfter = Math.max(1, Math.ceil((AUTH_FAILURE_WINDOW_MS - (now - attempt.startedAt)) / 1000));
  sendJson(res, 429, { error: 'Too many unsuccessful attempts. Try again later.' }, { 'Retry-After': String(retryAfter) });
  return true;
}

function recordAuthFailure(req, scope) {
  const key = `${scope}:${clientAddress(req)}`;
  const now = Date.now();
  let attempt = authFailures.get(key);
  if (!attempt || now - attempt.startedAt >= AUTH_FAILURE_WINDOW_MS) attempt = { startedAt: now, failures: 0 };
  attempt.failures += 1;
  authFailures.set(key, attempt);
  if (authFailures.size > 10_000) {
    for (const [entryKey, value] of authFailures) {
      if (now - value.startedAt >= AUTH_FAILURE_WINDOW_MS) authFailures.delete(entryKey);
    }
  }
}

function clearAuthFailures(req, scope) {
  authFailures.delete(`${scope}:${clientAddress(req)}`);
}

function requestOriginAllowed(req) {
  const origin = req.headers.origin;
  if (!origin) return req.headers['sec-fetch-site'] !== 'cross-site';
  let parsed;
  try { parsed = new URL(origin); } catch { return false; }
  if (!req.headers.host || parsed.host.toLowerCase() !== req.headers.host.toLowerCase()) return false;
  const forwardedProtocol = process.env.SPECRI_TRUST_PROXY === '1'
    ? String(req.headers['x-forwarded-proto'] || '').split(',')[0].trim()
    : '';
  const protocol = forwardedProtocol || (req.socket?.encrypted ? 'https' : 'http');
  return parsed.protocol === `${protocol}:`;
}

function adminCookie(req, sid, maxAge = 12 * 60 * 60) {
  const secure = req.socket?.encrypted || process.env.SPECRI_COOKIE_SECURE === '1' ? '; Secure' : '';
  return `specri_admin=${encodeURIComponent(sid)}; HttpOnly; SameSite=Strict; Path=/; Max-Age=${maxAge}${secure}`;
}

function hashPassword(password, salt = crypto.randomBytes(16).toString('hex')) {
  const hash = crypto.scryptSync(password, salt, 64).toString('hex');
  return { salt, hash };
}

function verifyPassword(password, salt, expectedHash) {
  const actual = crypto.scryptSync(password, salt, 64);
  const expected = Buffer.from(expectedHash, 'hex');
  return actual.length === expected.length && crypto.timingSafeEqual(actual, expected);
}

function base32Encode(buffer) {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
  let bits = 0;
  let value = 0;
  let output = '';
  for (const byte of buffer) {
    value = (value << 8) | byte;
    bits += 8;
    while (bits >= 5) {
      output += alphabet[(value >>> (bits - 5)) & 31];
      bits -= 5;
    }
  }
  if (bits > 0) output += alphabet[(value << (5 - bits)) & 31];
  return output;
}

function base32Decode(value) {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
  const normalized = String(value || '').toUpperCase().replace(/=+$/g, '').replace(/[\s-]/g, '');
  let bits = 0;
  let buffer = 0;
  const output = [];
  for (const character of normalized) {
    const index = alphabet.indexOf(character);
    if (index < 0) throw new Error('Invalid Base32 authenticator secret.');
    buffer = (buffer << 5) | index;
    bits += 5;
    if (bits >= 8) {
      output.push((buffer >>> (bits - 8)) & 255);
      bits -= 8;
    }
  }
  return Buffer.from(output);
}

function createTotpSecret() {
  return base32Encode(crypto.randomBytes(20));
}

function totpCode(secret, timestampMs = Date.now()) {
  const counter = BigInt(Math.floor(timestampMs / 1000 / TOTP_PERIOD_SECONDS));
  const message = Buffer.alloc(8);
  message.writeBigUInt64BE(counter);
  const digest = crypto.createHmac('sha1', base32Decode(secret)).update(message).digest();
  const offset = digest[digest.length - 1] & 0x0f;
  const binary = ((digest[offset] & 0x7f) << 24)
    | ((digest[offset + 1] & 0xff) << 16)
    | ((digest[offset + 2] & 0xff) << 8)
    | (digest[offset + 3] & 0xff);
  return String(binary % (10 ** TOTP_DIGITS)).padStart(TOTP_DIGITS, '0');
}

function verifyTotp(secret, suppliedCode, timestampMs = Date.now()) {
  const code = String(suppliedCode || '').replace(/\s/g, '');
  if (!secret || !/^\d{6}$/.test(code)) return null;
  const supplied = Buffer.from(code, 'ascii');
  const currentStep = Math.floor(timestampMs / 1000 / TOTP_PERIOD_SECONDS);
  let matchedStep = null;
  // Accept the previous/current/next 30-second window to tolerate small clock drift.
  // If a rare collision occurs across windows, prefer the newest matching step.
  for (const offset of [-1, 0, 1]) {
    const step = currentStep + offset;
    const expected = Buffer.from(totpCode(secret, step * TOTP_PERIOD_SECONDS * 1000), 'ascii');
    if (crypto.timingSafeEqual(supplied, expected)) matchedStep = Math.max(matchedStep ?? step, step);
  }
  return matchedStep;
}

function buildTotpUri(secret, username) {
  const label = encodeURIComponent(`${TOTP_ISSUER}:${username}`);
  const params = new URLSearchParams({
    secret,
    issuer: TOTP_ISSUER,
    algorithm: 'SHA1',
    digits: String(TOTP_DIGITS),
    period: String(TOTP_PERIOD_SECONDS),
  });
  return `otpauth://totp/${label}?${params.toString()}`;
}

function createQrSvg(value) {
  const qr = new QRCode(0, QRErrorCorrectLevel.M);
  qr.addData(value);
  qr.make();
  const count = qr.getModuleCount();
  const quietZone = 4;
  const side = count + quietZone * 2;
  const commands = [];
  for (let row = 0; row < count; row += 1) {
    for (let col = 0; col < count; col += 1) {
      if (qr.isDark(row, col)) commands.push(`M${col + quietZone},${row + quietZone}h1v1h-1z`);
    }
  }
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${side} ${side}" role="img" aria-label="Authenticator enrollment QR code" shape-rendering="crispEdges"><rect width="100%" height="100%" fill="#fff"/><path d="${commands.join('')}" fill="#000"/></svg>`;
}

function generateRecoveryCodes() {
  const plaintext = [];
  const hashes = [];
  for (let index = 0; index < RECOVERY_CODE_COUNT; index += 1) {
    const raw = crypto.randomBytes(10).toString('hex').toUpperCase();
    plaintext.push(raw.match(/.{1,5}/g).join('-'));
    hashes.push(crypto.createHash('sha256').update(raw).digest('hex'));
  }
  return { plaintext, hashes };
}

function verifyTotpOrRecoveryCode(code, currentConfig) {
  const candidate = String(code || '').trim();
  if (/^\d{6}$/.test(candidate)) {
    const counter = verifyTotp(currentConfig.totpSecret, candidate);
    const lastCounter = Number.isSafeInteger(currentConfig.totpLastCounter) ? currentConfig.totpLastCounter : -1;
    return counter !== null && counter > lastCounter ? { type: 'totp', counter } : null;
  }
  const normalized = candidate.replace(/[\s-]/g, '').toUpperCase();
  if (!/^[A-F0-9]{20}$/.test(normalized)) return null;
  const target = crypto.createHash('sha256').update(normalized).digest();
  const codes = Array.isArray(currentConfig.recoveryCodeHashes) ? currentConfig.recoveryCodeHashes : [];
  for (let index = 0; index < codes.length; index += 1) {
    const stored = Buffer.from(String(codes[index]), 'hex');
    if (stored.length === target.length && crypto.timingSafeEqual(stored, target)) {
      return { type: 'recovery', index };
    }
  }
  return null;
}

function consumeRecoveryCode(currentConfig, verification) {
  if (verification?.type !== 'recovery') return currentConfig;
  const remaining = [...(currentConfig.recoveryCodeHashes || [])];
  remaining.splice(verification.index, 1);
  return { ...currentConfig, recoveryCodeHashes: remaining };
}

function token() {
  return crypto.randomBytes(32).toString('base64url');
}

function newId(bytes = 9) {
  return crypto.randomBytes(bytes).toString('hex');
}

function makeCode() {
  const alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789';
  let code = '';
  for (let i = 0; i < 6; i += 1) code += alphabet[crypto.randomInt(alphabet.length)];
  return code;
}

function readDnsName(packet, startOffset) {
  const labels = [];
  let cursor = startOffset;
  let nextOffset = null;
  let jumps = 0;
  while (cursor < packet.length && jumps < 32) {
    const length = packet[cursor];
    if (length === 0) {
      cursor += 1;
      return { name: labels.join('.').toLowerCase(), nextOffset: nextOffset ?? cursor };
    }
    if ((length & 0xc0) === 0xc0) {
      if (cursor + 1 >= packet.length) return null;
      const pointer = ((length & 0x3f) << 8) | packet[cursor + 1];
      if (pointer >= packet.length) return null;
      if (nextOffset === null) nextOffset = cursor + 2;
      cursor = pointer;
      jumps += 1;
      continue;
    }
    if (length & 0xc0 || cursor + 1 + length > packet.length) return null;
    labels.push(packet.toString('utf8', cursor + 1, cursor + 1 + length));
    cursor += 1 + length;
  }
  return null;
}

function encodeDnsName(hostname) {
  const labels = hostname.split('.').filter(Boolean).map((label) => {
    const bytes = Buffer.from(label, 'utf8');
    return Buffer.concat([Buffer.from([bytes.length]), bytes]);
  });
  return Buffer.concat([...labels, Buffer.from([0])]);
}

function createMdnsAddressResponse(addresses) {
  const hostRecord = encodeDnsName(MDNS_HOSTNAME);
  const records = addresses.map((entry) => {
    const octets = entry.address.split('.').map(Number);
    const addressBytes = Buffer.from(octets);
    const fixed = Buffer.alloc(10);
    fixed.writeUInt16BE(1, 0);       // A record
    fixed.writeUInt16BE(0x8001, 2);   // IN class with cache-flush bit
    fixed.writeUInt32BE(120, 4);     // TTL: 120 seconds
    fixed.writeUInt16BE(4, 8);       // IPv4 address length
    return Buffer.concat([hostRecord, fixed, addressBytes]);
  });
  const header = Buffer.alloc(12);
  header.writeUInt16BE(0, 0);        // mDNS transaction ID
  header.writeUInt16BE(0x8400, 2);   // response + authoritative answer
  header.writeUInt16BE(0, 4);        // questions
  header.writeUInt16BE(records.length, 6);
  return Buffer.concat([header, ...records]);
}

function startMdnsResponder() {
  if (!MDNS_ENABLED || mdnsSocket) return;
  const socket = dgram.createSocket({ type: 'udp4', reuseAddr: true });
  mdnsSocket = socket;
  socket.on('error', (error) => {
    console.warn(`  mDNS name advertising is unavailable (${error.message}). Use the LAN IP links below instead.`);
    mdnsReady = false;
    try { socket.close(); } catch { /* already closed */ }
    if (mdnsSocket === socket) mdnsSocket = null;
  });
  socket.on('message', (packet, remote) => {
    try {
      if (packet.length < 12 || (packet.readUInt16BE(2) & 0x8000)) return;
      const questionCount = packet.readUInt16BE(4);
      let offset = 12;
      let matched = false;
      let unicast = false;
      for (let index = 0; index < questionCount; index += 1) {
        const parsedName = readDnsName(packet, offset);
        if (!parsedName || parsedName.nextOffset + 4 > packet.length) return;
        offset = parsedName.nextOffset;
        const type = packet.readUInt16BE(offset);
        const queryClass = packet.readUInt16BE(offset + 2);
        offset += 4;
        if (parsedName.name === MDNS_HOSTNAME && (type === 1 || type === 255)) {
          matched = true;
          if (queryClass & 0x8000) unicast = true;
        }
      }
      if (!matched) return;
      const addresses = getLanAddresses();
      if (!addresses.length) return;
      const response = createMdnsAddressResponse(addresses);
      const destination = unicast
        ? { address: remote.address, port: remote.port }
        : { address: MDNS_GROUP, port: 5353 };
      socket.send(response, destination.port, destination.address);
    } catch (error) {
      console.warn('[mDNS] Ignored an invalid query:', error.message);
    }
  });
  socket.bind(5353, '0.0.0.0', () => {
    try {
      socket.setMulticastTTL(255);
      const interfaces = [...new Set(getLanAddresses().map((item) => item.address))];
      if (interfaces.length) interfaces.forEach((address) => socket.addMembership(MDNS_GROUP, address));
      else socket.addMembership(MDNS_GROUP);
      mdnsReady = interfaces.length > 0;
    } catch (error) {
      mdnsReady = false;
      console.warn(`  mDNS could not join the local multicast group (${error.message}). LAN IP links remain available.`);
    }
  });
}

function isPrivateLanIPv4(value) {
  const parts = String(value || '').split('.').map(Number);
  if (parts.length !== 4 || parts.some((part) => !Number.isInteger(part) || part < 0 || part > 255)) return false;
  const [a, b] = parts;
  if (a === 10 || a === 192 && b === 168 || a === 172 && b >= 16 && b <= 31) return true;
  // Shared address space is commonly used by managed private networks. Do not
  // advertise link-local, loopback, multicast or public addresses as LAN URLs.
  return a === 100 && b >= 64 && b <= 127;
}

const VIRTUAL_INTERFACE = /(virtual|vEthernet|hyper[- ]?v|vmware|virtualbox|docker|wsl|tap[- ]?|tun[- ]?|vpn|wireguard|tailscale|zerotier|hamachi|bluetooth|loopback|npcap)/i;
const WIFI_INTERFACE = /(wi[- ]?fi|wireless|wlan|^wl)/i;
const ETHERNET_INTERFACE = /(ethernet|^eth|^en)/i;

function getLanAddresses() {
  const interfaces = os.networkInterfaces();
  const discovered = [];
  for (const [name, rows] of Object.entries(interfaces)) {
    for (const row of rows || []) {
      if (!row || row.family !== 'IPv4' || row.internal || !isPrivateLanIPv4(row.address)) continue;
      discovered.push({ interface: name, address: row.address, virtual: VIRTUAL_INTERFACE.test(name) });
    }
  }
  // Prefer actual Wi-Fi/Ethernet adapters and keep virtual/VPN addresses only
  // as a last resort. This prevents a Docker/WSL/VPN address being suggested
  // as the URL a phone should open.
  const physical = discovered.filter((entry) => !entry.virtual);
  const candidates = physical.length ? physical : discovered;
  candidates.sort((left, right) => {
    const rank = (entry) => WIFI_INTERFACE.test(entry.interface) ? 0
      : ETHERNET_INTERFACE.test(entry.interface) ? 1
        : entry.virtual ? 9 : 2;
    return rank(left) - rank(right) || left.interface.localeCompare(right.interface) || left.address.localeCompare(right.address);
  });
  return candidates.map((entry, index) => ({
    interface: entry.interface,
    address: entry.address,
    url: `${HTTPS_ENABLED ? 'https' : 'http'}://${entry.address}:${PORT}`,
    bootstrapUrl: HTTPS_ENABLED ? `http://${entry.address}:${BOOTSTRAP_PORT || (PORT + 1)}` : '',
    preferred: index === 0,
    virtualFallback: entry.virtual,
  }));
}

function parseCookies(req) {
  const result = {};
  const header = req.headers.cookie || '';
  for (const part of header.split(';')) {
    const index = part.indexOf('=');
    if (index > -1) {
      const key = part.slice(0, index).trim();
      const value = part.slice(index + 1).trim();
      try { result[key] = decodeURIComponent(value); } catch { result[key] = value; }
    }
  }
  return result;
}

function sendJson(res, status, data, extraHeaders = {}) {
  const body = JSON.stringify(data);
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': Buffer.byteLength(body),
    'Cache-Control': 'no-store',
    ...extraHeaders,
  });
  res.end(body);
}

function fail(res, status, message) {
  sendJson(res, status, { error: message });
}

function readJson(req) {
  return new Promise((resolve, reject) => {
    let size = 0;
    let tooLarge = false;
    const chunks = [];
    req.on('data', (chunk) => {
      if (tooLarge) return;
      size += chunk.length;
      if (size > MAX_BODY) {
        tooLarge = true;
        chunks.length = 0;
        return;
      }
      chunks.push(chunk);
    });
    req.on('end', () => {
      if (tooLarge) return reject(new HttpError(413, 'Request body is too large.'));
      if (!chunks.length) return resolve({});
      const contentType = String(req.headers['content-type'] || '').toLowerCase();
      if (contentType && !contentType.includes('application/json')) {
        return reject(new HttpError(415, 'Content-Type must be application/json.'));
      }
      try {
        const parsed = JSON.parse(Buffer.concat(chunks).toString('utf8'));
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          return reject(new HttpError(400, 'JSON body must be an object.'));
        }
        resolve(parsed);
      } catch {
        reject(new HttpError(400, 'Invalid JSON request.'));
      }
    });
    req.on('error', reject);
  });
}

function getAdminSession(req) {
  const sid = parseCookies(req).specri_admin;
  if (!sid) return null;
  const session = adminSessions.get(sid);
  if (!session || session.expiresAt < Date.now()) {
    adminSessions.delete(sid);
    return null;
  }
  session.expiresAt = Date.now() + (session.enrollmentOnly ? 10 * 60 * 1000 : 12 * 60 * 60 * 1000);
  return session;
}

function getAdmin(req) {
  const session = getAdminSession(req);
  return session && !session.enrollmentOnly ? session : null;
}

function getEnrollmentAdmin(req) {
  const session = getAdminSession(req);
  return session?.enrollmentOnly ? session : null;
}

function getParticipant(req) {
  const roomToken = req.headers['x-room-token'];
  if (!roomToken) return null;
  const session = participantTokens.get(roomToken);
  if (!session) return null;
  const room = rooms.get(session.roomId);
  if (!room) {
    participantTokens.delete(roomToken);
    return null;
  }
  const person = room.participants.get(session.participantId);
  if (!person) {
    participantTokens.delete(roomToken);
    return null;
  }
  person.lastSeen = Date.now();
  return { ...session, room, person, token: roomToken };
}

function publicRoom(room) {
  return {
    id: room.id,
    code: room.code,
    name: room.name,
    type: room.type,
    createdAt: room.createdAt,
    participantCount: room.participants.size,
    hostName: room.hostName,
  };
}

function roomState(room, person) {
  const now = Date.now();
  const activeParticipants = [...room.participants.values()].filter((p) => now - p.lastSeen <= PRESENCE_TTL);
  // Avoid shipping/rendering thousands of participant rows to every browser. The UI
  // displays the total and a bounded preview; a paginated directory can be added later.
  const participants = activeParticipants.slice(0, PARTICIPANT_LIST_LIMIT)
    .map((p) => ({ id: p.id, name: p.name, isHost: p.isHost, joinedAt: p.joinedAt }));
  return {
    room: publicRoom(room),
    self: { id: person.id, name: person.name, isHost: person.isHost },
    participantTotal: activeParticipants.length,
    participants,
    participantPreviewLimit: PARTICIPANT_LIST_LIMIT,
    messages: room.messages.slice(-120),
    notes: room.notes,
    markers: room.markers.slice(-30),
  };
}

function writeRoomEvent(stream, frame) {
  if (!stream.res.destroyed && stream.res.writable) {
    // Slow clients are disconnected rather than allowing unbounded memory growth.
    if (!stream.res.write(frame)) {
      stream.res.end();
      return false;
    }
    return true;
  }
  return false;
}

function broadcastRoomEvent(room, eventName, data, onlyParticipantId = null) {
  const streams = roomEventStreams.get(room.id);
  if (!streams || streams.size === 0) return;
  const frame = `event: ${eventName}\ndata: ${JSON.stringify(data)}\n\n`;
  for (const stream of streams) {
    if (onlyParticipantId && stream.participantId !== onlyParticipantId) continue;
    if (!writeRoomEvent(stream, frame)) streams.delete(stream);
  }
  if (streams.size === 0) roomEventStreams.delete(room.id);
}

function removeParticipant(room, participantId) {
  const person = room.participants.get(participantId);
  if (!person) return null;
  room.participants.delete(participantId);
  if (person.token) participantTokens.delete(person.token);
  broadcastRoomEvent(room, 'participant-left', {
    participantId,
    participantCount: room.participants.size,
    name: person.name,
  });
  return person;
}

function cleanRoom(room) {
  const now = Date.now();
  for (const [id, person] of room.participants) {
    if (now - person.lastSeen > PRESENCE_TTL) removeParticipant(room, id);
  }
  room.signals = room.signals.filter((signal) => now - signal.createdAt < 90_000);
  // Empty rooms are temporary: once every participant has left or timed out,
  // remove the room so dashboard Wi-Fi session counts reflect live workspaces.
  if (room.participants.size === 0 && rooms.has(room.id)) {
    rooms.delete(room.id);
    const streams = roomEventStreams.get(room.id);
    if (streams) {
      for (const stream of streams) stream.res.end();
      roomEventStreams.delete(room.id);
    }
  }
}

function base64Url(value) {
  return Buffer.from(value).toString('base64').replace(/=/g, '').replace(/\+/g, '-').replace(/\//g, '_');
}

function createLiveKitToken({ apiKey, apiSecret, roomName, identity, displayName, metadata, canPublish = true }) {
  const now = Math.floor(Date.now() / 1000);
  const header = base64Url(JSON.stringify({ alg: 'HS256', typ: 'JWT' }));
  const payload = base64Url(JSON.stringify({
    iss: apiKey,
    sub: identity,
    nbf: now - 5,
    iat: now,
    exp: now + 12 * 60 * 60,
    name: displayName,
    metadata: JSON.stringify(metadata || {}),
    video: { roomJoin: true, room: roomName, canPublish, canSubscribe: true, canPublishData: true },
  }));
  const signingInput = `${header}.${payload}`;
  const signature = crypto.createHmac('sha256', apiSecret).update(signingInput).digest();
  return `${signingInput}.${base64Url(signature)}`;
}

function getTlsFingerprint() {
  try {
    const certificate = new crypto.X509Certificate(fs.readFileSync(TLS_ROOT_CERT_FILE));
    return certificate.fingerprint256;
  } catch { return ''; }
}

function escapeHtmlServer(value) {
  return String(value ?? '').replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character]));
}

function startCertificateBootstrapServer() {
  if (!HTTPS_ENABLED) return;
  const fingerprint = getTlsFingerprint();
  const rootCertificate = fs.readFileSync(TLS_ROOT_CERT_FILE);
  const appHost = (req) => String(req.headers.host || '').split(':')[0].replace(/[^a-zA-Z0-9.:-]/g, '');
  const bootstrap = http.createServer((req, res) => {
    const remote = String(req.socket.remoteAddress || '').replace(/^::ffff:/, '');
    if (!remote.startsWith('127.') && remote !== '::1' && !isPrivateLanIPv4(remote)) {
      res.writeHead(403, { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store' });
      return res.end('SPECRI certificate setup is available only to devices on a private local network.');
    }
    if (req.method !== 'GET' && req.method !== 'HEAD') {
      res.writeHead(405, { Allow: 'GET, HEAD' });
      return res.end();
    }
    if (req.url?.split('?')[0] === '/specri-root-ca.cer') {
      res.writeHead(200, {
        'Content-Type': 'application/pkix-cert',
        'Content-Length': rootCertificate.length,
        'Content-Disposition': 'attachment; filename="SPECRI-LAN-Root-CA.cer"',
        'Cache-Control': 'no-store, no-cache, must-revalidate, private',
        'X-Content-Type-Options': 'nosniff',
        'Referrer-Policy': 'no-referrer',
      });
      return req.method === 'HEAD' ? res.end() : res.end(rootCertificate);
    }
    if (req.url?.split('?')[0] !== '/' && req.url?.split('?')[0] !== '/index.html') {
      res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
      return res.end('Not found.');
    }
    let host = appHost(req);
    const knownHosts = new Set([...getLanAddresses().map((entry) => entry.address), 'localhost', '127.0.0.1', 'specri.local', String(os.hostname() || '').toLowerCase()]);
    if (!knownHosts.has(String(host).toLowerCase())) host = '';
    const secureUrl = host ? `https://${host}:${PORT}/` : `https://<SPECRI-LAN-IP>:${PORT}/`;
    const qr = host ? createQrSvg(secureUrl) : '';
    const safeFingerprint = escapeHtmlServer(fingerprint || 'Fingerprint unavailable');
    const html = `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light"><title>SPECRI secure device setup</title><style>body{font:16px/1.55 system-ui,sans-serif;max-width:720px;margin:32px auto;padding:0 20px;color:#171717;background:#f6f6f7}main{background:#fff;border:1px solid #ddd;border-radius:18px;padding:26px;box-shadow:0 12px 36px #0000000d}h1{font-size:28px;line-height:1.15}a.button{display:inline-block;background:#111;color:#fff;padding:12px 16px;border-radius:9px;text-decoration:none;font-weight:650}code{overflow-wrap:anywhere;background:#f0f0f0;padding:3px 6px;border-radius:5px}.fingerprint{font-size:13px;word-break:break-all;background:#f4f4f4;padding:12px;border-radius:9px}li{margin:8px 0}.qr{width:190px;height:190px;display:block;background:white;padding:8px;border:1px solid #ddd;border-radius:12px}</style></head><body><main><h1>Secure this device for SPECRI</h1><p>Camera, microphone and screen-sharing APIs require a secure browser context. Install this SPECRI host certificate on each phone or laptop once, then open the HTTPS address.</p><p><a class="button" href="/specri-root-ca.cer">Download SPECRI root certificate</a></p><h2>Verify the certificate</h2><p>Before installing it, compare this SHA-256 fingerprint with the one printed in the SPECRI host terminal.</p><div class="fingerprint">${safeFingerprint}</div><h2>Install it on this device</h2><ol><li><b>Android:</b> open the downloaded <code>.cer</code> file or go to Settings → Security/Privacy → Encryption & credentials → Install a certificate → CA certificate. Menu names vary by manufacturer. Reopen the browser after installation.</li><li><b>iPhone/iPad:</b> open the downloaded certificate to install its profile, then go to Settings → General → About → Certificate Trust Settings and enable full trust for the SPECRI root certificate.</li><li><b>Windows/macOS:</b> import the certificate into the Trusted Root Certification Authorities / System keychain for the current user.</li></ol><p><b>Important:</b> this certificate grants the SPECRI host local trust on this device. Install it only after checking the fingerprint with the host owner. Never share the host's CA private key; SPECRI does not provide it here.</p><h2>Then open SPECRI securely</h2><p><code>${escapeHtmlServer(secureUrl)}</code></p>${qr ? `<img class="qr" alt="QR code for the secure SPECRI address" src="data:image/svg+xml;base64,${Buffer.from(qr).toString('base64')}">` : ''}<p>Keep this device connected to the same trusted Wi-Fi network as the SPECRI host.</p></main></body></html>`;
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Content-Length': Buffer.byteLength(html), 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer', 'X-Frame-Options': 'DENY', 'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'" });
    return req.method === 'HEAD' ? res.end() : res.end(html);
  });
  const desiredPort = Number(process.env.SPECRI_BOOTSTRAP_PORT || (PORT + 1));
  let candidate = desiredPort;
  const tryListen = () => {
    bootstrap.once('error', (error) => {
      if (error.code === 'EADDRINUSE' && candidate < 65535 && candidate - desiredPort < 12) {
        candidate += 1;
        return tryListen();
      }
      console.error(`[tls] Could not start the HTTP certificate setup portal: ${error.message}`);
    });
    bootstrap.listen(candidate, HOST, () => {
      BOOTSTRAP_PORT = bootstrap.address().port;
      console.log(`  Phone certificate setup: http://${getLanAddresses()[0]?.address || 'HOST-IP'}:${BOOTSTRAP_PORT}/`);
    });
  };
  tryListen();
  return bootstrap;
}

function attachLiveKitWebSocketProxy(targetServer) {
  targetServer.on('upgrade', (req, clientSocket, head) => {
    if (!LIVEKIT_ENABLED || !req.url || !req.url.startsWith('/rtc') || req.method !== 'GET' || (req.headers.origin && !requestOriginAllowed(req))) {
      clientSocket.destroy();
      return;
    }
    const upstream = net.connect({ host: LIVEKIT_HOST, port: LIVEKIT_PORT });
    upstream.once('connect', () => {
      const headers = { ...req.headers, host: `${LIVEKIT_HOST}:${LIVEKIT_PORT}` };
      const headerText = Object.entries(headers).map(([key, value]) => `${key}: ${Array.isArray(value) ? value.join(', ') : value}`).join('\r\n');
      upstream.write(`${req.method} ${req.url} HTTP/${req.httpVersion}\r\n${headerText}\r\n\r\n`);
      if (head?.length) upstream.write(head);
      clientSocket.pipe(upstream).pipe(clientSocket);
    });
    upstream.on('error', () => clientSocket.destroy());
    clientSocket.on('error', () => upstream.destroy());
    clientSocket.on('close', () => upstream.destroy());
  });
}

async function handleApi(req, res, url) {
  const method = req.method || 'GET';
  const route = url.pathname;

  if (method === 'GET' && (route === '/api/lan-qr.svg' || route === '/api/lan-bootstrap-qr.svg')) {
    const address = String(url.searchParams.get('address') || '');
    const targetPath = String(url.searchParams.get('path') || '/');
    const available = getLanAddresses().some((entry) => entry.address === address);
    if (!available) return fail(res, 400, 'Choose a current SPECRI LAN IPv4 address from the network links list.');
    if (targetPath !== '/' && !/^\/join\/[A-Z0-9]{6}$/.test(targetPath)) {
      return fail(res, 400, 'The QR code path is not a valid SPECRI join link.');
    }
    const targetUrl = route === '/api/lan-bootstrap-qr.svg'
      ? `http://${address}:${BOOTSTRAP_PORT || (PORT + 1)}/`
      : `${HTTPS_ENABLED ? 'https' : 'http'}://${address}:${PORT}${targetPath}`;
    const svg = createQrSvg(targetUrl).replace('Authenticator enrollment QR code', 'SPECRI local network link');
    res.writeHead(200, {
      'Content-Type': 'image/svg+xml; charset=utf-8',
      'Cache-Control': 'no-store',
      'X-Content-Type-Options': 'nosniff',
      'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; sandbox",
    });
    return res.end(svg);
  }

  if (method === 'GET' && route === '/api/health') {
    return sendJson(res, 200, { appName: 'SPECRI', status: 'ok', hostName: MDNS_HOSTNAME, port: PORT, protocol: HTTPS_ENABLED ? 'https' : 'http', mediaMode: LIVEKIT_ENABLED ? 'livekit-sfu-configured' : 'peer-to-peer-up-to-6' });
  }

  if (method === 'GET' && route === '/api/bootstrap') {
    return sendJson(res, 200, {
      setupRequired: !config.passwordSalt || !config.passwordHash,
      totpEnabled: Boolean(config.totpEnabled && config.totpSecret),
      appName: 'SPECRI',
      hostName: MDNS_HOSTNAME,
      hostUrl: MDNS_ENABLED && mdnsReady ? `${HTTPS_ENABLED ? 'https' : 'http'}://${MDNS_HOSTNAME}:${PORT}` : '',
      hostPort: PORT,
      protocol: HTTPS_ENABLED ? 'https' : 'http',
      secureContext: HTTPS_ENABLED,
      bootstrapPort: BOOTSTRAP_PORT,
      tlsFingerprint: HTTPS_ENABLED ? getTlsFingerprint() : '',
      certificateSetupRequiredOnRemoteDevices: HTTPS_ENABLED,
      mediaMode: LIVEKIT_ENABLED ? 'livekit-sfu-configured' : 'peer-to-peer-up-to-6',
      capacity: { maxParticipantsPerRoom: MAX_PARTICIPANTS_PER_ROOM, participantPreviewLimit: PARTICIPANT_LIST_LIMIT, realtimeTransport: 'sse', mediaMode: LIVEKIT_ENABLED ? 'livekit-sfu-configured' : 'peer-to-peer-up-to-6' },
      sourceUrl: SOURCE_URL,
      lanAddresses: getLanAddresses(),
    });
  }

  if (method === 'POST' && route === '/api/setup') {
    if (!isLoopbackRequest(req)) return fail(res, 403, 'Initial administrator setup must be completed in a browser on the SPECRI host computer. Open the This computer URL printed in the server window.');
    if (config.passwordSalt && config.passwordHash) return fail(res, 409, 'The administrator account is already configured.');
    if (isAuthRateLimited(req, res, 'setup')) return;
    const body = await readJson(req);
    if (config.passwordSalt && config.passwordHash) return fail(res, 409, 'The administrator account is already configured.');
    const username = normalizeAdminUsername(body.username);
    const password = String(body.password || '');
    const confirm = String(body.confirm || '');
    if (!username) return fail(res, 400, 'Choose a username with 3–32 characters. Use letters, numbers, dots, underscores or hyphens; it must start with a letter or number.');
    if (password.length < 8) return fail(res, 400, 'Use at least 8 characters for the administrator password.');
    if (password.length > 1024) return fail(res, 400, 'The administrator password is too long. Use at most 1,024 characters.');
    if (password !== confirm) {
      recordAuthFailure(req, 'setup');
      return fail(res, 400, 'The passwords do not match.');
    }
    clearAuthFailures(req, 'setup');
    const hashed = hashPassword(password);
    const totpSecret = createTotpSecret();
    saveConfig({
      adminUsername: username,
      passwordSalt: hashed.salt,
      passwordHash: hashed.hash,
      totpSecret,
      totpEnabled: false,
      createdAt: new Date().toISOString(),
    });
    const sid = token();
    adminSessions.set(sid, { username, enrollmentOnly: true, expiresAt: Date.now() + 10 * 60 * 1000 });
    return sendJson(res, 200, { ok: true, totpSetupRequired: true }, {
      'Set-Cookie': adminCookie(req, sid, 10 * 60),
      'Cache-Control': 'no-store',
    });
  }

  if (method === 'GET' && route === '/api/totp/enrollment') {
    if (!isLoopbackRequest(req)) return fail(res, 403, 'Authenticator enrollment is available only from the SPECRI host computer.');
    const session = getEnrollmentAdmin(req);
    if (!session || !config.totpSecret || config.totpEnabled) return fail(res, 401, 'A pending administrator authenticator setup is required.');
    return sendJson(res, 200, {
      issuer: TOTP_ISSUER,
      username: session.username,
      secret: config.totpSecret,
      otpauthUri: buildTotpUri(config.totpSecret, session.username),
      digits: TOTP_DIGITS,
      periodSeconds: TOTP_PERIOD_SECONDS,
    }, { 'Cache-Control': 'no-store', Pragma: 'no-cache' });
  }

  if (method === 'GET' && route === '/api/totp/enrollment-qr.svg') {
    if (!isLoopbackRequest(req)) return fail(res, 403, 'Authenticator enrollment is available only from the SPECRI host computer.');
    const session = getEnrollmentAdmin(req);
    if (!session || !config.totpSecret || config.totpEnabled) return fail(res, 401, 'A pending administrator authenticator setup is required.');
    const svg = createQrSvg(buildTotpUri(config.totpSecret, session.username));
    res.writeHead(200, {
      'Content-Type': 'image/svg+xml; charset=utf-8',
      'Content-Length': Buffer.byteLength(svg),
      'Cache-Control': 'no-store, no-cache, must-revalidate, private',
      Pragma: 'no-cache',
      'X-Content-Type-Options': 'nosniff',
      'Referrer-Policy': 'no-referrer',
    });
    return res.end(svg);
  }

  if (method === 'POST' && route === '/api/totp/enable') {
    if (!isLoopbackRequest(req)) return fail(res, 403, 'Authenticator enrollment is available only from the SPECRI host computer.');
    const session = getEnrollmentAdmin(req);
    if (!session || !config.totpSecret || config.totpEnabled) return fail(res, 401, 'A pending administrator authenticator setup is required.');
    if (isAuthRateLimited(req, res, 'totp-enroll')) return;
    const body = await readJson(req);
    const verifiedCounter = verifyTotp(config.totpSecret, body.code);
    if (verifiedCounter === null) {
      recordAuthFailure(req, 'totp-enroll');
      return fail(res, 400, 'That authenticator code is not valid. Check your device clock and try the current six-digit code.');
    }
    clearAuthFailures(req, 'totp-enroll');
    const recovery = generateRecoveryCodes();
    saveConfig({ ...config, totpEnabled: true, totpLastCounter: verifiedCounter, recoveryCodeHashes: recovery.hashes, totpEnabledAt: new Date().toISOString() });
    const enrollmentSid = parseCookies(req).specri_admin;
    session.expiresAt = Date.now() + 30 * 60 * 1000;
    return sendJson(res, 200, { ok: true, recoveryCodes: recovery.plaintext }, {
      'Cache-Control': 'no-store',
      'Set-Cookie': adminCookie(req, enrollmentSid, 30 * 60),
    });
  }

  if (method === 'POST' && route === '/api/totp/complete') {
    if (!isLoopbackRequest(req)) return fail(res, 403, 'Authenticator enrollment must be completed on the SPECRI host computer.');
    const session = getEnrollmentAdmin(req);
    if (!session || !config.totpEnabled) return fail(res, 401, 'Complete authenticator verification before continuing.');
    session.enrollmentOnly = false;
    session.expiresAt = Date.now() + 12 * 60 * 60 * 1000;
    return sendJson(res, 200, { ok: true });
  }

  if (method === 'POST' && route === '/api/login') {
    if (isAuthRateLimited(req, res, 'login')) return;
    const body = await readJson(req);
    const username = normalizeAdminUsername(body.username);
    const password = String(body.password || '');
    if (!username) return fail(res, 400, 'Enter a valid administrator username.');
    if (password.length > 1024) return fail(res, 400, 'The password is too long.');
    if (!config.passwordSalt || !config.passwordHash) return fail(res, 409, 'Complete the first-time setup before signing in.');
    const passwordMatches = verifyPassword(password, config.passwordSalt, config.passwordHash);
    if (username !== config.adminUsername || !passwordMatches) {
      recordAuthFailure(req, 'login');
      return fail(res, 401, 'The username or password is not correct.');
    }
    clearAuthFailures(req, 'login');

    if (!config.totpSecret) {
      config = { ...config, totpSecret: createTotpSecret(), totpEnabled: false };
      saveConfig(config);
    }
    const sid = token();
    if (!config.totpEnabled) {
      if (!isLoopbackRequest(req)) return fail(res, 403, 'Finish authenticator enrollment from the SPECRI host computer before signing in from another device.');
      adminSessions.set(sid, { username, enrollmentOnly: true, expiresAt: Date.now() + 10 * 60 * 1000 });
      return sendJson(res, 200, { ok: true, totpSetupRequired: true }, {
        'Set-Cookie': adminCookie(req, sid, 10 * 60),
        'Cache-Control': 'no-store',
      });
    }

    const verification = verifyTotpOrRecoveryCode(body.code, config);
    if (!verification) {
      recordAuthFailure(req, 'login');
      return fail(res, 401, 'The authenticator or recovery code is not correct.');
    }
    if (verification.type === 'recovery') saveConfig(consumeRecoveryCode(config, verification));
    else saveConfig({ ...config, totpLastCounter: verification.counter });
    adminSessions.set(sid, { username, expiresAt: Date.now() + 12 * 60 * 60 * 1000 });
    return sendJson(res, 200, { ok: true }, {
      'Set-Cookie': adminCookie(req, sid),
    });
  }

  if (method === 'POST' && route === '/api/password-reset') {
    if (isAuthRateLimited(req, res, 'password-reset')) return;
    const body = await readJson(req);
    const username = normalizeAdminUsername(body.username);
    const code = String(body.code || '');
    const password = String(body.password || '');
    const confirm = String(body.confirm || '');
    if (!username || username !== config.adminUsername || !config.totpEnabled || !config.totpSecret) {
      recordAuthFailure(req, 'password-reset');
      return fail(res, 400, 'The username or authenticator/recovery code is not valid.');
    }
    if (password.length < 8 || password.length > 1024) return fail(res, 400, 'Use a new password between 8 and 1,024 characters.');
    if (password !== confirm) return fail(res, 400, 'The new passwords do not match.');
    const verification = verifyTotpOrRecoveryCode(code, config);
    if (!verification) {
      recordAuthFailure(req, 'password-reset');
      return fail(res, 400, 'The username or authenticator/recovery code is not valid.');
    }
    clearAuthFailures(req, 'password-reset');
    const hashed = hashPassword(password);
    let next = { ...config, passwordSalt: hashed.salt, passwordHash: hashed.hash, passwordChangedAt: new Date().toISOString() };
    if (verification.type === 'recovery') next = consumeRecoveryCode(next, verification);
    else next = { ...next, totpLastCounter: verification.counter };
    saveConfig(next);
    adminSessions.clear();
    return sendJson(res, 200, { ok: true, message: 'Password updated. Sign in using your new password and authenticator code.' }, {
      'Set-Cookie': adminCookie(req, '', 0),
      'Cache-Control': 'no-store',
    });
  }

  if (method === 'POST' && route === '/api/logout') {
    const sid = parseCookies(req).specri_admin;
    if (sid) adminSessions.delete(sid);
    return sendJson(res, 200, { ok: true }, { 'Set-Cookie': adminCookie(req, '', 0) });
  }

  if (method === 'GET' && route === '/api/auth') {
    const admin = getAdmin(req);
    return sendJson(res, 200, { authenticated: Boolean(admin), username: admin?.username || null, setupRequired: !config.passwordSalt || !config.passwordHash, totpEnabled: Boolean(config.totpEnabled && config.totpSecret) });
  }

  if (method === 'GET' && route === '/api/dashboard') {
    if (!getAdmin(req)) return fail(res, 401, 'Sign in to manage this server.');
    for (const room of rooms.values()) cleanRoom(room);
    const activeRooms = [...rooms.values()].map(publicRoom).sort((a, b) => b.createdAt.localeCompare(a.createdAt));
    const totalParticipants = activeRooms.reduce((total, room) => total + room.participantCount, 0);
    return sendJson(res, 200, {
      activeRooms,
      activeLocalSessionCount: activeRooms.length,
      totalParticipants,
      networkScope: 'this-specri-host',
      hostName: MDNS_HOSTNAME,
      hostUrl: MDNS_ENABLED && mdnsReady ? `http://${MDNS_HOSTNAME}:${PORT}` : '',
      lanAddresses: getLanAddresses(),
    });
  }

  if (method === 'GET' && route === '/api/dashboard/participants') {
    if (!getAdmin(req)) return fail(res, 401, 'Sign in to manage this server.');
    for (const room of rooms.values()) cleanRoom(room);
    const requestedLimit = Number.parseInt(url.searchParams.get('limit') || '50', 10);
    const requestedOffset = Number.parseInt(url.searchParams.get('offset') || '0', 10);
    const limit = Math.max(1, Math.min(100, Number.isFinite(requestedLimit) ? requestedLimit : 50));
    const offset = Math.max(0, Number.isFinite(requestedOffset) ? requestedOffset : 0);
    const query = String(url.searchParams.get('q') || '').trim().toLowerCase().slice(0, 100);
    const allParticipants = [];
    for (const room of rooms.values()) {
      for (const person of room.participants.values()) {
        const row = {
          id: person.id,
          name: person.name,
          isHost: Boolean(person.isHost),
          joinedAt: new Date(person.joinedAt).toISOString(),
          roomId: room.id,
          roomName: room.name,
          roomCode: room.code,
          roomType: room.type,
        };
        if (query) {
          const searchable = `${row.name} ${row.roomName} ${row.roomCode} ${row.roomType}`.toLowerCase();
          if (!searchable.includes(query)) continue;
        }
        allParticipants.push(row);
      }
    }
    allParticipants.sort((a, b) => b.joinedAt.localeCompare(a.joinedAt));
    return sendJson(res, 200, {
      participants: allParticipants.slice(offset, offset + limit),
      total: allParticipants.length,
      offset,
      limit,
    });
  }

  if (method === 'POST' && route === '/api/rooms') {
    if (!getAdmin(req)) return fail(res, 401, 'Sign in to start a session.');
    const body = await readJson(req);
    const name = String(body.name || '').trim().slice(0, 70);
    const type = ['classroom', 'team'].includes(body.type) ? body.type : 'classroom';
    const roomPassword = String(body.password || '').trim();
    if (name.length < 2) return fail(res, 400, 'Give your session a name with at least 2 characters.');
    if (roomPassword && roomPassword.length < 4) return fail(res, 400, 'A session password must contain at least 4 characters.');
    if (roomPassword.length > 128) return fail(res, 400, 'A session password must contain at most 128 characters.');

    let code = makeCode();
    while ([...rooms.values()].some((room) => room.code === code)) code = makeCode();
    const roomId = newId();
    const hostId = newId(8);
    const room = {
      id: roomId,
      code,
      name,
      type,
      createdAt: new Date().toISOString(),
      hostId,
      hostName: 'Host',
      participants: new Map(),
      messages: [],
      notes: '',
      markers: [],
      signals: [],
      nextSignalId: 1,
      passwordSalt: roomPassword ? crypto.randomBytes(16).toString('hex') : null,
      passwordHash: null,
    };
    if (roomPassword) {
      const pair = hashPassword(roomPassword, room.passwordSalt);
      room.passwordHash = pair.hash;
    }
    const hostToken = token();
    room.participants.set(hostId, { id: hostId, name: 'Host', isHost: true, joinedAt: Date.now(), lastSeen: Date.now(), token: hostToken });
    participantTokens.set(hostToken, { roomId, participantId: hostId, isHost: true });
    rooms.set(roomId, room);
    room.messages.push({ id: newId(6), kind: 'system', text: 'The session is live. Share the local link with participants.', createdAt: new Date().toISOString() });
    return sendJson(res, 201, { room: publicRoom(room), roomToken: hostToken, roomUrl: `/join/${code}` });
  }

  if (method === 'POST' && route === '/api/join') {
    const body = await readJson(req);
    const code = String(body.code || '').toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 6);
    const name = String(body.name || '').trim().slice(0, 32);
    const password = String(body.password || '');
    const room = [...rooms.values()].find((entry) => entry.code === code);
    if (!room) return fail(res, 404, 'That session is no longer available. Ask the host for a current link.');
    if (name.length < 2) return fail(res, 400, 'Enter a display name with at least 2 characters.');
    if (room.passwordHash) {
      const joinScope = `room-join:${room.id}`;
      if (isAuthRateLimited(req, res, joinScope)) return;
      if (password.length > 128 || !verifyPassword(password, room.passwordSalt, room.passwordHash)) {
        recordAuthFailure(req, joinScope);
        return fail(res, 401, 'That session password is not correct.');
      }
      clearAuthFailures(req, joinScope);
    }
    cleanRoom(room);
    if (!rooms.has(room.id)) return fail(res, 404, 'That session has expired because everyone left. Ask the host to start a new session.');
    if (room.participants.size >= MAX_PARTICIPANTS_PER_ROOM) return fail(res, 429, `This room has reached its configured limit of ${MAX_PARTICIPANTS_PER_ROOM} participants.`);
    const id = newId(8);
    const roomToken = token();
    const participant = { id, name, isHost: false, joinedAt: Date.now(), lastSeen: Date.now(), token: roomToken };
    room.participants.set(id, participant);
    participantTokens.set(roomToken, { roomId: room.id, participantId: id, isHost: false });
    const systemMessage = { id: newId(6), kind: 'system', text: `${name} joined the session.`, createdAt: new Date().toISOString() };
    room.messages.push(systemMessage);
    broadcastRoomEvent(room, 'participant-joined', { participant: { id, name, isHost: false, joinedAt: participant.joinedAt }, participantCount: room.participants.size });
    broadcastRoomEvent(room, 'chat', { message: systemMessage });
    return sendJson(res, 200, { room: publicRoom(room), roomToken, participantId: id });
  }

  if (method === 'GET' && route === '/api/room/state') {
    const entry = getParticipant(req);
    if (!entry) return fail(res, 401, 'Your session has expired. Rejoin the room.');
    cleanRoom(entry.room);
    return sendJson(res, 200, roomState(entry.room, entry.person));
  }

  if (method === 'POST' && route === '/api/room/media-token') {
    const entry = getParticipant(req);
    if (!entry) return fail(res, 401, 'Your session has expired. Rejoin the room.');
    if (!LIVEKIT_ENABLED) return sendJson(res, 200, { enabled: false, mediaMode: 'peer-to-peer-up-to-6' });
    if (!LIVEKIT_API_KEY || LIVEKIT_API_SECRET.length < 32) return fail(res, 503, 'The local SFU is enabled but its API key/secret are not configured. Run the SPECRI SFU setup tool.');
    const roomName = `specri-${entry.room.id}`;
    const canPublish = Boolean(entry.person.isHost || (entry.room.type === 'team' && entry.room.participants.size <= 12));
    const accessToken = createLiveKitToken({
      apiKey: LIVEKIT_API_KEY,
      apiSecret: LIVEKIT_API_SECRET,
      roomName,
      identity: String(entry.person.id),
      displayName: entry.person.name,
      metadata: { participantId: entry.person.id, isHost: Boolean(entry.person.isHost) },
      canPublish,
    });
    return sendJson(res, 200, { enabled: true, mediaMode: 'livekit-sfu', url: `wss://${req.headers.host}`, token: accessToken, roomName, canPublish }, { 'Cache-Control': 'no-store' });
  }

  if (method === 'GET' && route === '/api/room/events') {
    const entry = getParticipant(req);
    if (!entry) return fail(res, 401, 'Your session has expired. Rejoin the room.');
    const room = entry.room;
    res.writeHead(200, {
      'Content-Type': 'text/event-stream; charset=utf-8',
      'Cache-Control': 'no-cache, no-transform',
      'Connection': 'keep-alive',
      'X-Accel-Buffering': 'no',
    });
    res.write('retry: 2500\n: Specri realtime stream connected\n\n');
    if (!roomEventStreams.has(room.id)) roomEventStreams.set(room.id, new Set());
    const stream = { res, participantId: entry.person.id };
    roomEventStreams.get(room.id).add(stream);
    const heartbeat = setInterval(() => {
      const active = room.participants.get(entry.person.id);
      if (!active) {
        res.end();
        return;
      }
      active.lastSeen = Date.now();
      if (res.writable && !res.destroyed) res.write(`: heartbeat ${Date.now()}\n\n`);
    }, 15000);
    const closeStream = () => {
      clearInterval(heartbeat);
      const set = roomEventStreams.get(room.id);
      if (set) {
        set.delete(stream);
        if (set.size === 0) roomEventStreams.delete(room.id);
      }
    };
    res.on('close', closeStream);
    return;
  }

  if (method === 'POST' && route === '/api/room/chat') {
    const entry = getParticipant(req);
    if (!entry) return fail(res, 401, 'Your session has expired. Rejoin the room.');
    const body = await readJson(req);
    const text = String(body.text || '').trim().slice(0, 1200);
    if (!text) return fail(res, 400, 'Write a message first.');
    const message = {
      id: newId(6),
      kind: 'chat',
      participantId: entry.person.id,
      name: entry.person.name,
      text,
      createdAt: new Date().toISOString(),
    };
    entry.room.messages.push(message);
    if (entry.room.messages.length > 200) entry.room.messages.splice(0, entry.room.messages.length - 200);
    broadcastRoomEvent(entry.room, 'chat', { message });
    return sendJson(res, 201, { message });
  }

  if (method === 'POST' && route === '/api/room/react') {
    const entry = getParticipant(req);
    if (!entry) return fail(res, 401, 'Your session has expired. Rejoin the room.');
    const body = await readJson(req);
    const reaction = String(body.reaction || '👏').slice(0, 8);
    const message = { id: newId(6), kind: 'reaction', participantId: entry.person.id, name: entry.person.name, reaction, createdAt: new Date().toISOString() };
    entry.room.messages.push(message);
    if (entry.room.messages.length > 200) entry.room.messages.splice(0, entry.room.messages.length - 200);
    broadcastRoomEvent(entry.room, 'chat', { message });
    return sendJson(res, 201, { ok: true });
  }

  if (method === 'POST' && route === '/api/room/notes') {
    const entry = getParticipant(req);
    if (!entry) return fail(res, 401, 'Your session has expired. Rejoin the room.');
    const body = await readJson(req);
    entry.room.notes = String(body.notes || '').slice(0, 12000);
    entry.room.notesUpdatedAt = new Date().toISOString();
    entry.room.notesUpdatedBy = entry.person.name;
    broadcastRoomEvent(entry.room, 'notes-updated', { notes: entry.room.notes, updatedAt: entry.room.notesUpdatedAt, updatedBy: entry.room.notesUpdatedBy, participantId: entry.person.id });
    return sendJson(res, 200, { ok: true, updatedAt: entry.room.notesUpdatedAt, updatedBy: entry.room.notesUpdatedBy });
  }

  if (method === 'POST' && route === '/api/room/marker') {
    const entry = getParticipant(req);
    if (!entry) return fail(res, 401, 'Your session has expired. Rejoin the room.');
    const body = await readJson(req);
    const x = Number(body.x);
    const y = Number(body.y);
    if (!Number.isFinite(x) || !Number.isFinite(y) || x < 0 || x > 1 || y < 0 || y > 1) return fail(res, 400, 'Invalid marker position.');
    const marker = { id: newId(5), x, y, name: entry.person.name, createdAt: Date.now() };
    entry.room.markers.push(marker);
    entry.room.markers = entry.room.markers.filter((item) => Date.now() - item.createdAt < 60_000).slice(-30);
    broadcastRoomEvent(entry.room, 'marker-added', { marker });
    return sendJson(res, 201, { marker });
  }

  if (method === 'POST' && route === '/api/room/signal') {
    const entry = getParticipant(req);
    if (!entry) return fail(res, 401, 'Your session has expired. Rejoin the room.');
    const body = await readJson(req);
    const to = String(body.to || '');
    const type = String(body.type || '');
    const allowed = ['offer', 'answer', 'candidate', 'renegotiate-request'];
    if (!entry.room.participants.has(to) || to === entry.person.id || !allowed.includes(type)) return fail(res, 400, 'Invalid peer signal.');
    const signalData = body.data ?? null;
    if (Buffer.byteLength(JSON.stringify(signalData)) > MAX_SIGNAL_BYTES) return fail(res, 413, 'Peer signal payload is too large.');
    const signal = { id: entry.room.nextSignalId++, from: entry.person.id, to, type, data: signalData, createdAt: Date.now() };
    entry.room.signals.push(signal);
    if (entry.room.signals.length > 1000) entry.room.signals.splice(0, entry.room.signals.length - 1000);
    broadcastRoomEvent(entry.room, 'signal', signal, to);
    return sendJson(res, 202, { ok: true });
  }

  if (method === 'GET' && route === '/api/room/signals') {
    const entry = getParticipant(req);
    if (!entry) return fail(res, 401, 'Your session has expired. Rejoin the room.');
    const since = Number(url.searchParams.get('since') || 0);
    const signals = entry.room.signals.filter((signal) => signal.to === entry.person.id && signal.id > since).map((signal) => ({ ...signal, data: signal.data }));
    return sendJson(res, 200, { signals });
  }

  if (method === 'POST' && route === '/api/room/leave') {
    const entry = getParticipant(req);
    if (!entry) return sendJson(res, 200, { ok: true });
    const room = entry.room;
    const person = removeParticipant(room, entry.person.id);
    const isHost = Boolean(person?.isHost);
    const message = { id: newId(6), kind: 'system', text: `${entry.person.name} left the session.`, createdAt: new Date().toISOString() };
    room.messages.push(message);
    broadcastRoomEvent(room, 'chat', { message });
    return sendJson(res, 200, { ok: true, isHost });
  }

  if (method === 'POST' && route === '/api/room/close') {
    const entry = getParticipant(req);
    if (!entry || !entry.person.isHost) return fail(res, 403, 'Only the host can end this session.');
    const roomId = entry.room.id;
    broadcastRoomEvent(entry.room, 'room-closed', { message: 'The host ended this session.' });
    rooms.delete(roomId);
    for (const [roomToken, session] of participantTokens) if (session.roomId === roomId) participantTokens.delete(roomToken);
    const streams = roomEventStreams.get(roomId);
    if (streams) { for (const stream of streams) stream.res.end(); roomEventStreams.delete(roomId); }
    return sendJson(res, 200, { ok: true });
  }

  return fail(res, 404, 'API route not found.');
}

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.ico': 'image/x-icon',
  '.json': 'application/json; charset=utf-8',
  '.txt': 'text/plain; charset=utf-8',
};

function serveStatic(req, res, url) {
  let pathname;
  try { pathname = decodeURIComponent(url.pathname); }
  catch { return fail(res, 400, 'Malformed URL path.'); }
  if (pathname === '/' || pathname.startsWith('/join/') || pathname.startsWith('/room/')) pathname = '/index.html';
  const relativePath = pathname.replace(/^[/\\]+/, '');
  const safePath = path.resolve(PUBLIC_DIR, relativePath);
  if (safePath !== PUBLIC_DIR && !safePath.startsWith(`${PUBLIC_DIR}${path.sep}`)) return fail(res, 403, 'Forbidden.');
  fs.readFile(safePath, (error, data) => {
    if (error) return fail(res, 404, 'File not found.');
    const ext = path.extname(safePath).toLowerCase();
    res.writeHead(200, {
      'Content-Type': MIME[ext] || 'application/octet-stream',
      'Content-Length': data.length,
      'Cache-Control': ext === '.html' ? 'no-cache' : 'public, max-age=300',
    });
    res.end(data);
  });
}

async function handleMainRequest(req, res) {
  res.setHeader('X-Content-Type-Options', 'nosniff');
  res.setHeader('Referrer-Policy', 'same-origin');
  res.setHeader('X-Frame-Options', 'DENY');
  res.setHeader('Cross-Origin-Resource-Policy', 'same-origin');
  res.setHeader('Permissions-Policy', 'camera=(self), microphone=(self), display-capture=(self), geolocation=()');
  res.setHeader('Strict-Transport-Security', HTTPS_ENABLED ? 'max-age=31536000' : 'max-age=0');
  res.setHeader('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:; connect-src 'self' ws: wss:; media-src 'self' blob:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'");
  try {
    const protocol = req.socket?.encrypted ? 'https' : 'http';
    const url = new URL(req.url || '/', `${protocol}://${req.headers.host || '127.0.0.1'}`);
    const method = req.method || 'GET';
    if (!['GET', 'HEAD', 'OPTIONS'].includes(method) && !requestOriginAllowed(req)) {
      return fail(res, 403, 'Cross-origin request rejected.');
    }
    if (url.pathname.startsWith('/api/')) await handleApi(req, res, url);
    else serveStatic(req, res, url);
  } catch (error) {
    if (!res.headersSent && !res.destroyed) {
      const status = Number.isInteger(error.statusCode) ? error.statusCode : 500;
      fail(res, status, status === 500 ? 'An internal server error occurred.' : error.message);
    } else if (!res.destroyed) {
      res.destroy();
    }
    if (!error.statusCode || error.statusCode >= 500) console.error('[server]', error);
  }
}

let tlsCredentials = null;
if (HTTPS_ENABLED) {
  try {
    tlsCredentials = {
      pfx: fs.readFileSync(TLS_PFX_FILE),
      passphrase: fs.readFileSync(TLS_PASSWORD_FILE, 'utf8').trim(),
    };
    if (!fs.existsSync(TLS_ROOT_CERT_FILE)) throw new Error('SPECRI root CA certificate is missing.');
  } catch (error) {
    console.error(`\nSPECRI HTTPS setup is incomplete: ${error.message}`);
    console.error('On Windows, run Start.bat so tools\setup-local-tls.ps1 can create and trust a local certificate.');
    console.error('For manual deployments, create a trusted certificate and set SPECRI_TLS_PFX, SPECRI_TLS_PASSWORD_FILE and SPECRI_TLS_ROOT_CERT_FILE.');
    process.exit(1);
  }
}

const server = HTTPS_ENABLED
  ? https.createServer(tlsCredentials, handleMainRequest)
  : http.createServer(handleMainRequest);
attachLiveKitWebSocketProxy(server);

function openLocalApp(port) {
  if (process.env.NO_OPEN === '1') return;
  const url = `${HTTPS_ENABLED ? 'https' : 'http'}://127.0.0.1:${port}`;
  const openCommand = process.platform === 'win32'
    ? `start "" "${url}"`
    : process.platform === 'darwin'
      ? `open "${url}"`
      : `xdg-open "${url}" >/dev/null 2>&1 || true`;
  require('node:child_process').exec(openCommand, () => {});
}

function printStartupBanner(port, alreadyRunning = false) {
  const lan = getLanAddresses();
  console.log('\n  SPECRI · LOCAL-FIRST COLLABORATION');
  console.log('  ─────────────────────────────────');
  console.log(`  This computer:   ${HTTPS_ENABLED ? 'https' : 'http'}://127.0.0.1:${port}`);
  if (lan.length) {
    const preferred = lan[0];
    console.log('  PHONE / TABLET ADDRESS (scan the QR in Dashboard → View network links):');
    console.log(`          ${preferred.url}  ·  ${preferred.interface}`);
    if (HTTPS_ENABLED) console.log(`  FIRST-TIME PHONE TRUST SETUP: http://${preferred.address}:${BOOTSTRAP_PORT || (port + 1)} (install the SPECRI root certificate once)`);
    console.log('  Other private LAN interfaces:');
    for (const address of lan.slice(1)) console.log(`          ${address.url}  ·  ${address.interface}`);
    if (preferred.virtualFallback) console.log('  WARNING: Only virtual/VPN adapters were detected. This address may not be reachable from Wi-Fi.');
  } else {
    console.log('  No private LAN IPv4 address detected. Run ipconfig and check that the host is connected to Wi-Fi/Ethernet.');
  }
  if (MDNS_ENABLED) {
    console.log(`  Optional mDNS name: ${HTTPS_ENABLED ? 'https' : 'http'}://${MDNS_HOSTNAME}:${port} (experimental; not the phone connection method)`);
  } else {
    console.log('  mDNS hostname discovery is disabled by default. SPECRI uses numeric LAN IPv4 links and QR codes for phones.');
  }
  if (HTTPS_ENABLED) console.log(`  Certificate SHA-256 fingerprint: ${getTlsFingerprint() || 'unavailable'}`);
  console.log('  If the numeric IP opens a timeout/refused error, run Setup-Firewall.bat as Administrator (Private networks only).');
  console.log('  If no numeric IP works, check Wi-Fi client isolation / guest network settings.');
  if (alreadyRunning) {
    console.log('\n  An existing SPECRI server was detected; this launcher is reusing it.');
    console.log('  Close this window when you are done. The original server stays running.\n');
  } else {
    console.log('\n  Keep this window open while the server is running.');
    console.log('  Press Ctrl+C to stop the server.\n');
  }
  openLocalApp(port);
}

function isSpecriAlreadyRunning(port) {
  return new Promise((resolve) => {
    const getter = HTTPS_ENABLED ? https.get : http.get;
    const request = getter({ hostname: '127.0.0.1', port, path: '/api/health', timeout: 1200, ...(HTTPS_ENABLED ? { rejectUnauthorized: false } : {}) }, (response) => {
      let body = '';
      response.setEncoding('utf8');
      response.on('data', (chunk) => { body += chunk; });
      response.on('end', () => {
        try {
          const payload = JSON.parse(body);
          resolve(response.statusCode === 200 && payload.appName === 'SPECRI' && payload.status === 'ok');
        } catch {
          resolve(false);
        }
      });
    });
    request.on('timeout', () => { request.destroy(); resolve(false); });
    request.on('error', () => resolve(false));
  });
}

let portAttempts = 1;
server.on('error', async (error) => {
  if (error.code !== 'EADDRINUSE') {
    console.error(`\nUnable to start SPECRI on port ${PORT}: ${error.message}`);
    process.exit(1);
    return;
  }

  const occupiedPort = PORT;
  if (await isSpecriAlreadyRunning(occupiedPort)) {
    printStartupBanner(occupiedPort, true);
    process.exit(0);
    return;
  }

  if (PORT_FALLBACK_ENABLED && portAttempts < MAX_PORT_ATTEMPTS && occupiedPort < 65535) {
    PORT = occupiedPort + 1;
    portAttempts += 1;
    console.warn(`\nPort ${occupiedPort} is already in use. Trying port ${PORT}...`);
    server.listen(PORT, HOST);
    return;
  }

  console.error(`\nPort ${occupiedPort} is already in use by another application.`);
  console.error('Close the application using that port, or set a different PORT environment variable.');
  if (process.env.PORT) console.error('To allow automatic fallback when PORT is set, also set AUTO_PORT_FALLBACK=1.');
  process.exit(1);
});

server.listen(PORT, HOST, () => {
  const address = server.address();
  if (address && typeof address === 'object') PORT = address.port;
  startMdnsResponder();
  if (HTTPS_ENABLED) bootstrapServer = startCertificateBootstrapServer();
  console.log(`  Media mode: ${LIVEKIT_ENABLED ? 'optional LiveKit SFU configured' : 'peer-to-peer mesh fallback (max 6 participants)'} `);
  console.log(`  Persistent host data: ${DATA_DIR}`);
  printStartupBanner(PORT);
});

let bootstrapServer = null;
let shuttingDown = false;
function shutdown() {
  if (shuttingDown) return;
  shuttingDown = true;
  console.log('\nStopping SPECRI. Temporary rooms and their content will be cleared.');
  for (const streams of roomEventStreams.values()) {
    for (const stream of streams) {
      if (!stream.res.destroyed) stream.res.end();
    }
  }
  roomEventStreams.clear();
  if (mdnsSocket) { try { mdnsSocket.close(); } catch { /* already closed */ } mdnsSocket = null; }
  mdnsReady = false;
  if (bootstrapServer && bootstrapServer.listening) bootstrapServer.close();
  server.close(() => process.exit(0));
  const forceExit = setTimeout(() => {
    server.closeAllConnections?.();
    process.exit(0);
  }, 5000);
  forceExit.unref();
}
process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);
