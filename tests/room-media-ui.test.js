/* Room media UX regression tests. SPDX-License-Identifier: AGPL-3.0-only */
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.join(__dirname, '..');
const app = fs.readFileSync(path.join(root, 'public', 'app.js'), 'utf8');
const server = fs.readFileSync(path.join(root, 'src', 'server.js'), 'utf8');
const css = fs.readFileSync(path.join(root, 'public', 'styles.css'), 'utf8');

test('meeting renders a video-first participant gallery with persistent name tiles', () => {
  assert.match(app, /id="participant-video-grid" class="participant-video-grid"/);
  assert.match(app, /function ensureParticipantTile\(person\)/);
  assert.match(app, /participant-tile-avatar/);
  assert.match(app, /participant-tile-name/);
  assert.match(css, /\.participant-video-grid\s*\{/);
  assert.match(css, /grid-template-columns:repeat\(2,minmax\(0,1fr\)\)/);
});

test('classroom LiveKit viewers can request microphone and camera, while screen sharing stays host-only', () => {
  assert.match(server, /const canPublishSources = canPublishScreen[\s\S]*\['microphone', 'camera'\]/);
  assert.match(server, /canPublishAudio: true[\s\S]*canPublishCamera: true[\s\S]*canPublishScreen/);
  assert.match(app, /async function toggleMic\(\)[\s\S]*navigator\.mediaDevices\.getUserMedia\(\{ audio: true, video: false \}\)/);
  assert.match(app, /if \(livekitMode && !livekitCanPublishAudio\)/);
  assert.doesNotMatch(app.match(/async function toggleMic\(\)[\s\S]*?\n\}/)?.[0] || '', /!livekitCanPublishScreen|!livekitCanPublishCamera/);
});

test('participant media-state events preserve tiles and announce host screen-share stop', () => {
  assert.match(server, /route === '\/api\/room\/media-state'/);
  assert.match(app, /type === 'media-state'[\s\S]*?applyParticipantMediaState/);
  assert.match(app, /function showHostStoppedScreenMessage/);
  assert.match(app, /Host stopped screen sharing\./);
  assert.match(app, /function applyParticipantMediaState/);
});

test('reactions are transient SSE events and animate over the stage instead of entering chat', () => {
  assert.match(server, /broadcastRoomEvent\(entry\.room, 'reaction', \{ reaction: event \}\)/);
  assert.match(app, /type === 'reaction'[\s\S]*?showFloatingReaction/);
  assert.match(app, /function showFloatingReaction\(reaction\)/);
  assert.match(app, /id="reaction-overlay" class="reaction-overlay"/);
  assert.match(css, /@keyframes specri-reaction-float/);
  const reactionRoute = server.match(/if \(method === 'POST' && route === '\/api\/room\/react'\) \{[\s\S]*?\n  \}/)?.[0] || '';
  assert.doesNotMatch(reactionRoute, /messages\.push/);
});

test('screen-only presenter is not duplicated in the participant gallery while sharing', () => {
  assert.match(app, /const galleryPeople = presentationMode === 'sharing'[\s\S]*const isScreenPresenter = media\.screen \|\| activeScreenPresenterIds\.has/);
  assert.match(app, /return !\(isScreenPresenter && !media\.camera\)/);
  assert.match(app, /function setPresentationMode\(mode\)/);
  assert.match(app, /shell\.classList\.toggle\('has-active-presentation'/);
  assert.match(app, /participant-gallery-empty/);
});

test('meeting opens in gallery-first mode and switches to the stage only while presenting', () => {
  assert.match(app, /const initialScreenIds = initialPresenters\.filter/);
  assert.match(app, /activeScreenPresenterIds = new Set\(initialScreenIds\)/);
  assert.match(app, /function showLocalPreview\(stream, caption\) \{\s*if \(currentRoom\?\.self\?\.id\) activeScreenPresenterIds\.add/);
  assert.match(app, /function showHostStoppedScreenMessage[\s\S]*setPresentationMode\('ended'\)/);
  assert.match(css, /room-shell:not\(\.has-active-presentation\):not\(\.has-presentation-ended\) \.stage/);
  assert.match(css, /participant-video-grid\[data-layout=\"grid-3\"\]/);
});
