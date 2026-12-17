import { useMemo, useState } from "react";
import { Alert, Button, InputNumber, Segmented, Select, Space, Tag, Typography, message } from "antd";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { apiClient } from "../../../../api/client";
import type { MonitorRow } from "../../../../api/productionMonitor";
import { listWriteOffReasons } from "../../../../api/writeOffReasons";
import { apiErrorMessage } from "../../../../utils/apiError";
import { ReportCancelled, sendReportWithConfirm } from "../../../../utils/reportConfirm";
import { newOpKey } from "../../../../utils/opKey";
import { reportRowDetails, reportRowTitle } from "./reportRowDetails";
import QuickReport from "./QuickReport";
import DecorThumbnail from "../../../../components/DecorThumbnail";

import ReportInputDetails, { type InputPreview } from "./ReportInputDetails";

const r2 = (v: number) => Math.round(v * 100) / 100;

interface ParamGroup {
  key: string;
  title: string;
  subtitle: string;
  rows: MonitorRow[];
  plan: number;
  good: number;
  available: number;
}

function getParamKey(r: MonitorRow): { title: string; subtitle: string; key: string } {
  const size = (r.part_id != null ? r.part_size : r.size) || "";
  const sizeKey = size || (r.part_id != null ? r.position : "");
  const destination = r.lamination_area_name || "";
  const detail = reportRowDetails(r);
  const route = [...new Set((r.route_dependencies ?? []).map((dep) => JSON.stringify([dep.operation, dep.site])))].sort();
  const scope = [r.site || r.area, destination, route, sizeKey];
  const part = r.part_id == null ? r.position : r.part_id;
  const op = r.operation || "";
  if (/распил/i.test(op)) {
    return {
      title: r.position || [r.mat_name, size].filter(Boolean).join(" "),
      subtitle: detail || r.position,
      key: JSON.stringify(["cut", part, r.position, ...scope]),
    };
  }
  if (/фрезер/i.test(op)) {
    const prog = r.program || r.series || "Стандартная фрезеровка";
    const side = r.program?.match(/_([12])$/)?.[1];
    return {
      title: side ? `Панель ${side} — программа ${prog}` : `Программа: ${prog}`,
      subtitle: detail || r.position,
      key: JSON.stringify(["milling", prog, part, ...scope]),
    };
  }
  if (r.operation_role === "film" || /ламинац|окутк|пресс/i.test(op)) {
    const decor = r.film || [r.color_name, r.mat_name].filter(Boolean).join(" ") || r.color || "Без плёнки";
    return {
      title: decor,
      subtitle: detail || r.position,
      key: JSON.stringify(["film", decor, part, ...scope]),
    };
  }
  // 4. По умолчанию — по серии / размеру / цвету
  const desc = [r.series, size, r.color].filter(Boolean).join(" · ") || r.position;
  return {
    title: desc,
    subtitle: detail,
    key: JSON.stringify(["operation", op, part, desc, r.program, ...scope]),
  };
}

export default function BatchQuickReport({
  rows,
  title,
  onDone,
}: {
  rows: MonitorRow[];
  title?: string;
  onDone?: () => void;
}) {
  const qc = useQueryClient();
  const openRows = useMemo(() => rows.filter((r) => !r.closed && r.plan - r.good > 0), [rows]);
  const laminationAreas = new Set(rows.flatMap((r) => r.lamination_area_name ? [r.lamination_area_name] : []));
  const totalPlan = r2(rows.reduce((s, r) => s + r.plan, 0));
  const totalGood = r2(rows.reduce((s, r) => s + (Math.min(r.good, r.plan)), 0));
  const totalLeft = r2(Math.max(0, totalPlan - totalGood));

  const [selectedLineId, setSelectedLineId] = useState<number | null>(null);
  const [good, setGood] = useState<number | null>(null);
  const [defect, setDefect] = useState<number | null>(null);
  const [reason, setReason] = useState<string | undefined>();
  const hasPanelSides = rows.some((r) => /_[12]$/.test(r.program || ""));
  const [showGroups, setShowGroups] = useState(hasPanelSides);
  const [groupInputs, setGroupInputs] = useState<Record<string, { good: number | null; defect: number | null; reason?: string }>>({});
  const [filterTab, setFilterTab] = useState<"all" | "open" | "done">("open");

  const doneRows = useMemo(() => rows.filter((r) => r.closed || r.good >= r.plan), [rows]);
  const displayedRows = useMemo(() => {
    if (filterTab === "open") return openRows;
    if (filterTab === "done") return doneRows;
    return rows;
  }, [rows, openRows, doneRows, filterTab]);

  const lineIds = openRows.map((row) => row.task_line_id);
  const inputPreview = useQuery({
    queryKey: ["production-report-input-preview", lineIds],
    queryFn: async ({ signal }) => (await apiClient.post<Record<number, InputPreview>>(
      "/production-report-input-preview", lineIds, { signal },
    )).data,
    enabled: lineIds.length > 0,
  });
  const availableForReport = (row: MonitorRow) => {
    if (row.closed || (lineIds.length && !inputPreview.isSuccess)) return 0;
    return inputPreview.data?.[row.task_line_id]?.available ?? 0;
  };
  const totalAvailable = r2(openRows.reduce((n, row) => n + availableForReport(row), 0));

  const rq = useQuery({
    queryKey: ["write-off-reasons", "production"],
    queryFn: () => listWriteOffReasons("production"),
    staleTime: 300_000,
  });
  const reasons = useMemo(() => (rq.data ?? []).filter((r) => r.is_active !== false), [rq.data]);

  // Группировка строк по ключевым производственным параметрам участка
  const groups: ParamGroup[] = useMemo(() => {
    const map = new Map<string, ParamGroup>();
    for (const r of rows) {
      const p = getParamKey(r);
      let g = map.get(p.key);
      if (!g) {
        g = { key: p.key, title: p.title, subtitle: p.subtitle, rows: [], plan: 0, good: 0, available: 0 };
        map.set(p.key, g);
      }
      g.rows.push(r);
      g.plan += r.plan;
      const done = Math.min(r.good, r.plan);
      g.good += done;
      g.available += availableForReport(r);
    }
    return [...map.values()].map((g) => ({
      ...g,
      plan: r2(g.plan),
      good: r2(g.good),
      available: r2(g.available),
    }));
  }, [rows, inputPreview.data, inputPreview.isSuccess]);

  const planBatch = (targets: MonitorRow[], gQty: number, dQty: number, dReason?: string) => {
    let remGood = gQty;
    let remDefect = dQty;
    const pool = targets.filter((row) => availableForReport(row) > 0);
    if (gQty + dQty > pool.reduce((sum, row) => sum + availableForReport(row), 0) + 1e-8) {
      throw new Error("Количество превышает доступный остаток. Уточните наличие ПФ по строкам");
    }
    return pool.flatMap((row) => {
      const capacity = availableForReport(row);
      const g = Math.min(remGood, capacity);
      const d = Math.min(remDefect, capacity - g);
      remGood = r2(remGood - g);
      remDefect = r2(remDefect - d);
      return g + d > 0 ? [{
        task_id: row.task_id, line_id: row.task_line_id,
        report: { good_pieces: g, defect_pieces: d, defect_reason: d > 0 ? dReason : undefined },
      }] : [];
    });
  };

  const submitBatch = async (entries: ReturnType<typeof planBatch>) => {
    const opKey = newOpKey();
    await sendReportWithConfirm((confirmed, closePreviousStages) =>
      apiClient.post("/production-quick-reports", entries.map((entry) => ({
        ...entry,
        report: { ...entry.report, confirmed, close_previous_stages: closePreviousStages },
      })), { headers: { "Idempotency-Key": opKey } }),
    );
  };

  const sendBatch = (targets: MonitorRow[], gQty: number, dQty: number, dReason?: string) =>
    submitBatch(planBatch(targets, gQty, dQty, dReason));

  const saveTotal = useMutation({
    mutationFn: async () => {
      await sendBatch(openRows, good ?? 0, defect ?? 0, reason);
    },
    onSuccess: () => {
      message.success(`Отчёт сохранён: ${good ?? 0} годных${defect ? `, брак ${defect}` : ""}`);
      setGood(null);
      setDefect(null);
      setReason(undefined);
      qc.invalidateQueries({ queryKey: ["production-report-input-preview"] });
      qc.invalidateQueries({ queryKey: ["production-monitor"] });
      onDone?.();
    },
    onError: (e) => {
      qc.invalidateQueries({ queryKey: ["production-report-input-preview"] });
      qc.invalidateQueries({ queryKey: ["production-monitor"] });
      if (e instanceof ReportCancelled) return;
      message.error(apiErrorMessage(e, "Отчёт не сохранён"));
    },
  });

  const saveGroup = useMutation({
    mutationFn: async (gKey: string) => {
      const g = groups.find((grp) => grp.key === gKey);
      if (!g) return;
      const inp = groupInputs[gKey] || {};
      const gGood = inp.good ?? 0;
      const gDefect = inp.defect ?? 0;
      await sendBatch(g.rows, gGood, gDefect, inp.reason || reason);
    },
    onSuccess: (_, gKey) => {
      message.success("Отчёт по параметру успешно сохранён");
      const nextInputs = { ...groupInputs };
      delete nextInputs[gKey];
      setGroupInputs(nextInputs);
      qc.invalidateQueries({ queryKey: ["production-report-input-preview"] });
      qc.invalidateQueries({ queryKey: ["production-monitor"] });
      qc.invalidateQueries({ queryKey: ["production-tasks"] });
      // Если больше ничего не заполнено, закрываем форму
      const remainingFilled = Object.values(nextInputs).filter((v) => (v.good ?? 0) > 0 || (v.defect ?? 0) > 0);
      if (remainingFilled.length === 0) {
        onDone?.();
      }
    },
    onError: (e) => {
      qc.invalidateQueries({ queryKey: ["production-report-input-preview"] });
      qc.invalidateQueries({ queryKey: ["production-monitor"] });
      if (e instanceof ReportCancelled) return;
      message.error(apiErrorMessage(e, "Отчёт не сохранён"));
    },
  });

  // Заполненные группы и подсчет сумм для массовой сдачи одной кнопкой
  const filledGroups = useMemo(() => {
    return groups.filter((g) => {
      const inp = groupInputs[g.key];
      return (inp?.good ?? 0) > 0 || (inp?.defect ?? 0) > 0;
    });
  }, [groups, groupInputs]);

  const totalFilledGood = useMemo(() => {
    return r2(filledGroups.reduce((s, g) => s + (groupInputs[g.key]?.good ?? 0), 0));
  }, [filledGroups, groupInputs]);

  const totalFilledDefect = useMemo(() => {
    return r2(filledGroups.reduce((s, g) => s + (groupInputs[g.key]?.defect ?? 0), 0));
  }, [filledGroups, groupInputs]);

  const isFilledValid = useMemo(() => {
    if (filledGroups.length === 0) return false;
    return filledGroups.every((g) => {
      const inp = groupInputs[g.key] || {};
      const d = inp.defect ?? 0;
      if (d > 0 && !inp.reason && !reason) return false;
      return true;
    });
  }, [filledGroups, groupInputs, reason]);

  const saveAllGroups = useMutation({
    mutationFn: async () => {
      const entries = filledGroups.flatMap((group) => {
        const input = groupInputs[group.key] || {};
        return planBatch(group.rows, input.good ?? 0, input.defect ?? 0, input.reason || reason);
      });
      await submitBatch(entries);
    },
    onSuccess: () => {
      message.success(
        `Сдано по ${filledGroups.length} группам: ${totalFilledGood} годных${totalFilledDefect ? `, брак: ${totalFilledDefect}` : ""}`
      );
      setGroupInputs({});
      qc.invalidateQueries({ queryKey: ["production-report-input-preview"] });
      qc.invalidateQueries({ queryKey: ["production-monitor"] });
      qc.invalidateQueries({ queryKey: ["production-tasks"] });
      onDone?.();
    },
    onError: (e) => {
      qc.invalidateQueries({ queryKey: ["production-report-input-preview"] });
      qc.invalidateQueries({ queryKey: ["production-monitor"] });
      if (e instanceof ReportCancelled) return;
      message.error(apiErrorMessage(e, "Отчёт по группам не сохранён"));
    },
  });

  const singleInputDetails = (row: MonitorRow) => {
    if (inputPreview.isError) return <Alert type="error" showIcon title="Не удалось проверить доступность ПФ"
      action={<Button onClick={() => void inputPreview.refetch()}>Повторить</Button>} />;
    if (lineIds.length > 0 && inputPreview.isPending) return <Alert type="info" showIcon title="Проверяем доступные партии ПФ" />;
    const details = inputPreview.data?.[row.task_line_id];
    return details ? <ReportInputDetails preview={details} /> : null;
  };

  const selectedRow = rows.find((row) => row.task_line_id === selectedLineId);
  if (selectedRow) {
    return (
      <div style={{ display: "grid", gap: 12, justifyItems: "start" }}>
        <Button type="link" onClick={() => setSelectedLineId(null)}>← К списку позиций</Button>
        {singleInputDetails(selectedRow)}
        <QuickReport key={selectedRow.task_line_id} row={selectedRow}
          initialGood={r2(availableForReport(selectedRow))} available={availableForReport(selectedRow)} onDone={onDone} />
      </div>
    );
  }

  if (rows.length === 1) {
    return (
      <Space orientation="vertical" size={8} style={{ width: "100%" }}>
        {singleInputDetails(rows[0])}
        <QuickReport row={rows[0]} available={availableForReport(rows[0])} onDone={onDone} />
      </Space>
    );
  }

  const validTotal = (good ?? 0) + (defect ?? 0) <= totalAvailable && ((good ?? 0) > 0 || (defect ?? 0) > 0) && (!(defect ?? 0) || !!reason);

  return (
    <Space orientation="vertical" size={8} style={{ width: "100%" }}>
      <div>
        <Typography.Text strong style={{ fontSize: 13 }}>
          {title ?? rows[0]?.operation ?? "Операция"}
        </Typography.Text>
        <div style={{ fontSize: 12, color: "#595959", marginTop: 2 }}>
          План: <b>{totalPlan}</b> шт · Сдано: <b>{totalGood}</b> шт · Осталось:{" "}
          <span style={{ color: totalLeft > 0 ? "#cf1322" : "#389e0d", fontWeight: 600 }}>{totalLeft} шт</span>
        </div>
      </div>

      {laminationAreas.size > 1 && (
        <Alert type="info" showIcon title="Позиции разделены по площадкам ламинации"
          description={`После этой операции детали направляются на разные участки: ${[...laminationAreas].join(", ")}.`} />
      )}

      {inputPreview.isError && (
        <Alert type="error" showIcon title="Не удалось проверить доступность"
          action={<Button onClick={() => void inputPreview.refetch()}>Повторить</Button>} />
      )}
      {inputPreview.isPending && lineIds.length > 0 && (
        <Typography.Text type="secondary">Проверяем остатки и предыдущие этапы…</Typography.Text>
      )}

      {/* Список конкретных позиций: что сдано и что осталось */}
      <div style={{ border: "1px solid #e8e8e8", borderRadius: 6, padding: "8px 10px", background: "#ffffff" }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6, gap: 6, flexWrap: "wrap" }}>
          <Typography.Text strong style={{ fontSize: 12 }}>
            Позиции в задании ({rows.length}):
          </Typography.Text>
          <Segmented
            size="small"
            value={filterTab}
            onChange={(v) => setFilterTab(v as "all" | "open" | "done")}
            options={[
              { label: `Все (${rows.length})`, value: "all" },
              { label: `В работе (${openRows.length})`, value: "open" },
              { label: `Завершено (${doneRows.length})`, value: "done" },
            ]}
          />
        </div>

        <div style={{ maxHeight: "min(420px, 45dvh)", overflowY: "auto", display: "grid", gap: 4 }}>
          {displayedRows.length === 0 ? (
            <div style={{ fontSize: 11, color: "#8c8c8c", padding: "8px 0", textAlign: "center" }}>
              {filterTab === "done" ? "Пока ничего не сдано" : "Нет открытых позиций"}
            </div>
          ) : (
            displayedRows.map((r) => {
              const closedShort = r.closed && r.good < r.plan;
              const isDone = r.closed || r.good >= r.plan;
              const isPart = !isDone && r.good > 0;
              const rem = r2(Math.max(0, r.plan - r.good));
              const sub = reportRowDetails(r);
              return (
                <div
                  key={r.task_line_id}
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    padding: "4px 8px",
                    background: isDone ? "#f6ffed" : isPart ? "#fffbe6" : "#fafafa",
                    border: `1px solid ${isDone ? "#b7eb8f" : isPart ? "#ffe58f" : "#f0f0f0"}`,
                    borderRadius: 4,
                    gap: 8,
                  }}
                >
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <div
                      style={{
                        fontSize: 14,
                        fontWeight: 500,
                        color: isDone ? "#237804" : undefined,
                      }}
                      title={reportRowTitle(r)}
                    >
                      {reportRowTitle(r)}
                    </div>
                    {sub && <div style={{ fontSize: 12, color: "#595959" }}>{sub}</div>}
                    {!isDone && inputPreview.data?.[r.task_line_id] && <div>
                      <ReportInputDetails preview={inputPreview.data[r.task_line_id]} />
                      <Tag color={availableForReport(r) < rem ? "warning" : "blue"}>
                        Можно сдать {availableForReport(r)} из {rem} шт
                      </Tag>
                      {!!(r.rework_pending_pieces || r.blocked_pieces) &&
                        <Tag color="processing">В замене {r.rework_pending_pieces || r.blocked_pieces} шт</Tag>}
                    </div>}
                  </div>
                  <div style={{ display: "flex", alignItems: "center", gap: 4, flexShrink: 0 }}>
                    <Tag
                      color={closedShort ? "default" : isDone ? "green" : isPart ? "orange" : "default"}
                      style={{ margin: 0, fontSize: 11, fontVariantNumeric: "tabular-nums" }}
                    >
                      {closedShort ? `Закрыто · сдано ${r2(r.good)}/${r2(r.plan)}` : isDone ? `✓ Сдано ${r2(Math.min(r.good, r.plan))}/${r2(r.plan)}` : `${r2(r.good)}/${r2(r.plan)} (ост. ${rem})`}
                    </Tag>
                    {!isDone && (!hasPanelSides || availableForReport(r) === 0) && (
                      <Button
                        size="small"
                        type="link"
                        style={{ padding: "0 2px", fontSize: 11 }}
                        aria-label={availableForReport(r) > 0 ? undefined : `Недостача по позиции: ${reportRowTitle(r)}`}
                        title={`Отчёт по позиции: ${reportRowTitle(r)}`}
                        onClick={() => setSelectedLineId(r.task_line_id)}
                      >
                        {availableForReport(r) > 0 ? `Отчитаться · ${r2(availableForReport(r))}` : "Недостача"}
                      </Button>
                    )}
                  </div>
                </div>
              );
            })
          )}
        </div>
      </div>

      {inputPreview.isPending && lineIds.length > 0 && <Alert type="info" showIcon message="Проверяем доступные партии ПФ" />}
      {inputPreview.isError && <Alert type="error" showIcon message="Не удалось проверить доступность ПФ"
        action={<Button onClick={() => inputPreview.refetch()}>Повторить</Button>} />}
      {/* Быстрое внесение всей суммы */}
      {totalLeft <= 0 ? (
        <Alert type="success" showIcon message="Все позиции этой операции полностью выполнены!" style={{ fontSize: 12 }} />
      ) : hasPanelSides ? (
        <Alert type="info" showIcon title="Введите количество отдельно по каждой стороне панели" />
      ) : (
        <div style={{ background: "#f5f5f5", padding: "8px 10px", borderRadius: 6 }}>
          <Typography.Text type="secondary" style={{ fontSize: 11, display: "block", marginBottom: 4 }}>
            Общий отчёт по открытым строкам:
          </Typography.Text>
          <Space size={6} wrap>
            <InputNumber
              size="small"
              min={0}
              placeholder={totalLeft > 0 ? `всего годных (ост. ${totalLeft})` : "годных"}
              value={good}
              onChange={setGood}
              style={{ width: 170 }}
              aria-label="Годных всего, шт"
              onPressEnter={() => validTotal && saveTotal.mutate()}
            />
            <InputNumber
              size="small"
              min={0}
              placeholder="брак"
              value={defect}
              onChange={setDefect}
              style={{ width: 80 }}
              aria-label="Брак всего, шт"
            />
          </Space>

          {(defect ?? 0) > 0 && (
            <div style={{ marginTop: 6 }}>
              <Select
                size="small"
                placeholder="причина брака"
                style={{ width: "100%" }}
                value={reason}
                onChange={setReason}
                options={reasons.map((r) => ({ value: r.code, label: r.name }))}
                showSearch
                optionFilterProp="label"
              />
            </div>
          )}

          <div style={{ marginTop: 6, display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <Button
              size="small"
              type="primary"
              disabled={!validTotal}
              loading={saveTotal.isPending}
              onClick={() => saveTotal.mutate()}
            >
              Сохранить всё ({good ?? 0} шт)
            </Button>
            {totalAvailable > 0 && (
              <Button size="small" type="link" style={{ padding: 0 }} onClick={() => setGood(totalAvailable)}>
                Подставить доступное ({totalAvailable} шт)
              </Button>
            )}
          </div>
        </div>
      )}

      {/* Разделение по принципиально важным параметрам для участка */}
      <div style={{ borderTop: "1px solid #f0f0f0", paddingTop: 4 }}>
        <Button
          size="small"
          type="text"
          style={{ padding: 0, fontSize: 12, color: "#1890ff", fontWeight: 500 }}
          onClick={() => setShowGroups(!showGroups)}
        >
          {showGroups ? "▲ Скрыть параметры участка" : `▼ Разбить по параметрам участка (${groups.length} групп)`}
        </Button>

        {showGroups && (
          <div style={{ marginTop: 8, display: "grid", gap: 6 }}>
            {/* Панель массовой сдачи по параметрам участка */}
            <div
              style={{
                background: filledGroups.length > 0 ? "#e6f7ff" : "#fafafa",
                border: `1px solid ${filledGroups.length > 0 ? "#91d5ff" : "#e8e8e8"}`,
                borderRadius: 6,
                padding: "8px 10px",
                display: "flex",
                flexDirection: "column",
                gap: 6,
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 6 }}>
                <div style={{ fontSize: 12 }}>
                  <b>Сдача по параметрам:</b>{" "}
                  {filledGroups.length > 0 ? (
                    <span style={{ color: "#096dd9" }}>
                      заполнено {filledGroups.length} из {groups.length} групп ({totalFilledGood} годн.
                      {totalFilledDefect ? `, брак: ${totalFilledDefect}` : ""})
                    </span>
                  ) : (
                    <span style={{ color: "#8c8c8c" }}>введите количества в нужные группы ниже</span>
                  )}
                </div>
                <Space size={6}>
                  <Button
                    size="small"
                    type="link"
                    style={{ padding: 0, fontSize: 11 }}
                    onClick={() => {
                      const allLeft: Record<string, { good: number | null; defect: number | null }> = {};
                      for (const g of groups) {
                        if (g.available > 0) {
                          allLeft[g.key] = { good: g.available, defect: null };
                        }
                      }
                      setGroupInputs(allLeft);
                    }}
                  >
                    всё доступное
                  </Button>
                  {filledGroups.length > 0 && (
                    <Button
                      size="small"
                      type="link"
                      danger
                      style={{ padding: 0, fontSize: 11 }}
                      onClick={() => setGroupInputs({})}
                    >
                      очистить
                    </Button>
                  )}
                </Space>
              </div>

              <Button
                size="middle"
                type="primary"
                disabled={!isFilledValid}
                loading={saveAllGroups.isPending}
                onClick={() => saveAllGroups.mutate()}
                style={{
                  width: "100%",
                  fontWeight: 600,
                }}
              >
                {filledGroups.length > 0
                  ? `Сдать все заполненные (${filledGroups.length} групп · ${totalFilledGood} шт)`
                  : "Сдать все заполненные группы"}
              </Button>
            </div>

            <div style={{ maxHeight: "min(440px, 48dvh)", overflowY: "auto", display: "grid", gap: 6, paddingRight: 2 }}>
              {groups.map((g) => {
                const inp = groupInputs[g.key] || {};
                const isGroupFilled = (inp.good ?? 0) > 0 || (inp.defect ?? 0) > 0;
                const gValid = isGroupFilled && (!(inp.defect ?? 0) || !!inp.reason || !!reason);
                return (
                  <div
                    key={g.key}
                    style={{
                      background: isGroupFilled ? "#f0f9ff" : "#fafafa",
                      border: `1px solid ${isGroupFilled ? "#91d5ff" : "#e8e8e8"}`,
                      borderRadius: 6,
                      padding: 8,
                    }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 0 }}>
                        <DecorThumbnail decor={g.title} size={20} />
                        <span style={{ fontWeight: 600, fontSize: 12 }}>{g.title}</span>
                      </div>
                      <Tag color={g.good >= g.plan ? "green" : g.available > 0 ? "blue" : "orange"} style={{ margin: 0, fontSize: 11, flexShrink: 0 }}>
                        Сдано {g.good}/{g.plan} · осталось {r2(Math.max(0, g.plan - g.good))}
                      </Tag>
                    </div>
                    {g.good < g.plan && (
                      <div style={{ fontSize: 12 }}>
                        {inputPreview.isSuccess ? `Доступно к сдаче: ${g.available} шт.` :
                          inputPreview.isError ? "Доступность неизвестна" : "Проверяем доступность…"}
                      </div>
                    )}
                    {g.subtitle && (
                      <Typography.Text type="secondary" style={{ fontSize: 11, display: "block", marginBottom: 6 }}>
                        {g.subtitle}
                      </Typography.Text>
                    )}

                    <Space size={6} wrap style={{ marginTop: 4 }}>
                      <InputNumber
                        size="small"
                        min={0}
                        placeholder={g.available > 0 ? `годно (до ${g.available})` : "годно"}
                        value={inp.good}
                        onChange={(v) =>
                          setGroupInputs((prev) => ({
                            ...prev,
                            [g.key]: { ...(prev[g.key] || {}), good: v },
                          }))
                        }
                        style={{ width: 140 }}
                      />
                      <InputNumber
                        size="small"
                        min={0}
                        placeholder="брак"
                        value={inp.defect}
                        onChange={(v) =>
                          setGroupInputs((prev) => ({
                            ...prev,
                            [g.key]: { ...(prev[g.key] || {}), defect: v },
                          }))
                        }
                        style={{ width: 70 }}
                      />
                      <Button
                        size="small"
                        type="default"
                        disabled={!gValid || (inp.good ?? 0) + (inp.defect ?? 0) > g.available}
                        loading={saveGroup.isPending}
                        onClick={() => saveGroup.mutate(g.key)}
                      >
                        Сдать
                      </Button>
                      {g.available > 0 && (
                        <Button
                          size="small"
                          type="link"
                          style={{ padding: 0, fontSize: 11 }}
                          onClick={() =>
                            setGroupInputs((prev) => ({
                              ...prev,
                              [g.key]: { ...(prev[g.key] || {}), good: g.available },
                            }))
                          }
                        >
                          все {g.available}
                        </Button>
                      )}
                    </Space>

                    {(inp.defect ?? 0) > 0 && (
                      <div style={{ marginTop: 6 }}>
                        <Select
                          size="small"
                          placeholder="причина брака для этой группы"
                          style={{ width: "100%" }}
                          value={inp.reason || reason}
                          onChange={(v) =>
                            setGroupInputs((prev) => ({
                              ...prev,
                              [g.key]: { ...(prev[g.key] || {}), reason: v },
                            }))
                          }
                          options={reasons.map((r) => ({ value: r.code, label: r.name }))}
                          showSearch
                          optionFilterProp="label"
                        />
                      </div>
                    )}
                  </div>
                );
              })}

              {groups.length > 3 && (
                <Button
                  size="middle"
                  type="primary"
                  disabled={!isFilledValid}
                  loading={saveAllGroups.isPending}
                  onClick={() => saveAllGroups.mutate()}
                  style={{ width: "100%", marginTop: 4, fontWeight: 600 }}
                >
                  {filledGroups.length > 0
                    ? `Сдать все заполненные (${filledGroups.length} групп · ${totalFilledGood} шт)`
                    : "Сдать все заполненные группы"}
                </Button>
              )}
            </div>
          </div>
        )}
      </div>
    </Space>
  );
}
