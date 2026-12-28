/* SPECRI field-test kit asset checks. Copyright (C) 2026 darshseraphic. SPDX-License-Identifier: AGPL-3.0-only */
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const root = path.resolve(__dirname, '..');
const read = (file) => fs.readFileSync(path.join(root, file), 'utf8');

test('field-test page references local assets and required controls', () => {
  const html = read('public/field-test.html');
  assert.match(html, /href="\/field-test\.css"/);
  assert.match(html, /src="\/field-test\.js"/);
  for (const id of ['camera-button', 'screen-button', 'probe-button', 'open-room', 'export-report', 'manual-list']) {
    assert.match(html, new RegExp(`id="${id}"`), `missing required control: ${id}`);
  }
  assert.doesNotMatch(html, /https?:\/\/cdn\./i, 'field-test page must not require a third-party CDN');
});

test('field-test JavaScript parses and uses user-gesture media APIs', () => {
  const js = read('public/field-test.js');
  const syntax = spawnSync(process.execPath, ['--check', path.join(root, 'public/field-test.js')], { encoding: 'utf8' });
  assert.equal(syntax.status, 0, syntax.stderr || syntax.stdout);
  assert.match(js, /getUserMedia/);
  assert.match(js, /getDisplayMedia/);
  assert.match(js, /\/api\/health/);
  assert.match(js, /meanAbsoluteRttVariationMs/);
  assert.match(js, /lifecycleEvents/);
  assert.match(js, /not IP packet loss, RTP jitter/i);
});

test('field-test scripts do not expose server-side credentials or request them', () => {
  const js = read('public/field-test.js');
  assert.doesNotMatch(js, /SPECRI_ADMIN_PASSWORD|SPECRI_LIVEKIT_API_SECRET|roomToken|totpSecret/i);
});
