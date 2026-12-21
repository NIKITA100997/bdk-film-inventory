import { Result } from "antd";
import { Link, Navigate, Routes, Route, useLocation } from "react-router-dom";
import Login from "./pages/Login";
import AppLayout from "./layout/AppLayout";
import { RequireAuth, RequirePermission } from "./auth/RoleGuard";
import { lazyPage } from "./utils/lazyPage";
import { RedirectToSection } from "./components/SectionTabs";
import { ITEM_VIEW_PERMISSIONS } from "./api/items";

const FilmWorkbench = lazyPage(() => import("./pages/desktop/FilmWorkbench"));
const Home = lazyPage(() => import("./pages/Home"));
const UnitCard = lazyPage(() => import("./pages/mobile/UnitCard"));
const PartUnitCard = lazyPage(() => import("./pages/mobile/PartUnitCard"));

const Stock = lazyPage(() => import("./pages/desktop/Stock"));
const MdfNorth = lazyPage(() => import("./pages/desktop/MdfNorth"));
const StockRedirect = lazyPage(() => import("./pages/desktop/Stock").then((m) => ({ default: m.StockRedirect })));
const Reports = lazyPage(() => import("./pages/desktop/Reports"));
const OrderPage = lazyPage(() => import("./pages/desktop/production/OrderPage"));
const PricesPage = lazyPage(() => import("./pages/desktop/PricesTab").then((m) => ({ default: m.PricesPage })));
const WarehouseTransfers = lazyPage(() => import("./pages/desktop/WarehouseTransfers"));
const Inventory = lazyPage(() => import("./pages/desktop/Inventory"));
const UserAdmin = lazyPage(() => import("./pages/desktop/UserAdmin"));
const RoleAdmin = lazyPage(() => import("./pages/desktop/RoleAdmin"));
const Purchasing = lazyPage(() => import("./pages/desktop/Purchasing"));
const SalesCalculator = lazyPage(() => import("./pages/desktop/SalesCalculator"));
const ProductionTasks = lazyPage(() => import("./pages/desktop/ProductionTasks"));
const Demand = lazyPage(() => import("./pages/desktop/production/Demand"));
const Settings = lazyPage(() => import("./pages/desktop/Settings"));
const Planning = lazyPage(() => import("./pages/desktop/Planning"));
const ProductionCalendar = lazyPage(() => import("./pages/desktop/production/ProductionCalendar"));
const Requests = lazyPage(() => import("./pages/desktop/Requests"));
const Nomenclature = lazyPage(() => import("./pages/desktop/Nomenclature"));
const ItemCard = lazyPage(() => import("./pages/desktop/ItemCard"));
const MaterialCardRedirect = lazyPage(() => import("./pages/desktop/ItemCard").then((m) => ({ default: m.MaterialCardRedirect })));
const PartCardRedirect = lazyPage(() => import("./pages/desktop/ItemCard").then((m) => ({ default: m.PartCardRedirect })));
const PeriodClosing = lazyPage(() => import("./pages/desktop/PeriodClosing"));
const Productivity = lazyPage(() => import("./pages/desktop/Productivity"));
const SearchPage = lazyPage(() => import("./pages/desktop/SearchPage"));
const ShipmentSchedule = lazyPage(() => import("./pages/desktop/ShipmentSchedule"));
const CustomerOrdersHub = lazyPage(() => import("./pages/desktop/customerOrders/CustomerOrdersHub"));
const PickRouteSheet = lazyPage(() => import("./pages/desktop/PickRouteSheet"));
const CustomerOrderPage = lazyPage(() => import("./pages/desktop/customerOrders/CustomerOrderPage"));
const ActionLog = lazyPage(() => import("./pages/desktop/ActionLog"));
const ExpressInventory = lazyPage(() => import("./pages/mobile/ExpressInventory"));

function LegacyFilmRedirect({ tab, extra = {} }: { tab: string; extra?: Record<string, string> }) {
  const location = useLocation();
  const params = new URLSearchParams(location.search);
  const kind = params.get("kind");
  if (kind === "pf" || kind === "material") {
    const stockKind = kind === "pf" ? "pf" : "materials";
    const stockTab = kind === "pf" && tab === "issue" ? "lots" : "items";
    return <Navigate to={`/stock?kind=${stockKind}&tab=${stockTab}`} replace state={location.state} />;
  }
  params.set("tab", tab);
  for (const [key, value] of Object.entries(extra)) params.set(key, value);
  return <Navigate to={`/film-operations?${params.toString()}`} replace state={location.state} />;
}

function LegacySupplyRedirect() {
  const location = useLocation();
  return <Navigate to="/stock?tab=requests" replace state={location.state} />;
}

function LegacyProductionMonitorRedirect() {
  const location = useLocation();
  const params = new URLSearchParams(location.search);
  params.set("tab", "monitor");
  return <Navigate to={`/production-tasks?${params.toString()}`} replace state={location.state} />;
}

/** Экраны программы внутри шапки и меню. Отдельным списком, чтобы каждая
 * рабочая вкладка (layout/WorkspaceTabs.tsx) могла отрисовать свой экран по
 * своему адресу, а открытые вкладки не пересоздавались при переключении. */
const appPageRoutes = (
  <>
    <Route path="/" element={<Home />} />

    {/* Плёнка имеет отдельный рабочий процесс; ПФ и материалы открываются из складских остатков. */}
    <Route path="/film-operations" element={<RequirePermission permissions={["units.issue", "units.receive", "units.return", "production_tasks.manage", "production_tasks.view", "reports.view"]}><FilmWorkbench /></RequirePermission>} />
    <Route path="/m/receive" element={<LegacyFilmRedirect tab="receive" />} />
    <Route path="/m/initial-stock" element={<LegacyFilmRedirect tab="receive" extra={{ mode: "nodoc" }} />} />
    {/* Старые адреса операций с плёнкой ведут в единый центр */}
    <Route path="/area-supply" element={<LegacySupplyRedirect />} />
    <Route path="/film-issue" element={<LegacyFilmRedirect tab="plan" />} />
    <Route path="/pick-route" element={<RequirePermission permissions={["units.issue", "production_tasks.view"]}><PickRouteSheet /></RequirePermission>} />
    <Route path="/m/issue" element={<LegacyFilmRedirect tab="issue" />} />
    <Route path="/blanks" element={<StockRedirect kind="film" tab="free" />} />
    <Route
      path="/m/unit-card"
      element={
        <RequirePermission
          permissions={["units.place", "units.writeoff", "units.split", "units.issue", "units.cut", "units.return"]}
        >
          <UnitCard />
        </RequirePermission>
      }
    />
    <Route
      path="/m/part-unit-card"
      element={
        <RequirePermission permissions={["part_units.manage", "part_units.view"]}>
          <PartUnitCard />
        </RequirePermission>
      }
    />
    {/* "Остатки"/"Карточка материала" видны любому аутентифицированному
    пользователю (как раньше ALL_ROLES) — /materials не пункт меню (8.1
    раздел бэклога доработок), вход только кликом по строке или сканом QR,
    поэтому доступ держим таким же широким, как у самого /stock. */}
    {/* Единые «Остатки» (плёнка и п/ф); старые адреса ведут сюда же. */}
    <Route path="/stock" element={<Stock />} />
    <Route path="/stock/mdf-north" element={<MdfNorth />} />
    <Route path="/search" element={<SearchPage />} />
    {/* 14.10: сроки и готовность — вкладками «Заказов клиентов» */}
    <Route path="/order-deadlines" element={<RedirectToSection to="/customer-orders" section="deadlines" />} />
    <Route
      path="/planning"
      element={
        <RequirePermission permissions={["production_tasks.manage", "production_tasks.view", "production_tasks.report", "plan.approve"]}>
          <Planning />
        </RequirePermission>
      }
    />
    {/* 14.10: планирование — одним пунктом; старые адреса ведут на вкладки */}
    <Route path="/weekly-plan" element={<RedirectToSection to="/planning" section="week" />} />
    <Route path="/planner" element={<RedirectToSection to="/planning" section="planner" />} />
    <Route
      path="/production-calendar"
      element={
        <RequirePermission permissions={["production_tasks.manage", "production_tasks.view"]}>
          <ProductionCalendar />
        </RequirePermission>
      }
    />
    <Route
      path="/customer-orders/:id"
      element={<RequirePermission permissions={["production_tasks.manage", "production_tasks.view", "production_tasks.report", "orders.request", "sales_calculator.view", "plan.approve"]}><CustomerOrderPage /></RequirePermission>}
    />
    <Route
      path="/customer-orders"
      element={<RequirePermission permissions={["production_tasks.manage", "production_tasks.view", "production_tasks.report", "orders.request", "sales_calculator.view", "plan.approve", "fg.ship"]}><CustomerOrdersHub /></RequirePermission>}
    />
    <Route
      path="/shipment-schedule"
      element={
        <RequirePermission permissions={["orders.request", "sales_calculator.view", "production_tasks.manage", "production_tasks.view"]}>
          <ShipmentSchedule />
        </RequirePermission>
      }
    />
    <Route path="/materials" element={<MaterialCardRedirect />} />
    {/* Раздел 6 плана «Детали/П/ф остатки» — сквозной ERP-справочник
    по всем доменам сразу, виден так же широко, как сам /stock (сам
    экран внутри уже сужает п/ф-часть по part_units.view/manage). */}
    <Route path="/general-stock" element={<Navigate to="/nomenclature?stock=1" replace />} />
    <Route path="/storage-places" element={<StockRedirect kind="all" tab="map" />} />

    <Route
      path="/reports"
      element={<RequirePermission permissions={["reports.view"]}><Reports /></RequirePermission>}
    />
    <Route path="/economics" element={<Navigate to="/reports?group=production" replace />} />
    <Route
      path="/defects"
      element={<Navigate to="/reports?group=defects" replace />}
    />
    {/* 14.10: журнал действий — это общий журнал движений («Остатки → Всё → Движения») */}
    <Route
      path="/action-log"
      element={
        <RequirePermission permissions={["reports.view", "units.correct", "units.writeoff", "users.manage"]}>
          <ActionLog />
        </RequirePermission>
      }
    />
    {/* "Стеллажи" видны всем (как "Остатки") — вкладка "Управление" внутри
    сама решает, показываться ли, по storage.manage. */}
    <Route path="/storage" element={<StockRedirect kind="film" tab="map" />} />
    <Route
      path="/warehouse-transfers"
      element={
        <RequirePermission permissions={["warehouse_transfers.manage"]}>
          <WarehouseTransfers />
        </RequirePermission>
      }
    />
    <Route
      path="/calc-settings"
      element={<Navigate to="/settings?tab=calc" replace />}
    />
    <Route
      path="/dictionaries"
      element={<Navigate to="/nomenclature?tab=dicts" replace />}
    />
    <Route
      path="/users"
      element={<RequirePermission permissions={["users.manage"]}><UserAdmin /></RequirePermission>}
    />
    <Route
      path="/roles"
      element={<RequirePermission permissions={["users.manage"]}><RoleAdmin /></RequirePermission>}
    />
    {/* 14.10: участки и линии — в «Настройках»; запросы — одним пунктом */}
    <Route path="/areas" element={<RedirectToSection to="/settings" section="areas" />} />
    {/* мои запросы — всем; ждущие решения — тем, кто подтверждает (проверяет сервер) */}
    <Route path="/requests" element={<Requests />} />
    <Route path="/action-requests" element={<RedirectToSection to="/requests" section="actions" />} />
    <Route
      path="/productivity"
      element={<RequirePermission permissions={["reports.view", "production_tasks.view", "production_tasks.manage"]}><Productivity /></RequirePermission>}
    />
    <Route
      path="/period-closing"
      element={<RequirePermission permissions={["period.manage"]}><PeriodClosing /></RequirePermission>}
    />
    <Route path="/deletion-requests" element={<RedirectToSection to="/requests" section="deletions" />} />
    <Route
      path="/label-template"
      element={<Navigate to="/settings?tab=label" replace />}
    />
    <Route
      path="/settings"
      element={<RequirePermission permissions={["labels.manage", "calc_settings.manage", "prices.manage", "users.manage", "production_tasks.manage"]}><Settings /></RequirePermission>}
    />
    <Route
      path="/inventory"
      element={<RequirePermission permissions={["inventory.manage", "part_units.count", "units.receive", "materials.manage", "production_tasks.manage", "part_units.manage", "fg.ship"]}><Inventory /></RequirePermission>}
    />
    <Route
      path="/inventory/express"
      element={<RequirePermission permissions={["inventory.manage", "part_units.count", "units.receive", "materials.manage", "production_tasks.manage", "part_units.manage", "fg.ship"]}><ExpressInventory /></RequirePermission>}
    />
    <Route path="/m/inventory" element={<Navigate to="/inventory/express" replace />} />
    <Route
      path="/production-tasks"
      element={
        <RequirePermission permissions={["production_tasks.manage", "production_tasks.view", "production_tasks.report", "reports.view"]}>
          <ProductionTasks />
        </RequirePermission>
      }
    />
    <Route path="/product-models" element={<Navigate to="/nomenclature?tab=models" replace />} />
    <Route path="/parts" element={<Navigate to="/nomenclature?kind=pf" replace />} />
    <Route
      path="/production-lines"
      element={
        <Navigate to="/areas?tab=lines" replace />
      }
    />
    <Route
      path="/prices"
      element={<RequirePermission permissions={["prices.view", "prices.manage"]}><PricesPage /></RequirePermission>}
    />
    <Route
      path="/nomenclature"
      element={
        <RequirePermission permissions={["materials.manage", "production_tasks.manage", "production_tasks.view", "part_units.manage", "part_units.view"]}>
          <Nomenclature />
        </RequirePermission>
      }
    />
    <Route
      path="/production-orders/:id"
      element={<RequirePermission permissions={["production_tasks.manage", "production_tasks.view", "production_tasks.report", "sales_calculator.view", "orders.request"]}><OrderPage /></RequirePermission>}
    />
    {/* заказы на производство — вкладкой раздела «Заказы» (28.10); ?order=ID сохраняется */}
    <Route path="/production-orders" element={<Navigate to="/production-tasks?tab=monitor&view=areas" replace />} />

    <Route
      path="/demand"
      element={
        <RequirePermission permissions={["production_tasks.manage", "production_tasks.view", "part_units.manage", "part_units.view", "units.issue", "purchasing.manage", "orders.request"]}>
          <Demand />
        </RequirePermission>
      }
    />
    <Route path="/pf-demand" element={<Navigate to="/demand?tab=pf" replace />} />
    <Route
      path="/roll-reconciliation"
      element={<LegacyFilmRedirect tab="reconciliation" extra={{ recon: "rolls" }} />}
    />
    <Route
      path="/area-tasks"
      element={<Navigate to="/production-tasks" replace />}
    />
    <Route path="/door-series" element={<Navigate to="/nomenclature?tab=types" replace />} />
    <Route path="/part-units" element={<StockRedirect kind="pf" tab="lots" />} />
    <Route
      path="/item/:id"
      element={
        <RequirePermission permissions={ITEM_VIEW_PERMISSIONS}>
          <ItemCard />
        </RequirePermission>
      }
    />
    <Route
      path="/part-card"
      element={
        <RequirePermission permissions={["part_units.manage", "part_units.view"]}>
          <PartCardRedirect />
        </RequirePermission>
      }
    />
    <Route path="/part-stock" element={<StockRedirect kind="pf" tab="items" />} />
    <Route path="/part-storage" element={<StockRedirect kind="pf" tab="map" />} />
    <Route
      path="/purchasing"
      element={<RequirePermission permissions={["purchasing.manage"]}><Purchasing /></RequirePermission>}
    />
    {/* 14.10: отгрузка — вкладкой «Заказов клиентов» */}
    <Route path="/shipments" element={<RedirectToSection to="/customer-orders" section="shipping" />} />
    <Route
      path="/production-monitor"
      element={
        <RequirePermission permissions={["production_tasks.manage", "production_tasks.view", "production_tasks.report", "reports.view"]}>
          <LegacyProductionMonitorRedirect />
        </RequirePermission>
      }
    />
    <Route path="/order-readiness" element={<RedirectToSection to="/customer-orders" section="readiness" />} />
    <Route
      path="/sales-calculator"
      element={<RequirePermission permissions={["sales_calculator.view"]}><SalesCalculator /></RequirePermission>}
    />
  </>
);

export default function AppRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route path="*" element={<Result status="404" title="Страница не найдена" extra={<Link to="/">На главную</Link>} />} />

      <Route
        element={
          <RequireAuth>
            <AppLayout pageRoutes={appPageRoutes} />
          </RequireAuth>
        }
      >
        {appPageRoutes}
      </Route>
    </Routes>
  );
}
