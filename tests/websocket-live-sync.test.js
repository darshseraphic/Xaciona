const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

const source = fs.readFileSync(path.join(__dirname, "../app/static/app-live.js"), "utf8");
const sync = source.slice(source.indexOf("let liveSyncInProgress"), source.indexOf("function connectSocket"));

test("reconciliation restores missed pages and removes deleted cached messages", async () => {
  const state = { user: { id: 1 }, activeId: 4, msgs: new Map([[4, [{ id: 1 }, { id: 2 }, { id: 3 }]]]),
    hasMore: new Map() };
  const requests = [];
  const context = { state, refreshGroups: async () => {}, refreshUsers: async () => {},
    renderRows() {}, loadMembers: async () => {}, syncAdminJoinRequests: async () => {},
    mergeById: (a, b) => [...new Map([...a, ...b].map(m => [m.id, m])).values()].sort((x, y) => x.id-y.id),
    api: async url => {
      requests.push(url);
      if (requests.length === 1) {
        // A live message arrives while the history request is in flight.
        state.msgs.get(4).push({ id: 6 });
        return { messages: [{ id: 4 }, { id: 5 }], has_more: true };
      }
      return { messages: [{ id: 1 }, { id: 3 }], has_more: false };
    } };
  await vm.runInNewContext(`${sync}\nsyncLiveState()`, context);
  assert.deepEqual(state.msgs.get(4).map(m => m.id), [1, 3, 4, 5, 6]);
  assert.equal(state.hasMore.get(4), false);
  assert.match(requests[1], /before=4/);
});

test("reconciliation clears an active conversation after access is removed", async () => {
  const state = { user: { id: 1 }, activeId: 4, msgs: new Map([[4, [{ id: 1 }]]]),
    hasMore: new Map([[4, true]]) };
  let rendered = false;
  const context = { state, refreshGroups: async () => { state.activeId = null; },
    refreshUsers: async () => {}, renderConvo() { rendered = true; } };
  await vm.runInNewContext(`${sync}\nsyncLiveState()`, context);
  assert.equal(state.msgs.has(4), false);
  assert.equal(state.hasMore.has(4), false);
  assert.equal(rendered, true);
});
