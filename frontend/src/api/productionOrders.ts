import type { ItemChar } from "../components/ItemChars";
import { apiClient } from "./client";
import type { LineOption, OptionField } from "./customerOrders";

// Заказ на производство (единая модель, пункт 4): позиции любого вида и
// количества; запуск раскладывает заказ по маршрутам на задания участкам.

export type OrderStatus = "draft" | "released" | "closed";

export const ORDER_STATUS_LABEL: Record<OrderStatus, string> = {
  draft: "Черновик",
  released: "Запущен",
  closed: "Закрыт",
};

export interface OrderOperation {
  stage_id: number;
  name: string;
  area: string | null;
  area_name: string | null;
  task_id: number | null;
  task_line_id: number | null;
  good: number;
  defect: number;
  remaining: number;
}

export interface OrderComponent {
  item_id: number;
  name: string;
  per_unit: number;
  total: number;
  unit: string;
  operation_name: string | null;
  /** уровень в полном составе (composition): 0 — прямо в изделии */
  depth?: number;
}

export interface OrderLine {
  id: number;
  item_id: number;
  item_name: string;
  kind_name: string;
  /** Характеристики позиции (серия, размер, цвет, кромка…). */
  item_chars?: ItemChar[];
  quantity: number;
  note: string | null;
  /** Счёт / заказ 1С строки — в одном запуске двери разных счетов. */
  invoice_no?: string | null;
  done: number;
  /** Изделие без этапов (царговые, 16.10): «в работе» с запуска, «Готово» — отметкой. */
  without_route?: boolean;
  operations: OrderOperation[];
  components: OrderComponent[];
  /** полный состав деревом (20.10): изделие → щит, каркас, панели → заготовки… */
  composition?: OrderComponent[];
  /** исполнение (26.10) */
  options?: LineOption[];
  option_fields?: OptionField[];
  source_text?: string | null;
  customer_order_line_id?: number | null;
}

/** Задать один выбор исполнения нескольким строкам (26.10). */
export const setOrderLinesOption = async (
  orderId: number,
  payload: { line_ids: number[]; code: string; name: string; value: string | null; op?: string | null },
): Promise<ProductionOrder> => (await apiClient.post<ProductionOrder>(`/production-orders/${orderId}/lines/options`, payload)).data;

export interface ProductionOrder {
  rework_origin?: { order_id: number; report_id: number; task_id: number } | null;
  id: number;
  name: string;
  /** из каких заказов клиентов собран (28.10) */
  customer_orders?: { id: number; invoice_no: string; customer: string | null }[];
  ship_date: string | null;
  note: string | null;
  status: OrderStatus;
  /** Клиенту (срок — отгрузка) или на склад (пополнение остатка, срок — «готово к»). */
  kind?: OrderKind;
  category_id?: number | null;
  category_name?: string | null;
  created_by_name: string;
  created_at: string;
  released_at: string | null;
  task_ids: number[];
  lines: OrderLine[];
  /** Задания участкам внутри заказа. */
  tasks: OrderTask[];
  /** План: последний день плана, не успевает к отгрузке, просрочено штук. */
  plan_finish?: string | null;
  plan_late?: boolean;
  plan_overdue?: number;
  planned?: boolean;
  /** Заявка менеджера (09.10): вилка отгрузки и статус; ship_date — твёрдая дата. */
  ship_from?: string | null;
  ship_to?: string | null;
  request_status?: RequestStatus | null;
  request_comment?: string | null;
  submitted_at?: string | null;
  submitted_by_name?: string | null;
  decided_by_name?: string | null;
  /** Этап 1 планирования (12.10): из счёта и от менеджера; обещанная готовность; факт по складу ГП. */
  customer?: string | null;
  amount_rub?: number | null;
  priority?: number;
  promised_ready?: string | null;
  ready_fact?: string | null;
  received_qty?: number;
  shipped_qty?: number;
  last_shipped_at?: string | null;
  date_changes?: DateChange[];
}

export interface DateChange {
  field: "ship" | "ready" | "ready_fact";
  old_date: string | null;
  new_date: string | null;
  reason: string | null;
  reason_name: string | null;
  comment: string | null;
  user_name: string | null;
  created_at: string;
}

export const PRIORITY_LABEL = ["обычный", "высокий", "срочный"] as const;
export const PRIORITY_COLOR = ["default", "orange", "red"] as const;

export const DATE_CHANGE_REASONS: { value: string; label: string }[] = [
  { value: "material", label: "Нет материала" },
  { value: "capacity", label: "Перегруз участка" },
  { value: "client", label: "Просьба клиента" },
  { value: "defect", label: "Брак, переделка" },
  { value: "equipment", label: "Поломка оборудования" },
  { value: "calendar", label: "Нерабочий день" },
  { value: "urgent", label: "Вставили срочный заказ" },
  { value: "other", label: "Другое" },
];

export const changeOrderPromise = async (
  id: number,
  payload: { ship_date?: string | null; ready_date?: string | null; reason?: string | null; comment?: string | null; ready_fact?: string | null; clear_ready_fact?: boolean },
): Promise<ProductionOrder> => (await apiClient.post<ProductionOrder>(`/production-orders/${id}/promise`, payload)).data;

export type RequestStatus = "submitted" | "returned" | "accepted";

export interface PlanCheck {
  earliest: string | null;
  by_route: string | null;
  bottleneck: string | null;
  fits: boolean | null;
  areas: {
    area: string; name: string; order_pieces: number; queue_pieces: number; per_day: number | null; days: number | null;
    /** set — задана, fact — по факту отчётов за 4 недели (28.10) */
    per_day_source?: "set" | "fact" | null;
    queue_days?: number | null;
  }[];
  error: string | null;
}

export const getPlanCheck = async (id: number): Promise<PlanCheck> =>
  (await apiClient.get<PlanCheck>(`/production-orders/${id}/plan-check`)).data;
export const submitOrderRequest = async (id: number, comment: string | null): Promise<ProductionOrder> =>
  (await apiClient.post<ProductionOrder>(`/production-orders/${id}/submit`, { comment })).data;
export const returnOrderRequest = async (id: number, comment: string): Promise<ProductionOrder> =>
  (await apiClient.post<ProductionOrder>(`/production-orders/${id}/return`, { comment })).data;
export const acceptOrderRequest = async (id: number, shipDate: string, comment: string | null, readyDate: string | null = null): Promise<ProductionOrder> =>
  (await apiClient.post<ProductionOrder>(`/production-orders/${id}/accept`, { ship_date: shipDate, comment, ready_date: readyDate })).data;

/** П/ф под заказ — что запустить вместе с ним (по составу вглубь). */
export interface PfNeed {
  order_line_id: number;
  part_id: number;
  part_name: string;
  quantity: number;
  consumer_part_id: number | null;
  depth: number;
  free_stock: number;
  lamination_area: string | null;
  factory_area: string | null;
  factory_min_pieces: number | null;
  mdf?: string[];
  /** Предложено взять со склада (в резерв под заказ) и запустить; режим детали. */
  from_stock?: number;
  launch?: number;
  mode?: string | null;
}

export interface PfPick {
  order_line_id: number;
  part_id: number;
  quantity: number;
  consumer_part_id: number | null;
  lamination_area?: string | null;
  /** Взять со склада — в резерв под задание, где деталь расходуется. */
  from_stock?: number;
}

export const getReleasePreview = async (orderId: number): Promise<PfNeed[]> =>
  (await apiClient.get<PfNeed[]>(`/production-orders/${orderId}/release-preview`)).data;

/** Окутка панелей отдельно (09.10): панели заказа с операцией плёнки. */
export interface LamRow {
  part_id: number;
  part_name: string;
  quantity: number;
  launched: number;
  press_area: string | null;
  factory_area: string | null;
  factory_min_pieces: number | null;
  film: string | null;
  strip_mm: Record<string, number | null>;
}

export const getOrderLamination = async (orderId: number): Promise<LamRow[]> =>
  (await apiClient.get<LamRow[]>(`/production-orders/${orderId}/lamination`)).data;

export const releaseOrderLamination = async (
  orderId: number,
  items: { part_id: number; quantity: number; area: string }[],
): Promise<ProductionOrder> =>
  (await apiClient.post<ProductionOrder>(`/production-orders/${orderId}/release-lamination`, { items })).data;

export const rescheduleOrder = async (orderId: number): Promise<ProductionOrder> =>
  (await apiClient.post<ProductionOrder>(`/production-orders/${orderId}/schedule`)).data;

export interface OrderTask {
  id: number;
  name: string;
  area: string;
  area_name: string | null;
  site_id?: number | null;
  site_name?: string | null;
  is_active: boolean;
  for_task_id: number | null;
  lines_count: number;
  planned: number;
  done: number;
  with_film: boolean;
  with_parts: boolean;
  plan_from?: string | null;
  plan_to?: string | null;
}

export type OrderKind = "customer" | "stock" | "rework";

export interface OrderInput {
  name: string;
  ship_date: string | null;
  ship_from?: string | null;
  ship_to?: string | null;
  customer?: string | null;
  amount_rub?: number | null;
  priority?: number;
  promised_ready?: string | null;
  note: string | null;
  kind?: OrderKind;
  category_id?: number | null;
  lines: {
    item_id: number;
    quantity: number;
    note: string | null;
    invoice_no?: string | null;
    // не терять при правке черновика (26.10)
    options?: LineOption[] | null;
    source_text?: string | null;
    customer_order_line_id?: number | null;
  }[];
}

/** Категория заказа — для аналитики (справочник, заполняют пользователи). */
export interface OrderCategory {
  id: number;
  name: string;
  is_active: boolean;
}
export const listOrderCategories = async (): Promise<OrderCategory[]> => (await apiClient.get<OrderCategory[]>("/order-categories")).data;
export const createOrderCategory = async (name: string): Promise<OrderCategory> =>
  (await apiClient.post<OrderCategory>("/order-categories", { name })).data;

/** itemId — заказы с этой позицией; modelId — с любым вариантом модели. */
export const listProductionOrders = async (includeClosed: boolean, itemId?: number, modelId?: number): Promise<ProductionOrder[]> =>
  (
    await apiClient.get<ProductionOrder[]>("/production-orders", {
      params: { include_closed: includeClosed, item_id: itemId, model_id: modelId },
    })
  ).data;

export const createProductionOrder = async (payload: OrderInput): Promise<ProductionOrder> =>
  (await apiClient.post<ProductionOrder>("/production-orders", payload)).data;

export const updateProductionOrder = async (id: number, payload: OrderInput): Promise<ProductionOrder> =>
  (await apiClient.put<ProductionOrder>(`/production-orders/${id}`, payload)).data;

export const deleteProductionOrder = async (id: number): Promise<void> => {
  await apiClient.delete(`/production-orders/${id}`);
};

/** Запуск: задания участкам, п/ф под заказ (pf) и сроки назад от отгрузки. */
/** Раскладка перед запуском (запуск на сервере откатывается). */
/** Ручная правка строки, что родится при запуске. */
export interface LineOverride {
  key: string;
  quantity?: number | null;
  program?: string | null;
  instruction?: string | null;
  material_sku_id?: number | null;
  strip_width_mm?: number | null;
  area?: string | null;
  skip?: boolean;
}

export interface ReleaseLayoutRow {
  display_name?: string;
  key: string;
  area: string;
  program: string | null;
  instruction: string | null;
  manual: boolean;
  name: string;
  qty: number;
  chars: ItemChar[];
  door: string | null;
  note: string | null;
  date_from: string | null;
  date_to: string | null;
  film: { sku_id: number | null; label: string; strip_width_mm: number | null; width_mm: number; need_m: number } | null;
  /** операция маршрута, к которой относится строка */
  operation?: string | null;
  /** «не делать этот этап» — в задание не попадёт (07.10) */
  skipped?: boolean;
  /** дверь — столбцы как в Excel (13.10) */
  invoice_no?: string | null;
  series?: string;
  size?: string;
  color?: string;
  source?: string;
  edge?: string;
  /** кромка по столбцам (20.10): тип с толщиной, цвет, сколько сторон */
  edge_type?: string;
  edge_color?: string;
  edge_sides?: number | null;
}
export interface ReleaseLayoutSheet {
  /** ключ листа (20.10): участок, а у распила/фрезеровки панелей — участок и место ламинации */
  key?: string;
  area: string;
  lam_area?: string | null;
  name: string;
  pf: boolean;
  cut_on_site: boolean;
  rows: ReleaseLayoutRow[];
  total: number;
  date_from: string | null;
  date_to: string | null;
  /** что расходуется на участке (13.10): детали каркаса, пенопласт… */
  components?: { name: string; qty: number; unit: string | null; group: string; comment: string | null }[];
}
export interface ReleaseLayout {
  sheets: ReleaseLayoutSheet[];
  film: { area: string; area_name: string; label: string; need_m: number; stock_m: number; min_width_mm: number; cut_on_site: boolean }[];
  /** comment — как резать: «Пилим 25 / шлифуем 24», у пенопласта — из какого листа и сколько м² (19.10) */
  materials: { name: string; qty: number; unit: string | null; group?: string; comment?: string | null; areas?: { area: string | null; area_name: string | null; qty: number }[] }[];
  /** п/ф заказа: нужно, со склада, в работу, для скольких строк заказа */
  pf: { name: string; need: number; from_stock: number; launch: number; order_lines: number; lamination_area: string | null }[];
  warnings: string[];
  finish: string | null;
  late: boolean;
  doors: number;
}
/** Ручные сроки до запуска: участок — на дату, весь заказ — сдвиг на N рабочих дней. */
export interface ReleasePlan {
  dates: Record<string, string>; // участок → YYYY-MM-DD
  shift_days: number;
  shift_next: boolean;
}
export const EMPTY_PLAN: ReleasePlan = { dates: {}, shift_days: 0, shift_next: true };
const planBody = (plan?: ReleasePlan) =>
  plan
    ? {
        dates: Object.entries(plan.dates).map(([area, date]) => ({ area, date })),
        shift_days: plan.shift_days,
        shift_next: plan.shift_next,
      }
    : {};

export const getProductionOrder = async (id: number): Promise<ProductionOrder> =>
  (await apiClient.get<ProductionOrder>(`/production-orders/${id}`)).data;

/** Настройка запуска черновика — сохраняется по ходу, чтобы вернуться позже. */
export interface ReleaseSettings {
  pf: Record<string, { picked: boolean; qty: number | null; stock: number | null; lam?: string | null }>;
  overrides: Record<string, LineOverride>;
  plan: ReleasePlan;
}
export const getReleaseSettings = async (id: number): Promise<{ settings: ReleaseSettings | null; updated_at: string | null }> =>
  (await apiClient.get<{ settings: ReleaseSettings | null; updated_at: string | null }>(`/production-orders/${id}/release-settings`)).data;
export const saveReleaseSettings = async (id: number, settings: ReleaseSettings): Promise<{ updated_at: string | null }> =>
  (await apiClient.put<{ updated_at: string | null }>(`/production-orders/${id}/release-settings`, { settings })).data;

export const getReleaseLayout = async (id: number, pf: PfPick[] = [], overrides: LineOverride[] = [], plan?: ReleasePlan): Promise<ReleaseLayout> =>
  (await apiClient.post<ReleaseLayout>(`/production-orders/${id}/release-layout`, { pf, overrides, ...planBody(plan) })).data;

/** Лист печати заданий — участок со строками выбранных заданий. */
export interface TaskPrintSheet {
  area: string;
  area_name: string;
  site: string | null;
  operation?: string | null;
  operation_role?: string | null;
  total: number;
  tasks: { id: number; name: string; order: string | null; ship_date: string | null; order_note?: string | null }[];
  rows: {
    task_id: number;
    route_dependencies?: import("./productionMonitor").RouteDependency[];
    name: string;
    chars: ItemChar[];
    invoice_no: string | null;
    source_orders?: { order_line_id: number; invoice_no: string | null; series: string; size: string; color: string; qty: number }[];
    source_missing?: boolean;
    qty: number;
    done: number;
    film: string | null;
    program: string | null;
    instruction: string | null;
    date_from: string | null;
    date_to: string | null;
    /** столбцы двери как в Excel (13.10): серия, размер, цвет, наименование из графика/1С, кромка */
    series?: string;
    size?: string;
    color?: string;
    source?: string;
    edge?: string;
    edge_type?: string;
    edge_color?: string;
    edge_sides?: number | null;
    /** панель щитовой двери — ведомость фрезеровки как в Excel (07.10) */
    panel?: { mdf: string; sand: string; series: string; blank: string } | null;
    skleyka?: { frame: string; panels: string; foam: string } | null;
  }[];
  /** комплектующие без своего маршрута на все строки (детали каркаса на
   * сборке); comment — «Пилим 25 мм / шлифуем 24 мм» (07.10) */
  components?: { name: string; qty: number; comment: string | null }[];
  /** группы участка (08.10): строки с одинаковыми признаками, которые задал участок */
  groups?: {
    label: string;
    qty: number;
    done: number;
    lines: number;
    invoices: string[];
    unresolved?: boolean;
    date_from: string | null;
    date_to: string | null;
  }[];
}
export const getTasksPrintData = async (taskIds: number[]): Promise<TaskPrintSheet[]> =>
  (await apiClient.post<TaskPrintSheet[]>("/production-tasks/print-data", { task_ids: taskIds })).data;

/** Ручные сроки: этап (задание) — на дату, весь заказ — сдвиг на N рабочих дней. */
export const setOrderPlanDates = async (
  orderId: number,
  payload: { tasks?: { task_id: number; date: string }[]; shift_days?: number; shift_next?: boolean },
): Promise<ProductionOrder> => (await apiClient.post<ProductionOrder>(`/production-orders/${orderId}/plan-dates`, payload)).data;

export const releaseProductionOrder = async (
  id: number,
  pf: PfPick[] = [],
  overrides: LineOverride[] = [],
  plan?: ReleasePlan,
  name?: string,
): Promise<ProductionOrder> =>
  (await apiClient.post<ProductionOrder>(`/production-orders/${id}/release`, { pf, overrides, ...planBody(plan), name })).data;

/** Закрыть как сделанный полностью, без отчётов (плёнку не трогает). */
export const completeProductionOrder = async (id: number): Promise<ProductionOrder> =>
  (await apiClient.post<ProductionOrder>(`/production-orders/${id}/complete`)).data;

export const closeProductionOrder = async (id: number): Promise<ProductionOrder> =>
  (await apiClient.post<ProductionOrder>(`/production-orders/${id}/close`)).data;

/** «Готово» по строке изделия без этапов — приход на склад готовой продукции. */
export const markOrderLineReady = async (orderId: number, lineId: number, qty: number) =>
  (await apiClient.post<ProductionOrder>(`/production-orders/${orderId}/lines/${lineId}/ready`, { qty })).data;

export interface ScheduleImportRow {
  series: string;
  size: string;
  color: string;
  name_text: string;
  qty: number;
  invoice_no: string;
  ship_date: string | null;
  item_name: string | null;
  exists: boolean;
  /** Тип строки — определён по серии (смешанный счёт). */
  type_name?: string | null;
  errors: string[];
  // Пометки разбора: новый цвет и найденная (или нет) плёнка.
  notes?: string[];
  /** несколько подходящих позиций (21.10) — выбор в окне загрузки, запоминается синонимом */
  candidates?: { id: number; name: string }[];
  /** исполнение из строки счёта (26.10) */
  options?: LineOption[];
}

/** Цвет из графика и его плёнка (привязка варианта «Цвет»). status: ok —
 * плёнка одна; pet — ПЭТ 2Д/3Д, решается у детали; choose — несколько
 * толщин, нужно выбрать; none — плёнка не найдена. */
export interface ScheduleImportColor {
  color: string;
  option: string | null;
  film: string | null;
  sku_id: number | null;
  status: "ok" | "pet" | "choose" | "none";
  rows: number;
}

/** График запуска, вставленный из Excel → черновик заказа (dry_run — предпросмотр). */
export const importOrderFromSchedule = async (payload: {
  text: string;
  /** null — тип строки по серии */
  type_id: number | null;
  name: string | null;
  dry_run: boolean;
  // цвет графика → выбранная позиция плёнки (сохраняется в привязку цвета)
  color_films?: Record<string, number>;
  /** строка счёта → выбранная позиция, когда подходит несколько */
  item_choices?: Record<string, number>;
  /** счёт 1С целиком: номер и отгрузка — на все строки без своих */
  invoice_no?: string | null;
  ship_date?: string | null;
  ship_from?: string | null;
  ship_to?: string | null;
}): Promise<{ rows: ScheduleImportRow[]; parse_errors: string[]; colors?: ScheduleImportColor[]; order: ProductionOrder | null }> =>
  (await apiClient.post("/production-orders/from-schedule", payload)).data;

/** Готовность заказа для продажника (без заданий и участков). */
export interface OrderReadiness {
  id: number;
  name: string;
  status: string;
  ship_date: string | null;
  plan_finish: string | null;
  plan_late: boolean;
  plan_overdue: number;
  planned: boolean;
  quantity: number;
  done: number;
  lines: { item_name: string; quantity: number; done: number }[];
  /** Этапы заказа: операции изделия, «П/ф» одной колонкой. */
  stages: ReadinessStage[];
}

export interface ReadinessStage {
  name: string;
  seq: number;
  plan: number;
  done: number;
  plan_date: string | null;
  status: "done" | "progress" | "planned" | "overdue" | "none";
}

/** Готовность по счёту 1С — строки счёта во всех запусках. */
export interface InvoiceReadiness {
  invoice: string;
  orders: string[];
  ship_date: string | null;
  plan_finish: string | null;
  plan_late: boolean;
  plan_overdue: number;
  planned: boolean;
  quantity: number;
  done: number;
  closed: boolean;
  lines: { item_name: string; quantity: number; done: number }[];
  stages: ReadinessStage[];
  customer?: string | null;
  promised_ready?: string | null;
  shipped?: number;
  state?: string;
}
export const getInvoicesReadiness = async (includeClosed = false): Promise<InvoiceReadiness[]> =>
  (await apiClient.get<InvoiceReadiness[]>("/production-orders/readiness-invoices", { params: { include_closed: includeClosed } })).data;

export const getOrdersReadiness = async (includeClosed = false): Promise<OrderReadiness[]> =>
  (await apiClient.get<OrderReadiness[]>("/production-orders/readiness", { params: { include_closed: includeClosed } })).data;
