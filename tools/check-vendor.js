/* Copyright (C) 2026 darshseraphic — SPDX-License-Identifier: AGPL-3.0-only */
'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const vendorRoot = path.join(__dirname, '..', 'src', 'vendor', 'qrcode');
const files = fs.readdirSync(vendorRoot).filter((name) => name.endsWith('.js')).sort();
for (const file of files) {
  const result = spawnSync(process.execPath, ['--check', path.join(vendorRoot, file)], { stdio: 'inherit' });
  if (result.status !== 0) process.exit(result.status || 1);
}
process.stdout.write(`Checked ${files.length} bundled QR Code JavaScript files.\n`);
