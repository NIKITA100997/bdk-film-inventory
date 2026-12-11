import { apiClient } from "./client";

/** Доска выдачи плёнки (15.10): что нужно по заданиям, что выдано, что
 * покрыто остатком на участке, что ещё выдать; рулоны на участках; Фабрика. */
export type FilmIssueStatus = "issued" | "covered" | "partial" | "none" | "site_stock";

export interface FilmIssueLine {
  task_id: number;
  task_name: string;
  order_name: string | null;
  line_id: number;
  part_name: string | null;
  film: string;
  spec_key: string;
  strip_width_mm: number;
  quantity_pieces: number;
  produced_pieces: number;
  need_m: number;
  issued_m: number;
  covered_by_area_m: number;
  to_issue_m: number;
  to_issue_m2: number;
  reserved_m: number;
  need_by: string | null;
  /** Когда задание поступило — очередь выдачи по поступлению (09.12.2026). */
  task_created_at: string | null;
  status: FilmIssueStatus;
}

export interface FilmIssueArea {
  area: string;
  area_name: string;
  site: string | null;
  lines: FilmIssueLine[];
}

export interface AreaRoll {
  unit_id: number;
  area: string;
  area_name: string;
  film: string;
  spec_key: string;
  width_mm: number;
  remaining_m: number;
  remaining_m2: number;
  is_strip: boolean;
  issued_at: string | null;
  task_name: string | null;
  leftover: boolean;
  /** Поля единицы для окна возврата/списания прямо с доски (09.12.2026). */
  length_m: number;
  material_sku_id: number;
  parent_id: number | null;
  status: string;
}

export interface SiteStock {
  spec_key: string;
  film: string;
  need_m2: number;
  free_stock_m2: number;
  to_transfer_m2: number;
}

export interface FactoryFilmFact {
  material_id: number;
  color_id: number;
  thickness_id: number | null;
  film: string;
  width_mm: number;
  good_pieces: number;
  defect_pieces: number;
  normative_m: number;
  fifo_m: number;
  manual_m: number;
  deficit_m: number;
}

export const getFactoryFilmFact = async (day: string, dayTo = day): Promise<FactoryFilmFact[]> =>
  (await apiClient.get<FactoryFilmFact[]>("/film-issue/factory-fact", { params: { day, day_to: dayTo } })).data;

export interface FactoryFilmEntry {
  kind: "report" | "cut";
  id: number;
  at: string;
  unit_id: number | null;
  task_id: number | null;
  report: {
    good_pieces: number;
    defect_pieces: number;
    counts_toward_line: boolean;
    note: string | null;
    defect_reason: string | null;
  } | null;

  part_name: string | null;
  good_pieces: number;
  defect_pieces: number;
  normative_m: number;
  used_m: number;
  deficit_m: number;
}

export const getFactoryFilmDetails = async (
  day: string, dayTo: string, row: FactoryFilmFact,
): Promise<FactoryFilmEntry[]> => (await apiClient.get<FactoryFilmEntry[]>("/film-issue/factory-fact/details", {
  params: {
    day, day_to: dayTo, material_id: row.material_id, color_id: row.color_id,
    thickness_id: row.thickness_id, width_mm: row.width_mm,
  },
})).data;

export function factoryBatchIssuePath(specKey: string): string {
  const params = new URLSearchParams({ tab: "issue", area: "fabrika", manual: "1", spec: specKey });
  return `/film-operations?${params}`;
}

export interface FilmIssueBoard {
  areas: FilmIssueArea[];
  rolls_on_areas: AreaRoll[];
  fabrika: SiteStock[];
  reserve_enabled: boolean;
  /** Участки с корзинным учётом плёнки (09.12.2026); пусто — корзин нет. */
  basket_areas: string[];
}

export const getFilmIssueBoard = async (): Promise<FilmIssueBoard> => (await apiClient.get<FilmIssueBoard>("/film-issue/board")).data;

/** Корзинный учёт плёнки на участке (09.12.2026): участок + плёнка + ширина
 * штрипса. «Выдано» — выдачи минус возвраты; расход по отчётам мастера
 * потребность не возвращает. */
export interface FilmBasketLine {
  line_id: number;
  task_id: number | null;
  task_name: string | null;
  part_name: string | null;
  need_m: number;
  issued_m: number;
  to_issue_m: number;
  deficit_m?: number;
}

export interface FilmBasketUnit {
  unit_id: number;
  width_mm: number;
  issued_m: number;
  consumed_m: number;
  on_area_m: number;
  bound_line_id: number | null;
  /** Выдано при выдаче, до вычета возврата. */
  gross_issued_m: number;
  /** Возвращено на склад после этой выдачи. */
  returned_m: number;
}

export interface FilmBasket {
  material_id: number | null;
  color_id: number | null;
  thickness_id: number | null;
  film: string;
  width_key: number;
  need_m: number;
  issued_m: number;
  consumed_m: number;
  on_area_m: number;
  to_issue_m: number;
  deficit_m?: number;
  lines: FilmBasketLine[];
  units: FilmBasketUnit[];
}

export interface FilmBaskets {
  area: string;
  area_name: string | null;
  enabled: boolean;
  baskets: FilmBasket[];
}

export type FilmBasketJournalKind = "issue" | "return" | "consume";

export interface FilmBasketJournalEntry {
  kind: FilmBasketJournalKind;
  at: string | null;
  m: number;
  unit_id: number | null;
  width_mm: number;
  task_id: number | null;
  task_name: string | null;
  part_name: string | null;
  user_name: string | null;
  note: string | null;
}

export const getAreaBaskets = async (area: string): Promise<FilmBaskets> =>
  (await apiClient.get<FilmBaskets>("/film-issue/area-baskets", { params: { area } })).data;

export const getAreaBasketJournal = async (args: {
  area: string;
  material_id?: number | null;
  color_id?: number | null;
  thickness_id?: number | null;
  width_key: number;
  limit?: number;
}): Promise<FilmBasketJournalEntry[]> =>
  (await apiClient.get<FilmBasketJournalEntry[]>("/film-issue/area-baskets/journal", { params: args })).data;

