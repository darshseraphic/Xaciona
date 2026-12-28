/* SPECRI real-device LAN diagnostics. Copyright (C) 2026 darshseraphic. SPDX-License-Identifier: AGPL-3.0-only */
'use strict';

const byId = (id) => document.getElementById(id);
const rows = [
  ['health', 'Host connection'],
  ['latency', 'Response time'],
  ['secure', 'Secure browser context'],
  ['media', 'Media capabilities'],
  ['storage', 'Browser storage'],
  ['viewport', 'Screen and browser'],
];

function setResult(key, state, detail) {
  const badge = byId(`${key}-status`);
  const text = byId(`${key}-detail`);
  badge.className = `badge ${state}`;
  badge.textContent = state === 'pass' ? 'PASS' : state === 'warn' ? 'CHECK' : state === 'fail' ? 'FAILED' : 'CHECKING';
  text.textContent = detail;
}

async function runChecks() {
  byId('results').setAttribute('aria-busy', 'true');
  byId('origin').textContent = window.location.origin;
  for (const [key] of rows) setResult(key, 'pending', 'Running check…');

  let passed = 0;
  let warnings = 0;
  let failed = 0;
  const count = (state) => {
    if (state === 'pass') passed += 1;
    else if (state === 'warn') warnings += 1;
    else if (state === 'fail') failed += 1;
  };

  try {
    const start = performance.now();
    const response = await fetch('/api/health', { cache: 'no-store', credentials: 'same-origin' });
    const elapsed = Math.round(performance.now() - start);
    const health = await response.json();
    if (response.ok && health.appName === 'SPECRI' && health.status === 'ok') {
      setResult('health', 'pass', `Connected to ${health.appName} over ${String(health.protocol || 'unknown').toUpperCase()} on port ${health.port}. Configured media mode: ${health.mediaMode || 'unknown'}. A successful room join is needed to confirm live SFU connectivity.`);
      count('pass');
      setResult('latency', elapsed < 150 ? 'pass' : 'warn', `${elapsed} ms round-trip to the host health endpoint. This is a single request, not a bandwidth or media-quality benchmark.`);
      count(elapsed < 150 ? 'pass' : 'warn');
    } else {
      setResult('health', 'fail', 'The address responded, but it did not identify a healthy SPECRI server.');
      count('fail');
      setResult('latency', 'warn', `${elapsed} ms round-trip; health response was not valid.`);
      count('warn');
    }
  } catch (error) {
    setResult('health', 'fail', `Could not reach this SPECRI host: ${error.message}. Check the URL, host server, Wi-Fi isolation and firewall.`);
    count('fail');
    setResult('latency', 'fail', 'Latency could not be measured because the host could not be reached.');
    count('fail');
  }

  const secure = window.isSecureContext === true;
  const secureState = secure ? 'pass' : 'warn';
  setResult('secure', secureState, secure
    ? 'This origin is a secure context. Browser media APIs can be available if permissions and device policies allow them.'
    : 'This page is using an insecure HTTP origin on a remote device. Install and trust the SPECRI root certificate from the onboarding portal, then reopen the HTTPS URL before media testing.');
  count(secureState);

  const hasMediaDevices = Boolean(navigator.mediaDevices);
  const hasCameraMic = Boolean(navigator.mediaDevices?.getUserMedia);
  const hasDisplayCapture = Boolean(navigator.mediaDevices?.getDisplayMedia);
  const mediaState = hasCameraMic && hasDisplayCapture ? 'pass' : 'warn';
  setResult('media', mediaState, `mediaDevices: ${hasMediaDevices ? 'available' : 'unavailable'}; camera/microphone API: ${hasCameraMic ? 'available' : 'unavailable'}; screen-capture API: ${hasDisplayCapture ? 'available' : 'unavailable'}; network info: ${navigator.connection ? `${navigator.connection.effectiveType || 'unknown'}, RTT ${navigator.connection.rtt ?? 'n/a'}ms, downlink ${navigator.connection.downlink ?? 'n/a'}Mbps` : 'not exposed'}. No permissions were requested and no stream was started.`);
  count(mediaState);

  try {
    const key = '__specri_lan_check__';
    localStorage.setItem(key, 'ok');
    const works = localStorage.getItem(key) === 'ok';
    localStorage.removeItem(key);
    setResult('storage', works ? 'pass' : 'warn', works ? 'Local browser storage is writable.' : 'Local browser storage did not return the value that was written.');
    count(works ? 'pass' : 'warn');
  } catch {
    setResult('storage', 'warn', 'Local browser storage is blocked by this browser or its privacy settings.');
    count('warn');
  }

  const width = window.innerWidth;
  const height = window.innerHeight;
  const viewportState = width >= 320 && height >= 320 ? 'pass' : 'warn';
  setResult('viewport', viewportState, `${width} × ${height} CSS pixels; device pixel ratio ${window.devicePixelRatio || 1}; ${navigator.userAgent}`);
  count(viewportState);

  byId('summary').textContent = `${passed} passed · ${warnings} need attention · ${failed} failed. This is a device-side preflight, not proof of full two-device collaboration.`;
  byId('results').setAttribute('aria-busy', 'false');
}

byId('retry').addEventListener('click', runChecks);
window.addEventListener('online', runChecks);
window.addEventListener('resize', () => {
  const width = window.innerWidth;
  const height = window.innerHeight;
  byId('viewport-detail').textContent = `${width} × ${height} CSS pixels; device pixel ratio ${window.devicePixelRatio || 1}; ${navigator.userAgent}`;
});
runChecks();
