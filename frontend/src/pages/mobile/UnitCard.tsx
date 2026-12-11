import { useEffect, useState } from "react";
import { UiBadge } from "../../components/UiBadge";
import {
  Button,
  Card,
  Form,
  Grid,
  Input,
  InputNumber,
  Typography,
  Descriptions,
  Alert,
  List,
  Space,
  Modal,
  Select,
  Checkbox,
  Image,
  message,
  Popconfirm,
} from "antd";
import { ArrowLeftOutlined } from "@ant-design/icons";
import type { Dayjs } from "dayjs";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocation, useNavigate } from "react-router-dom";
import { skuPhotoUrl } from "../../api/dictionaries";
import { rub } from "../../utils/format";
import {
  getUnit,
  returnUnit,
  getReturnPreview,
  placeUnit,
  getUnitEvents,
  PRICE_SOURCE_LABEL,
  getUnitReconciliation,
  linkTaskLine,
  setLegacyTaskNote,
  restoreWriteOffUnit,
  printLabel,
  skuLabel,
  type MaterialUnit,
  type CuttingRecipeResponse,
} from "../../api/units";
import { suggestLocation, listWarehouses } from "../../api/storage";
import { addUnitToTransfer } from "../../api/warehouseTransfers";
import { askHomeStockOverride, homeStockBlockText, showHomeStockBlock } from "../../components/homeStockOverride";
import { listUsers } from "../../api/users";
import { areaRequiresRoll, listAreas } from "../../api/areas";
import { listWriteOffReasons } from "../../api/writeOffReasons";
import { listActiveProductionTasks, type ProductionTask, type ProductionTaskLine } from "../../api/production";
import QrScanButton from "../../components/QrScanButton";
import UnitReturnReportsHint from "../../components/UnitReturnReportsHint";
import ShopFloorHelpButton from "../../components/ShopFloorHelpButton";
import LocationSelect from "../../components/LocationSelect";
import LotOperationModal from "../../components/lotOps/LotOperationModal";
import { lotFromUnit, type LotOp } from "../../components/lotOps/lotOps";
import OccurredAtField from "../../components/OccurredAtField";
import CuttingForm from "../../components/CuttingForm";
import { LinkTaskLineForm, LegacyNoteModal } from "../../components/TaskLineLinkControls";
// Раздел про сверку рулонов в карточке единицы — ReportModal живёт в
// desktop/production (форма отчёта мастера сложная и уже проверена там,
// заводить второй экземпляр под мобильную карточку смысла нет: карточка
// единицы и так открывается и с десктопа, и с планшета/телефона).
import ReportModal from "../desktop/production/ReportModal";
import { toOccurredAtIso } from "../../utils/occurredAt";
import { useWarehouseFilter } from "../../hooks/useWarehouseFilter";
import { useAuth } from "../../auth/AuthContext";
import { apiErrorMessage } from "../../utils/apiError";
import { fmtDateTime } from "../../utils/dates";
import { rollNo } from "../../utils/lotNo";
import { hasPerm } from "../../auth/permissions";

type ActionKind = "place" | "cut" | "return" | "writeoff" | "transfer" | "adjust" | null;

// Раздел про аудит прав — раньше действия показывались по статусу единицы
// без единой проверки прав: с одним лишь units.place человек видел и мог
// нажать "Списать"/"Раскрой", получая отказ только в момент клика. Здесь —
// то же право, что реально проверяет каждый эндпоинт (units.py). "cut"
// (единая резка, раздел про объединение резки в одну форму) — особый
// случай, показывается если есть units.split ИЛИ units.cut, реальную
// проверку по факту запрошенных шагов делает сам бэкенд при отправке.
const actionPermissions: Record<Exclude<ActionKind, "cut" | null>, string> = {
  place: "units.place",
  return: "units.return",
  writeoff: "units.writeoff",
  transfer: "warehouse_transfers.manage",
  // Раздел про ревизию путей плёнки/п/ф — узкое право, отдельное от
  // остальных складских действий: формальная корректировка вместо
  // правки истории напрямую в БД, обычно доверяется только
  // админу/начальнику склада.
  adjust: "units.correct",
};

const statusLabels: Record<string, string> = {
  Принят: "Принят",
  На_хранении: "На хранении",
  Выдан_участку: "Выдан участку",
  Списан: "Списан",
};

function availableActions(unit: MaterialUnit): Exclude<ActionKind, null>[] {
  // Раздел про ревизию путей плёнки/п/ф — "Скорректировать" не завязана
  // на статус (можно поправить длину и На_хранении, и Выдан_участку),
  // кроме уже списанной единицы — там нечего "поправить", есть
  // отдельный процесс возврата из списания.
  if (unit.status === "Принят") return ["place", "adjust"];
  if (unit.status === "На_хранении") return ["cut", "place", "transfer", "writeoff", "adjust"];
  if (unit.status === "Выдан_участку") {
    return unit.area === "tselnolistovye_dveri" ? ["cut", "return", "adjust"] : ["return", "adjust"];
  }
  return [];
}

const actionLabels: Record<Exclude<ActionKind, null>, string> = {
  place: "Разместить / переместить",
  cut: "Резать",
  return: "Вернуть",
  writeoff: "Списать",
  transfer: "Отправить на другой склад",
  adjust: "Скорректировать",
};

export default function UnitCard() {
  const navigate = useNavigate();
  const location = useLocation();
  const qc = useQueryClient();
  const screens = Grid.useBreakpoint();
  const isPhone = !screens.sm;
  const { user } = useAuth();
  const hasPermission = (code: string) => !!user?.is_superuser || !!user?.permissions.includes(code);
  const canIssue = hasPermission("units.issue");
  const [unit, setUnit] = useState<MaterialUnit | null>(null);
  const [action, setAction] = useState<ActionKind>(null);
  // «Списать» и «Скорректировать» — единое окно операций (06.10)
  const [lotOp, setLotOp] = useState<LotOp | null>(null);
  // Раздел про единую форму резки — после резки может остаться несколько
  // ещё не размещённых "keep"-кусков (несколько ширин из остатка сразу);
  // разместить их предлагаем по очереди, один за другим, тем же приёмом,
  // что раньше был только для одного нового штрипса у splitMutation.
  const [placeQueue, setPlaceQueue] = useState<MaterialUnit[]>([]);
  const [scanForm] = Form.useForm<{ id: number }>();
  const [placeForm] = Form.useForm<{ location_code: string }>();
  const [returnForm] = Form.useForm<{
    actual_length_m: number;
    write_off: boolean;
    write_off_reason?: string;
    write_off_note?: string;
  }>();
  const returnWriteOff = Form.useWatch("write_off", returnForm);
  const [transferWarehouseId, setTransferWarehouseId] = useState<number>();
  // Раздел про сверку рулонов в карточке единицы — раньше карточка
  // показывала только "Выдан участку", без ответа на "по какому заданию,
  // на какую строку" и без действий "Привязать"/"Пометить старым"/"Ввести
  // отчёт" — они жили только в отдельной вкладке "Сверка" (и то только
  // для окутки царговых). Тот же приём здесь, но для любой единицы.
  const [linkOpen, setLinkOpen] = useState(false);
  const [legacyOpen, setLegacyOpen] = useState(false);
  const [reportTarget, setReportTarget] = useState<{ taskId: number; line: ProductionTaskLine } | null>(null);
  const canLinkTask = canIssue; // units.issue — то же право, что "Выдать участку"
  const canMarkLegacy = hasPermission("production_tasks.manage");
  const canSeePrice = hasPermission("prices.view") || hasPermission("prices.manage");

  const warehousesQuery = useQuery({ queryKey: ["warehouses"], queryFn: listWarehouses, staleTime: 5 * 60_000 });
  const activeWarehouses = (warehousesQuery.data ?? []).filter((w) => w.is_active);

  const usersQuery = useQuery({ queryKey: ["users"], queryFn: listUsers, staleTime: 5 * 60_000 });
  const writeOffReasonsQuery = useQuery({
    queryKey: ["write-off-reasons", "warehouse"],
    queryFn: () => listWriteOffReasons("warehouse"),
    staleTime: 5 * 60_000,
  });
  const areasQuery = useQuery({ queryKey: ["areas"], queryFn: listAreas, staleTime: 5 * 60_000 });
  const areaLabel = (code: string) => areasQuery.data?.find((a) => a.code === code)?.name ?? code;
  const areaOptions = (areasQuery.data ?? []).filter((a) => a.is_active).map((a) => ({ value: a.code, label: a.name }));
  // Раздел про перемещение между складами — выбор склада перед выбором
  // стеллажа (LocationSelect уже умеет фильтровать по warehouseId, просто
  // раньше сюда не передавался): один общий пикер для форм place/return,
  // т.к. активно только одно действие за раз (CuttingForm подбирает адрес
  // сама, без этого общего пикера).
  const { warehouseId: locationWarehouseId, setWarehouseId: setLocationWarehouseId, picker: warehousePicker } =
    useWarehouseFilter(() => placeForm.setFieldValue("location_code", undefined));
  const eventsQuery = useQuery({
    queryKey: ["unit-events", unit?.id],
    queryFn: () => getUnitEvents(unit!.id),
    enabled: !!unit,
  });

  const placeSuggestion = useQuery({
    queryKey: ["suggest-location", "place", unit?.material_sku.id, unit?.is_strip, locationWarehouseId],
    queryFn: () => suggestLocation({
      material_sku_id: unit!.material_sku.id, is_strip: unit!.is_strip, warehouse_id: locationWarehouseId,
    }),
    enabled: !!unit && action === "place",
  });
  const returnPreviewQuery = useQuery({
    queryKey: ["return-preview", unit?.id],
    queryFn: () => getReturnPreview(unit!.id),
    enabled: !!unit && action === "return",
  });

  // Раздел про сверку рулонов в карточке единицы — задание/строка + итоги
  // отчётов по единице, независимо от статуса (см. reconciliation_rows,
  // unit_id в app/api/units.py).
  const reconciliationQuery = useQuery({
    queryKey: ["unit-reconciliation", unit?.id],
    queryFn: () => getUnitReconciliation(unit!.id),
    enabled: !!unit,
  });
  // Полный список заданий — только когда реально нужен: чтобы найти
  // строку под "Ввести отчёт" или предложить выбор в модалке привязки.
  // Не грузим его на каждое открытие карточки единицы просто так.
  const tasksQuery = useQuery({
    queryKey: ["production-tasks", "active"],
    queryFn: listActiveProductionTasks,
    enabled: !!unit && (linkOpen || reconciliationQuery.data?.task_line_id != null),
    staleTime: 30_000,
  });
  const findLine = (taskLineId: number): { task: ProductionTask; line: ProductionTaskLine } | null => {
    for (const t of tasksQuery.data ?? []) {
      const l = t.lines.find((x) => x.id === taskLineId);
      if (l) return { task: t, line: l };
    }
    return null;
  };
  const taskOrderRef = (t: ProductionTask) => (t.external_order_ref ? `№${t.external_order_ref}` : t.name || `#${t.id}`);
  const openTasks = (tasksQuery.data ?? []).filter((t) => t.is_active);

  const showUndoToast = (text: string, onUndo: () => Promise<void>) => {
    const key = `undo-${Date.now()}`;
    message.open({
      key,
      type: "success",
      duration: 8,
      content: (
        <Space size={8}>
          <span>{text}</span>
          <Button
            size="small"
            type="link"
            style={{ padding: 0, height: "auto", fontWeight: 600 }}
            onClick={async () => {
              message.destroy(key);
              try {
                await onUndo();
              } catch (e) {
                message.error(apiErrorMessage(e, "Не удалось отменить"));
              }
            }}
          >
            Отменить
          </Button>
        </Space>
      ),
    });
  };

  const linkMutation = useMutation({
    mutationFn: async (productionTaskLineId: number) => {
      const prevLineId = unit?.production_task_line_id ?? null;
      const updated = await linkTaskLine(unit!.id, productionTaskLineId);
      return { updated, prevLineId };
    },
    onSuccess: ({ updated: u, prevLineId }) => {
      setUnit(u);
      setLinkOpen(false);
      qc.invalidateQueries({ queryKey: ["unit-reconciliation", u.id] });
      showUndoToast("Единица привязана к заданию", async () => {
        const restored = await linkTaskLine(u.id, prevLineId);
        setUnit(restored);
        qc.invalidateQueries({ queryKey: ["unit-reconciliation", u.id] });
        message.info("Привязка отменена");
      });
    },
    onError: (e) => message.error(apiErrorMessage(e, "Не удалось привязать")),
  });

  const unlinkMutation = useMutation({
    mutationFn: async () => {
      const prevLineId = unit?.production_task_line_id ?? null;
      const updated = await linkTaskLine(unit!.id, null);
      return { updated, prevLineId };
    },
    onSuccess: ({ updated: u, prevLineId }) => {
      setUnit(u);
      qc.invalidateQueries({ queryKey: ["unit-reconciliation", u.id] });
      if (prevLineId != null) {
        showUndoToast("Задание отвязано от единицы", async () => {
          const restored = await linkTaskLine(u.id, prevLineId);
          setUnit(restored);
          qc.invalidateQueries({ queryKey: ["unit-reconciliation", u.id] });
          message.info("Привязка восстановлена");
        });
      } else {
        message.success("Задание отвязано от единицы");
      }
    },
    onError: (e) => message.error(apiErrorMessage(e, "Не удалось отвязать")),
  });

  const legacyMutation = useMutation({
    mutationFn: (note: string | null) => setLegacyTaskNote(unit!.id, note),
    onSuccess: (u) => {
      setUnit(u);
      setLegacyOpen(false);
      qc.invalidateQueries({ queryKey: ["unit-reconciliation", u.id] });
      message.success("Пометка сохранена");
    },
    onError: (e) => message.error(apiErrorMessage(e, "Не удалось сохранить пометку")),
  });

  const scanMutation = useMutation({
    mutationFn: (id: number) => getUnit(id),
    onSuccess: (u) => {
      setUnit(u);
      setAction(null);
    },
    onError: () => message.error("Единица не найдена"),
  });

  useEffect(() => {
    const preselectId = (location.state as { unitId?: number } | null)?.unitId;
    if (preselectId) scanMutation.mutate(preselectId);
    // scanMutation.mutate имеет стабильную идентичность между рендерами (react-query) — не в зависимостях намеренно
  }, [location.state]);

  const placeMutation = useMutation({
    mutationFn: async (values: { location_code: string }) => {
      const prevLocation = unit?.location_code ?? null;
      const updated = await placeUnit(unit!.id, values.location_code);
      return { updated, prevLocation };
    },
    onSuccess: ({ updated: u, prevLocation }) => {
      placeForm.resetFields();
      // Раздел про единую форму резки — если после резки в очереди ещё
      // есть неразмещённые куски, переходим к следующему вместо закрытия
      // действия (та же цепочка "выберите полку", что раньше была только
      // для одного нового штрипса).
      if (placeQueue.length > 0) {
        const [next, ...rest] = placeQueue;
        setPlaceQueue(rest);
        setUnit(next);
        message.success(`Адрес сохранён — далее ${rollNo(next.id)}`);
      } else {
        setUnit(u);
        setAction(null);
        if (prevLocation && prevLocation !== u.location_code) {
          showUndoToast(`Адрес ${u.location_code} сохранён`, async () => {
            const restored = await placeUnit(u.id, prevLocation);
            setUnit(restored);
            message.info(`Возвращено в ${prevLocation}`);
          });
        } else {
          message.success("Адрес сохранён");
        }
      }
    },
    onError: () => message.error("Не удалось разместить"),
  });

  const onCuttingDone = (res: CuttingRecipeResponse) => {
    const pieces = [res.length_result?.unit, ...res.width_results.map((w) => w.unit)].filter(
      (u): u is MaterialUnit => !!u,
    );
    const unplaced = pieces.filter((p) => p.status === "На_хранении" && !p.location_code);
    if (unplaced.length > 0) {
      setUnit(unplaced[0]);
      setPlaceQueue(unplaced.slice(1));
      setAction("place");
    } else {
      setUnit(res.donor_remainder);
      setAction(null);
    }
  };

  // Раздел про перемещение между складами — единица уже лежит на складе
  // целиком, без резки: просто попадает в хаб на другой склад, тот же
  // сервис add_unit_to_transfer, что и у назначения "transfer" в
  // CuttingForm, только без самой резки.
  const transferMutation = useMutation({
    mutationFn: async (toWarehouseId: number) => {
      try {
        return await addUnitToTransfer({ unit_id: unit!.id, to_warehouse_id: toWarehouseId });
      } catch (e) {
        // Запрет лишнего перемещения: на складе назначения уже хватает.
        const text = homeStockBlockText(e);
        if (!text) throw e;
        const canOverride = hasPerm(user, "units.transfer_override");
        if (!canOverride) {
          showHomeStockBlock(text);
          throw new Error("blocked");
        }
        const reason = await askHomeStockOverride(text);
        if (!reason) throw new Error("blocked");
        return addUnitToTransfer({ unit_id: unit!.id, to_warehouse_id: toWarehouseId, override_reason: reason });
      }
    },
    onSuccess: (transfer) => {
      const line = transfer.lines.find((l) => l.unit.id === unit!.id);
      if (line) setUnit(line.unit);
      setAction(null);
      setTransferWarehouseId(undefined);
      message.success("Единица добавлена в хаб на перемещение");
    },
    onError: (e) => {
      if (e instanceof Error && e.message === "blocked") return;
      message.error("Не удалось добавить в перемещение");
    },
  });

  const returnMutation = useMutation({
    mutationFn: (values: {
      actual_length_m: number;
      write_off?: boolean;
      write_off_reason?: string;
      write_off_note?: string;
      occurred_at?: Dayjs | null;
    }) =>
      returnUnit(unit!.id, {
        actual_length_m: values.actual_length_m,
        write_off_reason: values.write_off ? values.write_off_reason : undefined,
        write_off_note: values.write_off ? values.write_off_note : undefined,
        occurred_at: toOccurredAtIso(values.occurred_at),
      }),
    onSuccess: (u, values) => {
      setUnit(u);
      returnForm.resetFields();
      qc.invalidateQueries({ queryKey: ["unit-events", u.id] });
      if (values.write_off) {
        // Раздел про "принять и только потом списать нулевую" — рулон,
        // израсходованный в ноль на участке, списывается тем же
        // действием "Вернуть" (см. write_off_reason в ReturnRequest,
        // backend/app/api/units.py::return_unit), без промежуточного
        // захода в "На хранении" и лишнего шага "куда положить".
        setAction(null);
        message.success("Остаток возвращён и сразу списан");
        return;
      }
      // Раздел про возврат остатка — сразу переходим к размещению
      // (placeSuggestion уже подхватит новую ширину/остаток единицы), а
      // не закрываем карточку: один поток "вернули → куда положить →
      // напечатали бирку" вместо трёх отдельных действий.
      placeForm.resetFields();
      setLocationWarehouseId(returnPreviewQuery.data?.home_warehouse_id ?? undefined);
      setAction("place");
      message.success(
        <>
          Остаток возвращён на хранение —{" "}
          <a onClick={() => printLabel(u.id, { kind: "cutting_issue" })}>печать бирки</a>
        </>,
      );
    },
    onError: () => message.error("Не удалось оформить возврат"),
  });

  const userName = (id: number) => usersQuery.data?.find((u) => u.id === id)?.full_name ?? `#${id}`;
  const reasonName = (code: string) => writeOffReasonsQuery.data?.find((r) => r.code === code)?.name ?? code;

  return (
    <Card>
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          {isPhone && (
            <Button
              icon={<ArrowLeftOutlined />}
              onClick={() => (window.history.length > 1 ? navigate(-1) : navigate("/stock"))}
              aria-label="Назад"
            >
              Назад
            </Button>
          )}
          <Typography.Title level={4} style={{ margin: 0 }}>
            Карточка единицы
          </Typography.Title>
        </div>
        <ShopFloorHelpButton />
      </div>

      {!unit && (
        <Form
          form={scanForm}
          layout="vertical"
          onFinish={(v) => scanMutation.mutate(v.id)}
          style={{ marginTop: 16 }}
        >
          <Form.Item name="id" label="ID единицы (по бирке/QR)" rules={[{ required: true }]}>
            <InputNumber size="large" autoFocus style={{ width: "100%" }} placeholder="Введите ID или отсканируйте" />
          </Form.Item>
          <Space style={{ width: "100%" }}>
            <Button size="large" type="primary" htmlType="submit" loading={scanMutation.isPending}>
              Найти по ID
            </Button>
            <QrScanButton
              size="large"
              type="default"
              buttonText="Сканировать QR"
              onScan={(code) => {
                const parsedId = parseInt(code.replace(/\D/g, ""), 10);
                if (parsedId) scanMutation.mutate(parsedId);
                else message.error("QR не содержит числового ID единицы");
              }}
            />
          </Space>
        </Form>
      )}

      {unit && (
        <>
          {unit.status === "Списан" && (
            <Alert
              type="error"
              showIcon
              message="Рулон списан из учёта"
              description="Если списание было ошибочным, вы можете отменить его и вернуть рулон на хранение."
              action={
                (hasPermission("units.writeoff") || hasPermission("units.correct")) && (
                  <Button size="middle" type="primary" danger onClick={() => setLotOp("restore")}>
                    ↩️ Отменить списание
                  </Button>
                )
              }
              style={{ marginBottom: 16 }}
            />
          )}
          <Descriptions column={1} size="small" style={{ marginBottom: 16 }} bordered>
            <Descriptions.Item label="Тип и номер">
              <Space size={6}>
                <UiBadge color={unit.parent_id || (unit.width_mm && unit.width_mm < 500) ? "orange" : "blue"}>
                  {unit.parent_id || (unit.width_mm && unit.width_mm < 500) ? "Штрипс" : "Целый рулон"}
                </UiBadge>
                <b>{rollNo(unit.id)}</b>
              </Space>
            </Descriptions.Item>
            <Descriptions.Item label="Материал">
              <div style={{ display: "flex", gap: 12, alignItems: "center" }}>
                {unit.material_sku.photo_path && (
                  <Image
                    src={skuPhotoUrl(unit.material_sku.photo_path) ?? undefined}
                    width={54}
                    height={54}
                    style={{ objectFit: "cover", borderRadius: 6, border: "1px solid #d9d9d9", flexShrink: 0 }}
                  />
                )}
                <a
                  onClick={() =>
                    navigate("/materials", {
                      state: {
                        material: unit.material_sku.material.name,
                        color: unit.material_sku.color.name,
                        thickness: unit.material_sku.thickness.value_mm,
                      },
                    })
                  }
                >
                  {skuLabel(unit.material_sku)}
                </a>
              </div>
            </Descriptions.Item>
            <Descriptions.Item label="Ширина×длина">
              {unit.width_mm} мм × {unit.length_m} м
            </Descriptions.Item>
            <Descriptions.Item label="Статус">
              <UiBadge color="blue">{statusLabels[unit.status] ?? unit.status}</UiBadge>
              {unit.marked_illiquid && <UiBadge color="orange" style={{ marginLeft: 6 }}>неликвид</UiBadge>}
            </Descriptions.Item>
            <Descriptions.Item label="Где сейчас">
              {unit.location_code ?? (unit.area ? areaLabel(unit.area) : "—")}
            </Descriptions.Item>
            <Descriptions.Item label="УПД / паллета">
              {unit.upd_number} / {unit.pallet_number}
            </Descriptions.Item>
            {unit.parent_id && <Descriptions.Item label="Нарезан из рулона">№ {unit.parent_id}</Descriptions.Item>}
            {canSeePrice && (
              <Descriptions.Item label="Стоимость">
                {unit.price_per_m2 != null ? (
                  <>
                    {rub(unit.value_rub ?? 0)}{" "}
                    <Typography.Text type="secondary">
                      ({unit.price_per_m2} ₽/м², {PRICE_SOURCE_LABEL[unit.price_source ?? ""] ?? "—"})
                    </Typography.Text>
                  </>
                ) : (
                  <Typography.Text type="secondary">цены нет</Typography.Text>
                )}
              </Descriptions.Item>
            )}
            <Descriptions.Item label="Задание">
              {reconciliationQuery.isLoading ? (
                "…"
              ) : reconciliationQuery.data?.task_label ? (
                <Space size={6} wrap align="center">
                  <span>{reconciliationQuery.data.task_label}</span>
                  {reconciliationQuery.data.task_line_id != null &&
                    findLine(reconciliationQuery.data.task_line_id)?.line.is_closed && <UiBadge>Закрыто</UiBadge>}
                  {canLinkTask && (
                    <Popconfirm
                      title="Отвязать единицу от задания?"
                      description="Рулон останется выданным участку / на складе, но связь со строкой задания будет снята."
                      onConfirm={() => unlinkMutation.mutate()}
                      okText="Да, отвязать"
                      cancelText="Отмена"
                    >
                      <Button size="small" danger loading={unlinkMutation.isPending}>
                        Отвязать
                      </Button>
                    </Popconfirm>
                  )}
                </Space>
              ) : unit.legacy_task_note ? (
                <Space wrap>
                  <Typography.Text italic type="secondary">
                    {unit.legacy_task_note}
                  </Typography.Text>
                  {canMarkLegacy && (
                    <Button size="small" onClick={() => legacyMutation.mutate(null)} loading={legacyMutation.isPending}>
                      Снять пометку
                    </Button>
                  )}
                </Space>
              ) : (
                <Space wrap>
                  <Typography.Text type="secondary">не привязано</Typography.Text>
                  {canLinkTask && (
                    <Button size="small" onClick={() => setLinkOpen(true)}>
                      Привязать
                    </Button>
                  )}
                  {canMarkLegacy && (
                    <Button size="small" onClick={() => setLegacyOpen(true)}>
                      Пометить старым
                    </Button>
                  )}
                </Space>
              )}
            </Descriptions.Item>
            {reconciliationQuery.data?.task_line_id != null && (
              <Descriptions.Item label="Отчёты по строке">
                {reconciliationQuery.data.reports_count === 0 ? (
                  <Typography.Text type="danger">нет отчётов</Typography.Text>
                ) : (
                  `${reconciliationQuery.data.good_pieces_sum} годных / ${reconciliationQuery.data.defect_pieces_sum} брака (${reconciliationQuery.data.reports_count})`
                )}
              </Descriptions.Item>
            )}
          </Descriptions>

          {!action && (
            <Space orientation="vertical" style={{ width: "100%" }} size="middle">
              <Space wrap size="middle">
                {availableActions(unit)
                  .filter((a) => (a === "cut" ? hasPermission("units.split") || hasPermission("units.cut") : hasPermission(actionPermissions[a])))
                  .filter((a) => a !== "transfer" || activeWarehouses.length > 1)
                  .map((a) =>
                    a === "writeoff" ? (
                      <Button key={a} size="large" danger onClick={() => setLotOp("writeoff")}>
                        {actionLabels[a]}
                      </Button>
                    ) : a === "adjust" ? (
                      <Button
                        key={a}
                        size="large"
                        onClick={() => setLotOp("adjust")}
                      >
                        {actionLabels[a]}
                      </Button>
                    ) : (
                      <Button size="large" key={a} type="primary" onClick={() => setAction(a)}>
                        {actionLabels[a]}
                      </Button>
                    ),
                  )}
                {reconciliationQuery.data?.task_line_id != null && (
                  <Button
                    size="large"
                    onClick={() => {
                      const found = findLine(reconciliationQuery.data!.task_line_id!);
                      if (found) setReportTarget({ taskId: found.task.id, line: found.line });
                      else message.error("Строка задания не найдена в списке заданий");
                    }}
                  >
                    Ввести отчёт
                  </Button>
                )}
                {unit.status === "На_хранении" && canIssue && (
                  <Button
                    size="large"
                    onClick={() =>
                      navigate("/film-operations?tab=issue", {
                        state: {
                          material: unit.material_sku.material.name,
                          color: unit.material_sku.color.name,
                          thickness: unit.material_sku.thickness.value_mm,
                          manufacturer: unit.material_sku.manufacturer.name,
                        },
                      })
                    }
                  >
                    Выдать участку
                  </Button>
                )}
                <Button onClick={() => printLabel(unit.id)}>Печать бирки</Button>
                <Button
                  onClick={() => {
                    setUnit(null);
                    scanForm.resetFields();
                  }}
                >
                  Другая единица
                </Button>
              </Space>
            </Space>
          )}

          {action === "place" && (
            <Form form={placeForm} layout="vertical" onFinish={(v) => placeMutation.mutate(v)} style={{ marginTop: 16 }}>
              {placeSuggestion.data && (
                <Alert
                  style={{ marginBottom: 16 }}
                  type="success"
                  showIcon
                  message={`Рекомендуем: ${placeSuggestion.data}`}
                  action={
                    <Button size="small" onClick={() => placeForm.setFieldValue("location_code", placeSuggestion.data)}>
                      Подставить
                    </Button>
                  }
                />
              )}
              {warehousePicker && (
                <div style={{ marginBottom: 16 }}>
                  <Typography.Text style={{ display: "block", marginBottom: 4 }}>Склад</Typography.Text>
                  {warehousePicker}
                </div>
              )}
              <Form.Item
                name="location_code"
                label="Адрес ячейки"
                rules={[{ required: true }]}
                initialValue={unit.location_code ?? undefined}
              >
                <LocationSelect sku={unit.material_sku} warehouseId={locationWarehouseId} autoFocus />
              </Form.Item>
              <Button type="primary" htmlType="submit" block loading={placeMutation.isPending}>
                Сохранить адрес
              </Button>
              <Button block style={{ marginTop: 8 }} onClick={() => setAction(null)}>
                Отмена
              </Button>
            </Form>
          )}

          {action === "cut" && (
            <CuttingForm
              donor={unit}
              areaOptions={areaOptions}
              onDone={onCuttingDone}
              onCancel={() => setAction(null)}
            />
          )}

          {action === "transfer" && (
            <Space orientation="vertical" style={{ width: "100%", marginTop: 16 }}>
              <Typography.Text>Склад назначения</Typography.Text>
              <Select
                style={{ width: "100%" }}
                placeholder="Выберите склад"
                options={activeWarehouses.map((w) => ({ value: w.id, label: w.name }))}
                value={transferWarehouseId}
                onChange={setTransferWarehouseId}
              />
              <Button
                type="primary"
                block
                disabled={!transferWarehouseId}
                loading={transferMutation.isPending}
                onClick={() => transferMutation.mutate(transferWarehouseId!)}
              >
                Добавить в хаб на перемещение
              </Button>
              <Button block onClick={() => setAction(null)}>
                Отмена
              </Button>
            </Space>
          )}

          {action === "return" && (
            <Form
              form={returnForm}
              layout="vertical"
              onFinish={(v) => {
                const expected = returnPreviewQuery.data?.expected_return_length_m;
                if (expected != null) {
                  const tolerance = Math.max(0.1, expected * 0.05);
                  if (Math.abs(v.actual_length_m - expected) > tolerance) {
                    Modal.confirm({
                      title: "Длина заметно отличается от расчётной",
                      content: `Введено ${v.actual_length_m} м, по расчёту должно остаться ${expected} м (хорошие и брак за смену уже учтены). Всё равно сохранить?`,
                      okText: "Сохранить как есть",
                      cancelText: "Отмена",
                      onOk: () => returnMutation.mutate(v),
                    });
                    return;
                  }
                }
                returnMutation.mutate(v);
              }}
              style={{ marginTop: 16 }}
              initialValues={{ actual_length_m: unit.length_m, write_off: false }}
            >
              {returnPreviewQuery.data?.expected_return_length_m != null && (
                <Alert
                  style={{ marginBottom: 16 }}
                  type="info"
                  showIcon
                  message={`По расчёту должно остаться: ${returnPreviewQuery.data.expected_return_length_m} м (хороших ${returnPreviewQuery.data.good_pieces} шт, брака ${returnPreviewQuery.data.defect_pieces} шт)`}
                  action={
                    <Button
                      size="small"
                      onClick={() =>
                        returnForm.setFieldValue("actual_length_m", returnPreviewQuery.data!.expected_return_length_m)
                      }
                    >
                      Подставить
                    </Button>
                  }
                />
              )}
              <UnitReturnReportsHint unitId={unit.id} currentLengthM={unit.length_m} />
              <Form.Item name="actual_length_m" label="Фактическая текущая длина, м" rules={[{ required: true }]}>
                <InputNumber min={0} step={0.01} style={{ width: "100%" }} />
              </Form.Item>
              <Form.Item name="write_off" valuePropName="checked">
                <Checkbox>Списать этот остаток сразу (например, если рулон израсходован в ноль)</Checkbox>
              </Form.Item>
              {returnWriteOff && (
                <>
                  <Form.Item name="write_off_reason" label="Причина списания" rules={[{ required: true, message: "Выберите причину" }]}>
                    <Select
                      loading={writeOffReasonsQuery.isLoading}
                      options={(writeOffReasonsQuery.data ?? []).map((r) => ({ value: r.code, label: r.name }))}
                    />
                  </Form.Item>
                  <Form.Item name="write_off_note" label="Комментарий">
                    <Input.TextArea rows={2} />
                  </Form.Item>
                </>
              )}
              <OccurredAtField />
              <Button type="primary" htmlType="submit" block loading={returnMutation.isPending} disabled={returnPreviewQuery.isLoading}>
                {returnWriteOff ? "Вернуть и списать" : "Вернуть на склад"}
              </Button>
              <Button block style={{ marginTop: 8 }} onClick={() => setAction(null)}>
                Отмена
              </Button>
            </Form>
          )}

          <Typography.Title level={5} style={{ marginTop: 24 }}>
            История
          </Typography.Title>
          <List
            size="small"
            loading={eventsQuery.isLoading}
            dataSource={eventsQuery.data ?? []}
            locale={{ emptyText: "Событий пока нет" }}
            renderItem={(ev) => (
              <List.Item>
                <Space orientation="vertical" size={0}>
                  <span>
                    <UiBadge>{ev.event_type.replace(/_/g, " ")}</UiBadge>
                    {" "}{fmtDateTime(ev.timestamp)} — {userName(ev.user_id)}
                  </span>
                  {canSeePrice && !!ev.amount_rub && (
                    <Typography.Text type="secondary">
                      {ev.quantity_delta_m > 0 ? "+" : ""}
                      {ev.quantity_delta_m} м · {ev.amount_rub > 0 ? "+" : ""}
                      {rub(ev.amount_rub)}
                    </Typography.Text>
                  )}
                  {(ev.from_cell || ev.to_cell) && (
                    <Typography.Text type="secondary">
                      {ev.from_cell ?? "—"} → {ev.to_cell ?? "—"}
                    </Typography.Text>
                  )}
                  {ev.write_off_reason && (
                    <Typography.Text type="secondary">
                      Причина: {reasonName(ev.write_off_reason)}
                      {ev.write_off_note ? ` — ${ev.write_off_note}` : ""}
                    </Typography.Text>
                  )}
                </Space>
              </List.Item>
            )}
          />
        </>
      )}

      {lotOp && unit && (
        <LotOperationModal
          lot={lotFromUnit(unit)}
          op={lotOp}
          onClose={() => setLotOp(null)}
          onDone={(u) => {
            const prevOp = lotOp;
            const prevLength = Number(unit.length_m);
            const prevLocation = unit.location_code ?? undefined;
            const updated = u as MaterialUnit;
            setUnit(updated);
            setAction(null);
            qc.invalidateQueries({ queryKey: ["unit-events", updated.id] });
            if (prevOp === "writeoff" && updated.status === "Списан" && (hasPermission("units.writeoff") || hasPermission("units.correct"))) {
              showUndoToast("Единица списана", async () => {
                const restored = await restoreWriteOffUnit(updated.id, {
                  actual_length_m: prevLength,
                  location_code: prevLocation,
                  note: "Быстрая отмена списания",
                });
                setUnit(restored);
                qc.invalidateQueries({ queryKey: ["unit-events", updated.id] });
                message.info("Списание отменено");
              });
            }
          }}
        />
      )}

      {linkOpen && (
        <Modal title={`Привязать единицу ${rollNo(unit?.id)} к строке задания`} open onCancel={() => setLinkOpen(false)} footer={null} destroyOnHidden>
          <LinkTaskLineForm
            tasks={openTasks}
            orderRef={taskOrderRef}
            loading={linkMutation.isPending}
            onSubmit={(lineId) => linkMutation.mutate(lineId)}
          />
        </Modal>
      )}

      {legacyOpen && (
        <LegacyNoteModal
          initial={unit?.legacy_task_note ?? null}
          onCancel={() => setLegacyOpen(false)}
          onSubmit={(note) => legacyMutation.mutate(note)}
          loading={legacyMutation.isPending}
        />
      )}

      {reportTarget && (
        <ReportModal
          taskId={reportTarget.taskId}
          line={reportTarget.line}
          requiresDailyPlan={areasQuery.data?.find((a) => a.code === reconciliationQuery.data?.task_area)?.requires_daily_plan ?? false}
          requiresRoll={areaRequiresRoll(areasQuery.data, reconciliationQuery.data?.task_area)}
          area={reconciliationQuery.data?.task_area ?? undefined}
          onClose={() => {
            setReportTarget(null);
            qc.invalidateQueries({ queryKey: ["unit-reconciliation", unit?.id] });
          }}
        />
      )}
    </Card>
  );
}
