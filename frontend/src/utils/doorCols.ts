import type { ItemChar } from "../components/ItemChars";

const THICK_RE = /(\d+(?:[.,]\d+)?)\s*мм/i;
const SIDES_RE = /^(?:с\s+)?([24])\s*(?:[-–]?\s*[хx](?!\d)(?:\s+сторон[а-яё]*)?|сторон[а-яё]*)/i;

export interface DoorEdgeInfo {
  edge_type: string | null;
  edge_color: string | null;
  edge_sides: number | null;
  edge_label: string | null;
}

export interface DoorColsInfo extends DoorEdgeInfo {
  series: string | null;
  size: string | null;
  color: string | null;
  dimensions_str: string;
  width: number | null;
  height: number | null;
  thickness: number | null;
  filler?: string | null;
}

const EDGE_KIND = /(?<![а-яёa-z])(?:abs|абс|пэт|pet|алюмин[а-яё]*|alum[a-z]*)(?![а-яёa-z])/i;

function edgeFields(text: string) {
  return {
    kind: text.match(EDGE_KIND)?.[0].toLowerCase() ?? "",
    thickness: text.match(THICK_RE)?.[1].replace(".", ",") ?? "",
    color: text.replace(EDGE_KIND, " ").replace(THICK_RE, " ").replace(/\s+/g, " ").replace(/^[ ,.:—-]+|[ ,.:—-]+$/g, ""),
  };
}

export function parseEdgeInfo(chars?: ItemChar[] | null, text?: string | null): DoorEdgeInfo {
  const by = Object.fromEntries((chars ?? []).map(c => [c.code, c.value]));
  let source = {kind:"", thickness:"", color:""};
  let sides: number | null = null;
  for (const raw of (text ?? "").split(/(?<![а-яё])кромк[а-яё]*\s+/i).slice(1)) {
    let clause = raw.split(/[();]|,(?!\d)|\s+[—–-]\s+/)[0].replace(/^[ :]+|[ :]+$/g, "");
    const side = clause.match(SIDES_RE);
    if (side) {
      sides = Number(side[1]);
      clause = clause.slice(side[0].length).replace(/^[ ,:]+/, "");
    }
    if (!clause || (/^\d/.test(clause) && clause.match(THICK_RE)?.index !== 0)) continue;
    const fields = edgeFields(clause);
    source = {kind: fields.kind || source.kind, thickness: fields.thickness || source.thickness, color: fields.color || source.color};
  }
  const saved = edgeFields(by["кромка"] ?? "");
  const value = edgeFields(by["цвет_кромки"] ?? "");
  const kind = source.kind || value.kind || saved.kind;
  const color = source.color || value.color;
  const thickness = source.thickness || (!source.kind || source.kind === (value.kind || saved.kind) ? value.thickness || saved.thickness : "");
  let edgeType = "";
  if (/^(алюм|alum)/.test(kind)) edgeType = "алюминий";
  else if (kind === "пэт" || kind === "pet") edgeType = "ПЭТ " + (thickness || "1") + " мм";
  else if (kind || color || thickness || sides || by["кромка"]) edgeType = "ABS " + (thickness || "2") + " мм";
  const labelParts = [edgeType, color, sides ? sides + "х" : null].filter(Boolean);
  return {edge_type: edgeType || null, edge_color: color || null, edge_sides: sides, edge_label: labelParts.join(" · ") || null};
}

export function extractDoorCols(
  chars?: ItemChar[] | null,
  partName?: string | null,
  lengthM?: number | null,
  widthMm?: number | null,
  thicknessMm?: number | null,
): DoorColsInfo {
  const by: Record<string, string> = {};
  for (const c of chars ?? []) {
    by[c.code] = c.value;
  }

  const rawText = partName || "";
  const edge = parseEdgeInfo(chars, rawText);
  const isDoor = /дверь|полотно|\b[А-ЯA-Z]-\d+\b/i.test(rawText);

  let w: number | null = null;
  let h: number | null = null;
  let th: number | null = thicknessMm != null && thicknessMm > 0 ? Math.round(thicknessMm * 10) / 10 : null;

  // 1. Из явных параметров строки
  if (widthMm != null && widthMm > 0) w = Math.round(widthMm);
  if (lengthM != null && lengthM > 0) h = Math.round(lengthM * 1000);

  // 2. Из характеристик (chars)
  if (w == null && by["ширина"]) {
    const num = parseInt(by["ширина"].replace(/\D+/g, ""), 10);
    if (!isNaN(num) && num > 0) w = num;
  }
  if (h == null && by["высота"]) {
    const num = parseInt(by["высота"].replace(/\D+/g, ""), 10);
    if (!isNaN(num) && num > 0) h = num;
  }
  // Для дверных полотен толщину каркаса (22.5 мм и т.п.) не подмешиваем
  if (th == null && by["толщина"] && !isDoor) {
    const num = parseFloat(by["толщина"].replace(/[^\d.,]+/g, "").replace(",", "."));
    if (!isNaN(num) && num > 0) th = Math.round(num * 10) / 10;
  }

  // 3. Из названия строки (partName)
  // 3D: например "22.5х810х2010" или "25.5х50х2010"
  const m3d = rawText.match(/(\d+(?:[.,]\d+)?)\s*[хxXХ*×]\s*(\d+(?:[.,]\d+)?)\s*[хxXХ*×]\s*(\d+(?:[.,]\d+)?)/);
  if (m3d) {
    const d1 = parseFloat(m3d[1].replace(",", "."));
    const d2 = parseFloat(m3d[2].replace(",", "."));
    const d3 = parseFloat(m3d[3].replace(",", "."));
    const sorted = [d1, d2, d3].sort((a, b) => a - b);
    // Для не-дверей (каркасы, щиты, детали) явный 3D размер в названии авторитетен (не позволяет чужой панели подставить 6 мм)
    if (!isDoor) th = Math.round(sorted[0] * 10) / 10;
    if (w == null) w = Math.round(sorted[1]);
    if (h == null) h = Math.round(sorted[2]);
  } else {
    // 2D: например "600х2000" или "300х1850"
    const m2d = rawText.match(/(\d{3,4})\s*[хxXХ*×]\s*(\d{3,4})/);
    if (m2d) {
      const d1 = parseInt(m2d[1], 10);
      const d2 = parseInt(m2d[2], 10);
      if (w == null) w = Math.min(d1, d2);
      if (h == null) h = Math.max(d1, d2);
    }
  }

  let dimsStr = "";
  if (h != null && w != null) {
    dimsStr = th != null ? `${h} × ${w} × ${th} мм` : `${h} × ${w} мм`;
  } else if (m3d) {
    dimsStr = m3d[0].replace(/\s+/g, "");
  }

  const series = by["серия"] || (rawText.match(/([А-ЯA-Z]-\d+)/)?.[1] ?? null);
  const color = by["цвет"] || null;

  let filler: string | null = null;
  const fillerVal = by["наполнение"] || by["заполнитель"] || "";
  if (/пенопласт\s*21[.,]5/i.test(rawText) || /пенопласт\s*21[.,]5/i.test(fillerVal)) {
    filler = "Пенопласт 21.5 мм";
  } else if (/пенопласт\s*24[.,]5/i.test(rawText) || /пенопласт\s*24[.,]5/i.test(fillerVal)) {
    filler = "Пенопласт 24.5 мм";
  } else if (/пенопласт/i.test(rawText) || /пенопласт/i.test(fillerVal)) {
    filler = "Пенопласт";
  } else if (/\bсот\w*/i.test(rawText) || /\bсот\w*/i.test(fillerVal)) {
    filler = "Соты";
  }

  return {
    ...edge,
    series: series || null,
    size: dimsStr || null,
    color,
    dimensions_str: dimsStr,
    width: w,
    height: h,
    thickness: th,
    filler: filler || null,
  };
}
