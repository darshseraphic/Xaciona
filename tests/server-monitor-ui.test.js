"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const read = (name) => fs.readFileSync(path.join(__dirname, "..", "app", "static", name), "utf8");
const foundation = read("app-foundation.js");
const helper = foundation.match(/function formatServerSwap\(monitor\) \{[\s\S]*?\n\}/)[0];

for (const file of ["app-server-settings.js", "app.js"]) {
  test(`${file} renders unavailable and measured swap while retaining other metrics`, () => {
    const formatter = file === "app.js" ? read(file).match(/function formatServerSwap\(monitor\) \{[\s\S]*?\n\}/)[0] : helper;
    const update = read(file).match(/function updateServerMonitor\(monitor\) \{[\s\S]*?\n\}(?=\s*async function refreshServerDashboard)/)[0];
    const labels = {};
    const context = vm.createContext({
      state: { serverHistory: { cpu: [], ram: [], gpu: [], network: [], processMemory: [] } },
      document: { getElementById: () => null },
      fmtSize: (n) => `${n} B`, setServerMetric: (key, value) => { labels[key] = value; },
      setServerMeter: () => {}, updateServerSparkline: () => {},
    });
    vm.runInContext(`${formatter}\n${update}`, context);
    context.updateServerMonitor({ available: true, captured_at: 1, cpu_percent: 12, ram_percent: 60,
      process_memory_bytes: 42, swap_available: false, swap_used_bytes: null, swap_total_bytes: null, swap_percent: null });
    assert.equal(labels["server-memory-sub"], "Process RAM · Swap unavailable");
    assert.equal(labels["server-cpu-value"], "12.0%");
    assert.equal(labels["server-ram-value"], "60.0%");
    context.updateServerMonitor({ available: true, captured_at: 1, swap_available: true,
      swap_used_bytes: 0, swap_total_bytes: 100, swap_percent: 0 });
    assert.equal(labels["server-memory-sub"], "Process RAM · Swap 0 B of 100 B (0.0%)");
  });
}
