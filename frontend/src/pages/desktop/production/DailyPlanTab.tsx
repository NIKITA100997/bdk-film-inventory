import QueryBoundary from "../../../components/QueryBoundary";
import StripPoolAdjustModal from "../../../components/StripPoolAdjustModal";
import SmartBatchingModal from "./SmartBatchingModal";
import { ThunderboltOutlined } from "@ant-design/icons";
import { useState } from "react";
import NextStep, { scrollToId } from "../../../components/NextStep";
import ShopFloorHelpButton from "../../../components/ShopFloorHelpButton";
import { apiClient } from "../../../api/client";
import { Card, Collapse, Space, Typography, DatePicker, Button, Empty, Select, Progress, Segmented } from "antd";
import dayjs from "dayjs";
import { useQuery } from "@tanstack/react-query";
import ResponsiveTable from "../../../components/ResponsiveTable";
import UiBadge from "../../../components/UiBadge";
import { lineRequiresFilmUnit, lineFilmLabel, listActiveProductionTasks, type ProductionTask, type ProductionTaskLine } from "../../../api/production";
import { areaRequiresRoll, listAreas } from "../../../api/areas";
import { useAuth } from "../../../auth/AuthContext";
import ReportModal from "./ReportModal";
import TaskCardDrawer from "./TaskCardDrawer";
import FastReportPanel from "./fastReport/FastReportPanel";
import { listPlanSlots } from "../../../api/planning";
import { hasPerm } from "../../../auth/permissions";
import { rollNo } from "../../../utils/lotNo";

const isOpenProductionLine = (line: ProductionTaskLine) =>
  !line.is_closed && !line.production_closed && line.remaining_pieces > 0.001;

/** Рабочее место мастера участка. По умолчанию открыт быстрый отчёт с
 * поиском; общий список строк и сводка по заданиям доступны отдельными
 * режимами. Планировщик смены остаётся отдельным режимом для участков,
 * где он используется. Для просмотра от лица админа доступен выбор участка.
 * Раздел про просмотр от лица админа/без своего участка — у реального
 * мастера участок закреплён на аккаунте (user.area), но администратор
 * обычно логинится без привязки к участку и иначе никогда не увидит
 * ни эту, ни новую панель — добавлен выбор участка (viewArea) именно
 * для такого случая. */
export default function DailyPlanTab() {
  const { user } = useAuth();
  const canReport =
    !!user?.is_superuser ||
    !!user?.permissions.includes("production_tasks.manage") ||
    !!user?.permissions.includes("production_tasks.report");
  const canManage = hasPerm(user, "production_tasks.manage");
  const [selectedDate, setSelectedDate] = useState<dayjs.Dayjs>(dayjs());
  const [viewArea, setViewArea] = useState<string | null>(null);
  const [smartBatchingOpen, setSmartBatchingOpen] = useState(false);
  const [stationMode, setStationMode] = useState<"report" | "lines" | "tasks" | "plan">("report");
  const [reportCardTask, setReportCardTask] = useState<number | null>(null);
  const [reportTarget, setReportTarget] = useState<
    { taskId: number; line: ProductionTaskLine; assignmentId: number; area: string } | null
  >(null);
  const [adjustTarget, setAdjustTarget] = useState<{ line: ProductionTaskLine; area: string } | null>(null);

  const areasQuery = useQuery({ queryKey: ["areas"], queryFn: listAreas });
  const areaRequiresDailyPlan = (code: string) => areasQuery.data?.find((a) => a.code === code)?.requires_daily_plan ?? true;
  // Мастер с закреплённым участком всегда видит только свой; у
  // администратора участок не закреплён — тогда используем то, что он
  // выбрал вручную (по умолчанию "Все участки", как и раньше).
  const effectiveArea = user?.area ?? viewArea;

  const tasksQuery = useQuery({ queryKey: ["production-tasks", "active"], queryFn: listActiveProductionTasks });
  const tasks = (tasksQuery.data ?? []).filter((t) => (!effectiveArea || t.area === effectiveArea) && t.is_active);
  const openLines = tasks.reduce((n, t) => n + t.lines.filter(isOpenProductionLine).length, 0);

  const areaPicker = (
    <Space wrap align="center" style={{ width: "100%", justifyContent: "space-between" }}>
      <Space wrap align="center">
        {!user?.area && (
          <Select
            allowClear
            placeholder="Все участки"
            style={{ width: 260 }}
            value={viewArea ?? undefined}
            onChange={(v) => setViewArea(v ?? null)}
            options={(areasQuery.data ?? []).map((a) => ({ value: a.code, label: a.name }))}
          />
        )}
        {effectiveArea && (
          <Segmented
            value={stationMode}
            onChange={(v) => setStationMode(v as "report" | "lines" | "tasks" | "plan")}
            options={[
              { value: "report", label: "Быстрый отчёт" },
              { value: "lines", label: "Все строки" },
              { value: "tasks", label: "По заданиям" },
              ...(areaRequiresDailyPlan(effectiveArea) ? [{ value: "plan", label: "📅 Суточный план" }] : []),
            ]}
          />
        )}
      </Space>
      <Space wrap align="center">
        {effectiveArea && (
          <Button
            icon={<ThunderboltOutlined style={{ color: "#faad14" }} />}
            onClick={() => setSmartBatchingOpen(true)}
          >
            🎯 Оптимизация (Smart Batching)
          </Button>
        )}
        <ShopFloorHelpButton size="middle" />
      </Space>
    </Space>
  );

  if (effectiveArea && (stationMode !== "plan" || !areaRequiresDailyPlan(effectiveArea))) {
    if (!tasksQuery.data) return <QueryBoundary query={tasksQuery} title="Не удалось загрузить задания участка">{null}</QueryBoundary>;

  return (
      <Space orientation="vertical" size="large" style={{ width: "100%" }}>
        {areaPicker}
        <MasterNextStep area={effectiveArea} openLines={openLines} mode={stationMode === "report" ? "report" : "tasks"} />
        <div id="area-tasks">
          {stationMode === "report" ? (
            <>
              <div id="area-report">
                <FastReportPanel area={effectiveArea} allowLegacy onOpenTask={setReportCardTask} />
              </div>
              <TaskCardDrawer taskId={reportCardTask} onClose={() => setReportCardTask(null)} canManage={canManage} canReport={canReport} />
            </>
          ) : stationMode === "lines" ? (
            <AreaTaskLines tasks={tasks} canManage={canManage} canReport={canReport} />
          ) : (
            <AreaTasks tasks={tasks} canManage={canManage} canReport={canReport} />
          )}
        </div>
        <Collapse
          items={[
            { key: "plan", label: "План на день из планировщика", children: <PlanForDay area={effectiveArea} canReport={canReport} /> },
          ]}
        />
      
      <SmartBatchingModal
        open={smartBatchingOpen}
        onClose={() => setSmartBatchingOpen(false)}
        area={effectiveArea ?? ""}
        areaName={areasQuery.data?.find((a) => a.code === effectiveArea)?.name}
      />
</Space>
    );
  }

  const dateStr = selectedDate.format("YYYY-MM-DD");

  const dailyItems = tasks.flatMap((task) =>
    task.lines.flatMap((line) => {
      const lineAssignments = line.assignments?.filter((a) => a.date === dateStr) ?? [];
      if (lineAssignments.length === 0) return [];
      return lineAssignments.map((a) => ({
        task,
        line,
        assignment: a,
      }));
    }),
  );

  return (
    <Space orientation="vertical" size="large" style={{ width: "100%" }}>
      {areaPicker}
      {effectiveArea && (
        <MasterNextStep
          area={effectiveArea}
          openLines={openLines}
          mode="daily"
          isToday={selectedDate.isSame(dayjs(), "day")}
          planned={dailyItems.length}
          unreported={dailyItems.filter((r) => !r.assignment.produced_good_pieces && !r.assignment.defect_pieces).length}
          canManage={canManage}
        />
      )}
      {effectiveArea && <PlanForDay area={effectiveArea} canReport={canReport} />}
      {effectiveArea && <div id="area-tasks"><AreaTasks tasks={tasks} canManage={canManage} canReport={canReport} /></div>}
      <SmartBatchingModal
        open={smartBatchingOpen}
        onClose={() => setSmartBatchingOpen(false)}
        area={effectiveArea ?? ""}
        areaName={areasQuery.data?.find((a) => a.code === effectiveArea)?.name}
      />
      <Card
        id="area-daily"
        title={`📅 Суточный план участка на ${selectedDate.format("DD.MM.YYYY")}`}
        extra={
          <Space>
            <Typography.Text>Дата смены:</Typography.Text>
            <DatePicker value={selectedDate} onChange={(d) => d && setSelectedDate(d)} format="DD.MM.YYYY" allowClear={false} />
          </Space>
        }
      >
        {dailyItems.length === 0 ? (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={`На ${selectedDate.format("DD.MM.YYYY")} нет запланированных задач по линиям`}
          />
        ) : (
          <ResponsiveTable
            tableKey="daily-plan"
            allowViewSelection
            cardBreakpoint="xl"
            cardCollapsedColumns={["Деталь", "Плёнка (номенклатура)", "Штрипс", "Сотрудники линии", "№ рулона"]}
            stickyColumns={1}
            lockedColumns={["Модель / Задание"]}
            defaultHiddenColumns={["Деталь", "Плёнка (номенклатура)", "Штрипс", "Сотрудники линии"]}
            rowKey={(r) => `${r.line.id}-${r.assignment.id}`}
            dataSource={dailyItems}
            pagination={false}
            scroll={{ x: "max-content" }}
            columns={[
              { title: "Модель / Задание", render: (_, r) => r.task.product_model_name ?? r.task.name ?? `Задание №${r.task.id}` },
              { title: "Деталь", render: (_, r) => r.line.part_name ?? "—" },
              { title: "Линия", render: (_, r) => r.assignment.line_name },
              { title: "Плёнка (номенклатура)", render: (_, r) => lineFilmLabel(r.line) },
              {
                title: "Штрипс",
                render: (_, r) => (
                  <Space size={4} wrap>
                    <span>{r.line.strip_width_mm || r.line.width_mm} мм</span>
                    {r.line.area_strip_stock_m != null && r.line.area_strip_stock_m > 0 && (
                      <UiBadge color="green" title="Доступно в пуле штрипсов участка">в пуле {r.line.area_strip_stock_m} м</UiBadge>
                    )}
                    {r.line.film_deficit_m && r.line.film_deficit_m > 0 ? (
                      <UiBadge color="error" title="Овердрафт: списано в дефицит">дефицит -{r.line.film_deficit_m} м</UiBadge>
                    ) : null}
                    {r.line.material_id && r.line.color_id && <Button
                      size="middle"
                      type="default"
                      style={{ minHeight: 44, paddingInline: 12 }}
                      onClick={() => setAdjustTarget({ line: r.line, area: r.task.area })}
                      title="Экспресс-сверка остатка штрипсов в пуле"
                    >
                      Сверка
                    </Button>}
                  </Space>
                ),
              },
              { title: "План на день", render: (_, r) => <UiBadge color="blue">{r.assignment.quantity_pieces} шт</UiBadge> },
              { title: "Сотрудники линии", render: (_, r) => r.assignment.employee_names },
              {
                title: "Хорошие/Брак за день",
                render: (_, r) => (
                  <Space size={4}>
                    <UiBadge color="green">{r.assignment.produced_good_pieces} шт</UiBadge>
                    {r.assignment.defect_pieces > 0 && <UiBadge color="error">брак {r.assignment.defect_pieces} шт</UiBadge>}
                  </Space>
                ),
              },
              // Раздел про цифровой аналог "Ежедневки" (пилот: окутка
              // царговых) — колонки бумажного бланка, отсутствуют ("—")
              // для остальных участков, где рулон при отчёте не выбирают.
              { title: "№ рулона", render: (_, r) => r.assignment.material_unit_id ?? "—" },
              {
                title: "Получено метров",
                render: (_, r) => (r.assignment.issued_length_m != null ? `${r.assignment.issued_length_m} м` : "—"),
              },
              {
                title: "Расход плёнки за день",
                render: (_, r) =>
                  r.assignment.material_unit_id != null
                    ? `${((r.assignment.produced_good_pieces + r.assignment.defect_pieces) * r.line.length_m).toFixed(2)} м`
                    : "—",
              },
              {
                title: "Остаток метров",
                render: (_, r) => (r.assignment.remaining_length_m != null ? `${r.assignment.remaining_length_m} м` : "—"),
              },
              {
                title: "Действия",
                render: (_, r) =>
                  canReport && (
                    <Button
                      size="small"
                      onClick={() =>
                        setReportTarget({ taskId: r.task.id, line: r.line, assignmentId: r.assignment.id, area: r.task.area })
                      }
                    >
                      Отчитаться
                    </Button>
                  ),
              },
            ]}
          />
        )}
      </Card>

      {adjustTarget && (
        <StripPoolAdjustModal
          open={!!adjustTarget}
          onClose={() => setAdjustTarget(null)}
          area={adjustTarget.area}
          material={adjustTarget.line.material}
          materialId={adjustTarget.line.material_id}
          color={adjustTarget.line.color}
          colorId={adjustTarget.line.color_id}
          thicknessId={adjustTarget.line.thickness_id}
          stripWidthMm={adjustTarget.line.strip_width_mm || adjustTarget.line.width_mm}
          currentStockM={adjustTarget.line.area_strip_stock_m}
          deficitM={adjustTarget.line.film_deficit_m}
        />
      )}
      {reportTarget && (
        <ReportModal
          taskId={reportTarget.taskId}
          line={reportTarget.line}
          presetAssignmentId={reportTarget.assignmentId}
          requiresRoll={lineRequiresFilmUnit(reportTarget.line, areaRequiresRoll(areasQuery.data, reportTarget.area))}
          area={reportTarget.area}
          onClose={() => setReportTarget(null)}
        />
      )}
    
      <SmartBatchingModal
        open={smartBatchingOpen}
        onClose={() => setSmartBatchingOpen(false)}
        area={effectiveArea ?? ""}
        areaName={areasQuery.data?.find((a) => a.code === effectiveArea)?.name}
      />
</Space>
  );
}

/** План участка на день из планировщика (сроки заказов): что сделать
 * сегодня, включая просроченное с прошлых дней, и отчёт прямо из строки. */
function PlanForDay({ area, canReport }: { area: string; canReport: boolean }) {
  const [day, setDay] = useState<dayjs.Dayjs>(dayjs());
  const [reportTarget, setReportTarget] = useState<{ taskId: number; line: ProductionTaskLine } | null>(null);
  const isToday = day.isSame(dayjs(), "day");
  const slotsQuery = useQuery({
    queryKey: ["plan-slots", area, day.format("YYYY-MM-DD"), "master"],
    queryFn: () =>
      listPlanSlots({ area, date_from: day.format("YYYY-MM-DD"), date_to: day.format("YYYY-MM-DD"), include_earlier: isToday }),
  });
  const tasksQuery = useQuery({ queryKey: ["production-tasks", "active"], queryFn: listActiveProductionTasks });
  const areasQuery = useQuery({ queryKey: ["areas"], queryFn: listAreas });
  const lineById = new Map((tasksQuery.data ?? []).flatMap((t) => t.lines.map((l) => [l.id, { task: t, line: l }] as const)));
  const rows = slotsQuery.data ?? [];
  return (
    <Card
      size="small"
      title={`🗓 По плану на ${day.format("DD.MM.YYYY")}${isToday ? " (с просроченным)" : ""}`}
      extra={<DatePicker value={day} onChange={(d) => d && setDay(d)} format="DD.MM.YYYY" allowClear={false} />}
    >
      {rows.length === 0 ? (
        <Typography.Text type="secondary">На этот день по планировщику ничего не стоит.</Typography.Text>
      ) : (
        <ResponsiveTable
          tableKey="plan-for-day"
          lockedColumns={["Что"]}
          rowKey={(r) => `${r.id}`}
          dataSource={rows}
          pagination={false}
          size="small"
          scroll={{ x: "max-content" }}
          columns={[
            {
              title: "Что",
              render: (_, r) => (
                <span>
                  {r.what}
                  {r.operation && <Typography.Text type="secondary"> · {r.operation}</Typography.Text>}
                  {r.overdue && (
                    <span style={{ marginLeft: 6, fontSize: 11, background: "#fff1f0", color: "#cf1322", border: "1px solid #ffa39e", borderRadius: 3, padding: "0 4px" }}>
                      просрочено
                    </span>
                  )}
                </span>
              ),
            },
            { title: "Заказ", render: (_, r) => (r.order_id ? `№${r.order_id} «${r.order_name}»` : r.task_name) },
            { title: "План, шт", render: (_, r) => <b>{r.quantity}</b> },
            { title: "Сделано по строке", render: (_, r) => `${r.line_done} из ${r.line_plan}` },
            {
              title: "",
              render: (_, r) => {
                const hit = lineById.get(r.task_line_id);
                return (
                  canReport &&
                  hit && (
                    <Button size="small" type="primary" ghost onClick={() => setReportTarget({ taskId: hit.task.id, line: hit.line })}>
                      Отчитаться
                    </Button>
                  )
                );
              },
            },
          ]}
        />
      )}
      {reportTarget && (
        <ReportModal
          taskId={reportTarget.taskId}
          line={reportTarget.line}
          // Строка в плане на день — распределение по линиям не обязательно.
          requiresDailyPlan={false}
          requiresRoll={lineRequiresFilmUnit(reportTarget.line, areaRequiresRoll(areasQuery.data, area))}
          area={area}
          onClose={() => setReportTarget(null)}
        />
      )}
    </Card>
  );
}

/** Задания участка — открытые задания списком, клик открывает карточку
 * задания (строки, отчёт по заданию, п/ф под него, план, история). */
function AreaTasks({ tasks, canManage, canReport }: { tasks: ProductionTask[]; canManage: boolean; canReport: boolean }) {
  const [cardTask, setCardTask] = useState<number | null>(null);
  const rows = tasks.map((t) => {
    const plan = t.lines.reduce((s, l) => s + l.quantity_pieces, 0);
    const done = t.lines.reduce((s, l) => s + Math.min(l.produced_good_pieces, l.quantity_pieces), 0);
    return { t, plan, done };
  });
  return (
    <Card size="small" title={`Задания участка · ${rows.length}`}>
      {rows.length === 0 ? (
        <Typography.Text type="secondary">Открытых заданий нет.</Typography.Text>
      ) : (
        <ResponsiveTable
          cardBreakpoint="lg"
          cardTitleColumn="Задание"
          size="small"
          rowKey={(r) => r.t.id}
          pagination={rows.length > 10 ? { pageSize: 10, size: "small" } : false}
          dataSource={rows}
          scroll={{ x: "max-content" }}
          onRow={(r) => ({ onClick: () => setCardTask(r.t.id), style: { cursor: "pointer" } })}
          columns={[
            {
              title: "Задание",
              render: (_, r) => (
                <Space direction="vertical" size={4}>
                  <Typography.Text strong>№{r.t.id} · {r.t.name ?? r.t.product_model_name ?? "Задание"}</Typography.Text>
                  {r.t.for_task_id && <UiBadge color="purple">п/ф для задания №{r.t.for_task_id}</UiBadge>}
                  {r.t.external_order_ref && <Typography.Text type="secondary">Заказ клиента №{r.t.external_order_ref}</Typography.Text>}
                </Space>
              ),
            },
            { title: "Задание производства", render: (_, r) => (r.t.production_order_name ?? (r.t.production_order_id ? `№${r.t.production_order_id}` : "—")) },
            {
              title: "Сделано",
              render: (_, r) => (
                <Space size={8}>
                  <Progress percent={r.plan ? Math.round((r.done / r.plan) * 100) : 0} size="small" style={{ width: 100, margin: 0 }} />
                  <span>
                    {r.done} из {r.plan}
                  </span>
                </Space>
              ),
            },
            {
              title: "",
              render: (_, r) => <Button type="primary" ghost style={{ minHeight: 44 }} onClick={() => setCardTask(r.t.id)}>Открыть задание</Button>,
            },
          ]}
        />
      )}
      <TaskCardDrawer taskId={cardTask} onClose={() => setCardTask(null)} canManage={canManage} canReport={canReport} />
    </Card>
  );
}

/** Общий построчный вид открытой работы участка с цепочкой
 * заказ клиента → задание производства → задание участка → строка. */
function AreaTaskLines({ tasks, canManage, canReport }: { tasks: ProductionTask[]; canManage: boolean; canReport: boolean }) {
  const [cardTask, setCardTask] = useState<number | null>(null);
  const rows = tasks
    .flatMap((task) =>
      task.lines
        .filter(isOpenProductionLine)
        .map((line) => ({ task, line })),
    )
    .sort((a, b) =>
      (a.task.production_order_name ?? "").localeCompare(b.task.production_order_name ?? "", "ru") ||
      a.task.id - b.task.id ||
      (a.line.part_name ?? a.line.line_name).localeCompare(b.line.part_name ?? b.line.line_name, "ru"),
    );

  return (
    <Card size="small" title={`Строки участка · ${rows.length}`}>
      {rows.length === 0 ? (
        <Typography.Text type="secondary">Открытых строк заданий нет.</Typography.Text>
      ) : (
        <ResponsiveTable
          tableKey="my-area-task-lines"
          allowViewSelection
          cardBreakpoint="xl"
          cardTitleColumn="Строка задания"
          rowKey={(r) => r.line.id}
          dataSource={rows}
          pagination={rows.length > 20 ? { pageSize: 20, size: "small", showSizeChanger: true } : false}
          size="small"
          scroll={{ x: "max-content" }}
          onRow={(r) => ({ onClick: () => setCardTask(r.task.id), style: { cursor: "pointer" } })}
          columns={[
            {
              title: "Заказ клиента",
              render: (_, r) => r.task.external_order_ref ? `№${r.task.external_order_ref}` : "—",
            },
            {
              title: "Задание производства",
              render: (_, r) => r.task.production_order_name ?? (r.task.production_order_id ? `№${r.task.production_order_id}` : "—"),
            },
            {
              title: "Задание участка",
              render: (_, r) => (
                <Space direction="vertical" size={2}>
                  <Typography.Text strong>№{r.task.id} · {r.task.name ?? r.task.product_model_name ?? "Задание"}</Typography.Text>
                  {r.task.for_task_id && <UiBadge color="purple">п/ф для задания №{r.task.for_task_id}</UiBadge>}
                </Space>
              ),
            },
            {
              title: "Строка задания",
              render: (_, r) => (
                <Space direction="vertical" size={2}>
                  <Typography.Text strong>{r.line.part_name ?? r.line.line_name}</Typography.Text>
                  {r.line.operation_name && <Typography.Text type="secondary">{r.line.operation_name}</Typography.Text>}
                  {(r.line.invoice_no || r.line.source_invoices?.length) && (
                    <Typography.Text type="secondary">Счета: {r.line.invoice_no ?? r.line.source_invoices?.join(", ")}</Typography.Text>
                  )}
                </Space>
              ),
            },
            {
              title: "Плёнка и выдача",
              render: (_, r) => (
                <Space direction="vertical" size={2}>
                  <Typography.Text>{lineFilmLabel(r.line)}{r.line.strip_width_mm ? ` · штрипс ${r.line.strip_width_mm} мм` : ""}</Typography.Text>
                  {r.line.issued_units.length ? r.line.issued_units.map((unit) => (
                    <Typography.Text key={unit.id} type="secondary">
                      №{rollNo(unit.id)} · {unit.width_mm} мм · {unit.length_m} м
                    </Typography.Text>
                  )) : r.line.material ? <Typography.Text type="secondary">Рулон ещё не выдан</Typography.Text> : null}
                </Space>
              ),
            },
            {
              title: "Готово",
              render: (_, r) => {
                const planned = r.line.quantity_pieces;
                const done = Math.min(r.line.produced_good_pieces, planned);
                return (
                  <Space size={8}>
                    <Progress percent={planned ? Math.round(done / planned * 100) : 0} size="small" style={{ width: 90, margin: 0 }} />
                    <span>{done} из {planned}</span>
                  </Space>
                );
              },
            },
            {
              title: "",
              render: (_, r) => (
                <Button
                  type="primary"
                  ghost
                  style={{ minHeight: 44 }}
                  onClick={(event) => { event.stopPropagation(); setCardTask(r.task.id); }}
                >
                  Открыть задание
                </Button>
              ),
            },
          ]}
        />
      )}
      <TaskCardDrawer taskId={cardTask} onClose={() => setCardTask(null)} canManage={canManage} canReport={canReport} />
    </Card>
  );
}


/** «Что дальше» мастеру (28.10): сначала отставание участка, потом —
 * распределить смену или сдать отчёт; всё сдано — «готово». */
function MasterNextStep({
  area,
  openLines,
  mode,
  isToday = true,
  planned = 0,
  unreported = 0,
  canManage = false,
}: {
  area: string;
  openLines: number;
  mode: "tasks" | "daily" | "report";
  isToday?: boolean;
  planned?: number;
  unreported?: number;
  canManage?: boolean;
}) {
  const overdue = useQuery({
    queryKey: ["planning-overdue"],
    queryFn: async () => (await apiClient.get<{ area: string; since: string; overdue: number }[]>("/planning/overdue")).data,
    staleTime: 120_000,
    retry: false,
  });
  const mine = (overdue.data ?? []).filter((r) => r.area === area);
  if (mine.length) {
    const since = mine.map((r) => r.since).sort()[0];
    const qty = mine.reduce((n, r) => n + r.overdue, 0);
    return (
      <NextStep
        tone="warn"
        title={`Отстаёте: ${mine.length} строк, ${Math.round(qty)} шт — с ${dayjs(since).format("DD.MM")}`}
        text="План прошедших дней не сделан. Сделали, но не отчитались — сдайте отчёт; не успели — скажите начальнику цеха, он перенесёт."
        actionLabel={mode === "tasks" ? "К заданиям ↓" : "К отчёту ↓"}
        onAction={() => scrollToId(mode === "tasks" ? "area-tasks" : mode === "report" ? "area-report" : "area-daily")}
      />
    );
  }
  if (!openLines) return <NextStep tone="done" title="Открытых заданий нет" text="Новые появятся, когда начальник цеха запустит заказ." />;
  if (mode === "tasks")
    return (
      <NextStep tone="action" title={`Открытые строки: ${openLines}`} text="Откройте задание участка, чтобы увидеть строки заказа, материал и выданный штрипс. Отчёт вносится в карточке задания."
        actionLabel="К заданиям ↓" onAction={() => scrollToId("area-tasks")} />
    );
  if (mode === "report")
    return (
      <NextStep tone="action" title={`Открытых строк: ${openLines}`} text="Найдите нужную деталь через поиск и внесите быстрый отчёт прямо здесь."
        actionLabel="К быстрому отчёту ↓" onAction={() => scrollToId("area-report")} />
    );
  if (!isToday) return null;
  if (!planned)
    return canManage ? (
      <NextStep tone="action" title="Распределите смену на сегодня" text={`Открытых строк ${openLines} — разложите по линиям и людям, потом по ним сдаётся отчёт.`}
        actionLabel="К заданиям ↓" onAction={() => scrollToId("area-tasks")} />
    ) : (
      <NextStep tone="wait" title="На сегодня смена ещё не распределена" text="Распределяет начальник участка или цеха." />
    );
  if (unreported)
    return (
      <NextStep tone="action" title={`Сдайте отчёт: ${unreported} из ${planned} распределений без отчёта`} text="В суточном плане ниже — по каждой строке годные и брак."
        actionLabel="К суточному плану ↓" onAction={() => scrollToId("area-daily")} />
    );
  return <NextStep tone="done" title="Отчёт за сегодня сдан по всем распределениям" />;
}
