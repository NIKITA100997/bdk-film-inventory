import { useQuery } from "@tanstack/react-query";
import { apiClient } from "../../../../api/client";
import type { MonitorRow } from "../../../../api/productionMonitor";
import type { InputPreview } from "./ReportInputDetails";

export function openGlueLines(rows: MonitorRow[], orderIds: Set<number | null>) {
  return [...new Map(rows.filter((row) => row.order_id != null && orderIds.has(row.order_id)
    && !row.closed && row.good < row.plan && row.area === "skleyka_shchitov")
    .map((row) => [row.task_line_id, row])).values()];
}

export function useGluePreview(lines: MonitorRow[]) {
  // The preview allocates shared lots in request order.
  const ids = lines.map((row) => row.task_line_id);
  return useQuery({
    queryKey: ["production-report-input-preview", ids, "glue"],
    queryFn: async ({ signal }) => (await apiClient.post<Record<number, InputPreview & { tracks_input: boolean }>>(
      "/production-report-input-preview", ids, { signal },
    )).data,
    enabled: ids.length > 0 && ids.length <= 500,
  });
}
