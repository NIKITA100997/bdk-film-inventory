import type { FilmStageMode, FilmStockSource } from "./areas";
import { apiClient } from "./client";

export interface ItemKind {
  id: number;
  code: string;
  name: string;
  unit: string;
  lot_tracking: boolean;
}

export interface Item {
  id: number;
  kind_code: string;
  kind_name: string;
  unit: string;
  name: string;
  code_1c: string | null;
  is_active: boolean;
  source_type: "sku" | "part" | "model" | null;
  source_id: number | null;
  group_id: number | null;
  base_item_id?: number | null;
  /** Синонимы (14.10) — поиск находит и по ним. */
  aliases?: string[];
  /** Модель (серия) — варианты ссылаются на неё через model_id. */
  is_model: boolean;
  model_id: number | null;
  type_id?: number | null;
  material: string | null;
  color: string | null;
  thickness: number | null;
  /** Если декор ПЭТ: "3d"; пусто — 2Д (основа). Только п/ф. */
  pet_type?: string | null;
  /** Признаки (utils/itemAttrs.ts) — действующие: своё или как у типа / по правилу. */
  direction?: string | null;
  stage?: string | null;
  make_mode?: string | null;
  /** Какие признаки заданы у самой позиции. */
  own_attrs?: string[];
}

export interface UnlinkedLineGroup {
  part_name: string;
  bom_lines: number;
  task_lines: number;
  active_task_lines: number;
  suggestions: { part_id: number; part_name: string; score: number }[];
}

export const listItemKinds = async (): Promise<ItemKind[]> => (await apiClient.get<ItemKind[]>("/item-kinds")).data;

export const listItems = async (params: { kind?: string; q?: string; include_inactive?: boolean }, signal?: AbortSignal): Promise<Item[]> =>
  (await apiClient.get<Item[]>("/items", { params, signal })).data;

/** Группа номенклатуры — папка, как в 1С (вложенная, внутри вида). */
export interface ItemGroup {
  id: number;
  kind_code: string;
  parent_id: number | null;
  name: string;
  sort_order: number;
  items: number;
}

export const listItemGroups = async (): Promise<ItemGroup[]> => (await apiClient.get<ItemGroup[]>("/item-groups")).data;
export const createItemGroup = async (payload: { kind_code: string; parent_id: number | null; name: string }): Promise<ItemGroup> =>
  (await apiClient.post<ItemGroup>("/item-groups", payload)).data;
export const updateItemGroup = async (id: number, payload: { parent_id: number | null; name: string; sort_order: number }): Promise<ItemGroup> =>
  (await apiClient.put<ItemGroup>(`/item-groups/${id}`, payload)).data;
export const deleteItemGroup = async (id: number): Promise<void> => {
  await apiClient.delete(`/item-groups/${id}`);
};
export const setItemsGroup = async (payload: { item_ids: number[]; group_id: number | null }): Promise<{ moved: number }> =>
  (await apiClient.post<{ moved: number }>("/items/set-group", payload)).data;
/** Массово: направление / стадия / режим. undefined — не менять, "auto" — как у типа. */
export const setItemsAttrs = async (payload: {
  item_ids: number[];
  direction?: string;
  stage?: string;
  make_mode?: string;
}): Promise<{ updated: number }> => (await apiClient.post<{ updated: number }>("/items/set-attrs", payload)).data;
/** Массово: какой ПЭТ идёт на детали, если декор ПЭТ. */
export const setItemsPet = async (payload: { item_ids: number[]; pet_type: "2d" | "3d" }): Promise<{ updated: number }> =>
  (await apiClient.post<{ updated: number }>("/items/set-pet", payload)).data;

/** Путь группы «МК / Стоевые» и все её потомки (для отбора с подгруппами). */
export function groupPath(groups: ItemGroup[], id: number | null): string {
  const byId = new Map(groups.map((g) => [g.id, g]));
  const parts: string[] = [];
  for (let g = id != null ? byId.get(id) : undefined; g; g = g.parent_id != null ? byId.get(g.parent_id) : undefined) parts.unshift(g.name);
  return parts.join(" / ");
}

export function groupWithDescendants(groups: ItemGroup[], id: number): Set<number> {
  const out = new Set([id]);
  let grew = true;
  while (grew) {
    grew = false;
    for (const g of groups) {
      if (g.parent_id != null && out.has(g.parent_id) && !out.has(g.id)) {
        out.add(g.id);
        grew = true;
      }
    }
  }
  return out;
}

/** Дерево групп вида для TreeSelect. */
export function groupTree(groups: ItemGroup[], kind: string, parent: number | null = null): { value: number; title: string; children: ReturnType<typeof groupTree> }[] {
  return groups
    .filter((g) => g.kind_code === kind && g.parent_id === parent)
    .map((g) => ({ value: g.id, title: g.name, children: groupTree(groups, kind, g.id) }));
}

export const listUnlinkedLines = async (): Promise<UnlinkedLineGroup[]> =>
  (await apiClient.get<UnlinkedLineGroup[]>("/items/unlinked-lines")).data;

export const linkLines = async (payload: { part_name: string; part_id: number }): Promise<{ bom_lines: number; task_lines: number }> =>
  (await apiClient.post<{ bom_lines: number; task_lines: number }>("/items/link-lines", payload)).data;

export interface ManualLinkGroup {
  part_name: string;
  part_id: number;
  linked_part_name: string;
  bom_lines: number;
  task_lines: number;
}

export const listManualLinks = async (): Promise<ManualLinkGroup[]> =>
  (await apiClient.get<ManualLinkGroup[]>("/items/manual-links")).data;

export interface SizeCandidate {
  part_name: string;
  width_mm: number;
  length_m: number;
  strip_width_mm: number | null;
  area: string | null;
  proposed_name: string;
  existing_part_id: number | null;
  bom_lines: number;
  task_lines: number;
  active_task_lines: number;
}

export const listSizeCandidates = async (): Promise<SizeCandidate[]> =>
  (await apiClient.get<SizeCandidate[]>("/items/size-candidates")).data;

export const createSizeParts = async (payload: {
  keys: [string, number, number][];
  route_part_id: number | null;
}): Promise<{ created: number; linked_existing: number; bom_lines: number; task_lines: number }> =>
  (await apiClient.post("/items/size-parts", payload)).data;

export const unlinkLines = async (payload: { part_name: string; part_id: number }): Promise<{ bom_lines: number; task_lines: number }> =>
  (await apiClient.post<{ bom_lines: number; task_lines: number }>("/items/unlink-lines", payload)).data;

export interface TechCard {
  /** Фото позиции (14.10); у плёнки — своё, в её карточке. */
  photo_path?: string | null;
  /** Признаки: действующие; own_attrs — заданные у самой позиции (остальные — от типа). */
  direction?: string | null;
  stage?: string | null;
  make_mode?: string | null;
  own_attrs?: string[];
  item_id: number;
  name: string;
  kind_code: string;
  kind_name: string;
  source_type: "sku" | "part" | "model" | null;
  source_id: number | null;
  operations: {
    id: number | null;
    sequence_order: number;
    code: string | null;
    name: string;
    area: string | null;
    area_name: string | null;
    role?: "film" | "program" | null;
    piece_rate?: number | null;
    film_report_mode?: FilmStageMode | null;
    film_stock_source?: FilmStockSource | null;
  }[];
  inputs: {
    name: string;
    part_id: number | null;
    qty_per_unit: number | null;
    unit: string;
    note: string | null;
    // Строка общего состава: компонент, откуда строка (bom / manual / rule) и операция расхода.
    component_item_id: number | null;
    source: "bom" | "manual" | "rule" | null;
    stage_id: number | null;
    operation_name: string | null;
    // «Или»: строки с одним номером — варианты друг друга; только из брака (переработка).
    alt_group: number | null;
    from_defect: boolean;
  }[];
  used_in: { name: string; source_type: "model" | "part" | "item"; source_id: number; qty_per_unit: number | null; item_id: number | null }[];
  // Плёнка: группа для складской части карточки.
  material: string | null;
  color: string | null;
  thickness: number | null;
  is_active: boolean;
  type_name: string | null;
  type_id: number | null;
  is_model: boolean;
  model_id: number | null;
  model_name: string | null;
}

export const getTechCard = async (itemId: number): Promise<TechCard> =>
  (await apiClient.get<TechCard>(`/items/${itemId}/techcard`)).data;

/** Маршрут любой позиции (единая модель, пункт 3) — правка на месте. */
export const setItemRoute = async (
  itemId: number,
  steps: { code: string; name: string; area: string | null; role?: "film" | "program" | null; piece_rate?: number | null; film_report_mode?: FilmStageMode | null; film_stock_source?: FilmStockSource | null }[],
): Promise<TechCard["operations"]> => (await apiClient.put<TechCard["operations"]>(`/items/${itemId}/route`, steps)).data;

/** Ручной состав позиции (source=manual) целиком. */
export const setItemComponents = async (
  itemId: number,
  rows: { component_item_id: number; qty_per_unit: number; stage_id: number | null; alt_group?: number | null; from_defect?: boolean }[],
): Promise<TechCard> => (await apiClient.put<TechCard>(`/items/${itemId}/components`, rows)).data;

/** Позиция номенклатуры за деталью / плёнкой / моделью — для перехода в карточку позиции. */
/** Права, с которыми открываются номенклатура и карточка позиции (просмотр). */
export const ITEM_VIEW_PERMISSIONS = [
  "materials.manage",
  "production_tasks.manage",
  "production_tasks.view",
  "part_units.manage",
  "part_units.view",
  "units.receive",
  "units.issue",
  "units.return",
];

export const lookupItem = async (params: {
  part_id?: number;
  sku_id?: number;
  model_id?: number;
  material?: string;
  color?: string;
  thickness?: number;
}): Promise<number> =>
  (await apiClient.get<{ item_id: number }>("/items/lookup", { params })).data.item_id;

/** Деталь в плёнке: у детали — её позиции «деталь · декор», у позиции в плёнке — деталь без плёнки. */
export interface LaminatedRef {
  item_id: number;
  name: string;
  stock: number;
}
export interface ItemLaminated {
  base: LaminatedRef | null;
  variants: LaminatedRef[];
  can_laminate: boolean;
}
export const getItemLaminated = async (itemId: number): Promise<ItemLaminated> =>
  (await apiClient.get<ItemLaminated>(`/items/${itemId}/laminated`)).data;
export const createItemLaminated = async (itemId: number, payload: { material_id?: number; color_id: number }): Promise<LaminatedRef> =>
  (await apiClient.post<LaminatedRef>(`/items/${itemId}/laminated`, payload)).data;


/** Нормативы запаса позиции (08.10) — одинаково для любого вида, в единице
 * позиции (плёнка — м²). */
export interface Normatives {
  min_stock: number | null;
  min_batch: number | null;
  batch_multiple: number | null;
  unit?: string;
}

export const getNormatives = async (itemId: number): Promise<Normatives> =>
  (await apiClient.get<Normatives>(`/items/${itemId}/normatives`)).data;

export const setNormatives = async (itemId: number, v: Normatives): Promise<Normatives> =>
  (await apiClient.put<Normatives>(`/items/${itemId}/normatives`, v)).data;

/** Синонимы позиции (14.10): другие названия из нарядов, графиков, 1С. film — сопоставление цвета плёнки (правится в «Справочниках»). */
export interface ItemAlias {
  id: number | null;
  text: string;
  source: string | null;
  created_at: string | null;
  film: boolean;
}
export const listItemAliases = async (itemId: number): Promise<ItemAlias[]> => (await apiClient.get<ItemAlias[]>(`/items/${itemId}/aliases`)).data;
export const addItemAlias = async (itemId: number, text: string): Promise<ItemAlias[]> =>
  (await apiClient.post<ItemAlias[]>(`/items/${itemId}/aliases`, { text })).data;
export const deleteItemAlias = async (itemId: number, aliasId: number): Promise<ItemAlias[]> =>
  (await apiClient.delete<ItemAlias[]>(`/items/${itemId}/aliases/${aliasId}`)).data;

/** Слияние дублей (14.10): apply=false — пробный прогон (что и сколько переедет). */
export interface MergeResult {
  src: string;
  dst: string;
  moved: Record<string, number>;
  notes: string[];
  applied: boolean;
}
export const mergeItem = async (itemId: number, intoItemId: number, apply: boolean): Promise<MergeResult> =>
  (await apiClient.post<MergeResult>(`/items/${itemId}/merge`, { into_item_id: intoItemId, apply })).data;

/** Аналоги любой позиции (14.10; у плёнки — свои в её карточке) с остатком аналога. */
export interface ItemAnalog {
  link_id: number;
  item_id: number;
  name: string;
  kind_name: string;
  note: string | null;
  stock: number | null;
  unit: string;
}
export const listItemAnalogs = async (itemId: number): Promise<ItemAnalog[]> => (await apiClient.get<ItemAnalog[]>(`/items/${itemId}/analogs`)).data;
export const addItemAnalog = async (itemId: number, analogItemId: number, note: string | null): Promise<ItemAnalog[]> =>
  (await apiClient.post<ItemAnalog[]>(`/items/${itemId}/analogs`, { analog_item_id: analogItemId, note })).data;
export const deleteItemAnalog = async (itemId: number, linkId: number): Promise<ItemAnalog[]> =>
  (await apiClient.delete<ItemAnalog[]>(`/items/${itemId}/analogs/${linkId}`)).data;
export const uploadItemPhoto = async (itemId: number, file: File): Promise<{ photo_path: string | null }> => {
  const fd = new FormData();
  fd.append("file", file);
  return (await apiClient.post<{ photo_path: string | null }>(`/items/${itemId}/photo`, fd)).data;
};
export const deleteItemPhoto = async (itemId: number): Promise<{ photo_path: string | null }> =>
  (await apiClient.delete<{ photo_path: string | null }>(`/items/${itemId}/photo`)).data;
