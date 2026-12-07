import type { QueryClient } from "@tanstack/react-query";

export const stockQueryKeys = {
  lots: ["unified-lots"],
  summary: ["stock-summary"],
  unplaced: ["units-unplaced"],
  issued: ["units-issued"],
  unitReconciliation: ["unit-reconciliation"],
  reconciliation: ["units-reconciliation"],
  manualAvailable: ["issue-manual-available"],
  manualIssued: ["issue-manual-issued"],
} as const;

export function invalidateStockQueries(client: QueryClient) {
  return Promise.all(Object.values(stockQueryKeys).map((queryKey) => client.invalidateQueries({ queryKey })));
}
