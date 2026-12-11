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
