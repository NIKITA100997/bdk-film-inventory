import { matrixScope, orderIdsForFlow } from "./monitor/orderFlowScope";
import { useEffect, useMemo, useState } from "react";
import QueryBoundary from "../../../components/QueryBoundary";
import { Button, Card, Empty, Segmented, Space, Tooltip } from "antd";
import { DownloadOutlined, FullscreenExitOutlined, FullscreenOutlined, PrinterOutlined, ReloadOutlined } from "@ant-design/icons";
import PrintTasksModal, { type PrintableTask } from "./PrintTasksModal";
import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import dayjs from "dayjs";
import { getProductionMonitor, type MonitorRow } from "../../../api/productionMonitor";
import { DIRECTIONS } from "../../../utils/itemAttrs";
import { exportToExcel } from "../../../utils/excel";
import { useTabTitle } from "../../../layout/tabTitle";
import { usePersistentState } from "../../../hooks/usePersistentState";
import { useAuth } from "../../../auth/AuthContext";
import { hasPerm } from "../../../auth/permissions";
import OrdersView, { buildLines } from "./monitor/OrdersView";
import AreasView from "./monitor/AreasView";
import PrepView from "./monitor/PrepView";
import DefectHub from "./monitor/DefectHub";
import MonitorFilterBar, { type StatusFilter } from "./monitor/MonitorFilterBar";
import TaskCardDrawer from "./TaskCardDrawer";
import OrderCardModal from "./OrderCardModal";

// Вид продукции: у дверей, погонажа и панелей свои этапы
const PRODUCTS = ["shield", "tsarg", "trim", "panel", "other"] as const;
const productOf = (r: Pick<MonitorRow, "direction">) => (r.direction && (PRODUCTS as readonly string[]).includes(r.direction) ? r.direction : "other");
const productLabel = (p: string) => (p === "other" ? "Прочее" : DIRECTIONS[p] ?? p);
const norm = (s: string) => s.toLowerCase().replace(/ё/g, "е");
type View = "orders" | "areas" | "prep" | "defects";

export default function ProductionMonitor() {
  useTabTitle("Монитор производства");
  const { user } = useAuth();
  const [params, setParams] = useSearchParams();
  const [showDone, setShowDone] = usePersistentState("monitor.showDone", false);
  const [savedView, setSavedView] = usePersistentState<View>("monitor.view", "orders");
  const [savedProduct, setSavedProduct] = usePersistentState<string>("monitor.product", "shield");
  const [savedArea, setSavedArea] = usePersistentState<string | undefined>("monitor.area", undefined);
  const rawView = (params.get("view") as string) ?? savedView;
  const view: View = rawView === "prod_orders" ? "areas" : (rawView as View) || "orders";
  const area = params.get("area") ?? savedArea;

  useEffect(() => {
    if (params.get("view") === "prod_orders") {
      set({ view: "areas" });
    }
    if ((savedView as string) === "prod_orders") {
      setSavedView("areas");
    }
  }, [params, savedView, setSavedView]);

  const [q, setQ] = useState("");
  const orderIds = [...new Set(params.getAll("order_id").map(Number)
    .filter((id) => Number.isSafeInteger(id) && id > 0))];
  const setOrderIds = (ids: number[]) => {
    setParams((current) => {
      const next = new URLSearchParams(current);
      next.delete("order_id");
      for (const id of ids) next.append("order_id", String(id));
      return next;
    }, { replace: true });
  };
  const [selectedSeries, setSelectedSeries] = useState<string[]>([]);
  const [dateRange, setDateRange] = useState<[dayjs.Dayjs | null, dayjs.Dayjs | null] | null>(null);
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [isFullscreen, setIsFullscreen] = useState(false);
  const requestedTask = Number(params.get("task"));
  const taskId = Number.isSafeInteger(requestedTask) && requestedTask > 0 ? requestedTask : null;
  const [orderCardId, setOrderCardId] = useState<number | null>(null);
  const [printOpen, setPrintOpen] = useState(false);

  useEffect(() => {
    if (!isFullscreen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !taskId && !orderCardId && !printOpen) {
        setIsFullscreen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [isFullscreen, taskId, orderCardId, printOpen]);

  const includePreparation = view === "prep" || view === "orders";
  const requestOrderIds = includePreparation ? [...orderIds].sort((a, b) => a - b) : [];
  const query = useQuery({
    queryKey: ["production-monitor", showDone, includePreparation, requestOrderIds],
    queryFn: ({ signal }) => getProductionMonitor(showDone, includePreparation, signal, requestOrderIds),
    placeholderData: (previous) => previous,
    enabled: view !== "defects",
    refetchInterval: 120_000,
  });
  const data = query.data;

  const set = (next: Record<string, string | undefined>) => {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(next)) (v == null ? p.delete(k) : p.set(k, v));
    setParams(p, { replace: true });
  };

  const openTask = (id: number) => set({ task: String(id) });

  const directions = data?.directions?.map((direction) => productOf({ direction }))
    ?? data?.rows.map(productOf) ?? [];
  const products = PRODUCTS.filter((p) => directions.includes(p));
  const product = params.get("product") ?? (view === "areas" ? "all" : savedProduct);
  const productOk = view === "prep" || product === "all" || !products.length ? null : products.includes(product as never) ? product : products[0];

  const orderMap = useMemo(() => new Map((data?.orders ?? []).map((o) => [o.id, o])), [data?.orders]);

  const rows = useMemo(() => {
    const needle = norm(q.trim());
    const all = data?.rows ?? [];
    const scoped = view === "orders" ? matrixScope(all, !showDone) : all;
    const working = view === "orders" && statusFilter !== "all" ? orderIdsForFlow(all, true) : null;
    return scoped.filter((r) => {
      // 1. Фильтр направления
      if (productOk && productOf(r) !== productOk) return false;

      // 2. Фильтр по выбранным заказам
      if (orderIds.length > 0 && !orderIds.includes(r.order_id ?? 0)) return false;

      // 2b. Фильтр по серии / изделию
      if (selectedSeries.length > 0) {
        const matches = selectedSeries.some((val) => {
          if (val.startsWith("series:")) {
            const ser = val.slice(7).toLowerCase();
            const rSer = (r.series ?? "").toLowerCase();
            if (rSer.includes(ser)) return true;
            return (r.source_orders ?? []).some((src) => (src.series ?? "").toLowerCase().includes(ser));
          } else if (val.startsWith("item:")) {
            const itm = val.slice(5).toLowerCase();
            const pos = (r.position ?? "").toLowerCase();
            const src = (r.source ?? "").toLowerCase();
            return pos.includes(itm) || src.includes(itm);
          }
          return false;
        });
        if (!matches) return false;
      }

      // 3. Фильтр по диапазону дат отгрузки заказа
      if (dateRange && dateRange[0] && dateRange[1] && r.order_id) {
        const order = orderMap.get(r.order_id);
        if (order?.ship_date) {
          const ship = dayjs(order.ship_date);
          if (ship.isBefore(dateRange[0], "day") || ship.isAfter(dateRange[1], "day")) {
            return false;
          }
        }
      }

      // 4. Быстрый фильтр по статусу строки
      if (statusFilter === "in_work") {
        if (working ? !working.has(r.order_id ?? -1) : r.closed || r.good >= r.plan) return false;
      } else if (statusFilter === "urgent") {
        if (working ? !working.has(r.order_id ?? -1) : r.closed || r.good >= r.plan) return false;
        if (!r.order_id) return false;
        const order = orderMap.get(r.order_id);
        if (!order?.ship_date) return false;
        const ship = dayjs(order.ship_date);
        const daysLeft = ship.diff(dayjs(), "day");
        if (daysLeft > 2) return false;
      } else if (statusFilter === "deficit") {
        const hasDeficit = (r.film_deficit_m ?? 0) > 0 || r.film_status === "partial" || r.film_status === "none";
        if (!hasDeficit) return false;
      }

      // 5. Текстовый поиск по всем ключевым полям
      if (needle) {
        const orderName = r.order_id ? orderMap.get(r.order_id)?.name ?? "" : "";
        const searchPool = [
          r.invoice_no ?? "",
          r.series ?? "",
          orderName,
          ...(r.source_orders ?? []).map((src) => `${src.invoice_no ?? ""} ${src.series}`),
          r.color ?? "",
          r.color_name ?? "",
          r.mat_name ?? "",
          r.source ?? "",
          r.position,
          r.task_name ?? "",
          r.operation ?? "",
        ];
        if (!searchPool.some((s) => norm(s).includes(needle))) return false;
      }

      return true;
    });
  }, [data, productOk, orderIds, selectedSeries, dateRange, statusFilter, q, orderMap, view, showDone]);

  const printableTasks = useMemo(() => {
    const map = new Map<number, PrintableTask>();
    const areaMap = new Map((data?.areas ?? []).map((a) => [a.code, a.name]));
    for (const r of rows) {
      if (r.task_id && !r.closed) {
        map.set(r.task_id, { id: r.task_id, area: r.area, area_name: areaMap.get(r.area) ?? r.area });
      }
    }
    return [...map.values()];
  }, [rows, data?.areas]);

  const orderOptions = useMemo(() => {
    const ids = new Set((data?.rows ?? []).filter((r) => !productOk || productOf(r) === productOk).map((r) => r.order_id ?? 0));
    return (data?.orders ?? [])
      .filter((o) => o.has_lines !== false && (o.directions
        ? !productOk || o.directions.some((direction) => productOf({ direction }) === productOk)
        : ids.has(o.id)))
      .map((o) => ({
        value: o.id,
        label: `№${o.id} «${o.name}»${o.ship_date ? ` · отгрузка ${dayjs(o.ship_date).format("DD.MM")}` : ""}`,
      }));
  }, [data, productOk]);

  const itemOrSeriesOptions = useMemo(() => {
    const seriesSet = new Set<string>();
    const itemSet = new Set<string>();
    for (const r of data?.rows ?? []) {
      if (productOk && productOf(r) !== productOk) continue;
      if (r.series && r.series.trim()) {
        r.series.split(",").forEach((s) => {
          const t = s.trim();
          if (t) seriesSet.add(t);
        });
      }
      for (const src of r.source_orders ?? []) {
        if (src.series && src.series.trim()) {
          seriesSet.add(src.series.trim());
        }
      }
      if (r.order_line_id != null && !r.part_id && r.position) {
        // Извлекаем базовое имя изделия без размера (например, "Дверь щитовая Г-40")
        const cleanName = r.position.replace(/\s*\d{3,4}\s*[хx*×]\s*\d{3,4}.*$/i, "").trim();
        if (cleanName && cleanName.length > 2) itemSet.add(cleanName);
      }
    }
    const seriesList = Array.from(seriesSet).sort((a, b) => a.localeCompare(b, "ru"));
    const itemsList = Array.from(itemSet).sort((a, b) => a.localeCompare(b, "ru"));

    const groups: { label: string; options: { value: string; label: string }[] }[] = [];
    if (seriesList.length > 0) {
      groups.push({
        label: `Серии (${seriesList.length})`,
        options: seriesList.map((s) => ({ value: `series:${s}`, label: s })),
      });
    }
    if (itemsList.length > 0) {
      groups.push({
        label: `Изделия (${itemsList.length})`,
        options: itemsList.map((it) => ({ value: `item:${it}`, label: it })),
      });
    }
    return groups;
  }, [data, productOk]);

  const exportOrders = () => {
    const { lines, ops } = buildLines(rows, data?.orders ?? [], data?.areas ?? []);
    const out = lines.map((l) => {
      const rec: Record<string, string | number> = {
        order: l.order_name,
        launch: l.launch ? dayjs(l.launch).format("DD.MM.YYYY") : "",
        invoice: l.invoice,
        series: l.series,
        size: l.size,
        color: l.color,
        name: l.source,
        qty: l.qty,
        left: l.left,
        pf: `${l.pf.readySets}/${l.pf.totalSets}`,
      };
      ops.forEach((op, i) => {
        const rs = l.ops[op] ?? [];
        rec[`op${i}`] = rs.length ? rs.reduce((s, r) => s + (r.closed ? r.plan : Math.min(r.good, r.plan)), 0) : "";
      });
      return rec;
    });
    exportToExcel(
      `Монитор ${productOk ? productLabel(productOk) : ""} ${dayjs().format("DD.MM.YYYY")}`,
      out,
      [
        { key: "order", header: "Заказ" },
        { key: "launch", header: "Дата запуска" },
        { key: "invoice", header: "№ счёта" },
        { key: "series", header: "Серия" },
        { key: "size", header: "Размер" },
        { key: "color", header: "Цвет" },
        { key: "name", header: "Наименование" },
        { key: "qty", header: "Кол-во" },
        { key: "left", header: "Осталось" },
        { key: "pf", header: "Готовность п/ф (компл)" },
        ...ops.map((op, i) => ({ key: `op${i}`, header: op })),
      ],
      [`Монитор производства — ${productOk ? productLabel(productOk) : "все"}, ${dayjs().format("DD.MM.YYYY HH:mm")}`],
    );
  };

  const containerStyle: React.CSSProperties = isFullscreen
    ? {
        position: "fixed",
        inset: 0,
        zIndex: 100,
        backgroundColor: "#f5f5f5",
        padding: "10px 16px",
        overflowY: "auto",
        height: "100vh",
        width: "100vw",
      }
    : { width: "100%" };

  return (
    <div style={containerStyle}>
      <Space orientation="vertical" size="small" style={{ width: "100%" }}>
        {/* Компактная панель режимов и глобальных действий */}
        <Card size="small" bodyStyle={{ padding: "8px 12px" }}>
          <Space wrap size={[10, 8]} style={{ width: "100%", justifyContent: "space-between" }}>
            <Space wrap size={[10, 8]}>
              <Segmented
                value={view}
                onChange={(v) => {
                  setSavedView(v as View);
                  set({ view: v as string });
                }}
                options={[
                  { label: "Матрица заказов", value: "orders" },
                  { label: "Участки и заказы", value: "areas" },
                  { label: "Подготовка к склейке", value: "prep" },
                  { label: "Брак и замена", value: "defects" },
                ]}
              />

              {products.length > 0 && view !== "prep" && view !== "defects" && (
                <Segmented
                  value={productOk ?? "all"}
                  onChange={(v) => {
                    if (v !== "all") setSavedProduct(v as string);
                    set({ product: v as string });
                  }}
                  options={[
                    ...(view === "areas" ? [{ label: "Все", value: "all" }] : []),
                    ...products.map((p) => ({ label: productLabel(p), value: p })),
                  ]}
                />
              )}
            </Space>

            <Space size={6} wrap>
              <Tooltip title={isFullscreen ? "Выйти из полноэкранного режима" : "Развернуть монитор на весь экран для удобного обзора"}>
                <Button
                  icon={isFullscreen ? <FullscreenExitOutlined /> : <FullscreenOutlined />}
                  type={isFullscreen ? "primary" : "default"}
                  onClick={() => setIsFullscreen(!isFullscreen)}
                >
                  {isFullscreen ? "Обычный экран" : "Во весь экран"}
                </Button>
              </Tooltip>

              <Button icon={<ReloadOutlined />} loading={query.isFetching} onClick={() => query.refetch()}>
                Обновить
              </Button>

              {view === "orders" && (
                <Button icon={<DownloadOutlined />} disabled={!rows.length} onClick={exportOrders}>
                  Excel
                </Button>
              )}

              <Button
                icon={<PrinterOutlined />}
                disabled={!printableTasks.length}
                onClick={() => setPrintOpen(true)}
                title="Пакетная печать нарядов"
              >
                Печать нарядов {printableTasks.length ? `(${printableTasks.length})` : ""}
              </Button>
            </Space>
          </Space>
        </Card>

        {/* Фильтры и поиск — отображаются прямо над таблицами монитора */}
        {(() => {
          const filterBarNode = (
            <MonitorFilterBar
              q={q}
              onSearchChange={setQ}
              statusFilter={statusFilter as StatusFilter}
              onStatusFilterChange={setStatusFilter}
              showDone={showDone}
              onShowDoneChange={setShowDone}
              orderIds={orderIds}
              onOrderIdsChange={setOrderIds}
              orderOptions={orderOptions}
              selectedSeries={selectedSeries}
              onSelectedSeriesChange={setSelectedSeries}
              itemOrSeriesOptions={itemOrSeriesOptions}
              dateRange={dateRange}
              onDateRangeChange={setDateRange}
            />
          );

          if (view === "defects") return <DefectHub onOpenTask={openTask} />;
          if (!data) return <QueryBoundary query={query} title="Не удалось загрузить монитор производства">
            <Empty description="Нет заданий для отображения в мониторе" />
          </QueryBoundary>;
          if (rows.length === 0 && (view !== "orders" || data.orders.length === 0)) return <>{filterBarNode}<Empty description={data.rows.length
            ? "По выбранным фильтрам нет заданий" : "Нет заданий для отображения в мониторе"} /></>;

          if (view === "prep") {
            return (
              <PrepView
                rows={rows}
                orderRows={data.rows}
                orders={data.orders}
                areas={data.areas}
                hideDone={!showDone}
                onOpenTask={openTask}
                filterBar={filterBarNode}
              />
            );
          }

          if (view === "orders") {
            return (
              <OrdersView
                orderRows={data.rows}
                rows={rows}
                orders={data.orders}
                areas={data.areas}
                onOpenTask={openTask}
                filterBar={filterBarNode}
              />
            );
          }

          return (
            <AreasView
              rows={rows}
              orders={data.orders}
              areas={data.areas}
              area={area ?? undefined}
              onArea={(code) => {
                setSavedArea(code);
                set({ area: code });
              }}
              hideDone={!showDone}
              onOpenTask={openTask}
              onOpenOrder={setOrderCardId}
              filterBar={filterBarNode}
            />
          );
        })()}

        {/* Просторная карточка задания для начальника производства */}
        <TaskCardDrawer
          taskId={taskId}
          onClose={() => {
            set({ task: undefined });
            query.refetch();
          }}
          canManage={hasPerm(user, "production_tasks.manage")}
          canReport={hasPerm(user, "production_tasks.manage", "production_tasks.report")}
        />

        {/* Полная карточка заказа в виде удобного модального окна */}
        <OrderCardModal
          orderId={orderCardId}
          onClose={() => {
            setOrderCardId(null);
            query.refetch();
          }}
          canManage={hasPerm(user, "production_tasks.manage")}
        />

        {printOpen && (
          <PrintTasksModal
            tasks={printableTasks}
            title={orderIds.length === 1 ? `Наряды заказа №${orderIds[0]}` : `Наряды цеха (${printableTasks.length} заданий)`}
            onClose={() => setPrintOpen(false)}
          />
        )}
      </Space>
    </div>
  );
}
