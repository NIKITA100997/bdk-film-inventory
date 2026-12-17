import type { MonitorRow } from "../../../../api/productionMonitor";

/** Готовность заказа определяется по последней операции каждой позиции. */
export function orderIdsForFlow(rows: MonitorRow[], hideDone: boolean, direction?: MonitorRow["direction"]): Set<number> {
  const terminal = new Map<string, { orderId: number; sequence: number; open: boolean }>();
  for (const row of rows) {
    if (row.order_id == null || row.part_id != null || (direction && row.direction !== direction)) continue;
    const key = JSON.stringify([row.order_id, row.order_line_id ?? [row.invoice_no, row.series, row.size, row.source]]);
    const sequence = row.op_seq ?? 0;
    const open = !row.closed && row.good < row.plan;
    const previous = terminal.get(key);
    if (!previous || sequence > previous.sequence) terminal.set(key, { orderId: row.order_id, sequence, open });
    else if (sequence === previous.sequence) previous.open ||= open;
  }
  return new Set([...terminal.values()].filter((row) => !hideDone || row.open).map((row) => row.orderId));
}

/** Select orders before filtering individual operations. Keep every size in an open order. */
export function matrixScope(rows: MonitorRow[], hideDone: boolean) {
  if (!hideDone) return rows;
  const open = orderIdsForFlow(rows, true);
  return rows.filter(r => r.order_id != null && open.has(r.order_id));
}

export function routeOrder(ops: string[], groups: Record<string, MonitorRow[]>) {
  const sequence = (op: string) => Math.min(...groups[op].map(r => r.op_seq ?? 1000));
  return ops.filter(op => groups[op]?.length).sort((a, b) => sequence(a) - sequence(b));
}

export function remainingOnRoute(ops: string[], groups: Record<string, MonitorRow[]>, qty: number) {
  const route = routeOrder(ops, groups);
  if (!route.length) return qty;
  const terminal = route.flatMap(op => groups[op]).filter(r => r.route_terminal === true);
  const rows = terminal.length ? terminal : groups[route[route.length - 1]];
  return rows.reduce((sum, r) => sum + (r.closed ? 0 : Math.max(0, r.plan - r.good)), 0);
}

/** Presentation only: a shared packing column may have an earlier sequence on shorter routes. */
export function matrixColumns(ordered: string[], rows: MonitorRow[]) {
  const byArea = (area: string) => rows.find(r => r.part_id == null && r.area === area);
  const lock = byArea("frezerovka_pod_zamok");
  const pack = byArea("upakovka_shchitovykh_dverey");
  if (!lock || !pack) return ordered;
  const before = lock.operation ?? lock.area;
  const after = pack.operation ?? pack.area;
  if (before === after || !ordered.includes(before) || !ordered.includes(after)) return ordered;
  const columns = ordered.filter(op => op !== before);
  columns.splice(columns.indexOf(after), 0, before);
  return columns;
}
