import { invalidateRealtimeGroup, invalidateStockQueries } from "../api/queryKeys";
import { useEffect } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { apiClient } from "../api/client";

/** Подписка на Server-Sent Events (SSE) для мгновенного обновления остатков,
 * заданий и уведомлений на планшетах и десктопе без частого polling. */
export function useRealtimeSync(enabled: boolean): void {
  const qc = useQueryClient();

  useEffect(() => {
    if (!enabled) return;
    const token = localStorage.getItem("access_token");
    if (!token) return;

    const base = (apiClient.defaults.baseURL || "/api").replace(/\/+$/, "");
    const url = `${base}/realtime/stream?token=${encodeURIComponent(token)}`;
    const es = new EventSource(url);

    const onUnits = () => {
      void invalidateStockQueries(qc);
      void invalidateRealtimeGroup(qc, "units");
    };
    const onPartUnits = () => void invalidateRealtimeGroup(qc, "partUnits");
    const onTasks = () => void invalidateRealtimeGroup(qc, "tasks");
    const onApprovals = () => void invalidateRealtimeGroup(qc, "approvals");

    es.addEventListener("units", onUnits);
    es.addEventListener("part_units", onPartUnits);
    es.addEventListener("tasks", onTasks);
    es.addEventListener("approvals", onApprovals);

    return () => {
      es.close();
    };
  }, [enabled, qc]);
}
