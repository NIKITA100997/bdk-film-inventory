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

/** Ключи, которые обновляет SSE-поток (07.12): раньше список префиксов жил
 * в useRealtimeSync, и новый экран легко было забыть в него вписать. */
export type RealtimeGroup = "units" | "partUnits" | "tasks" | "approvals";

export const realtimeQueryKeys: Record<RealtimeGroup, readonly (readonly string[])[]> = {
  units: [["production-tasks"], ["factoryPulse"]],
  partUnits: [stockQueryKeys.lots, ["part-units"], ["production-monitor"], ["production-tasks"], ["production-report-input-preview"], ["factoryPulse"]],
  tasks: [["production-monitor"], ["production-tasks"], ["production-report-input-preview"], ["inbox"], ["factoryPulse"]],
  approvals: [["action-requests-summary"], ["inbox"]],
};

export function invalidateRealtimeGroup(client: QueryClient, group: RealtimeGroup) {
  return Promise.all(realtimeQueryKeys[group].map((queryKey) => client.invalidateQueries({ queryKey })));
}
