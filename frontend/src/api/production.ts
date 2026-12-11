import type { ItemChar } from "../components/ItemChars";
import { opHeaders } from "../utils/opKey";
import { apiClient } from "./client";
import { enqueueOfflineAction, isNetworkError } from "../services/offlineQueue";
import type { AreaValue } from "./units";
import type { DeleteResult } from "./deletionRequests";

export interface ProductionLine {
  id: number;
  name: string;
  area: AreaValue;
  is_active: boolean;
  // шт за смену (09.10); мощность участка — сумма его активных линий
  capacity_per_shift?: number | null;
}

export interface ProductionLineCreate {
  name: string;
  area: AreaValue;
}

export interface ProductionLineUpdate {
  name?: string;
  area?: AreaValue;
  is_active?: boolean;
  capacity_per_shift?: number;
}

export interface ProductModelPart {
  id: number;
  area: AreaValue;
  qty_per_unit: number;
  width_mm: number;
  length_m: number;
  strip_width_mm: number | null;
  part_name: string | null;
}

export interface ProductModelPartCreate {
  area: AreaValue;
  qty_per_unit: number;
  width_mm: number;
  length_m: number;
  strip_width_mm?: number;
  part_name?: string;
}

export interface ProductModel {
  id: number;
  name: string;
  area: AreaValue;
  is_active: boolean;
  // Раздел про калькулятор заказа — погонаж (короб/наличник/добор/плинтус)
  // заведён в этой же таблице, но это не дверное полотно, а сопутствующий
  // комплект, добавляемый к дверной строке заказа (см. SalesCalculator.tsx).
  is_trim: boolean;
  parts: ProductModelPart[];
}

export interface ProductModelCreate {
  name: string;
  area: AreaValue;
  is_trim?: boolean;
}

export interface ProductModelUpdate {
  name?: string;
  is_active?: boolean;
  is_trim?: boolean;
}

export interface ProductionTaskLineIssuedUnit {
  id: number;
  width_mm: number;
  length_m: number;
  material_sku_id: number;
  parent_id: number | null;
  is_strip: boolean;
  // Раздел про разбор задания единой таблицей — "Выдан_участку" / "В_
  // перемещении" (едет через хаб) / "На_хранении" (хаб уже принял, ждёт
  // довыдачи участку локально на том складе) — тот же кусок в разных
  // точках своего пути к участку.
  status: string;
  // Раздел про цифровой аналог "Ежедневки" без распределения по дням —
  // сколько метров этого рулона совокупно осталось (по всем отчётам, что
  // уже на него ссылались); length_m выше — неизменное выданное значение.
  // Опционально — тот же тип переиспользует AcceptReturnButton (Issue.tsx)
  // для единиц вне контекста строки задания, где этого поля не бывает.
  remaining_length_m?: number;
  // Раздел про автоматический уход строки из очереди "Выдачи" —
  // различает реальный возврат (return_unit явно очищает area, null) от
  // "На_хранении, но ждёт довыдачи участку" после приёмки на хабе
  // (area остаётся указан) — иначе оба неотличимы по одному status.
  area: string | null;
}

// Раздел про общий штрипс на детали одного задания — рулон, выданный
// ДРУГОЙ строке того же задания с такой же шириной штрипса и той же
// плёнкой; мастер может списать его в отчёте по этой строке, если
// метража хватает, не возвращая на склад. from_line_id/from_part_name —
// чтобы подписать, с какой детали рулон.
export interface BorrowableUnit extends ProductionTaskLineIssuedUnit {
  from_line_id: number | null;
  from_part_name: string | null;
}

/** Подпись плёнки строки задания; у строки без плёнки (сборка, склейка…) — «без плёнки». */
export function lineFilmLabel(l: { material: string | null; color: string | null; thickness: number | null }): string {
  return l.material === null ? "без плёнки" : `${l.material}, ${l.color}, ${l.thickness} мм`;
}

export function lineRequiresFilmUnit(line: ProductionTaskLine, areaDefault: boolean): boolean {
  return line.material !== null && (line.film_report_mode ? line.film_report_mode === "selected_unit" : areaDefault);
}

export interface ProductionTaskLine {
  film_report_mode?: "selected_unit" | "fifo" | "tech_stage" | "separate_cut" | null;
  id: number;
  line_id: number | null;
  line_name: string;
  // null у строки без плёнки (задание на любой участок — сборка, склейка…).
  material: string | null;
  color: string | null;
  thickness: number | null;
  material_id?: number | null;
  color_id?: number | null;
  thickness_id?: number | null;
  // Операция техкарты строки без плёнки (этап детали), иначе null.
  operation_name?: string | null;
  quantity_pieces: number;
  width_mm: number;
  length_m: number;
  strip_width_mm: number | null;
  part_name: string | null;
  /** Характеристики изделия (серия, размер, цвет, кромка…) — у строк дверей. */
  item_chars?: ItemChar[];
  /** Группа строки на участке (08.10): одинаковые признаки, которые задал участок. */
  group_key?: string | null;
  group_label?: string | null;
  /** Номер счёта заказа (1084-ЛД, 1090 и т.д.) */
  invoice_no?: string | null;
  source_invoices?: string[];
  /** Деталь п/ф строки; null — изделие (дверь и т.п.). */
  part_id?: number | null;
  /** Ручная правка при запуске: программа станка, указание мастеру, что поменяли. */
  program?: string | null;
  instruction?: string | null;
  manual_changes?: string[];
  // Раздел про закрытие строки задания по выдаче — ручной флаг "выдача
  // закрыта", отдельный от shortfall_length_m/remaining_pieces.
  is_closed: boolean;
  // Раздел про явное завершение работы по строке в ПРОИЗВОДСТВЕ —
  // независимый от is_closed ручной флаг (та же механика, отдельная
  // ось): не зависит от remaining_pieces, не переоткрывается сам, если
  // quantity_pieces потом вырос.
  production_closed: boolean;
  /** «из неликвида» (23.10): под строку — только рулоны с пометкой неликвид */
  use_illiquid?: boolean;
  produced_good_pieces: number;
  defect_pieces: number;
  remaining_pieces: number;
  remaining_length_m: number;
  shortfall_length_m: number;
  assigned_pieces: number;
  unassigned_pieces: number;
  assignments: ProductionTaskLineAssignment[];
  // Раздел про план/факт по расходу плёнки — план (кол-во деталей × длина
  // на деталь) против факта (уже выдано/отрезано складом, issued_length_m
  // ниже же) — не зависит от бумажной самоотчётности цеха о производстве.
  planned_length_m: number;
  issued_length_m: number;
  issued_units: ProductionTaskLineIssuedUnit[];
  // Раздел про общий штрипс на детали одного задания — рулоны соседних
  // строк того же задания с такой же шириной штрипса, которые мастер
  // может списать в отчёте по этой строке. Пусто, если ширина уникальна
  // в задании или соседям ничего не выдано.
  borrowable_units: BorrowableUnit[];
  /** Предупреждения о плёнке: ПЭТ 2Д/3Д не совпадает, партии «после снятия» ждут декор «Ламис». */
  film_warnings?: string[];
  film_deficit_m?: number;
  area_strip_stock_m?: number;
  area_strip_count?: number;
}

export interface ProductionTask {
  id: number;
  product_model_id: number | null;
  product_model_name: string | null;
  name: string | null;
  area: AreaValue;
  quantity: number | null;
  external_order_ref: number | null;
  /** Задание п/ф под другое задание цеха. */
  for_task_id?: number | null;
  /** Заказ на производство, в который входит задание. */
  production_order_id?: number | null;
  production_order_name?: string | null;
  production_order_ship_date?: string | null;
  created_by: number;
  created_at: string;
  is_active: boolean;
  lines: ProductionTaskLine[];
  // Сумма planned_length_m/issued_length_m по всем строкам — прогресс по
  // заданию в целом.
  planned_length_m: number;
  issued_length_m: number;
  // Раздел про сводку по заданию (штрипсы + % брака) — та же сумма по
  // строкам, что и planned/issued выше, только по факту произведённых/
  // бракованных штук.
  produced_good_pieces: number;
  defect_pieces: number;
  lam_area?: string | null;
  site_id?: number | null;
  site_name?: string | null;
}

export interface ProductionTaskLineManualCreate {
  line_id?: number;
  material: string;
  color: string;
  thickness: number;
  quantity_pieces: number;
  width_mm: number;
  length_m: number;
  strip_width_mm?: number;
  part_name?: string;
}

export interface ProductionTaskManualCreate {
  name: string;
  area: AreaValue;
  product_model_id?: number;
  quantity?: number;
  external_order_ref?: number;
  /** Заказ, в который добавить задание; пусто — новый заказ. */
  production_order_id?: number;
  /** Срок нового заказа (к какому дню сделать). */
  ship_date?: string | null;
  lines: ProductionTaskLineManualCreate[];
}

export interface ProductionTaskLineReport {
  id: number;
  assignment_id: number | null;
  material_unit_id: number | null;
  part_unit_id: number | null;
  good_pieces: number;
  defect_pieces: number;
  defect_reason: string | null;
  note: string | null;
  reported_by: number;
  reported_at: string;
}

export interface ProductionTaskLineReportCreate {
  /** подтверждено человеком: сверх плана или повтор (19.10, utils/reportConfirm) */
  confirmed?: boolean;
  close_previous_stages?: boolean;
  // Раздел про отключение распределения по дням — null для участка с
  // requires_daily_plan=false (backend это допускает только для него).
  assignment_id: number | null;
  /** Линия участка («Ежедневка» по линиям, 06.10) — своя линия мастера. */
  line_id?: number | null;
  // Раздел про цифровой аналог "Ежедневки" (пилот: окутка царговых) —
  // backend требует его для участков, где включён этот учёт.
  material_unit_id?: number | null;
  // Раздел про физический учёт деталей (пилот: окутка царговых) — какая
  // партия п/ф укутывалась; необязательно даже для этого участка.
  part_unit_id?: number | null;
  good_pieces: number;
  defect_pieces: number;
  defect_reason?: string;
  // Раздел про переработку брака — по умолчанию списывается насовсем
  // ("spisat"), как раньше; "pererabotka" резервирует брак (партия
  // получает статус В_переработку) вместо необратимого списания —
  // забрать резерв в готовую деталь можно позже действием "Переработать
  // в деталь" ("Учёт п/ф"). Не указано — бэкенд сам подставляет "spisat".
  defect_disposition?: "spisat" | "pererabotka" | "snyat";
  note?: string;
  // Раздел про доп. рулон на ту же строку (двусторонние детали — один и
  // тот же комплект деталей физически расходует несколько рулонов
  // одновременно, не разные штуки на каждый) — good_pieces здесь не факт
  // производства, а подобранная под указанный вручную остаток именно
  // ЭТОГО рулона величина; False, чтобы не задвоить план строки (его уже
  // засчитал основной отчёт). Не указано — как раньше, True на бэкенде.
  counts_toward_line?: boolean;
  /** "remainder" — доп. рулон / остаток указан вручную (штуки под остаток рулона). */
  kind?: "remainder" | null;
  // доп. рулон израсходован в ноль — закрыть сразу (09.10)
  used_up?: boolean;
  /** Фактический расход плёнки, м (прессы, 06.10). Пусто — по норме. */
  film_used_m?: number | null;
}

export const listProductionLines = async (): Promise<ProductionLine[]> =>
  (await apiClient.get<ProductionLine[]>("/production-lines")).data;

export const createProductionLine = async (payload: ProductionLineCreate): Promise<ProductionLine> =>
  (await apiClient.post<ProductionLine>("/production-lines", payload)).data;

export const updateProductionLine = async (lineId: number, payload: ProductionLineUpdate): Promise<ProductionLine> =>
  (await apiClient.patch<ProductionLine>(`/production-lines/${lineId}`, payload)).data;

export const listProductModels = async (): Promise<ProductModel[]> =>
  (await apiClient.get<ProductModel[]>("/product-models")).data;

export const getProductModel = async (modelId: number): Promise<ProductModel> =>
  (await apiClient.get<ProductModel>(`/product-models/${modelId}`)).data;

export const createProductModel = async (payload: ProductModelCreate): Promise<ProductModel> =>
  (await apiClient.post<ProductModel>("/product-models", payload)).data;

export const updateProductModel = async (modelId: number, payload: ProductModelUpdate): Promise<ProductModel> =>
  (await apiClient.patch<ProductModel>(`/product-models/${modelId}`, payload)).data;

export const addProductModelPart = async (modelId: number, payload: ProductModelPartCreate): Promise<ProductModelPart> =>
  (await apiClient.post<ProductModelPart>(`/product-models/${modelId}/parts`, payload)).data;

export const updateProductModelPart = async (
  modelId: number,
  partId: number,
  payload: ProductModelPartCreate,
): Promise<ProductModelPart> =>
  (await apiClient.put<ProductModelPart>(`/product-models/${modelId}/parts/${partId}`, payload)).data;

export const deleteProductModelPart = async (modelId: number, partId: number): Promise<void> => {
  await apiClient.delete(`/product-models/${modelId}/parts/${partId}`);
};

export const getProductionTask = async (taskId: number): Promise<ProductionTask> =>
  (await apiClient.get<ProductionTask>(`/production-tasks/${taskId}`)).data;

export interface TaskCardReport {
  id: number;
  reported_at: string;
  user_name: string | null;
  part_name: string | null;
  operation_name: string | null;
  good_pieces: number;
  defect_pieces: number;
  defect_reason_name: string | null;
  material_unit_id: number | null;
  note: string | null;
}

/** Карточка задания: заказ, связанные задания (окутка ↔ её п/ф), история отчётов. */
export interface TaskCard {
  order: { id: number; name: string; status: string; ship_date: string | null } | null;
  for_task: ProductionTask | null;
  replacement_origin_task_id?: number | null;
  replacement_task_ids?: number[];
  pf_tasks: ProductionTask[];
  reports: TaskCardReport[];
}

export const getTaskCard = async (taskId: number): Promise<TaskCard> =>
  (await apiClient.get<TaskCard>(`/production-tasks/${taskId}/card`)).data;

export const listProductionTasks = async (params?: { active_only?: boolean }): Promise<ProductionTask[]> =>
  (await apiClient.get<ProductionTask[]>("/production-tasks", { params })).data;

export const listActiveProductionTasks = async (): Promise<ProductionTask[]> =>
  (await apiClient.get<ProductionTask[]>("/production-tasks", { params: { active_only: true } })).data;

export type FilmIssueAssignment = Pick<
  ProductionTaskLineAssignment,
  "id" | "line_id" | "line_name" | "date" | "employee_names" | "quantity_pieces"
>;

export type FilmIssueUnit = Pick<
  ProductionTaskLineIssuedUnit,
  "id" | "width_mm" | "length_m" | "material_sku_id" | "parent_id" | "is_strip" | "status" | "remaining_length_m" | "area"
>;

export type FilmIssueTaskLine = Pick<
  ProductionTaskLine,
  | "id"
  | "material"
  | "color"
  | "thickness"
  | "quantity_pieces"
  | "width_mm"
  | "length_m"
  | "strip_width_mm"
  | "part_name"
  | "is_closed"
  | "use_illiquid"
  | "produced_good_pieces"
  | "defect_pieces"
  | "remaining_pieces"
  | "remaining_length_m"
  | "shortfall_length_m"
  | "issued_length_m"
> & {
  issued_units: FilmIssueUnit[];
  assignments: FilmIssueAssignment[];
};

export type FilmIssueTask = Pick<
  ProductionTask,
  "id" | "product_model_name" | "name" | "area" | "is_active" | "production_order_name"
> & { lines: FilmIssueTaskLine[] };

export const listFilmIssueQueue = async (): Promise<FilmIssueTask[]> =>
  (await apiClient.get<FilmIssueTask[]>("/film-issue/mobile-queue")).data;

export const createProductionTaskManual = async (payload: ProductionTaskManualCreate): Promise<ProductionTask> =>
  (await apiClient.post<ProductionTask>("/production-tasks/manual", payload)).data;

// Раздел про загрузку наряд-заказа — печатная форма даёт только форму
// деталей (название/ширина/длина/кол-во), без плёнки: material/color/
// thickness пользователь выбирает на фронтенде отдельно, тем же полем,
// что и для строк из BOM (см. ProductionTaskLineManualCreate выше).
export interface NaryadParsedLine {
  part_name: string;
  width_mm: number;
  length_m: number;
  quantity_pieces: number;
  // Раздел про короб МДФ (погонажный наряд) — ширина полосы ПВХ, уже
  // посчитанная по профилю (ширина+глубина из текста названия); для
  // остальных деталей — точное значение из найденного соответствия в
  // справочнике (см. suggested_part_id), либо null, если совпадения нет
  // — тогда досчитывается стандартно при создании (calc_default_strip_width).
  strip_width_mm: number | null;
  // Раздел про соответствие деталям у наряд-заказа — id найденной в
  // справочнике детали при уверенном совпадении; сейчас не используется
  // на фронтенде отдельно (виден эффект через уже заполненный
  // strip_width_mm выше), то же поле, что и у плана заготовок.
  suggested_part_id: number | null;
  // Раздел про доборный погонаж со своим цветом на строку — последняя
  // скобочная группа из названия ("Полипропилен Аляска" у "Добор
  // телескоп 10х100х2070 (Полипропилен Аляска)"); null у РАСКЛАДКИ
  // (дверное полотно — там плёнка общая на всё задание, выбирается
  // отдельным полем) и у погонажных строк без скобок с цветом.
  color_raw: string | null;
  suggested_sku_id: number | null;
  material: string | null;
  thickness: number | null;
  sku_candidates: SkuCandidate[];
  // Раздел про закрепление плёнки за деталью — см. одноимённое поле у
  // BlankPlanParsedLine.
  material_locked: boolean;
  /** ПЭТ 2Д/3Д выбран по признаку детали. */
  pet_auto?: boolean;
  // Раздел про проверку остатка при загрузке задания — см. одноимённое
  // поле у BlankPlanParsedLine.
  stock_area_m2: number | null;
  /** 15.10: не распознана — выбрать позицию; suggested_item_id — найдена по синониму */
  unrecognized?: boolean;
  suggested_item_id?: number | null;
}

export interface NaryadParseResult {
  suggested_name: string;
  lines: NaryadParsedLine[];
  order_number: number | null;
}

/** Сопоставить нераспознанную строку наряда с позицией (15.10); remember — запомнить синонимом. */
export const resolveNaryadLine = async (p: { part_name: string; quantity_pieces: number; item_id: number; remember: boolean }) =>
  (await apiClient.post<NaryadParsedLine>("/production-tasks/naryad-resolve", p)).data;

export const parseNaryadFile = async (file: File): Promise<NaryadParseResult> => {
  const formData = new FormData();
  formData.append("file", file);
  const { data } = await apiClient.post<NaryadParseResult>("/production-tasks/parse-naryad", formData, {
    headers: { "Content-Type": "multipart/form-data" },
  });
  return data;
};

// Раздел про импорт плана заготовок (Excel) — в отличие от наряд-заказа
// цвет свой у каждой строки, поэтому материал подбирается построчно уже
// на сервере (backend/app/services/blank_plan_import.py); если
// получилось однозначно (у цвета ровно одна активная позиция) — поля
// уже заполнены подсказкой, иначе пустые, и фронтенд не даст создать
// задание, пока оператор не заполнит их сам.
export interface SkuCandidate {
  sku_id: number;
  label: string;
}

export interface BlankPlanParsedLine {
  part_name: string;
  suggested_part_id: number | null;
  width_mm: number | null;
  length_m: number | null;
  strip_width_mm: number | null;
  color_raw: string;
  suggested_sku_id: number | null;
  material: string | null;
  thickness: number | null;
  quantity_pieces: number;
  // Раздел про обратную связь — несколько похожих по сочетанию
  // материал+цвет позиций, когда сервер не смог подобрать однозначно
  // (services.blank_plan_import.enrich_blank_plan_blocks) — показать на
  // выбор вместо того, чтобы искать заново руками с нуля.
  sku_candidates: SkuCandidate[];
  // Раздел про закрепление плёнки за деталью — material/suggested_sku_id
  // пришли от Part.default_material_sku_id, текст цвета из файла не
  // смотрелся вовсе.
  material_locked: boolean;
  /** ПЭТ 2Д/3Д выбран по признаку детали. */
  pet_auto?: boolean;
  // Раздел про проверку остатка при загрузке задания — суммарный остаток
  // (м², любой производитель) по материалу+цвету+толщине подобранной
  // позиции; null — материал не подобрался вовсе (нечего проверять).
  stock_area_m2: number | null;
}

export interface BlankPlanBlock {
  sheet_name: string;
  suggested_name: string;
  lines: BlankPlanParsedLine[];
}

export interface BlankPlanParseResult {
  blocks: BlankPlanBlock[];
}

export const parseBlankPlan = async (file: File): Promise<BlankPlanParseResult> => {
  const formData = new FormData();
  formData.append("file", file);
  const { data } = await apiClient.post<BlankPlanParseResult>("/production-tasks/parse-blank-plan", formData, {
    headers: { "Content-Type": "multipart/form-data" },
  });
  return data;
};

export const listTaskLineReports = async (taskId: number, lineId: number): Promise<ProductionTaskLineReport[]> =>
  (await apiClient.get<ProductionTaskLineReport[]>(`/production-tasks/${taskId}/lines/${lineId}/reports`)).data;

export const createTaskLineReport = async (
  taskId: number,
  lineId: number,
  payload: ProductionTaskLineReportCreate,
): Promise<ProductionTaskLineReport> =>
  (await apiClient.post<ProductionTaskLineReport>(`/production-tasks/${taskId}/lines/${lineId}/reports`, payload)).data;

// Раздел про сбой формы отчёта (несколько payload'ов одного клика
// "Сохранить" раньше слались независимыми запросами — если один падал
// после того, как другие уже закоммитились, повторный клик задваивал уже
// прошедшие) — вся пачка одной строки одной транзакцией на бэкенде: либо
// коммитятся все payload'ы разом, либо ни один (см. create_task_line_
// reports_batch). Использовать вместо N отдельных createTaskLineReport
// внутри одного Promise.all на одну и ту же строку задания.
export const createTaskLineReportsBatch = async (
  taskId: number,
  lineId: number,
  payloads: ProductionTaskLineReportCreate[],
  /** ключ операции — повтор после обрыва сети не задвоит отчёт (utils/opKey) */
  opKey?: string,
): Promise<ProductionTaskLineReport[]> => {
  try {
    return (
      await apiClient.post<ProductionTaskLineReport[]>(
        `/production-tasks/${taskId}/lines/${lineId}/reports/batch`,
        payloads,
        opHeaders(opKey),
      )
    ).data;
  } catch (err: any) {
    if (isNetworkError(err)) {
      const totalGood = payloads.reduce((acc, p) => acc + (p.good_pieces || 0), 0);
      const totalDefect = payloads.reduce((acc, p) => acc + (p.defect_pieces || 0), 0);
      enqueueOfflineAction({
        endpoint: `/production-tasks/${taskId}/lines/${lineId}/reports/batch`,
        method: "POST",
        payload: payloads,
        title: `Отчёт №${taskId}: годно ${totalGood} шт, брак ${totalDefect} шт`,
        opKey,
      });
      return [];
    }
    throw err;
  }
};

export interface ProductionTaskLineAssignment {
  id: number;
  line_id: number;
  line_name: string;
  date: string;
  employee_names: string;
  quantity_pieces: number;
  created_by: number;
  created_at: string;
  produced_good_pieces: number;
  defect_pieces: number;
  // Раздел про цифровой аналог "Ежедневки" — рулон, из которого резали
  // по этой записи (день/линия), и его метраж. null, если ещё не
  // отчитались с указанием рулона (участок вне пилота либо отчёта ещё
  // не было).
  material_unit_id: number | null;
  issued_length_m: number | null;
  remaining_length_m: number | null;
}

export interface ProductionTaskLineAssignmentCreate {
  line_id: number;
  date: string;
  employee_names: string;
  quantity_pieces: number;
}

export const listTaskLineAssignments = async (
  taskId: number,
  lineId: number,
): Promise<ProductionTaskLineAssignment[]> =>
  (await apiClient.get<ProductionTaskLineAssignment[]>(`/production-tasks/${taskId}/lines/${lineId}/assignments`)).data;

export const createTaskLineAssignment = async (
  taskId: number,
  lineId: number,
  payload: ProductionTaskLineAssignmentCreate,
): Promise<ProductionTaskLineAssignment> =>
  (
    await apiClient.post<ProductionTaskLineAssignment>(
      `/production-tasks/${taskId}/lines/${lineId}/assignments`,
      payload,
    )
  ).data;

export const deleteProductionTask = async (taskId: number): Promise<DeleteResult> =>
  (await apiClient.delete<DeleteResult>(`/production-tasks/${taskId}`)).data;

/** «Закрыть: всё сделано» — остаток строк засчитывается без рулона, задание в архив. */
export const completeProductionTask = async (taskId: number, closePreviousStages = false): Promise<ProductionTask> =>
  (await apiClient.post<ProductionTask>(`/production-tasks/${taskId}/complete`, null, { params: { close_previous_stages: closePreviousStages } })).data;

/** «Закрыть по позициям» (15.10): сколько сделано всего по каждой строке;
 * недостающее — без рулона и списания, отмеченные строки закрываются. */
export const completeProductionTaskLines = async (
  taskId: number,
  lines: { line_id: number; done_pieces: number; close: boolean }[],
  closePreviousStages = false,
): Promise<ProductionTask> =>
  (await apiClient.post<ProductionTask>(`/production-tasks/${taskId}/complete-lines`, { lines, close_previous_stages: closePreviousStages })).data;

export const archiveProductionTask = async (taskId: number, isActive: boolean): Promise<ProductionTask> =>
  (await apiClient.patch<ProductionTask>(`/production-tasks/${taskId}/archive`, null, { params: { is_active: isActive } })).data;

// Раздел про закрытие строки задания по выдаче — та же механика, что
// archiveProductionTask выше, но для ОДНОЙ строки, не всего задания:
// строка, по которой всё уже физически улажено (выдано/возвращено/
// списано), но отчёты дозаводятся только сейчас, перестаёт висеть в
// "Выдача участку" как требующая внимания.
export const closeTaskLine = async (taskId: number, lineId: number, isClosed: boolean): Promise<ProductionTask> =>
  (
    await apiClient.patch<ProductionTask>(`/production-tasks/${taskId}/lines/${lineId}/close`, null, {
      params: { is_closed: isClosed },
    })
  ).data;

// Раздел про явное завершение работы по строке в ПРОИЗВОДСТВЕ —
// независимая ось от closeTaskLine выше (тот про выдачу/остаток
// рулона): этот флаг про то, что строку больше не предлагают для новых
// отчётов о производстве.
/** Строка «из неликвида» (23.10): подбор и резерв — только рулоны с пометкой неликвид. */
export const setLineIlliquid = async (taskId: number, lineId: number, value: boolean): Promise<ProductionTask> =>
  (await apiClient.patch<ProductionTask>(`/production-tasks/${taskId}/lines/${lineId}/illiquid`, { value })).data;

export const closeProductionLine = async (taskId: number, lineId: number, productionClosed: boolean): Promise<ProductionTask> =>
  (
    await apiClient.patch<ProductionTask>(`/production-tasks/${taskId}/lines/${lineId}/close-production`, null, {
      params: { production_closed: productionClosed },
    })
  ).data;

// Раздел про правку размера/материала прямо в задании (пока размеры ещё
// тестируются и не всегда хватает нужной номенклатуры) — width_mm/length_m
// нельзя очистить, strip_width_mm можно вернуть на null (обратно на
// "авто"); sku_id — сменить материал/цвет/толщину разом на существующую
// позицию номенклатуры. Бэкенд отклонит правку 409, если по строке уже
// была резка/отчёт/распределение.
export interface ProductionTaskLineSpecUpdate {
  width_mm?: number;
  length_m?: number;
  strip_width_mm?: number | null;
  sku_id?: number;
}

export const updateTaskLineSpec = async (
  taskId: number,
  lineId: number,
  payload: ProductionTaskLineSpecUpdate,
): Promise<ProductionTask> =>
  (await apiClient.patch<ProductionTask>(`/production-tasks/${taskId}/lines/${lineId}`, payload)).data;

export const deleteProductModel = async (modelId: number): Promise<void> => {
  await apiClient.delete(`/product-models/${modelId}`);
};

// Раздел про «Заготовки» — сколько плёнки этой позиции и ширины ещё
// нужно по ВСЕМ активным заданиям (не только уже распределённым по
// дням/линиям, как очередь «Выдача участку») в сравнении с тем, сколько
// уже нарезано и лежит на складе никому не назначенным.
export interface BlankDemandLine {
  material: string;
  color: string;
  thickness: number;
  width_mm: number;
  needed_length_m: number;
  on_hand_length_m: number;
  deficit_length_m: number;
}

export const getBlanksDemand = async (): Promise<BlankDemandLine[]> =>
  (await apiClient.get<BlankDemandLine[]>("/blanks-demand")).data;

/** Операция техкарты на участке — этап детали п/ф (этап 3: задание на любой участок). */
export interface AreaOperation {
  part_stage_id: number;
  part_id: number;
  part_name: string;
  stage_name: string;
  is_first: boolean;
}

export const listAreaOperations = async (area: string): Promise<AreaOperation[]> =>
  (await apiClient.get<AreaOperation[]>("/production-operations", { params: { area } })).data;

/** Задание без плёнки: строки — операция техкарты или просто работа (упаковка и т.п.). */
export const createOperationTask = async (payload: {
  name: string;
  area: string;
  production_order_id?: number;
  ship_date?: string | null;
  lines: { part_stage_id: number | null; name: string | null; quantity_pieces: number }[];
}): Promise<ProductionTask> => (await apiClient.post<ProductionTask>("/production-tasks/operations", payload)).data;

// Сменный наряд-задание / Маршрутная карта на станок (Job Card)
export interface JobCardMaterial {
  material: string | null;
  color: string | null;
  thickness: number | null;
  strip_width_mm: number | null;
  planned_meters: number;
  issued_meters: number;
  rolls_assigned: string[];
}

export interface JobCardLine {
  id: number;
  line_id: number | null;
  line_name: string | null;
  part_name: string | null;
  operation_name: string | null;
  route_dependencies?: import("./productionMonitor").RouteDependency[];
  dimensions: string;
  length_mm: number;
  width_mm: number;
  thickness_mm: number | null;
  strip_width_mm: number | null;
  material_label: string | null;
  program: string | null;
  instruction: string | null;
  edge_type?: string | null;
  edge_color?: string | null;
  edge_sides?: number | null;
  quantity_pieces: number;
  produced_good_pieces: number;
  defect_pieces: number;
  remaining_pieces: number;
  production_closed: boolean;
}

export interface JobCardRelatedTask {
  id: number;
  name: string | null;
  area: string;
  area_name: string | null;
  quantity: number | null;
  is_ready: boolean;
}

export interface JobCardData {
  task_id: number;
  task_name: string | null;
  area_code: string;
  area_name: string;
  site?: string | null;
  created_at: string;
  deadline_date: string | null;
  order_id: number | null;
  order_name: string | null;
  order_note: string | null;
  external_order_ref: number | null;
  total_quantity: number;
  total_produced_good: number;
  total_defects: number;
  total_remaining: number;
  completion_percent: number;
  primary_line_name: string | null;
  qr_code_value: string;
  materials: JobCardMaterial[];
  lines: JobCardLine[];
  pf_tasks: JobCardRelatedTask[];
  for_task: JobCardRelatedTask | null;
}

export const getJobCard = async (taskId: number): Promise<JobCardData> =>
  (await apiClient.get<JobCardData>(`/production-tasks/${taskId}/job-card`)).data;

export interface StripPoolAdjustRequest {
  area: string;
  material_id: number;
  color_id: number;
  thickness_id?: number | null;
  target_width_mm: number;
  actual_meters: number;
  note?: string | null;
}

export interface StripPoolAdjustResult {
  ok: boolean;
  area: string;
  target_width_mm: number;
  previous_meters: number;
  actual_meters: number;
  delta_meters: number;
  active_units_count: number;
}

export async function adjustStripPool(payload: StripPoolAdjustRequest): Promise<StripPoolAdjustResult> {
  try {
    const { data } = await apiClient.post<StripPoolAdjustResult>("/production-tasks/strip-pool/adjust", payload);
    return data;
  } catch (err: any) {
    if (isNetworkError(err)) {
      enqueueOfflineAction({
        endpoint: "/production-tasks/strip-pool/adjust",
        method: "POST",
        payload,
        title: `Сверка пула ${payload.area}: ${payload.actual_meters} м (штрипс ${payload.target_width_mm} мм)`,
      });
      return {
        ok: true,
        area: payload.area,
        target_width_mm: payload.target_width_mm,
        previous_meters: payload.actual_meters,
        actual_meters: payload.actual_meters,
        delta_meters: 0,
        active_units_count: 1,
      };
    }
    throw err;
  }
}

