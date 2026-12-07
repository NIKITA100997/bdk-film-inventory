import { useMemo, useState, type CSSProperties, type ReactNode } from "react";
import dayjs from "dayjs";
import {
  Button,
  Checkbox,
  DatePicker,
  Form,
  Grid,
  Input,
  InputNumber,
  Modal,
  Segmented,
  Select,
  Space,
  Tag,
  Typography,
} from "antd";
import { useQuery } from "@tanstack/react-query";
import {
  type LineOverride,
  type ReleaseLayoutRow,
  type ReleaseLayoutSheet,
} from "../../../api/productionOrders";
import { listAreas } from "../../../api/areas";
import { listMaterialSkus } from "../../../api/dictionaries";
import ResponsiveTable from "../../../components/ResponsiveTable";
import GroupedTable, { type GroupDim } from "../../../components/GroupedTable";

export const d = (s: string | null) => (s ? dayjs(s).format("DD.MM") : "—");
export const period = (a: string | null, b: string | null) => (a && b && a !== b ? `${d(a)}–${d(b)}` : d(a));

export type Overrides = Record<string, LineOverride>;

export interface Agg extends ReleaseLayoutRow {
  rowKey: string;
  keys: string[];
  lines: number;
}

/** Правка строки (или группы строк в «Сводно»): что поменять против расчёта. */
export function EditLineModal({
  row,
  sheet,
  overrides,
  onSave,
  onClose,
}: {
  row: Agg;
  sheet: ReleaseLayoutSheet;
  overrides: Overrides;
  onSave: (keys: string[], ov: Omit<LineOverride, "key"> | null) => void;
  onClose: () => void;
}) {
  const [form] = Form.useForm();
  const areasQuery = useQuery({ queryKey: ["areas"], queryFn: listAreas });
  const skusQuery = useQuery({ queryKey: ["material-skus", "active"], queryFn: () => listMaterialSkus(false), enabled: !!row.film });
  const current = overrides[row.keys[0]] ?? {};
  const single = row.keys.length === 1;
  return (
    <Modal
      open
      title={single ? `Правка строки: ${row.name}` : `Правка ${row.keys.length} строк: ${row.name}`}
      okText="Применить"
      cancelText="Отмена"
      onCancel={onClose}
      onOk={() =>
        form.validateFields().then((v) => {
          const ov: Omit<LineOverride, "key"> = {
            quantity: single ? v.quantity ?? null : null,
            program: v.program ?? null,
            instruction: v.instruction ?? null,
            material_sku_id: v.material_sku_id ?? null,
            strip_width_mm: v.strip_width_mm ?? null,
            area: v.area && v.area !== sheet.area ? v.area : null,
            skip: !!v.skip,
          };
          onSave(row.keys, ov);
        })
      }
      footer={(_, { OkBtn, CancelBtn }) => (
        <Space>
          {row.keys.some((k) => overrides[k]) && (
            <Button danger onClick={() => onSave(row.keys, null)}>
              Сбросить правку
            </Button>
          )}
          <CancelBtn />
          <OkBtn />
        </Space>
      )}
    >
      <Form
        form={form}
        layout="vertical"
        initialValues={{
          quantity: current.quantity ?? row.qty,
          program: current.program ?? row.program ?? undefined,
          instruction: current.instruction ?? row.instruction ?? undefined,
          material_sku_id: current.material_sku_id ?? row.film?.sku_id ?? undefined,
          strip_width_mm: current.strip_width_mm ?? row.film?.strip_width_mm ?? undefined,
          area: current.area ?? sheet.area,
          skip: !!current.skip,
        }}
      >
        {single && (
          <Form.Item name="quantity" label="Количество, шт">
            <InputNumber min={1} style={{ width: 160 }} />
          </Form.Item>
        )}
        <Form.Item name="program" label="Программа станка" extra="Для фрезеровки; нестандартный размер — программа от конструктора">
          <Input placeholder="например, В13.2_(М5х3)" />
        </Form.Item>
        <Form.Item name="instruction" label="Указание мастеру" extra="Видно в задании и в отчёте мастера">
          <Input maxLength={255} placeholder="например, +2 на брак, кромка по образцу" />
        </Form.Item>
        {row.film && (
          <Form.Item name="material_sku_id" label="Плёнка">
            <Select
              showSearch
              optionFilterProp="label"
              loading={skusQuery.isLoading}
              options={(skusQuery.data ?? [])
                .filter((s) => s.thickness.value_mm > 0)
                .map((s) => ({ value: s.id, label: `${s.material.name} ${s.color.name} ${s.thickness.value_mm} мм · ${s.manufacturer.name}` }))}
            />
          </Form.Item>
        )}
        {row.film && row.film.strip_width_mm != null && (
          <Form.Item name="strip_width_mm" label="Ширина штрипса, мм">
            <InputNumber min={1} style={{ width: 160 }} />
          </Form.Item>
        )}
        <Form.Item name="area" label="Участок">
          <Select
            showSearch
            optionFilterProp="label"
            options={(areasQuery.data ?? []).filter((a) => a.is_active).map((a) => ({ value: a.code, label: a.name }))}
          />
        </Form.Item>
        <Form.Item name="skip" valuePropName="checked" style={{ marginBottom: 0 }}>
          <Checkbox>Не делать этот этап (строка не попадёт в задание)</Checkbox>
        </Form.Item>
      </Form>
    </Modal>
  );
}

/** Лист участка: «Сводно» — одинаковые позиции сложены (как листы Excel по
 * размерам), «По строкам заказа» — каждая строка со счётом и дверью. У
 * строки «✎» — ручная правка; в «Сводно» она применяется ко всей группе. */
export function SheetTable({
  sheet,
  overrides,
  onEdit,
  onSkip,
  date,
  onDate,
  orderTitle,
  orderNote,
}: {
  sheet: ReleaseLayoutSheet;
  /** шапка печати и Excel (13.10): общий заказ и его комментарий */
  orderTitle?: string;
  orderNote?: string | null;
  overrides: Overrides;
  onEdit?: (row: Agg) => void;
  /** шлифовка «Да/Нет» (07.10): skip=true — этап не делать */
  onSkip?: (keys: string[], skip: boolean) => void;
  // ручной срок участка: всё по нему — на этот день (следующие — за ним)
  date: string | undefined;
  onDate?: (d: string | null) => void;
}) {
  const [mode, setMode] = useState<"sum" | "rows">("sum");
  // вкладки листа (13.10): задание и что на нём расходуется (детали каркаса, пенопласт…)
  const [view, setView] = useState<"task" | "components">("task");
  const hasFilm = sheet.rows.some((r) => r.film);
  // двери — столбцы как в Excel: № счёта | Серия | Размер | Цвет | Наименование
  const doors = sheet.rows.some((r) => r.series || r.size);
  // кромка — на фрезеровке периметра и на самой кромке (20.10: тип, цвет, сторон)
  const hasEdge = doors && /периметр|кромк/i.test(sheet.name);
  const hasProg = sheet.rows.some((r) => r.program || r.instruction);
  const title = (op: string) => `${orderTitle ? `${orderTitle} — ` : ""}${sheet.name}${op ? ` — ${op}` : ""}`;
  const data: Agg[] = useMemo(() => {
    if (mode === "rows") return sheet.rows.map((r, i) => ({ ...r, rowKey: `${r.key}#${i}`, keys: [r.key], lines: 1 }));
    const m = new Map<string, Agg>();
    for (const r of sheet.rows) {
      const k = `${r.operation ?? ""}|${r.series ? r.invoice_no ?? "" : ""}|${r.name}|${r.film?.label ?? ""}|${r.film?.strip_width_mm ?? ""}|${r.program ?? ""}|${r.instruction ?? ""}|${r.skipped ? 1 : 0}`;
      const a = m.get(k);
      if (a) {
        a.qty += r.qty;
        a.lines += 1;
        if (!a.keys.includes(r.key)) a.keys.push(r.key);
        a.manual = a.manual || r.manual;
        if (a.film && r.film) a.film = { ...a.film, need_m: Math.round((a.film.need_m + r.film.need_m) * 10) / 10 };
        if (r.date_from && (!a.date_from || r.date_from < a.date_from)) a.date_from = r.date_from;
        if (r.date_to && (!a.date_to || r.date_to > a.date_to)) a.date_to = r.date_to;
      } else m.set(k, { ...r, film: r.film ? { ...r.film } : null, rowKey: k, keys: [r.key], lines: 1 });
    }
    return [...m.values()].sort((a, b) => (a.display_name ?? a.name).localeCompare(b.display_name ?? b.name, "ru"));
  }, [sheet, mode]);
  // Несколько операций на одном участке — один лист, разбитый по операциям
  // (порядок — как в маршруте), с подытогом у каждой.
  const groups = useMemo(() => {
    const order: string[] = [];
    for (const r of sheet.rows) if (!order.includes(r.operation ?? "")) order.push(r.operation ?? "");
    return order.map((op) => {
      const rows = data.filter((r) => (r.operation ?? "") === op);
      return { op, rows, total: Math.round(rows.filter((r) => !r.skipped).reduce((t, r) => t + r.qty, 0) * 100) / 100 };
    });
  }, [sheet, data]);

  const dims: GroupDim<Agg>[] = doors
    ? [
        { key: "inv", label: "Счёт", value: (r) => r.invoice_no ?? "" },
        { key: "series", label: "Серия", value: (r) => r.series ?? "" },
        { key: "size", label: "Размер", value: (r) => r.size ?? "" },
        { key: "color", label: "Цвет", value: (r) => r.color ?? "" },
        ...(hasEdge ? [{ key: "edge", label: "Кромка", value: (r: Agg) => [r.edge_type, r.edge_color].filter(Boolean).join(", ") }] : []),
        ...(hasFilm ? [{ key: "film", label: "Плёнка", value: (r: Agg) => r.film?.label ?? "" }] : []),
        ...(hasProg ? [{ key: "prog", label: "Программа", value: (r: Agg) => r.program ?? "" }] : []),
      ]
    : [
        { key: "name", label: "Деталь", value: (r) => r.name },
        ...(hasFilm ? [{ key: "film", label: "Плёнка", value: (r: Agg) => r.film?.label ?? "" }] : []),
        ...(hasProg ? [{ key: "prog", label: "Программа", value: (r: Agg) => r.program ?? "" }] : []),
        ...(mode === "rows" ? [{ key: "door", label: "Для двери", value: (r: Agg) => r.door ?? "" }] : []),
      ];

  const comps = sheet.components ?? [];
  return (
    <Space orientation="vertical" size="small" style={{ width: "100%" }}>
      {comps.length > 0 && (
        <Segmented
          value={view}
          onChange={(v) => setView(v as "task" | "components")}
          options={[
            { value: "task", label: "Задание" },
            { value: "components", label: `Комплектующие и материалы (${comps.length})` },
          ]}
        />
      )}
      {view === "components" && comps.length > 0 ? (
        <ResponsiveTable
          exportTitle={title("комплектующие и материалы")}
          exportNote={orderNote ? `Комментарий: ${orderNote}` : undefined}
          cardBreakpoint="lg"
          size="small"
          rowKey="name"
          pagination={false}
          dataSource={comps}
          columns={[
            { title: "Группа", dataIndex: "group", width: 140 },
            { title: "Номенклатура", dataIndex: "name" },
            { title: "Кол-во", align: "right", render: (_, c) => `${Math.round(c.qty * 100) / 100} ${c.unit ?? "шт"}` },
            ...(comps.some((c) => c.comment) ? [{ title: "Как резать", render: (_: unknown, c: (typeof comps)[number]) => c.comment ?? "" }] : []),
          ]}
        />
      ) : (
      <>
      <Space wrap>
        <Segmented
          size="small"
          value={mode}
          onChange={(v) => setMode(v as "sum" | "rows")}
          options={[
            { value: "sum", label: "Сводно" },
            { value: "rows", label: "По строкам заказа" },
          ]}
        />
        <Typography.Text type="secondary">
          Всего {sheet.total} шт · срок {period(sheet.date_from, sheet.date_to)}
          {sheet.cut_on_site && " · плёнку режут на участке — выдаётся рулон целиком"}
        </Typography.Text>
        {onDate && (
          <Space size={4}>
            <Typography.Text>Поставить участок на дату:</Typography.Text>
            <DatePicker
              size="small"
              format="DD.MM.YYYY"
              value={date ? dayjs(date) : null}
              onChange={(v) => onDate(v ? v.format("YYYY-MM-DD") : null)}
            />
            {date && <Tag color="orange">срок вручную</Tag>}
          </Space>
        )}
      </Space>
      {groups.map((g) => {
        const sanding = !!onSkip && /шлифов/i.test(g.op);
        const allKeys = g.rows.flatMap((r) => r.keys);
        return (
        <div key={g.op || "-"} style={{ display: "grid", gap: 6 }}>
          {(groups.length > 1 || sanding) && (
            <Space wrap>
              <Typography.Text strong>
                Операция «{g.op || "—"}» · {g.total} шт
              </Typography.Text>
              {sanding && (
                <>
                  <Button size="small" onClick={() => onSkip!(allKeys, false)}>
                    Шлифуем все
                  </Button>
                  <Button size="small" onClick={() => onSkip!(allKeys, true)}>
                    Не шлифуем ничего
                  </Button>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    МДФ Kastamonu (под ПЭТ) не шлифуется — его здесь нет
                  </Typography.Text>
                </>
              )}
            </Space>
          )}
          <GroupedTable<Agg>
            // ширины столбцов заданы явно, таблица пересоздаётся при смене
            // режима — иначе при max-content первый столбец «запоминал»
            // ширину широкого режима и рос при каждом переключении (05.10)
            key={mode}
            // группировки (20.10): свои у каждого участка, запоминаются
            storageKey={`sheet.${sheet.area}`}
            dims={dims}
            defaultDims={[]}
            labelColumn="name"
            tableLayout="fixed"
            exportTitle={title(g.op)}
            exportNote={orderNote ? `Комментарий: ${orderNote}` : undefined}
            cardBreakpoint="lg"
            size="small"
            rowKey={(r) => r.rowKey}
            pagination={false}
            scroll={{ x: (doors ? 110 + 80 + 90 + 150 + 300 : 360) + 80 + (mode === "rows" && !doors ? 240 : 70) + (hasEdge ? 314 : 0) + (hasProg ? 200 : 0) + (hasFilm ? 230 : 0) + 100 + (onEdit ? 56 : 0), y: 420 }}
            dataSource={g.rows}
            rowClassName={(r) => (r.skipped ? "row-skipped" : "")}
            columns={[
              ...(sanding
                ? [
                    {
                      key: "sand",
                      title: "Шлифовка",
                      width: 90,
                      align: "center" as const,
                      groupRender: (rows: Agg[]) => {
                        const on = rows.filter((r) => !r.skipped).length;
                        return (
                          <Checkbox
                            checked={on === rows.length}
                            indeterminate={on > 0 && on < rows.length}
                            onChange={(e) => onSkip!(rows.flatMap((r) => r.keys), !e.target.checked)}
                          />
                        );
                      },
                      render: (_: unknown, r: Agg) => (
                        <Checkbox checked={!r.skipped} onChange={(e) => onSkip!(r.keys, !e.target.checked)}>
                          {r.skipped ? "нет" : "да"}
                        </Checkbox>
                      ),
                    },
                  ]
                : []),
              ...(doors
                ? [
                    { key: "inv", title: "№ счёта", width: 110, sortValue: (r: Agg) => r.invoice_no ?? "", render: (_: unknown, r: Agg) => r.invoice_no ?? "" },
                    { key: "series", title: "Серия", width: 80, sortValue: (r: Agg) => r.series ?? "", render: (_: unknown, r: Agg) => r.series ?? "" },
                    { key: "size", title: "Размер", width: 90, sortValue: (r: Agg) => r.size ?? "", render: (_: unknown, r: Agg) => r.size ?? "" },
                    { key: "color", title: "Цвет", width: 150, sortValue: (r: Agg) => r.color ?? "", render: (_: unknown, r: Agg) => r.color ?? "" },
                  ]
                : []),
              {
                key: "name",
                title: "Наименование",
                width: doors ? 300 : 360,
                sortValue: (r: Agg) => (r.series ? r.source || r.name : r.display_name ?? r.name),
                // п/ф — название (размер в нём уже есть) и признаки, которых в нём
                // нет; дверь — характеристики крупно, длинное название мелко. Одинаково
                // у строки под одну дверь и у объединённой (08.10).
                // дверь — наименование как в графике/1С (серия, размер, цвет — своими
                // столбцами); п/ф — название детали (13.10: без повторов)
                render: (_: unknown, r: Agg) => (
                  <Space orientation="vertical" size={2} style={{ wordBreak: "break-word" }}>
                    <span title={r.display_name !== r.name ? r.name : undefined}
                      style={r.skipped ? { opacity: 0.5, textDecoration: "line-through" } : undefined}>
                      {r.series ? r.source || r.name : r.display_name ?? r.name}
                    </span>
                    {r.skipped && <Tag>не делаем</Tag>}
                    {(r.manual || r.keys.some((k) => overrides[k])) && <Tag color="orange">изменено вручную</Tag>}
                  </Space>
                ),
              },
              {
                key: "qty",
                title: doors ? "Кол-во дверей" : "Кол-во",
                align: "right" as const,
                width: 80,
                sortValue: (r: Agg) => r.qty,
                render: (_: unknown, r: Agg) => <b>{r.qty}</b>,
                groupRender: (rows: Agg[]) => <b>{Math.round(rows.filter((r) => !r.skipped).reduce((t, r) => t + r.qty, 0) * 100) / 100}</b>,
              },
              ...(hasEdge
                ? [
                    {
                      key: "etype",
                      title: "Тип кромки",
                      width: 110,
                      sortValue: (r: Agg) => r.edge_type ?? "",
                      render: (_: unknown, r: Agg) =>
                        r.edge_type?.includes("?") ? <Typography.Text type="warning">{r.edge_type}</Typography.Text> : <b>{r.edge_type ?? ""}</b>,
                    },
                    { key: "ecolor", title: "Цвет кромки", width: 120, sortValue: (r: Agg) => r.edge_color ?? "", render: (_: unknown, r: Agg) => r.edge_color ?? "" },
                    {
                      key: "esides",
                      title: "Сторон",
                      width: 84,
                      sortValue: (r: Agg) => r.edge_sides ?? null,
                      align: "right" as const,
                      render: (_: unknown, r: Agg) => (r.edge_sides ? <b>{r.edge_sides}</b> : r.edge_type ? <Typography.Text type="warning">?</Typography.Text> : ""),
                    },
                  ]
                : []),
              ...(hasProg
                ? [
                    {
                      key: "prog",
                      title: "Программа / указание",
                      width: 200,
                      sortValue: (r: Agg) => r.program ?? "",
                      render: (_: unknown, r: Agg) => (
                        <Space orientation="vertical" size={0}>
                          {r.program && <b>{r.program}</b>}
                          {r.instruction && <Typography.Text type="warning">⚑ {r.instruction}</Typography.Text>}
                        </Space>
                      ),
                    },
                  ]
                : []),
              ...(mode === "rows" && !doors
                ? [
                    {
                      key: "door",
                      title: "Для двери / счёт",
                      width: 240,
                      sortValue: (r: Agg) => r.door ?? "",
                      render: (_: unknown, r: Agg) => (
                        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                          {[r.door, r.note].filter(Boolean).join(" · ")}
                        </Typography.Text>
                      ),
                    },
                  ]
                : mode === "rows" || doors
                  ? []
                  : [
                      {
                        key: "lines",
                        title: "Строк",
                        width: 70,
                        align: "right" as const,
                        sortValue: (r: Agg) => r.lines,
                        render: (_: unknown, r: Agg) => r.lines,
                        groupRender: (rows: Agg[]) => rows.reduce((t, r) => t + r.lines, 0),
                      },
                    ]),
              ...(hasFilm
                ? [
                    {
                      key: "film",
                      title: "Плёнка",
                      width: 230,
                      sortValue: (r: Agg) => r.film?.label ?? "",
                      groupRender: (rows: Agg[]) =>
                        rows.some((r) => r.film) ? (
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                            {Math.round(rows.reduce((t, r) => t + (r.film?.need_m ?? 0), 0) * 10) / 10} м
                          </Typography.Text>
                        ) : null,
                      render: (_: unknown, r: Agg) =>
                        r.film ? (
                          <Space orientation="vertical" size={0}>
                            <span>{r.film.label}</span>
                            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                              {r.film.strip_width_mm ? `штрипс ${r.film.strip_width_mm} мм` : "рулон, режут на участке"} · {r.film.need_m} м
                            </Typography.Text>
                          </Space>
                        ) : (
                          <Tag color="red">не определена</Tag>
                        ),
                    },
                  ]
                : []),
              { key: "date", title: "Срок", width: 100, sortValue: (r: Agg) => r.date_from ?? "", render: (_: unknown, r: Agg) => period(r.date_from, r.date_to) },
              ...(onEdit
                ? [
                    {
                      key: "edit",
                      title: "",
                      width: 56,
                      // правка всей группы сразу (20.10)
                      groupRender: (rows: Agg[]) => {
                        const keys = [...new Set(rows.flatMap((r) => r.keys))];
                        return (
                          <Button
                            size="small"
                            title={`Править все строки группы (${keys.length})`}
                            onClick={() => onEdit({ ...rows[0], keys, lines: rows.reduce((t, r) => t + r.lines, 0), qty: rows.reduce((t, r) => t + r.qty, 0) })}
                          >
                            ✎
                          </Button>
                        );
                      },
                      render: (_: unknown, r: Agg) => (
                        <Button size="small" title={r.keys.length > 1 ? `Править ${r.keys.length} строк` : "Править строку"} onClick={() => onEdit(r)}>
                          ✎
                        </Button>
                      ),
                    },
                  ]
                : []),
            ]}
          />
        </div>
        );
      })}
      </>
      )}
    </Space>
  );
}

/** Разделы раскладки: список слева (все участки видны сразу, без «…»),
 * выбранный лист — справа; на узком экране — список сверху. */
export interface SectionItem {
  key: string;
  label: string;
  sub?: string;
  meta?: string;
  mark?: string;
  /** заголовок группы — показывается над первым пунктом группы */
  group?: string;
  children: ReactNode;
}

export function SectionsView({ items, initial, placement = "side" }: { items: SectionItem[]; initial?: string; placement?: "side" | "top" }) {
  const [sel, setSel] = useState(initial ?? items[0]?.key);
  const cur = items.find((i) => i.key === sel) ?? items[0];
  const wide = Grid.useBreakpoint().lg ?? true;
  const tile = (i: SectionItem, extra?: CSSProperties) => {
    const on = i.key === cur?.key;
    return (
      <button
        key={i.key}
        type="button"
        role="tab"
        aria-selected={on}
        onClick={() => setSel(i.key)}
        style={{
          textAlign: "left",
          padding: "7px 10px",
          borderRadius: 8,
          border: `1px solid ${on ? "#C97A2B" : "rgba(128,128,128,.25)"}`,
          background: on ? "rgba(201,122,43,.10)" : "transparent",
          cursor: "pointer",
          font: "inherit",
          color: "inherit",
          ...extra,
        }}
      >
        <div style={{ fontWeight: on ? 600 : 500 }}>{i.label}</div>
        {(i.sub || i.mark) && (
          <div style={{ fontSize: 12, opacity: 0.7 }}>
            {i.sub}
            {i.mark && <Tag color="orange" style={{ marginLeft: 6, fontSize: 11 }}>{i.mark}</Tag>}
          </div>
        )}
      </button>
    );
  };
  const headStyle: CSSProperties = { fontSize: 11, letterSpacing: ".06em", textTransform: "uppercase", opacity: 0.6 };
  // группы по порядку появления
  const groups: { group?: string; items: SectionItem[] }[] = [];
  for (const i of items) {
    const last = groups[groups.length - 1];
    if (last && last.group === i.group) last.items.push(i);
    else groups.push({ group: i.group, items: [i] });
  }
  if (placement === "top") {
    return (
      <Space orientation="vertical" size="small" style={{ width: "100%" }}>
        <div
          role="tablist"
          aria-orientation="horizontal"
          style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(min(100%, 190px), 1fr))", gap: 8, width: "100%" }}
        >
          {items.map((i) => {
            const on = i.key === cur?.key;
            return (
              <button
                key={i.key}
                type="button"
                role="tab"
                aria-selected={on}
                onClick={() => setSel(i.key)}
                style={{
                  display: "flex",
                  flexDirection: "column",
                  alignItems: "flex-start",
                  justifyContent: "center",
                  gap: 4,
                  minHeight: 62,
                  minWidth: 0,
                  padding: "9px 12px",
                  borderRadius: 8,
                  border: `2px solid ${on ? "#C97A2B" : "#D9D9D9"}`,
                  background: on ? "rgba(201,122,43,.12)" : "#fff",
                  boxShadow: on ? "0 1px 4px rgba(201,122,43,.18)" : undefined,
                  cursor: "pointer",
                  textAlign: "left",
                  font: "inherit",
                  color: "inherit",
                }}
              >
                <span style={{ fontWeight: on ? 700 : 600, lineHeight: 1.2, overflowWrap: "anywhere" }}>{i.label}</span>
                <span style={{ fontSize: 12, color: on ? "#8C4B10" : "#6B7280", lineHeight: 1.2 }}>
                  {i.meta ?? i.sub?.split(" · ")[0] ?? "—"}
                </span>
                {i.mark && <Tag color="orange" style={{ margin: 0 }}>{i.mark}</Tag>}
              </button>
            );
          })}
        </div>
        {cur?.sub && <Typography.Text type="secondary">{cur.sub}</Typography.Text>}
        <div style={{ width: "100%", minWidth: 0 }}>{cur?.children}</div>
      </Space>
    );
  }
  return (
    <div style={{ display: "flex", flexWrap: "wrap", gap: 16, alignItems: "flex-start" }}>
      {wide ? (
        <div
          role="tablist"
          aria-orientation="vertical"
          style={{ flex: "0 1 280px", minWidth: 220, display: "grid", gap: 4, maxHeight: "70vh", overflowY: "auto" }}
        >
          {groups.map((g, gi) => (
            <div key={g.group ?? `_${gi}`} style={{ display: "grid", gap: 4, marginTop: gi ? 8 : 0 }}>
              {g.group && <div style={headStyle}>{g.group}</div>}
              {g.items.map((i) => tile(i))}
            </div>
          ))}
        </div>
      ) : (
        // Узкий экран (планшет вертикально): разделы — плиткой во всю ширину
        // над содержимым, иначе выбранный раздел уезжал под длинный столбец.
        <div role="tablist" aria-orientation="horizontal" style={{ flex: "1 1 100%", display: "grid", gap: 10 }}>
          {groups.map((g, gi) => (
            <div key={g.group ?? `_${gi}`} style={{ display: "grid", gap: 4 }}>
              {g.group && <div style={headStyle}>{g.group}</div>}
              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(190px, 1fr))", gap: 4 }}>
                {g.items.map((i) => tile(i))}
              </div>
            </div>
          ))}
        </div>
      )}
      <div style={{ flex: "1 1 600px", minWidth: 0 }}>{cur?.children}</div>
    </div>
  );
}
