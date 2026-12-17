import assert from "node:assert/strict";
import test from "node:test";
import { matrixColumns, matrixScope, remainingOnRoute, routeOrder } from "../src/pages/desktop/production/monitor/orderFlowScope.ts";

const lock = { order_id: 563, order_line_id: 2903, plan: 2, good: 2, op_seq: 4, route_terminal: false };
const pack = { ...lock, op_seq: 5, good: 0, route_terminal: true };
const next = { ...pack, order_line_id: 2904, plan: 36 };
const done = { ...pack, good: 2 };
test("packing follows machining even if shared columns use the opposite order", () => {
  const ops = ["pack", "lock"];
  const groups = { pack: [pack], lock: [lock] };
  assert.deepEqual(routeOrder(ops, groups), ["lock", "pack"]);
  assert.equal(remainingOnRoute(ops, groups, 2), 2);
  assert.equal(remainingOnRoute(ops, { ...groups, pack: [done] }, 2), 0);
});
test("both modes keep completed sizes and planned quantity in an open order", () => {
  for (const hide of [true,false]) {
    const rows = matrixScope([lock, done, next], hide).filter(r => r.route_terminal);
    assert.equal(rows.reduce((n,r)=>n+r.plan,0),38);
    assert.equal(rows.reduce((n,r)=>n+r.good,0),2);
  }
});
test("hide only the entire completed order", () => {
  const rows = [lock, done, {...next, good:36}];
  assert.deepEqual(matrixScope(rows,true),[]);
  assert.deepEqual(matrixScope(rows,false),rows);
});

test("lock milling is directly before packing without adding missing stages", () => {
  const rows = [{area:"frezerovka_pod_zamok",operation:"lock"}, {area:"upakovka_shchitovykh_dverey",operation:"pack"}];
  assert.deepEqual(matrixColumns(["assembly","pack","lock"],rows),["assembly","lock","pack"]);
  assert.deepEqual(matrixColumns(["lock","assembly","pack"],rows),["assembly","lock","pack"]);
  assert.deepEqual(matrixColumns(["assembly","pack"],rows),["assembly","pack"]);
});
