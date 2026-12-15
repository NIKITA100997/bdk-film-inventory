import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiClient } from "../../../../api/client";
import { Alert, Button, Space, Tag, Tooltip, Typography } from "antd";
import type { MonitorArea, MonitorOrder, MonitorRow } from "../../../../api/productionMonitor";
import GroupedTable, { type GroupColumn } from "../../../../components/GroupedTable";
import { OpCell, OpGroupCell, ReportModal, type LineRec } from "./OrdersView";
import { computeFlow, FlowStrip } from "./flow";
import ReportInputDetails, { type InputPreview } from "./ReportInputDetails";
import { orderIdsForFlow } from "./orderFlowScope";

const r2 = (v: number) => Math.round(v * 100) / 100;

const FILM_OK = new Set(["issued", "covered", "site_stock"]);
function FilmCell({ rs }: { rs: MonitorRow[] }) {
  const open = rs.filter((r) => !r.closed && r.plan - r.good > 0);
  const totalDeficit = rs.reduce((s, r) => s + (r.film_deficit_m ?? 0), 0);
  if (!open.length) {
    if (totalDeficit > 0) {
      return (
        <Tooltip title={`Овердрафт штрипсов в пуле участка: накоплен дефицит ${r2(totalDeficit)} м`}>
          <Tag color="error" style={{ marginInlineEnd: 0 }}>дефицит -{r2(totalDeficit)} м</Tag>
        </Tooltip>
      );
    }
    return rs.length ? <Typography.Text type="secondary">—</Typography.Text> : null;
  }
  const ok = open.filter((r) => FILM_OK.has(r.film_status ?? "")).length;
  const partial = open.filter((r) => r.film_status === "partial").length;
  const toIssue = open.reduce((s, r) => s + (FILM_OK.has(r.film_status ?? "") ? 0 : r.film_to_issue_m ?? 0), 0);
  const [color, text] = ok === open.length ? ["green", "выдана"] : ok === 0 && partial === 0 ? ["red", "не выдана"] : ["orange", `${ok} из ${open.length}`];
  return (
    <Space size={2} direction="vertical" align="center">
      <Tooltip title={`Строк с плёнкой в работе: ${open.length}; выдано: ${ok}${toIssue > 0 ? `; ещё выдать ${r2(toIssue)} м` : ""}`}>
        <Tag color={color} style={{ marginInlineEnd: 0 }}>
          {text}
        </Tag>
      </Tooltip>
      {totalDeficit > 0 && (
        <Tooltip title={`Овердрафт штрипсов в пуле участка: списано в дефицит ${r2(totalDeficit)} м`}>
          <Tag color="error" style={{ marginInlineEnd: 0, fontSize: 10, lineHeight: "16px", padding: "0 4px" }}>
            -{r2(totalDeficit)} м
          </Tag>
        </Tooltip>
      )}
    </Space>
  );
}

/** Этапы до склейки щитов по ходу работ (23.10). */
function stageOf(r: MonitorRow, areaName: Map<string, string>, followsLamination: (row: MonitorRow) => boolean): { label: string; seq: number } {
  const label = (fallback: string) => r.route_dependencies != null && r.operation ? r.operation : fallback;
  const op = (r.operation ?? "").toLowerCase();
  if (op.includes("сборка каркас")) return { label: label("Сборка каркаса"), seq: 10 };
  if (op.includes("распил")) return { label: label("Распил заготовок"), seq: 20 };
  if (op.includes("шлифов")) return { label: label("Шлифовка"), seq: 40 };
  if (op.includes("фрезер")) {
    const after = /после\s+ламинац|ламинированн/.test(op)
      || (!/до\s+ламинац/.test(op) && (followsLamination(r) || r.area === "frezerovka_laminirovannykh_paneley"));
    return after
      ? { label: "Фрезеровка после ламинации", seq: 60 }
      : { label: "Фрезеровка до ламинации", seq: 30 };
  }
  if (op.includes("ламинац") || op.includes("окутк")) {
    return r.area === "fabrika" ? { label: label("Ламинация (Фабрика)"), seq: 51 } : { label: label("Ламинация (прессы)"), seq: 50 };
  }
  if (!op && (r.area === "fabrika" || r.area === "uchastok_membranno_vakuumnykh_pressov")) { return r.area === "fabrika" ? { label: "Ламинация (Фабрика)", seq: 51 } : { label: "Ламинация (прессы)", seq: 50 }; }
  return { label: r.operation ?? areaName.get(r.area) ?? r.area, seq: 90 };
}

const SIZE = /(\d+(?:[.,]\d+)?)\s*[хx]\s*(\d+)\s*[хx]\s*(\d+)/i;
function partKey(position: string): { kind: string; size: string } {
  const m = position.match(SIZE);
  const size = m ? `${m[1]}х${m[2]}х${m[3]}` : position;
  if (/каркас/i.test(position)) return { kind: "Каркасы", size };
  if (/панел|накладк|заготовк|мдф|скин/i.test(position)) return { kind: "Панели", size };
  return { kind: "Прочие п/ф", size: position };
}

function getReadyToGlue(l: LineRec): {
  readyPcs: number;
  isPanel: boolean;
  formula: string;
  laminatedPcs: number;
} {
  const isPanel = l.invoice === "Панели";
  const rows = Object.values(l.ops).flat();
  const known = rows.filter((row) => row.glue_available_pieces != null);
  const readyPcs = known.reduce((sum, row) => sum + (row.glue_available_pieces ?? 0), 0);
  const laminatedPcs = rows
    .filter((row) => row.operation_role === "film" || /^(ламинац|окутк)/i.test(row.operation ?? ""))
    .reduce((sum, row) => sum + Math.min(row.good, row.plan), 0);
  const formula = known.length && known.length === rows.length
    ? `Доступно по партиям с учётом резервов · ${r2(readyPcs)} шт.`
    : `Доступно по подтверждённым партиям · ${r2(readyPcs)} шт. Часть маршрутов не подтверждена.`;
  return { readyPcs, isPanel, formula, laminatedPcs };
}

export default function PrepView({
  rows,
  orderRows,
  orders,
  areas,
  hideDone,
  onOpenTask,
  filterBar,
}: {
  rows: MonitorRow[];
  orderRows: MonitorRow[];
  orders: MonitorOrder[];
  areas: MonitorArea[];
  hideDone: boolean;
  onOpenTask: (id: number) => void;
  filterBar?: React.ReactNode;
}) {
  const [report, setReport] = useState<{ rows: MonitorRow[]; taskId: number }>();
  const { lines, ops, colorsOf } = useMemo(() => {
    const areaName = new Map(areas.map((a) => [a.code, a.name]));
    const orderBy = new Map(orders.map((o) => [o.id, o]));
    const shieldOrders = orderIdsForFlow(orderRows, hideDone, "shield");
    const map = new Map<string, LineRec>();
    const seqOf = new Map<string, number>();
    const colors = new Map<string, Set<string>>();

    const routeRows = new Map(orderRows.map((row) => [row.task_line_id, row]));
    function followsLamination(row: MonitorRow): boolean {
      const seen = new Set<number>([row.task_line_id]);
      const pending = [...(row.route_dependencies ?? [])];
      while (pending.length) {
        const dep = pending.pop()!;
        if (seen.has(dep.line_id)) continue;
        seen.add(dep.line_id);
        const previous = routeRows.get(dep.line_id);
        if (previous?.operation_role === "film" || /^(ламинац|окутк)/i.test(dep.operation.trim())) return true;
        pending.push(...(previous?.route_dependencies ?? []));
      }
      return false;
    }

    for (const r of rows) {
      if (r.part_id == null || r.order_id == null || !shieldOrders.has(r.order_id)) continue;
      const st = stageOf(r, areaName, followsLamination);
      const pk = partKey(r.position);
      const key = `${r.order_id}|${pk.kind}|${pk.size}`;
      seqOf.set(st.label, Math.min(seqOf.get(st.label) ?? st.seq, st.seq));
      let l = map.get(key);
      if (!l) {
        const o = orderBy.get(r.order_id);
        l = {
          key,
          order_id: r.order_id,
          order_name: o ? `№${o.id} «${o.name}»` : `№${r.order_id}`,
          ship: o?.ship_date ?? null,
          launch: r.launch_date ?? null,
          invoice: pk.kind,
          series: "",
          size: pk.size,
          color: "",
          source: `${pk.kind === "Каркасы" ? "Каркас" : pk.kind === "Панели" ? "Панель" : ""} ${pk.size}`.trim(),
          qty: 0,
          ops: {},
          pf: { plan: 0, done: 0, framesPlan: 0, framesDone: 0, panelsPlan: 0, panelsDone: 0, readySets: 0, totalSets: 0 },
          left: 0,
        };
        map.set(key, l);
      }
      (l.ops[st.label] ??= []).push(r.route_dependencies != null ? r : { ...r, op_seq: st.seq });
      if (/панел|накладк|заготовк|мдф|скин/i.test(r.position)) {
        const c = r.position.match(/\(([^)]*)\)/)?.[1] || r.film || r.color;
        if (c) (colors.get(key) ?? colors.set(key, new Set()).get(key)!).add(c);
      }
    }

    const opsList = [...seqOf.entries()].sort((a, b) => a[1] - b[1] || a[0].localeCompare(b[0], "ru")).map(([k]) => k);
    for (const l of map.values()) {
      const firstOp = opsList.find((op) => l.ops[op]?.length);
      const routeRows = Object.values(l.ops).flat();
      const terminal = routeRows.filter((r) => r.route_terminal);
      l.qty = routeRows.every((r) => r.route_terminal != null)
        ? terminal.reduce((sum, r) => sum + r.plan, 0)
        : firstOp ? l.ops[firstOp].reduce((sum, r) => sum + r.plan, 0) : 0;
      const lastOp = [...opsList].reverse().find((op) => l.ops[op]?.length);
      l.left = lastOp ? l.ops[lastOp].reduce((s, r) => s + (r.closed ? 0 : Math.max(0, r.plan - r.good)), 0) : 0;
    }
    return { lines: [...map.values()], ops: opsList, colorsOf: colors };
  }, [rows, orderRows, orders, areas, hideDone]);

  const flows = useMemo(() => {
    const kinds = [...new Set(lines.map((l) => l.invoice))];
    return kinds.map((k) => {
      const ls = lines.filter((l) => l.invoice === k);
      return { kind: k, flow: computeFlow(ls, ops.filter((op) => ls.some((l) => l.ops[op]?.length))) };
    });
  }, [lines, ops]);

  const lineFlow = (key: string, op: string) => {
    for (const f of flows) {
      const v = f.flow.byLine.get(key)?.[op];
      if (v) return v;
    }
    return undefined;
  };

  const [stage, setStage] = useState<string | null>(null);
  const stageOn = stage && ops.includes(stage) ? stage : null;

  const data = useMemo(
    () =>
      lines.filter((l) => {
        if (!stageOn) return true;
        const f = lineFlow(l.key, stageOn);
        return !!f && (f.ready > 0 || f.inWork > 0);
      }),
    [lines, stageOn, flows],
  );

  const orderSummary = useMemo(() => {
    let framesReady = 0;
    let framesPlan = 0;
    let panelsReady = 0;
    let panelsPlan = 0;
    for (const l of data) {
      const { readyPcs, isPanel } = getReadyToGlue(l);
      if (isPanel) {
        panelsReady += readyPcs;
        panelsPlan += l.qty;
      } else if (l.invoice === "Каркасы") {
        framesReady += readyPcs;
        framesPlan += l.qty;
      }
    }
    return { framesReady, framesPlan, panelsReady, panelsPlan };
  }, [data, ops]);

  const visibleOrderIds = new Set(data.map((line) => line.order_id));
  const glueLines = orderRows.filter((row) => row.order_id != null && visibleOrderIds.has(row.order_id)
    && !row.closed && row.good < row.plan && row.area === "skleyka_shchitov");
  const glueIds = glueLines.map((row) => row.task_line_id);
  const gluePreview = useQuery({
    queryKey: ["production-report-input-preview", glueIds, "glue"],
    queryFn: async ({ signal }) => (await apiClient.post<Record<number, InputPreview & { tracks_input: boolean }>>("/production-report-input-preview", glueIds, { signal })).data,
    enabled: glueIds.length > 0 && glueIds.length <= 500,
  });
  const rowsById = new Map(orderRows.map((row) => [row.task_line_id, row]));
  const glueChecks = glueLines.map((line) => {
    const preview = gluePreview.data?.[line.task_line_id];
    const pendingInputs = (line.route_dependencies ?? []).flatMap((dependency) => {
      const source = rowsById.get(dependency.line_id);
      return source && source.part_id != null && source.order_id === line.order_id
        && !source.closed && source.good === 0 && source.plan > 0
        ? [{ dependency, source }] : [];
    });
    return { line, preview, pendingInputs };
  });
  const glueReady = glueChecks.reduce((sum, { preview }) =>
    sum + (preview?.tracks_input ? preview.available : 0), 0);
  const blockedGlueChecks = glueChecks.filter(({ preview }) =>
    !preview?.tracks_input || preview.available < preview.remaining);

  if (!lines.length)
    return <>{filterBar}<Alert type="info" showIcon title="Нет заданий на каркасы и панели под щитовые двери по выбранным фильтрам" /></>;

  const columns: GroupColumn<LineRec>[] = [
    {
      key: "name",
      title: "Позиция",
      width: 220,
      sortValue: (l) => l.source,
      render: (_, l) => {
        const cs = [...(colorsOf.get(l.key) ?? [])];
        return (
          <div style={{ lineHeight: 1.2 }}>
            <b>{l.source}</b>
            {cs.length > 0 && (
              <div title={cs.join("; ")} style={{ fontSize: 11, color: "#8c8c8c", cursor: "default" }}>
                декоров/цветов: {cs.length}
              </div>
            )}
          </div>
        );
      },
    },
    {
      key: "qty",
      title: "Кол-во",
      width: 90,
      align: "right",
      sortValue: (l) => l.qty,
      render: (_, l) => {
        const isPanel = l.invoice === "Панели";
        const tip = isPanel ? `План: ${r2(l.qty)} панелей (на ${r2(Math.floor(l.qty / 2))} дверей)` : `План: ${r2(l.qty)} шт.`;
        return (
          <b title={tip} style={{ cursor: "default" }}>
            {r2(l.qty)}
          </b>
        );
      },
      groupRender: (ls) => {
        let fQty = 0;
        let pQty = 0;
        let otherQty = 0;
        for (const l of ls) {
          if (/каркас/i.test(l.invoice) || /каркас/i.test(l.source)) fQty += l.qty;
          else if (/панел|накладк|заготовк|мдф|скин/i.test(l.invoice) || /панел|накладк|заготовк|мдф|скин/i.test(l.source)) pQty += l.qty;
          else otherQty += l.qty;
        }
        if (fQty > 0 && pQty === 0 && otherQty === 0) return <b>{r2(fQty)} шт.</b>;
        if (pQty > 0 && fQty === 0 && otherQty === 0) return <b>{r2(pQty)} шт.</b>;
        return (
          <span style={{ fontSize: 11, fontVariantNumeric: "tabular-nums" }}>
            {fQty > 0 && <span>К: <b>{r2(fQty)}</b> </span>}
            {pQty > 0 && <span>П: <b>{r2(pQty)}</b></span>}
            {otherQty > 0 && <span> Пр: {r2(otherQty)}</span>}
          </span>
        );
      },
    },
    // Колонка ПЛЁНКИ перенесена в подготовку к склейке
    {
      key: "film",
      title: "Плёнка",
      width: 104,
      align: "center",
      render: (_, l) => {
        const filmRows = Object.values(l.ops).flat().filter((r) => r.film_status || r.film);
        if (!filmRows.length) return <span style={{ color: "#bfbfbf" }}>—</span>;
        return <FilmCell rs={filmRows} />;
      },
    },
    ...ops.map(
      (op): GroupColumn<LineRec> => ({
        key: `op:${op}`,
        title: <span style={{ whiteSpace: "normal", fontSize: 12 }}>{op}</span>,
        width: 104,
        align: "center",
        render: (_, l) => <OpCell rs={l.ops[op]} ready={lineFlow(l.key, op)?.ready} onOpenTask={onOpenTask} onReport={(rows, taskId) => setReport({ rows, taskId })} />,
        groupRender: (ls) => <OpGroupCell ls={ls} op={op} onOpenTask={onOpenTask} />,
      }),
    ),
    {
      key: "toglue",
      title: <span style={{ whiteSpace: "normal", fontSize: 12 }}>ПФ на завершающих этапах</span>,
      width: 150,
      align: "right",
      render: (_, l) => {
        const { readyPcs, isPanel, formula, laminatedPcs } = getReadyToGlue(l);
        const isFrame = l.invoice === "Каркасы";
        if (readyPcs <= 0 && (!isPanel || !laminatedPcs)) return <span style={{ color: "#bfbfbf" }}>0</span>;
        const isFull = readyPcs >= l.qty - 1e-6;
        return (
          <div
            title={formula}
            style={{
              display: "inline-block",
              padding: "2px 6px",
              borderRadius: 4,
              fontSize: 12,
              fontWeight: 500,
              cursor: "help",
              color: isFull ? "#389e0d" : readyPcs > 0 ? "#d46b08" : "#595959",
              background: isFull ? "#f6ffed" : readyPcs > 0 ? "#fff7e6" : "#f5f5f5",
              border: `1px solid ${isFull ? "#b7eb8f" : readyPcs > 0 ? "#ffd591" : "#d9d9d9"}`,
            }}
          >
            {isFrame ? (
              <span>К: <b>{r2(readyPcs)}</b>/{r2(l.qty)}</span>
            ) : (
              <span>
                {isPanel ? "П: " : ""}<b>{r2(readyPcs)}</b>/{r2(l.qty)} шт.
                {laminatedPcs > readyPcs && (
                  <span style={{ fontSize: 10, opacity: 0.85, marginLeft: 2 }}>[лам:{r2(laminatedPcs)}]</span>
                )}
              </span>
            )}
          </div>
        );
      },
      groupRender: (ls) => {
        let fReady = 0;
        let fPlan = 0;
        let pReady = 0;
        let pPlan = 0;
        let otherReady = 0;
        let otherPlan = 0;
        for (const l of ls) {
          const { readyPcs, isPanel } = getReadyToGlue(l);
          if (isPanel) {
            pReady += readyPcs;
            pPlan += l.qty;
          } else if (l.invoice === "Каркасы") {
            fReady += readyPcs;
            fPlan += l.qty;
          } else {
            otherReady += readyPcs;
            otherPlan += l.qty;
          }
        }
        const totals = [
          fPlan > 0 && `К: ${r2(fReady)}/${r2(fPlan)}`,
          pPlan > 0 && `П: ${r2(pReady)}/${r2(pPlan)} шт.`,
          otherPlan > 0 && `Прочие ПФ: ${r2(otherReady)}/${r2(otherPlan)} шт.`,
        ].filter(Boolean);
        return <b>{totals.join(" · ")}</b>;
      },
    },
  ];

  return (
    <Space orientation="vertical" size="small" style={{ width: "100%" }}>
      {(orderSummary.framesPlan > 0 || orderSummary.panelsPlan > 0) && (
        <div
          style={{
            background: "#f6ffed",
            border: "1px solid #b7eb8f",
            borderRadius: 8,
            padding: "8px 14px",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            flexWrap: "wrap",
            gap: 10,
          }}
        >
          <div>
            <Typography.Text strong style={{ fontSize: 13, color: "#237804" }}>
              {hideDone ? "Выпуск и остатки ПФ по заказам в работе" : "Выпуск и остатки ПФ по всем выбранным заказам"}
            </Typography.Text>

          </div>
          <div style={{ fontSize: 12, color: "#595959", display: "flex", gap: 16 }}>
            <span>Каркасы в наличии: <b>{r2(orderSummary.framesReady)}</b> из {r2(orderSummary.framesPlan)} шт</span>
            <span>Облицовочные панели в наличии: <b>{r2(orderSummary.panelsReady)}</b> из {r2(orderSummary.panelsPlan)} шт</span>
          </div>
        </div>
      )}

      {glueIds.length > 0 && glueIds.length <= 500 && (
        <Space wrap>
          <Button onClick={() => gluePreview.refetch()} loading={gluePreview.isFetching}>
            Обновить расчёт склейки
          </Button>
          {gluePreview.isError && <Typography.Text type="danger">Не удалось рассчитать доступность склейки</Typography.Text>}
          {gluePreview.isSuccess && <b>Можно склеить: {r2(glueReady)} шт.</b>}
          {gluePreview.isSuccess && glueChecks.length > 0 && (
            <details>
              <summary>Расшифровка по позициям ({blockedGlueChecks.length} с недостачей или неполными данными)</summary>
              <ul>
                {glueChecks.map(({ line, preview, pendingInputs }) => (
                  <li key={line.task_line_id}>
                    <Typography.Text strong>№{line.order_id} · {line.position}</Typography.Text>
                    {preview && (
                      <>
                        <div><b>Можно склеить:</b> {preview.tracks_input ? `${preview.available} из ${preview.remaining} шт.` : "не подтверждено"}</div>
                        {preview.previous.length > 0 && <div><b>Выпуск предыдущих этапов</b></div>}
                        <ReportInputDetails preview={preview} />
                      </>
                    )}
                    {!preview?.tracks_input && !preview?.stage_shortages?.length && !preview?.input_shortage
                      && (pendingInputs.length ? pendingInputs.map(({ dependency, source }) => (
                        <div key={dependency.line_id}>
                          Ожидается выпуск · {dependency.operation}{dependency.site ? ` · ${dependency.site}` : ""}
                          {" · "}{source.position} · выпущено 0 из {r2(source.plan)} шт.
                        </div>
                      )) : <div>Доступность по партиям не подтверждена.</div>)}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </Space>
      )}

      <div style={{ display: "flex", flexWrap: "wrap", columnGap: 16, rowGap: 4, minWidth: 0 }}>
        {flows.map((f) => (
          <div key={f.kind} style={{ maxWidth: "100%", minWidth: 0 }}>
            <FlowStrip title={f.kind} flow={f.flow} active={stageOn} onPick={setStage} />
          </div>
        ))}
      </div>

      {stageOn && (
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          Показаны позиции на этапе «{stageOn}» —{" "}
          <Button type="link" size="small" style={{ padding: 0 }} onClick={() => setStage(null)}>
            показать все
          </Button>
        </Typography.Text>
      )}

      {filterBar}
      <GroupedTable<LineRec>
        storageKey="monitor.prep"
        dims={[
          { key: "kind", label: "Вид", value: (l) => l.invoice },
          { key: "order", label: "Заказ", value: (l) => l.order_name },
          { key: "size", label: "Размер детали", value: (l) => l.size },
        ]}
        defaultDims={["kind", "order"]}
        labelColumn="name"
        size="small"
        rowKey={(l) => l.key}
        dataSource={data}
        pagination={false}
        tableLayout="fixed"
        scroll={{ x: 220 + 90 + 104 + ops.length * 104 + 150 + 40, y: "calc(100vh - 360px)" }}
        columns={columns}
        extra={
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            распил и фрезеровка — по заготовке МДФ, дальше — по панели цвета; связаны по заказу и размеру
          </Typography.Text>
        }
      />
      {report && (
        <ReportModal rows={report.rows} open onClose={() => setReport(undefined)}>
          <Button type="link" onClick={() => {
            setReport(undefined);
            onOpenTask(report.taskId);
          }}>
            Открыть задание №{report.taskId}
          </Button>
        </ReportModal>
      )}
    </Space>
  );
}
