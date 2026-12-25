const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const code = fs.readFileSync(require.resolve("../skathi/src/arcade/controller.js"), "utf8").replace("export async function mount", "async function mount");

function setup(reply) {
  const calls = [], errors = [];
  const api = new Proxy({}, {get: (_, name) => async (...args) => {
    calls.push([name, ...args]);
    return reply();
  }});
  const context = vm.createContext({
    matchMedia: () => ({}), api, document:{getElementById: () => null},
    STATE: {daemonUp: true, settings: {}, nodes: [{id:"a", probe:{http204_ms:1}}]},
    notify: (msg, error) => {if (error) errors.push(msg)},
    changeConnection: id => calls.push(["connect", id])
  });
  vm.runInContext(code + "; host = api; STATE = globalThis.STATE; toast = notify; speak = () => {};", context);
  return {context, calls, errors};
}

test("double click with cached probes queues just one daemon decision", async () => {
  const {context, calls, errors} = setup(() => ({ok:true, settings:{mode:"rotate"}}));
  vm.runInContext("fighter = 2", context);
  await Promise.all([context.connectByProfile(), context.connectByProfile()]);
  assert.deepEqual(calls, [["set_balancer_mode", "rotate", true, true]]);
  assert.equal(errors.length, 0);
  assert.equal(vm.runInContext("pending", context), "");
});

test("rejection releases the button without a fallback connection", async () => {
  const {context, calls, errors} = setup(() => ({ok:false, error:"offline"}));
  await context.connectByProfile();
  assert.deepEqual(errors, ["offline"]);
  assert.equal(vm.runInContext("pending", context), "");
  assert.equal(calls.length, 1);
});

test("fighter change alone does not force a scan", () => {
  const {context, calls} = setup(() => ({ok:true}));
  vm.runInContext("fighter = 1; syncBalancerMode(false)", context);
  assert.deepEqual(calls, [["set_balancer_mode", "services", undefined, false]]);
});
