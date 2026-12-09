import { apiClient } from "./client";

export interface PfDemandSource {
  task_id: number;
  task_name: string;
  open_plan: number;
  done: number;
  remaining: number;
  /** Явный резерв, как его ввели. */
  reserve_set: number;
  /** Обеспечено остатком: резерв + сделанное по заданиям п/ф под это задание. */
  reserved: number;
  /** Производится под это задание. */
  in_work: number;
  shortage: number;
  due_date?: string | null;
  area?: string | null;
  area_stock?: number;
  is_pet?: boolean;
  site_id?: number | null;
  site_name?: string | null;
}

export interface PfDemandRow {
  part_id: number;
  part_name: string;
  min_stock: number | null;
  min_batch: number | null;
  batch_multiple?: number | null;
  item_id?: number | null;
  task_demand: number;
  task_demand_pet?: number;
  task_demand_standard?: number;
  stock: number;
  stock_pet?: number;
  stock_standard?: number;
  shortage_pet?: number;
  in_work: number;
  need: number;
  shortage: number;
  suggested: number;
  /** нехватка по приоритетам (28.10) */
  shortage_tasks?: number;
  shortage_min?: number;
  first_stage_id: number;
  first_stage_name: string;
  first_stage_area: string | null;
  sources: PfDemandSource[];
  /** Остатка в резерве под задания цеха. */
  reserved: number;
  /** Остаток без резервов. */
  free: number;
  storage_stock?: number;
  area_stock?: number;
  stock_by_area?: Record<string, number>;
  target_areas?: string[];
  sites?: string[];
  /** Ламинация панели: участок по маршруту (прессы), альтернатива — окутка на Фабрике. */
  lamination_area?: string | null;
  factory_area?: string | null;
  factory_min_pieces?: number | null;
}

/** Площадка ламинации по умолчанию: крупная партия — Фабрика, иначе по маршруту. */
export const suggestLaminationArea = (r: PfDemandRow, qty: number | null | undefined): string | undefined =>
  !r.lamination_area ? undefined : r.factory_area && r.factory_min_pieces && (qty ?? 0) >= r.factory_min_pieces ? r.factory_area : r.lamination_area;

// indexes: null — task_ids=1&task_ids=2, как ждёт FastAPI, а не task_ids[]=1.
export const listPfDemand = async (
  options: { site?: string; task_ids?: number[]; through_area?: string } | number[] = [],
): Promise<PfDemandRow[]> => {
  let taskIds: number[] = [];
  let site: string | undefined;
  let throughArea: string | undefined;
  if (Array.isArray(options)) {
    taskIds = options;
  } else if (options) {
    taskIds = options.task_ids || [];
    site = options.site;
    throughArea = options.through_area;
  }
  const params: Record<string, any> = {};
  if (taskIds.length) params.task_ids = taskIds;
  if (site) params.site = site;
  if (throughArea) params.through_area = throughArea;
  return (
    await apiClient.get<PfDemandRow[]>("/pf-demand", {
      params: Object.keys(params).length ? params : undefined,
      paramsSerializer: { indexes: null },
    })
  ).data;
};

export interface PfPreviewItem {
  part_id?: number;
  part_name?: string;
  width_mm?: number;
  length_m?: number;
  quantity_pieces: number;
}

/** Обеспечение п/ф задания, которое ещё только составляют. */
export const previewPfDemand = async (items: PfPreviewItem[]): Promise<PfDemandRow[]> =>
  (await apiClient.post<PfDemandRow[]>("/pf-demand/preview", { items })).data;

/** Резерв детали на задание цеха, шт; 0 — снять. */
export const setPfReservation = async (payload: { task_id: number; part_id: number; quantity_pieces: number }): Promise<void> => {
  await apiClient.put("/pf-demand/reservations", payload);
};

export const createPfTasks = async (payload: {
  items: { part_id: number; quantity_pieces: number; lamination_area?: string | null }[];
  ship_date?: string | null;
  for_task_id?: number | null;
}): Promise<{ task_ids: number[] }> => (await apiClient.post<{ task_ids: number[] }>("/pf-demand/tasks", payload)).data;

export interface PartReserve {
  part_id: number;
  stock: number;
  reserved: number;
  free: number;
  tasks: PfDemandSource[];
}

/** Резерв п/ф по деталям (только детали, у которых он есть). */
export const listPfReserves = async (): Promise<PartReserve[]> =>
  (await apiClient.get<PartReserve[]>("/pf-demand/reserves")).data;

/** Средний расход п/ф и мин. остаток от него (14.10). */
export interface ConsumptionRow {
  item_id: number;
  part_id: number;
  name: string;
  consumed: number;
  to_work: number;
  per_week: number;
  per_day: number;
  reserve_days: number | null;
  min_stock: number | null;
  suggested_min: number | null;
}
export interface ConsumptionOut {
  weeks: number;
  workdays: number;
  date_from: string;
  date_to: string;
  rows: ConsumptionRow[];
}
export const getPfConsumption = async (weeks: number): Promise<ConsumptionOut> =>
  (await apiClient.get<ConsumptionOut>("/pf-demand/consumption", { params: { weeks } })).data;
export const setReserveDays = async (p: { item_id: number; reserve_days: number | null; weeks: number; apply?: boolean }): Promise<ConsumptionRow | null> =>
  (await apiClient.put<ConsumptionRow | null>("/pf-demand/consumption/reserve-days", p)).data;
export const applyReserveDays = async (weeks: number, itemIds: number[] = []): Promise<{ changed: number }> =>
  (await apiClient.post<{ changed: number }>("/pf-demand/consumption/apply", { weeks, item_ids: itemIds })).data;

export interface PfTransferPayload {
  part_id: number;
  quantity_pieces: number;
  target_area: string;
  note?: string;
}

export interface PfTransferResponse {
  transferred_pieces: number;
  transferred_units_count: number;
  target_area: string;
}

export const transferPfUnits = async (payload: PfTransferPayload): Promise<PfTransferResponse> =>
  (await apiClient.post<PfTransferResponse>("/pf-demand/transfer", payload)).data;

export interface PfProducePayload {
  part_id: number;
  quantity_pieces: number;
  stage_id?: number | null;
  transfer_to_area?: string | null;
  note?: string;
  film_restriction?: string | null;
}

export interface PfProduceResponse {
  unit_id: number;
  part_id: number;
  quantity_pieces: number;
  status: string;
  area?: string | null;
}

export const producePfUnits = async (payload: PfProducePayload): Promise<PfProduceResponse> =>
  (await apiClient.post<PfProduceResponse>("/pf-demand/produce", payload)).data;

