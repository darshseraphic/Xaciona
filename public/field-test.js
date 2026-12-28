/* SPECRI field-test diagnostics. Copyright (C) 2026 darshseraphic. SPDX-License-Identifier: AGPL-3.0-only */
'use strict';

(() => {
  const $ = (id) => document.getElementById(id);
  const state = {
    schemaVersion: '1.0',
    application: 'SPECRI',
    capturedAt: new Date().toISOString(),
    origin: location.origin,
    browser: navigator.userAgent,
    platform: navigator.platform || 'not exposed',
    language: navigator.language || 'not exposed',
    viewport: { width: innerWidth, height: innerHeight, devicePixelRatio: devicePixelRatio || 1 },
    networkInformation: null,
    checks: {},
    manual: {},
    lifecycleEvents: [],
    notes: {}
  };
  let activeStream = null;
  let activeStreamKind = null;
  let probeRunning = false;

  const setBadge = (id, status, label) => {
    const node = $(id);
    node.className = `badge ${status}`;
    node.textContent = label;
  };
  const setCheck = (key, status, detail) => {
    state.checks[key] = { status, detail, at: new Date().toISOString() };
  };
  const safeText = (value, max = 240) => String(value || '').trim().slice(0, max);
  const percentile = (values, p) => {
    if (!values.length) return null;
    const sorted = [...values].sort((a, b) => a - b);
    return sorted[Math.min(sorted.length - 1, Math.ceil(p * sorted.length) - 1)];
  };
  const average = (values) => values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : null;

  async function checkHost() {
    try {
      const started = performance.now();
      const response = await fetch(`/api/health?fieldTest=${Date.now()}`, { cache: 'no-store', credentials: 'same-origin' });
      const elapsed = Math.round(performance.now() - started);
      const health = await response.json();
      if (!response.ok || health.appName !== 'SPECRI' || health.status !== 'ok') throw new Error('Health endpoint did not identify a healthy SPECRI server.');
      const detail = `SPECRI ${health.protocol || location.protocol.replace(':', '')} · port ${(health.port ?? location.port) || '(default)'} · media mode ${health.mediaMode || 'not reported'} · ${elapsed} ms initial request.`;
      $('health-detail').textContent = detail;
      setBadge('health-badge', 'pass', 'PASS');
      setCheck('host', 'pass', { ...health, initialHttpRttMs: elapsed });
      return health;
    } catch (error) {
      $('health-detail').textContent = `${error.message} Check the host process, selected numeric LAN IP, firewall and Wi-Fi client isolation.`;
      setBadge('health-badge', 'fail', 'FAILED');
      setCheck('host', 'fail', error.message);
      return null;
    }
  }

  function checkSecurityAndCapabilities() {
    const secure = window.isSecureContext === true;
    const https = location.protocol === 'https:';
    const tlsStatus = secure && https ? 'pass' : 'fail';
    $('tls-detail').textContent = secure && https
      ? 'This page loaded over HTTPS as a secure browser context. The browser accepted the certificate for this origin.'
      : `Origin is ${location.protocol}; secureContext=${secure}. Use the HTTPS LAN URL and install/trust the SPECRI root CA on this device.`;
    setBadge('tls-badge', tlsStatus, secure && https ? 'PASS' : 'FAILED');
    setCheck('httpsSecureContext', tlsStatus, { protocol: location.protocol, isSecureContext: secure });

    const mediaDevices = Boolean(navigator.mediaDevices);
    const getUserMedia = typeof navigator.mediaDevices?.getUserMedia === 'function';
    const getDisplayMedia = typeof navigator.mediaDevices?.getDisplayMedia === 'function';
    const mediaStatus = mediaDevices && getUserMedia ? 'pass' : 'warn';
    $('api-detail').textContent = `mediaDevices=${mediaDevices}; getUserMedia=${getUserMedia}; getDisplayMedia=${getDisplayMedia}. API presence does not confirm permission or successful capture.`;
    setBadge('api-badge', mediaStatus, mediaStatus === 'pass' ? 'AVAILABLE' : 'LIMITED');
    setCheck('mediaApiAvailability', mediaStatus, { mediaDevices, getUserMedia, getDisplayMedia });

    $('device-detail').textContent = `${navigator.userAgent} · ${innerWidth}×${innerHeight} CSS px · DPR ${devicePixelRatio || 1} · ${navigator.language || 'language not exposed'}`;
    setBadge('device-badge', 'pass', 'RECORDED');
    state.viewport = { width: innerWidth, height: innerHeight, devicePixelRatio: devicePixelRatio || 1 };
    const connection = navigator.connection || navigator.mozConnection || navigator.webkitConnection;
    state.networkInformation = connection ? {
      effectiveType: connection.effectiveType || null,
      rtt: connection.rtt ?? null,
      downlinkMbps: connection.downlink ?? null,
      saveData: connection.saveData ?? null
    } : { available: false, note: 'Network Information API is not exposed by this browser.' };
  }

  function stopMedia(reason = 'Stopped by tester.') {
    if (activeStream) activeStream.getTracks().forEach((track) => track.stop());
    activeStream = null;
    activeStreamKind = null;
    $('preview').srcObject = null;
    $('preview-wrap').hidden = true;
    $('stop-media').disabled = true;
    if (reason) logEvent(`Media capture: ${reason}`);
  }

  async function testCameraAndMic() {
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      $('camera-status').textContent = 'Unavailable: open this page from a trusted HTTPS origin in a browser that supports getUserMedia.';
      setCheck('cameraMicrophone', 'fail', 'Secure context or getUserMedia API unavailable.');
      return;
    }
    stopMedia('Previous media stream stopped before a new test.');
    $('camera-button').disabled = true;
    $('camera-status').textContent = 'Waiting for camera and microphone permission…';
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: { facingMode: 'user' } });
      const audioTracks = stream.getAudioTracks();
      const videoTracks = stream.getVideoTracks();
      if (!audioTracks.length || !videoTracks.length) throw new Error('The browser did not return both audio and video tracks.');
      activeStream = stream;
      activeStreamKind = 'camera-microphone';
      $('preview').srcObject = stream;
      $('preview-wrap').hidden = false;
      $('preview-label').textContent = 'Local camera preview · microphone track active';
      $('stop-media').disabled = false;
      $('camera-status').textContent = `PASS · ${videoTracks[0].label || 'Camera'} and ${audioTracks[0].label || 'Microphone'} tracks started. Speak and confirm the device/browser indicates microphone activity; no recording is made.`;
      setCheck('cameraMicrophone', 'pass', { audioTrackCount: audioTracks.length, videoTrackCount: videoTracks.length, audioReadyState: audioTracks[0].readyState, videoReadyState: videoTracks[0].readyState });
      logEvent('Camera + microphone capture started successfully.');
    } catch (error) {
      $('camera-status').textContent = `FAILED · ${error.name || 'Error'}: ${error.message}`;
      setCheck('cameraMicrophone', 'fail', `${error.name || 'Error'}: ${error.message}`);
      logEvent(`Camera/microphone test failed: ${error.name || error.message}`);
    } finally {
      $('camera-button').disabled = false;
    }
  }

  async function testScreenShare() {
    if (!window.isSecureContext || !navigator.mediaDevices?.getDisplayMedia) {
      $('screen-status').textContent = 'NOT AVAILABLE · This browser or device does not expose getDisplayMedia on this origin.';
      setCheck('screenShare', 'not-supported', 'getDisplayMedia unavailable or page is not a secure context.');
      return;
    }
    stopMedia('Previous media stream stopped before screen capture.');
    $('screen-button').disabled = true;
    $('screen-status').textContent = 'Waiting for you to choose a screen, window or tab…';
    try {
      const stream = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false });
      const track = stream.getVideoTracks()[0];
      if (!track) throw new Error('No display video track was returned.');
      activeStream = stream;
      activeStreamKind = 'screen';
      $('preview').srcObject = stream;
      $('preview-wrap').hidden = false;
      $('preview-label').textContent = 'Local screen-share preview';
      $('stop-media').disabled = false;
      $('screen-status').textContent = 'PASS · Display capture started. Stop it using the browser share indicator or the button below.';
      setCheck('screenShare', 'pass', { trackState: track.readyState, displaySurface: track.getSettings().displaySurface || 'not exposed' });
      track.addEventListener('ended', () => {
        if (activeStreamKind === 'screen') stopMedia('Screen sharing ended from the browser UI.');
      }, { once: true });
      logEvent('Screen capture started successfully.');
    } catch (error) {
      $('screen-status').textContent = `FAILED / CANCELLED · ${error.name || 'Error'}: ${error.message}`;
      setCheck('screenShare', error.name === 'NotAllowedError' ? 'not-completed' : 'fail', `${error.name || 'Error'}: ${error.message}`);
      logEvent(`Screen-share test did not complete: ${error.name || error.message}`);
    } finally {
      $('screen-button').disabled = false;
    }
  }

  async function runNetworkSample() {
    if (probeRunning) return;
    probeRunning = true;
    $('probe-button').disabled = true;
    $('probe-detail').textContent = 'Running 25 sequential requests to /api/health…';
    setBadge('probe-badge', 'pending', 'RUNNING');
    const samples = [];
    const failures = [];
    for (let index = 0; index < 25; index += 1) {
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 3500);
      const started = performance.now();
      try {
        const response = await fetch(`/api/health?probe=${index + 1}&nonce=${Date.now()}`, {
          cache: 'no-store', credentials: 'same-origin', signal: controller.signal
        });
        const elapsed = performance.now() - started;
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const body = await response.json();
        if (body.appName !== 'SPECRI' || body.status !== 'ok') throw new Error('Unexpected health response');
        samples.push(Number(elapsed.toFixed(2)));
      } catch (error) {
        failures.push({ probe: index + 1, message: error.name === 'AbortError' ? 'timeout' : error.message });
      } finally {
        clearTimeout(timeout);
      }
      $('probe-detail').textContent = `Probe ${index + 1}/25 · ${samples.length} succeeded · ${failures.length} failed.`;
    }
    const differences = samples.slice(1).map((value, index) => Math.abs(value - samples[index]));
    const result = {
      attempts: 25,
      successes: samples.length,
      failures,
      failureRatePercent: Number((failures.length / 25 * 100).toFixed(2)),
      minRttMs: samples.length ? Number(Math.min(...samples).toFixed(2)) : null,
      medianRttMs: percentile(samples, 0.5) === null ? null : Number(percentile(samples, 0.5).toFixed(2)),
      p95RttMs: percentile(samples, 0.95) === null ? null : Number(percentile(samples, 0.95).toFixed(2)),
      meanRttMs: average(samples) === null ? null : Number(average(samples).toFixed(2)),
      meanAbsoluteRttVariationMs: average(differences) === null ? null : Number(average(differences).toFixed(2)),
      samplesMs: samples,
      limitations: 'HTTP request RTT and request failures only. Not IP packet loss, RTP jitter, throughput, or glass-to-glass latency.'
    };
    state.checks.httpNetworkSample = { status: failures.length === 0 ? 'pass' : (samples.length ? 'warn' : 'fail'), ...result, at: new Date().toISOString() };
    $('metric-min').textContent = result.minRttMs === null ? '—' : `${result.minRttMs} ms`;
    $('metric-median').textContent = result.medianRttMs === null ? '—' : `${result.medianRttMs} ms`;
    $('metric-p95').textContent = result.p95RttMs === null ? '—' : `${result.p95RttMs} ms`;
    $('metric-variation').textContent = result.meanAbsoluteRttVariationMs === null ? '—' : `${result.meanAbsoluteRttVariationMs} ms`;
    $('metric-failures').textContent = `${failures.length}/25`;
    $('probe-metrics').hidden = false;
    setBadge('probe-badge', failures.length === 0 ? 'pass' : (samples.length ? 'warn' : 'fail'), failures.length === 0 ? 'PASS' : (samples.length ? 'CHECK' : 'FAILED'));
    $('probe-detail').textContent = `${samples.length}/25 HTTP probes succeeded. Mean ${result.meanRttMs ?? 'n/a'} ms; p95 ${result.p95RttMs ?? 'n/a'} ms. Mean absolute RTT variation is a simple HTTP metric, not WebRTC jitter.`;
    $('probe-button').disabled = false;
    probeRunning = false;
  }

  function logEvent(message) {
    const event = { at: new Date().toISOString(), message, visibility: document.visibilityState, online: navigator.onLine };
    state.lifecycleEvents.push(event);
    if (state.lifecycleEvents.length > 100) state.lifecycleEvents.shift();
    const item = document.createElement('li');
    item.textContent = `${new Date(event.at).toLocaleTimeString()} · ${message}`;
    $('event-log').prepend(item);
    while ($('event-log').children.length > 18) $('event-log').lastElementChild.remove();
    $('lifecycle-summary').textContent = `${state.lifecycleEvents.length} events recorded · ${navigator.onLine ? 'online' : 'offline'} · ${document.visibilityState}`;
  }

  function collectManual() {
    const values = {};
    document.querySelectorAll('[data-test]').forEach((select) => { values[select.dataset.test] = select.value; });
    return values;
  }

  function buildReport() {
    state.capturedAt = new Date().toISOString();
    state.manual = collectManual();
    state.notes = {
      deviceLabel: safeText($('device-label').value, 60),
      networkLabel: safeText($('network-label').value, 60),
      testerNotes: safeText($('tester-notes').value, 240)
    };
    state.viewport = { width: innerWidth, height: innerHeight, devicePixelRatio: devicePixelRatio || 1 };
    return JSON.parse(JSON.stringify(state));
  }

  function downloadReport() {
    const report = buildReport();
    const blob = new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = `specri-field-test-${new Date().toISOString().replace(/[:.]/g, '-')}.json`;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    URL.revokeObjectURL(url);
  }

  async function copySummary() {
    const report = buildReport();
    const summary = [
      `SPECRI field test · ${report.capturedAt}`,
      `Origin: ${report.origin}`,
      `Browser: ${report.browser}`,
      `Checks: ${Object.entries(report.checks).map(([key, value]) => `${key}=${value.status}`).join(', ')}`,
      `Manual: ${Object.entries(report.manual).map(([key, value]) => `${key}=${value}`).join(', ')}`,
      `Notes: ${report.notes.testerNotes || '(none)'}`
    ].join('\n');
    try {
      await navigator.clipboard.writeText(summary);
      $('copy-summary').textContent = 'Copied';
      setTimeout(() => { $('copy-summary').textContent = 'Copy summary'; }, 1800);
    } catch {
      window.prompt('Copy this test summary:', summary);
    }
  }

  function openRoomJoin() {
    const code = $('room-code').value.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 6);
    $('room-code').value = code;
    if (code.length !== 6) {
      $('room-code').setCustomValidity('Enter the complete six-character room code.');
      $('room-code').reportValidity();
      return;
    }
    $('room-code').setCustomValidity('');
    const url = `${location.origin}/join/${code}`;
    setCheck('roomJoinRoute', 'opened', { url, note: 'The test opened the normal participant join form. Complete the actual join manually.' });
    window.open(url, '_blank', 'noopener');
  }

  async function init() {
    $('origin').textContent = location.origin;
    await checkHost();
    checkSecurityAndCapabilities();
    setBadge('overall-pill', 'warn', 'FIELD TEST · PARTIAL');
    $('stop-media').disabled = true;
    logEvent('Diagnostics initialized.');
  }

  $('camera-button').addEventListener('click', testCameraAndMic);
  $('screen-button').addEventListener('click', testScreenShare);
  $('stop-media').addEventListener('click', () => stopMedia('Stopped by tester.'));
  $('probe-button').addEventListener('click', runNetworkSample);
  $('open-room').addEventListener('click', openRoomJoin);
  $('room-code').addEventListener('input', () => { $('room-code').value = $('room-code').value.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 6); });
  $('export-report').addEventListener('click', downloadReport);
  $('copy-summary').addEventListener('click', copySummary);
  document.addEventListener('visibilitychange', () => logEvent(`Visibility changed: ${document.visibilityState}.`));
  window.addEventListener('pageshow', (event) => logEvent(`Page shown${event.persisted ? ' from back-forward cache' : ''}.`));
  window.addEventListener('pagehide', () => logEvent('Page hidden or navigated away.'));
  window.addEventListener('online', () => logEvent('Browser reports network online.'));
  window.addEventListener('offline', () => logEvent('Browser reports network offline.'));
  window.addEventListener('resize', () => {
    state.viewport = { width: innerWidth, height: innerHeight, devicePixelRatio: devicePixelRatio || 1 };
  });
  window.addEventListener('beforeunload', () => {
    if (activeStream) activeStream.getTracks().forEach((track) => track.stop());
  });
  document.querySelectorAll('[data-test]').forEach((select) => {
    select.addEventListener('change', () => { state.manual[select.dataset.test] = select.value; });
  });
  init();
})();
