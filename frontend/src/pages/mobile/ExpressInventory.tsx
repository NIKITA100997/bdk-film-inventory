import { useEffect, useMemo, useRef, useState } from "react";
import type { InputRef } from "antd";
import { UiBadge } from "../../components/UiBadge";
import QueryErrorNotice from "../../components/QueryErrorNotice";
import {
  Alert,
  Badge,
  Button,
  Card,
  Col,
  Divider,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Progress,
  Radio,
  Row,
  Segmented,
  Select,
  Space,
  Spin,
  Statistic,
  Switch,
  Tag,
  Typography,
  message,
} from "antd";
import {
  CameraOutlined,
  CheckCircleOutlined,
  CheckOutlined,
  CloseCircleOutlined,
  CompassOutlined,
  EditOutlined,
  FileDoneOutlined,
  QrcodeOutlined,
  ReloadOutlined,
  RollbackOutlined,
  ThunderboltOutlined,
} from "@ant-design/icons";
import { useIsMutating, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate, useSearchParams } from "react-router-dom";
import dayjs from "dayjs";
import { useAuth } from "../../auth/AuthContext";
import QrScanModal from "../../components/QrScanModal";
import LocationSelect from "../../components/LocationSelect";
import { createRack, listRacks, listWarehouses } from "../../api/storage";
import { hasPerm } from "../../auth/permissions";
import { getUnit } from "../../api/units";
import {
  COUNT_KIND_LABEL,
  closePartCount,
  confirmCellPartCount,
  getPartCount,
  listCountPlaces,
  listPartCounts,
  relocatePartCountUnit,
  scanPartCountCode,
  setPartCountLine,
  startPartCount,
  previewWarehouseCount,
  type CountKind,
  type CountPlace,
  type PartCountDetail,
  type PartCountLine,
} from "../../api/partCounts";
import { apiErrorMessage } from "../../utils/apiError";
import { pfNo, rollNo } from "../../utils/lotNo";
import { useBarcodeScanner } from "../../utils/useBarcodeScanner";
import { triggerScanFeedback } from "../../utils/feedback";

const fmt = (v: number | null | undefined) => (v == null ? "—" : `${Math.round(v * 1000) / 1000}`.replace(".", ","));

export default function ExpressInventory() {
  const [params, setParams] = useSearchParams();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const sessionParam = Number(params.get("session")) || null;

  // Список всех пересчётов
  const sessionsQuery = useQuery({
    queryKey: ["part-counts"],
    queryFn: listPartCounts,
  });

  const openSessions = useMemo(
    () => (sessionsQuery.data ?? []).filter((s) => s.status === "in_progress"),
    [sessionsQuery.data],
  );

  const activeSessionId = sessionParam || openSessions[0]?.id || null;

  // Если сессия выбрана, загружаем её детали
  const detailQuery = useQuery({
    queryKey: ["part-count", activeSessionId],
    queryFn: ({ signal }) => getPartCount(activeSessionId!, signal),
    enabled: !!activeSessionId,
  });

  const [newModalOpen, setNewModalOpen] = useState(false);

  return (
    <div style={{ maxWidth: 1200, margin: "0 auto", padding: "12px 16px 80px" }}>
      <QueryErrorNotice query={[sessionsQuery, detailQuery]} title="Не удалось загрузить инвентаризацию" />
      {/* Шапка экрана экспресс-ревизии */}
      <Card
        style={{ marginBottom: 16, borderRadius: 12, boxShadow: "0 2px 8px rgba(0,0,0,0.06)" }}
        bodyStyle={{ padding: "16px 20px" }}
      >
        <Row justify="space-between" align="middle" gutter={[12, 12]}>
          <Col xs={24} md={12}>
            <Space align="center" size={10} wrap>
              <Button type="text" icon={<RollbackOutlined />} onClick={() => navigate("/inventory")}>
                К общей инвентаризации
              </Button>
              <Typography.Title level={4} style={{ margin: 0 }}>
                📱 Экспресс-ревизия у стеллажа
              </Typography.Title>
            </Space>
          </Col>
          <Col xs={24} md={12} style={{ textAlign: "right" }}>
            <Space size={8} wrap>
              {openSessions.length > 1 && (
                <Select
                  value={activeSessionId}
                  onChange={(val) => setParams({ session: String(val) })}
                  style={{ minWidth: 220 }}
                  options={openSessions.map((s) => ({
                    value: s.id,
                    label: `№${s.id} · ${s.place_name} (${s.lines_counted}/${s.lines_total})`,
                  }))}
                />
              )}
              <Button type="primary" icon={<ThunderboltOutlined />} onClick={() => setNewModalOpen(true)}>
                + Новая ревизия
              </Button>
            </Space>
          </Col>
        </Row>
      </Card>

      {/* Если нет открытых сессий */}
      {!activeSessionId && !sessionsQuery.isLoading && (
        <Card style={{ textAlign: "center", padding: 32, borderRadius: 12 }}>
          <Empty
            description="Сейчас нет активных инвентаризаций. Начните ревизию склада или участка, чтобы сканировать ячейки и рулоны у стеллажа."
          >
            <Button type="primary" size="large" icon={<ThunderboltOutlined />} onClick={() => setNewModalOpen(true)}>
              Начать экспресс-ревизию
            </Button>
          </Empty>
        </Card>
      )}

      {/* Активная сессия ревизии */}
      {detailQuery.isLoading && <Spin style={{ display: "block", margin: "48px auto" }} />}

      {detailQuery.data && (
        <ExpressSessionBoard
          key={detailQuery.data.id}
          detail={detailQuery.data}
          onUpdate={(updated) => {
            qc.setQueryData(["part-count", updated.id], updated);
            qc.invalidateQueries({ queryKey: ["part-counts"] });
          }}
        />
      )}

      {/* Модалка запуска новой ревизии */}
      {newModalOpen && (
        <NewExpressModal
          onClose={() => setNewModalOpen(false)}
          onStarted={(id) => {
            setNewModalOpen(false);
            setParams({ session: String(id) });
            qc.invalidateQueries({ queryKey: ["part-counts"] });
          }}
        />
      )}
    </div>
  );
}

// -------------------------------------------------------------
// Доска экспресс-ревизии для активной сессии
// -------------------------------------------------------------
function ExpressSessionBoard({
  detail,
  onUpdate,
}: {
  detail: PartCountDetail;
  onUpdate: (updated: PartCountDetail) => void;
}) {
  const [selectedCell, setSelectedCell] = useState<string>("ALL");
  const [listLimit, setListLimit] = useState(48);
  const [filterMode, setFilterMode] = useState<"all" | "open" | "matched" | "diff">("all");
  const [kindFilter, setKindFilter] = useState<"all" | CountKind>("all");
  const [scanInput, setScanInput] = useState("");
  const scanField = useRef<InputRef>(null);
  const scanKey = ["part-count-scan", detail.id];
  const pendingScans = useIsMutating({ mutationKey: scanKey, exact: true });
  const scanCell = useRef(selectedCell);
  scanCell.current = selectedCell;
  const [recentScanIds, setRecentScanIds] = useState<number[]>([]);
  const [failedScans, setFailedScans] = useState<string[]>([]);
  const [cameraOpen, setCameraOpen] = useState(false);
  const [continuousScan, setContinuousScan] = useState(true);
  const [awaitingFact, setAwaitingFact] = useState(false);
  const cameraLineId = useRef<number | undefined>(undefined);
  const [cameraQty, setCameraQty] = useState<number | null>(null);
  const [summaryOpen, setSummaryOpen] = useState(false);
  const [editLine, setEditLine] = useState<PartCountLine | null>(null);
  const [scannedLineId, setScannedLineId] = useState<number>();
  const [moveOpen, setMoveOpen] = useState(false);
  const [rackFormOpen, setRackFormOpen] = useState(false);
  const movePanel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (moveOpen) movePanel.current?.scrollIntoView({ block: "nearest" });
  }, [moveOpen, scannedLineId]);
  const [destination, setDestination] = useState<string>();
  const [lastDestination, setLastDestination] = useState<string>();
  const { user } = useAuth();
  const queryClient = useQueryClient();
  const scannedLine = detail.lines.find((line) => line.id === scannedLineId);
  const scannedUnitId = scannedLine?.material_unit_id;
  const scannedUnit = useQuery({
    queryKey: ["unit", scannedUnitId],
    queryFn: () => getUnit(scannedUnitId!),
    enabled: moveOpen && scannedUnitId != null,
  });
  const moveScannedUnit = useMutation({
    mutationFn: ({ lineId, location }: { lineId: number; location: string }) =>
      relocatePartCountUnit(detail.id, lineId, location),
    onSuccess: (updated, { location }) => {
      setRackFormOpen(false);
      onUpdate(updated);
      void queryClient.invalidateQueries({ queryKey: ["unit", scannedUnitId] });
      setMoveOpen(false);
      setDestination(undefined);
      for (const key of ["part-count", "unified-lots", "unified-movements", "rack-occupancy", "unit-events"]) {
        void queryClient.invalidateQueries({ queryKey: [key] });
      }
      setLastDestination(location);
      message.success(`Перемещено в ${location}`);
      scanField.current?.focus();
    },
    onError: (error) => message.error(apiErrorMessage(error, "Не удалось переместить плёнку")),
  });
  const canPlaceScannedUnit = scannedUnit.data?.status === "Принят" || scannedUnit.data?.status === "На_хранении";


  const availableKinds = useMemo(() => {
    const set = new Set<string>();
    for (const l of detail.lines) set.add(l.kind);
    const order: CountKind[] = detail.place_type === "area" ? ["pf", "plenka", "material", "fg"] : ["plenka", "pf", "material", "fg"];
    return order.filter((k) => set.has(k) || detail.kinds.includes(k));
  }, [detail.lines, detail.kinds, detail.place_type]);

  const kindFilteredLines = useMemo(() => {
    if (kindFilter === "all") return detail.lines;
    return detail.lines.filter((l) => l.kind === kindFilter);
  }, [detail.lines, kindFilter]);

  // Группировка строк по ячейкам
  const cellGroups = useMemo(() => {
    const map = new Map<string, PartCountLine[]>();
    for (const ln of kindFilteredLines) {
      const cell = (ln.location_code || "БЕЗ ЯЧЕЙКИ").toUpperCase();
      const list = map.get(cell) ?? [];
      list.push(ln);
      map.set(cell, list);
    }
    // Сортировка по коду ячейки
    const sorted = [...map.entries()].sort(([a], [b]) => a.localeCompare(b, "ru", { numeric: true }));
    return sorted;
  }, [kindFilteredLines]);

  // Строки выбранной ячейки
  const cellLines = useMemo(() => {
    if (selectedCell === "ALL") return kindFilteredLines;
    return cellGroups.find(([c]) => c === selectedCell)?.[1] ?? [];
  }, [kindFilteredLines, selectedCell, cellGroups]);

  const foundFilm = detail.scope?.found_film;
  const unknownBarcodes = Object.entries(detail.scope?.unknown_barcodes ?? {})
    .filter(([, cell]) => selectedCell === "ALL" || cell === selectedCell);
  const visibleLines = useMemo(() => {
    return cellLines.filter((l) => {
      if (filterMode === "open") return l.counted_qty == null;
      if (filterMode === "matched") return l.counted_qty != null && l.diff === 0;
      if (filterMode === "diff") {
        const foundAt = foundFilm?.[String(l.id)];
        return (l.counted_qty != null && l.diff !== 0) || Boolean(l.elsewhere)
          || Boolean(foundAt && foundAt !== l.location_code?.toUpperCase());
      }
      return true;
    });
  }, [cellLines, filterMode, foundFilm]);

  // Быстрые статистики ячейки
  const cellStats = useMemo(() => {
    const total = cellLines.length;
    const counted = cellLines.filter((l) => l.counted_qty != null).length;
    const matched = cellLines.filter((l) => l.counted_qty != null && l.diff === 0).length;
    const diffs = cellLines.filter((l) => l.counted_qty != null && l.diff !== 0).length;
    return { total, counted, matched, diffs, open: total - counted };
  }, [cellLines]);

  // Общие статистики сессии
  const sessionStats = useMemo(() => {
    const total = detail.lines_total;
    const counted = detail.lines_counted;
    const diffs = detail.lines_diff;
    const matched = counted - diffs;
    const percent = total > 0 ? Math.round((counted / total) * 100) : 100;
    return { total, counted, matched, diffs, percent };
  }, [detail]);

  // Аппаратный сканер ТСД — при сканировании штрихкода в активной сессии
  useBarcodeScanner({
    onScan: (barcode) => {
      return handleScanCode(barcode);
    },
    enabled: !detail.closed_at,
  });

  // Мутация быстрого сканирования
  const scanMutation = useMutation({
    mutationKey: scanKey,
    scope: { id: `part-count-scan-${detail.id}` },
    mutationFn: (barcode: string) =>
      scanPartCountCode(detail.id, {
        barcode,
        current_cell: scanCell.current !== "ALL" && scanCell.current !== "БЕЗ ЯЧЕЙКИ" ? scanCell.current : undefined,
        auto_confirm: !cameraOpen && detail.place_type !== "warehouse",
      }),
    onSuccess: (res) => {
      onUpdate(res.session);
      const found = res.session.lines.find((line) => line.id === res.line_id);
      if (found?.material_unit_id != null) {
        setRecentScanIds((ids) => [found.id, ...ids.filter((id) => id !== found.id)]);
      }
      if (res.action !== "cell_selected") {
        if (!cameraOpen || !continuousScan || cameraLineId.current == null) {
          const lineId = found?.material_unit_id != null ? found.id : undefined;
          cameraLineId.current = lineId;
          setCameraQty(found?.counted_qty ?? null);
          setScannedLineId(lineId);
        }
        setAwaitingFact(cameraOpen && !continuousScan && found?.material_unit_id != null);
        setMoveOpen(false);
        setDestination(undefined);
      }
      if (res.action === "cell_selected" && res.cell_code) {
        setListLimit(48);
        scanCell.current = res.cell_code;
        setSelectedCell(res.cell_code);
        message.info(`📍 Выбрана ячейка ${res.cell_code}`);
        triggerScanFeedback(true);
      } else if (res.action === "unit_mismatch" || res.action === "part_unit_mismatch") {
        message.warning(res.message, 5);
        triggerScanFeedback(false);
      } else if (res.action === "unit_added" || res.action === "part_unit_added") {
        message.success(`➕ ${res.message}`, 4);
        triggerScanFeedback(true);
      } else if (res.action === "not_found") {
        message.error(res.message, 4);
        triggerScanFeedback(false);
      } else {
        message.success(res.message);
        triggerScanFeedback(true);
      }
      if (!cameraOpen) scanField.current?.focus();
    },
    onError: (err, barcode) => {
      setFailedScans((codes) => [...codes, barcode]);
      setCameraOpen(false);
      message.error(apiErrorMessage(err, "Скан не подтверждён сервером. Повторите отправку"));
      triggerScanFeedback(false);
    },
  });

  // Мутация подтверждения одного рулона (1 тап)
  const setLineMutation = useMutation({
    scope: { id: `part-count-scan-${detail.id}` },
    mutationFn: ({ lineId, qty }: { lineId: number; qty: number | null }) =>
      setPartCountLine(detail.id, lineId, qty),
    onSuccess: (updated) => {
      onUpdate(updated);
      message.success("Факт зафиксирован");
      setAwaitingFact(false);
      setEditLine(null);
    },
    onError: (err) => message.error(apiErrorMessage(err, "Не удалось сохранить факт")),
  });

  // Мутация подтверждения всех в ячейке
  const confirmCellMutation = useMutation({
    mutationFn: (cellCode: string) => confirmCellPartCount(detail.id, cellCode),
    onSuccess: (updated) => {
      onUpdate(updated);
      message.success(`Все оставшиеся в ячейке ${selectedCell} подтверждены!`);
    },
    onError: (err) => message.error(apiErrorMessage(err, "Не удалось подтвердить ячейку")),
  });

  // Мутация перемещения единицы в текущую ячейку
  const relocateMutation = useMutation({
    mutationFn: ({ lineId, newCell }: { lineId: number; newCell: string }) =>
      relocatePartCountUnit(detail.id, lineId, newCell),
    onSuccess: (updated) => {
      onUpdate(updated);
      message.success("Перемещение записано в журнал ревизии");
    },
    onError: (err) => message.error(apiErrorMessage(err, "Не удалось переместить")),
  });

  // Завершение и закрытие пересчёта
  const closeMutation = useMutation({
    mutationFn: () => closePartCount(detail.id),
    onSuccess: (updated) => {
      onUpdate(updated);
      message.success("Инвентаризация закрыта! Перейдите к решениям по расхождениям.");
      setSummaryOpen(false);
    },
    onError: (err) => message.error(apiErrorMessage(err, "Не удалось закрыть ревизию")),
  });

  const handleScanCode = (code: string) => {
    if (!code.trim() || moveOpen || detail.closed_at || closeMutation.isPending) return false;
    if (cameraOpen && !continuousScan && (awaitingFact || queryClient.isMutating({ mutationKey: scanKey, exact: true }))) return false;
    setScanInput("");
    scanMutation.mutate(code.trim());

    return true;
  };

  return (
    <Space orientation="vertical" size="middle" style={{ width: "100%" }}>
      {/* Верхний прогресс-блок ревизии */}
      <Card bodyStyle={{ padding: 16 }} style={{ borderRadius: 12 }}>
        <Row gutter={[16, 16]} align="middle">
          <Col xs={24} sm={10}>
            <Space orientation="vertical" size={2} style={{ width: "100%" }}>
              <Space wrap align="center">
                <UiBadge color="blue" style={{ fontSize: 13, padding: "2px 8px" }}>
                  {detail.place_name}{detail.scope?.rack_code ? ` · ${detail.scope.rack_code}` : ""}
                </UiBadge>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  {detail.scope?.only_selected_cells ? `${detail.scope.cell_codes?.join(", ")} · ` : ""}Инвентаризация №{detail.id} от {dayjs(detail.started_at).format("DD.MM HH:mm")}
                </Typography.Text>
              </Space>
              <div style={{ marginTop: 8 }}>
                <Progress
                  percent={sessionStats.percent}
                  strokeColor={{ "0%": "#108ee9", "100%": "#52c41a" }}
                  status="active"
                />
              </div>
            </Space>
          </Col>
          <Col xs={12} sm={4}>
            <Statistic title="Всего в листе" value={sessionStats.total} suffix="поз." />
          </Col>
          <Col xs={12} sm={4}>
            <Statistic
              title="Проверено"
              value={sessionStats.counted}
              valueStyle={{ color: "#52c41a" }}
              suffix={`/ ${sessionStats.total}`}
            />
          </Col>
          <Col xs={12} sm={3}>
            <Statistic
              title="Расхождений"
              value={sessionStats.diffs}
              valueStyle={{ color: sessionStats.diffs > 0 ? "#ff4d4f" : "#52c41a" }}
            />
          </Col>
          <Col xs={12} sm={3} style={{ textAlign: "right" }}>
            <Button
              type="primary"
              icon={<FileDoneOutlined />}
              onClick={() => setSummaryOpen(true)}
              style={{ width: "100%" }}
            >
              Итоги
            </Button>
          </Col>
        </Row>
      </Card>

      {/* Быстрое сканирование: строка ввода + крупная кнопка камеры */}
      <Card bodyStyle={{ padding: "12px 16px" }} style={{ borderRadius: 12, background: "#f8faff" }}>
        <Row gutter={[8, 8]} align="middle">
          <Col xs={18} sm={16}>
            <Input.Search
              size="large"
              placeholder="QR ячейки или бирка" aria-label="QR ячейки или бирка"
              enterButton="Сканировать"
              ref={scanField}
              value={scanInput}
              onChange={(e) => setScanInput(e.target.value)}
              onSearch={handleScanCode}
              prefix={<QrcodeOutlined style={{ color: "#1890ff", fontSize: 18 }} />}
            />
          </Col>
          <Col xs={6} sm={4}>
            <Button
              type="primary"
              size="large"
              icon={<CameraOutlined />}
              onClick={() => {
                cameraLineId.current = undefined;
                setScannedLineId(undefined);
                setCameraQty(null);
                setCameraOpen(true);
              }}
              style={{ width: "100%" }}
            >
              Камера
            </Button>
          </Col>
          <Col xs={24} sm={4} style={{ textAlign: "right" }}>
            <Space align="center" size={6}>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                Серия:
              </Typography.Text>
              <Switch
                checked={continuousScan}
                onChange={setContinuousScan}
                size="small"
                checkedChildren="Вкл"
                unCheckedChildren="Выкл"
              />
            </Space>
          </Col>
        </Row>
      </Card>

      {pendingScans > 0 && <Typography.Text>Сканы в обработке — {pendingScans}</Typography.Text>}
      {failedScans.length > 0 && (
        <Alert type="error" title="Не удалось сохранить сканы"
          description={failedScans.join(", ")}
          action={<Button disabled={!!pendingScans || moveOpen || !!detail.closed_at} onClick={() => {
            setFailedScans([]);
            failedScans.forEach(handleScanCode);
          }}>Повторить</Button>} />
      )}
      {recentScanIds.length > 0 && (
        <Space wrap>
          <Typography.Text>Сканы в этой серии</Typography.Text>
          {recentScanIds.map((id) => {
            const line = detail.lines.find((item) => item.id === id);
            if (!line?.material_unit_id) return null;
            return <Button key={id} disabled={!!pendingScans || moveOpen}
              type={scannedLineId === id ? "primary" : "default"}
              onClick={() => setScannedLineId(id)}>
              {rollNo(line.material_unit_id)}
            </Button>;
          })}
        </Space>
      )}
      {!detail.closed_at && scannedLine && scannedUnitId != null && (
        <Card size="small" title={`${rollNo(scannedUnitId)} · ${scannedLine.name}`}>
          <Space orientation="vertical" style={{ width: "100%" }}>
            <Typography.Text>
              Адрес {scannedLine.location_code ?? "не указан"} · По учёту {scannedLine.expected_qty > 0 ? `${fmt(scannedLine.expected_qty)} м` : "сверх листа"} · Факт{" "}
              {scannedLine.counted_qty == null ? "не введён" : `${fmt(scannedLine.counted_qty)} м`}
            </Typography.Text>
            <Space wrap>
              {scannedLine.expected_qty > 0 && scannedLine.counted_qty == null && (
                <Button size="large" loading={setLineMutation.isPending}
                  onClick={() => setLineMutation.mutate({ lineId: scannedLine.id, qty: scannedLine.expected_qty })}>
                  Подтвердить {fmt(scannedLine.expected_qty)} м по учёту
                </Button>
              )}
              <Button size="large" onClick={() => setEditLine(scannedLine)}>Ввести метраж</Button>
              {hasPerm(user, "units.place") && !moveOpen && (
                <Button type="primary" size="large" disabled={pendingScans > 0} onClick={() => setMoveOpen(true)}>Переместить</Button>
              )}
            </Space>
            {moveOpen && (
              <div ref={movePanel}>
                <Space orientation="vertical" style={{ width: "100%" }}>
                  <Typography.Text type="secondary">Адрес меняется сразу. Отмена ревизии его не вернёт.</Typography.Text>
                  {scannedUnit.isPending && <Spin size="small" />}
                  {scannedUnit.isError && (
                    <Alert type="error" title="Не удалось загрузить единицу"
                      action={<Button onClick={() => void scannedUnit.refetch()}>Повторить</Button>} />
                  )}
                  {scannedUnit.isSuccess && !canPlaceScannedUnit && (
                    <Alert type="warning" title={scannedUnit.data.status === "Выдан_участку"
                      ? "Оформите возврат с участка перед размещением"
                      : "Единицу нельзя разместить в текущем статусе"} />
                  )}
                  {canPlaceScannedUnit && (
                    <>
                      {lastDestination && lastDestination !== scannedLine.location_code && (
                        <Button size="large" onClick={() => setDestination(lastDestination)}>
                          Последний адрес · {lastDestination}
                        </Button>
                      )}
                      <LocationSelect sku={scannedUnit.data?.material_sku} value={destination}
                        onChange={setDestination} disabled={moveScannedUnit.isPending}
                        placeholder="Выберите стеллаж и ячейку" />
                      {hasPerm(user, "storage.manage") && !rackFormOpen && (
                        <Button size="large" onClick={() => setRackFormOpen(true)} disabled={moveScannedUnit.isPending}>
                          Добавить стеллаж
                        </Button>
                      )}
                      {rackFormOpen && (
                        <QuickRackForm
                          warehouseId={detail.place_type === "warehouse" ? Number(detail.place_ref) : undefined}
                          isStrip={Boolean(scannedUnit.data?.is_strip)}
                          onCancel={() => setRackFormOpen(false)}
                          onCreated={(cell) => {
                            setDestination(cell);
                            setRackFormOpen(false);
                          }}
                        />
                      )}
                      <Button type="primary" size="large" block loading={moveScannedUnit.isPending}
                        disabled={rackFormOpen || !destination || destination === scannedUnit.data?.location_code}
                        onClick={() => destination && moveScannedUnit.mutate({ lineId: scannedLine.id, location: destination })}>
                        Подтвердить перемещение
                      </Button>
                    </>
                  )}
                  {!rackFormOpen && (
                    <Button onClick={() => setMoveOpen(false)} disabled={moveScannedUnit.isPending}>Отмена</Button>
                  )}
                </Space>
              </div>
            )}
          </Space>
        </Card>
      )}

      {/* Выбор стеллажа / ячейки (Горизонтальные чипсы) */}
      <Card
        title={
          <Space align="center" size={8}>
            <CompassOutlined style={{ color: "#1890ff" }} />
            <span>Текущая ячейка</span>
          </Space>
        }
        bodyStyle={{ padding: "12px 16px" }}
        style={{ borderRadius: 12 }}
      >
        <Select
          aria-label="Текущая ячейка"
          size="large"
          showSearch
          optionFilterProp="label"
          value={selectedCell}
          onChange={(cell) => { setSelectedCell(cell); setListLimit(48); }}
          style={{ width: "100%" }}
          options={[
            { value: "ALL", label: `Все ячейки (${kindFilteredLines.length})` },
            ...[...new Set(detail.scope?.cell_codes ?? [
              ...cellGroups.map(([cell]) => cell), ...(selectedCell === "ALL" ? [] : [selectedCell]),
            ])].map((cell) => {
              const lines = cellGroups.find(([code]) => code === cell)?.[1] ?? [];
              return { value: cell, label: `${cell} (${lines.filter((line) => line.counted_qty != null).length}/${lines.length})` };
            }),
          ]}
        />

        {/* Панель текущей выбранной ячейки */}
        {selectedCell !== "ALL" && (
          <div
            style={{
              marginTop: 12,
              padding: "10px 14px",
              background: "#fafafa",
              borderRadius: 8,
              border: "1px dashed #d9d9d9",
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              flexWrap: "wrap",
              gap: 8,
            }}
          >
            <Space size={12} wrap>
              <Typography.Text strong style={{ fontSize: 15 }}>
                📍 Ячейка {selectedCell}:
              </Typography.Text>
              <UiBadge color={cellStats.open === 0 ? "green" : "blue"}>
                Проверено: {cellStats.counted} из {cellStats.total}
              </UiBadge>
              {cellStats.diffs > 0 && <UiBadge color="red">Расхождений: {cellStats.diffs}</UiBadge>}
            </Space>

            {cellStats.open > 0 && (
              <Popconfirm
                title={`Подтвердить ${cellStats.open} оставшихся рулонов в ячейке ${selectedCell} как «сходится»?`}
                okText="Да, подтвердить"
                cancelText="Отмена"
                onConfirm={() => confirmCellMutation.mutate(selectedCell)}
              >
                <Button
                  type="primary"
                  ghost
                  icon={<CheckOutlined />}
                  loading={confirmCellMutation.isPending}
                >
                  Остальное в ячейке сходится ({cellStats.open} шт)
                </Button>
              </Popconfirm>
            )}
          </div>
        )}
      </Card>

      {/* Фильтр вида продукции и статуса карточек */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 10 }}>
        <Space wrap size={8}>
          {availableKinds.length > 1 && (
            <Segmented
              value={kindFilter}
              onChange={(v) => {
                setKindFilter(v as "all" | CountKind);
                setSelectedCell("ALL");
              }}
              options={[
                { label: `Все виды (${detail.lines.length})`, value: "all" },
                ...availableKinds.map((k) => ({
                  label: `${COUNT_KIND_LABEL[k]} (${detail.lines.filter((l) => l.kind === k).length})`,
                  value: k,
                })),
              ]}
            />
          )}
          <Radio.Group
            value={filterMode}
            onChange={(e) => setFilterMode(e.target.value)}
            buttonStyle="solid"
            size="middle"
          >
            <Radio.Button value="all">Все ({cellLines.length})</Radio.Button>
            <Radio.Button value="open">Без факта ({cellStats.open})</Radio.Button>
            <Radio.Button value="matched">Сошлось ({cellStats.matched})</Radio.Button>
            <Radio.Button value="diff">Расхождения ({(filterMode === "diff" ? visibleLines.length : cellStats.diffs) + unknownBarcodes.length})</Radio.Button>
          </Radio.Group>
        </Space>
        <Typography.Text type="secondary" style={{ fontSize: 13 }}>
          Показано: {Math.min(listLimit, visibleLines.length)} из {visibleLines.length}
        </Typography.Text>
      </div>

      {filterMode === "diff" && unknownBarcodes.map(([barcode, cell]) => (
        <Alert key={barcode} type="warning" showIcon title={`Неизвестная бирка ${barcode}`}
          description={cell ? `Отсканировано в ячейке ${cell}` : "Ячейка не указана"} />
      ))}

      {/* Список крупных сенсорных карточек рулонов и партий */}
      {visibleLines.length === 0 ? (
        <Card style={{ textAlign: "center", padding: 32, borderRadius: 12 }}>
          <Empty description="В этой ячейке нет позиций с выбранным статусом" />
        </Card>
      ) : (
        <Row gutter={[12, 12]}>
          {visibleLines.slice(0, listLimit).map((line) => (
            <Col xs={24} sm={12} key={line.id}>
              <ExpressUnitCard
                line={line}
                currentCell={foundFilm?.[String(line.id)] ?? "ALL"}
                canRelocate={!detail.closed_at && hasPerm(user, "units.place")}
                onConfirmFull={() => setLineMutation.mutate({ lineId: line.id, qty: line.expected_qty })}
                onSetZero={() => setLineMutation.mutate({ lineId: line.id, qty: 0 })}
                onOpenEdit={() => setEditLine(line)}
                onOpenMove={!detail.closed_at && !moveOpen && line.material_unit_id != null && hasPerm(user, "units.place")
                  ? () => {
                      if (pendingScans) return;
                      setScannedLineId(line.id);
                      setDestination(undefined);
                      setMoveOpen(true);
                    }
                  : undefined}
                onReset={() => setLineMutation.mutate({ lineId: line.id, qty: null })}
                onRelocate={() =>
                  relocateMutation.mutate({ lineId: line.id, newCell: foundFilm?.[String(line.id)] ?? selectedCell })
                }
                loading={setLineMutation.isPending || relocateMutation.isPending}
              />
            </Col>
          ))}
        </Row>
      )}

      {visibleLines.length > listLimit && (
        <Button block size="large" onClick={() => setListLimit((limit) => limit + 48)}>Показать ещё</Button>
      )}

      {/* Модалка камеры (QR сканер) */}
      <QrScanModal
        open={cameraOpen}
        continuous
        onClose={() => { setCameraOpen(false); setAwaitingFact(false); }}
        onScan={handleScanCode}
        title="Сканирование ячейки или бирки рулона"
      >
        <Space orientation="vertical" style={{ width: "100%" }}>
          <Segmented
            block
            options={[{ label: "Сканировать и сверять", value: "verify" }, { label: "Сканировать серию", value: "series" }]}
            value={continuousScan ? "series" : "verify"}
            disabled={pendingScans > 0 || setLineMutation.isPending}
            onChange={(mode) => {
              setContinuousScan(mode === "series");
              setAwaitingFact(false);
            }}
          />
          {pendingScans > 0 && <Typography.Text>Сканы в обработке — {pendingScans}</Typography.Text>}
          {continuousScan && recentScanIds.length > 0 && (
            <div style={{ maxHeight: 160, overflowY: "auto" }}>
              <Space wrap>
                {recentScanIds.map((id) => {
                  const line = detail.lines.find((item) => item.id === id);
                  if (line?.material_unit_id == null) return null;
                  return (
                    <Button key={id} type={scannedLineId === id ? "primary" : "default"}
                      disabled={setLineMutation.isPending}
                      onClick={() => { cameraLineId.current = id; setScannedLineId(id); setCameraQty(line.counted_qty); }}>
                      {rollNo(line.material_unit_id)} · {line.counted_qty == null ? "Без метража" : `${fmt(line.counted_qty)} м`}
                    </Button>
                  );
                })}
              </Space>
            </div>
          )}
          {scannedLine && scannedUnitId != null && (
            <Card size="small" title={`${rollNo(scannedUnitId)} · ${scannedLine.name}`}>
              <Space orientation="vertical" style={{ width: "100%" }}>
                <Typography.Text>Ячейка {scannedLine.location_code ?? "не указана"} · По учёту {fmt(scannedLine.expected_qty)} м</Typography.Text>
                <InputNumber min={0} step={0.001} value={cameraQty} onChange={setCameraQty}
                  placeholder="Фактический метраж" aria-label="Фактический метраж"
                  disabled={setLineMutation.isPending} style={{ width: "100%" }}
                  onFocus={() => { if (!continuousScan) setAwaitingFact(true); }}
                />
                <Space wrap>
                  <Button disabled={pendingScans > 0 || setLineMutation.isPending || scannedLine.expected_qty <= 0}
                    onClick={() => {
                      setCameraQty(scannedLine.expected_qty);
                      setLineMutation.mutate({ lineId: scannedLine.id, qty: scannedLine.expected_qty });
                    }}>Как по учёту</Button>
                  <Button type="primary" loading={setLineMutation.isPending}
                    disabled={pendingScans > 0 || cameraQty == null}
                    onClick={() => { if (cameraQty != null) setLineMutation.mutate({ lineId: scannedLine.id, qty: cameraQty }); }}>
                    Сохранить метраж
                  </Button>
                  {awaitingFact && <Button disabled={setLineMutation.isPending} onClick={() => setAwaitingFact(false)}>Пропустить</Button>}
                </Space>
              </Space>
            </Card>
          )}
        </Space>
      </QrScanModal>

      {/* Сенсорная цифровая клавиатура / модалка уточнения остатка */}
      {editLine && (
        <TouchQtyModal
          line={editLine}
          onClose={() => setEditLine(null)}
          onSave={(qty) => setLineMutation.mutate({ lineId: editLine.id, qty })}
        />
      )}

      {/* Сводная сличительная ведомость и закрытие */}
      {summaryOpen && (
        <SummaryModal
          detail={detail}
          onClose={() => setSummaryOpen(false)}
          onCloseSession={() => {
            if (pendingScans || failedScans.length) {
              message.warning("Дождитесь сохранения сканов и повторите неудачные перед закрытием ревизии");
              return;
            }
            closeMutation.mutate();
          }}
          closing={closeMutation.isPending}
          actionsBusy={!!pendingScans || relocateMutation.isPending || setLineMutation.isPending || closeMutation.isPending}
          onMoveFound={hasPerm(user, "units.place")
            ? (lineId, newCell) => relocateMutation.mutate({ lineId, newCell })
            : undefined}
          onEditFact={(line) => { setSummaryOpen(false); setEditLine(line); }}
          onUndoMissing={(lineId) => setLineMutation.mutate({ lineId, qty: null })}
        />
      )}
    </Space>
  );
}

// -------------------------------------------------------------
// Крупная сенсорная карточка позиции (рулон / партия)
// -------------------------------------------------------------
function ExpressUnitCard({
  line,
  currentCell,
  canRelocate,
  onConfirmFull,
  onSetZero,
  onOpenEdit,
  onOpenMove,
  onReset,
  onRelocate,
  loading,
}: {
  line: PartCountLine;
  currentCell: string;
  canRelocate: boolean;
  onConfirmFull: () => void;
  onSetZero: () => void;
  onOpenEdit: () => void;
  onOpenMove?: () => void;
  onReset: () => void;
  onRelocate: () => void;
  loading: boolean;
}) {
  const isCounted = line.counted_qty != null;
  const isMatch = isCounted && line.diff === 0;
  const isDiff = isCounted && line.diff !== 0;

  // Проверка несоответствия ячейки
  const lineCell = (line.location_code || "").toUpperCase();
  const isMismatch =
    currentCell !== "ALL" && currentCell !== "БЕЗ ЯЧЕЙКИ" && lineCell && lineCell !== currentCell;

  const cardBorder = isMatch
    ? "2px solid #52c41a"
    : isDiff
      ? "2px solid #ff4d4f"
      : "1px solid #e8e8e8";

  const cardBg = isMatch ? "#f6ffed" : isDiff ? "#fff2f0" : "#ffffff";

  return (
    <Card
      style={{
        borderRadius: 12,
        border: cardBorder,
        background: cardBg,
        boxShadow: "0 2px 6px rgba(0,0,0,0.04)",
        transition: "all 0.2s ease",
      }}
      bodyStyle={{ padding: "14px 16px" }}
    >
      {/* Заголовок карточки: номер партии/рулона и статус */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", marginBottom: 8 }}>
        <Space size={6} wrap>
          <Typography.Text strong style={{ fontSize: 16 }}>
            {line.kind === "plenka" ? rollNo(line.material_unit_id) : line.name}
          </Typography.Text>
          {line.dimensions && (
            <UiBadge color="blue" style={{ fontSize: 12 }}>
              {line.dimensions}
            </UiBadge>
          )}
          {line.stage_name && (
            <UiBadge color="purple" style={{ fontSize: 12 }}>
              {line.stage_name}
            </UiBadge>
          )}
          {line.kind === "plenka" && line.detail && (
            <UiBadge color="cyan" style={{ fontSize: 12 }}>
              {line.detail}
            </UiBadge>
          )}
          {line.location_code && (
            <UiBadge color="geekblue" style={{ fontSize: 12 }}>
              📍 {line.location_code}
            </UiBadge>
          )}
        </Space>

        {/* Статус-бейдж */}
        {!isCounted ? (
          <Badge status="default" text="Ожидает" />
        ) : isMatch ? (
          <UiBadge color="green" style={{ fontSize: 13, padding: "2px 8px" }}>
            <CheckCircleOutlined /> Сошлось ({fmt(line.counted_qty)} {line.unit})
          </UiBadge>
        ) : (
          <UiBadge color="red" style={{ fontSize: 13, padding: "2px 8px" }}>
            <CloseCircleOutlined /> {line.diff! < 0 ? `Недостача ${fmt(-line.diff!)}` : `Излишек +${fmt(line.diff!)}`} {line.unit}
          </UiBadge>
        )}
      </div>

      {/* Наименование и параметры */}
      {line.kind === "plenka" ? (
        <Typography.Paragraph
          ellipsis={{ rows: 2 }}
          style={{ marginBottom: 10, fontSize: 14, minHeight: 38 }}
        >
          {line.name}
        </Typography.Paragraph>
      ) : (
        <div style={{ marginBottom: 10, minHeight: 28 }}>
          <Space size={6} wrap>
            {(line.part_unit_id || line.lot) && (
              <Tag color="orange" style={{ fontSize: 12 }}>
                {line.part_unit_id ? pfNo(line.part_unit_id) : line.lot}
              </Tag>
            )}
            {line.manufactured_at && (
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                изг. {dayjs(line.manufactured_at).format("DD.MM.YYYY")}
              </Typography.Text>
            )}
            {line.group_name && (
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                · {line.group_name}
              </Typography.Text>
            )}
          </Space>
        </div>
      )}

      {/* Числится по учёту vs Факт */}
      <Row gutter={8} style={{ marginBottom: 12, background: "rgba(0,0,0,0.02)", padding: "8px 10px", borderRadius: 8 }}>
        <Col span={12}>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            По учёту:
          </Typography.Text>
          <div style={{ fontSize: 15, fontWeight: 600 }}>
            {fmt(line.expected_qty)} {line.unit}
          </div>
        </Col>
        <Col span={12}>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            Факт у стеллажа:
          </Typography.Text>
          <div
            style={{
              fontSize: 15,
              fontWeight: 600,
              color: isMatch ? "#52c41a" : isDiff ? "#ff4d4f" : "#999",
            }}
          >
            {line.counted_qty != null ? `${fmt(line.counted_qty)} ${line.unit}` : "Не введён"}
          </div>
        </Col>
      </Row>

      {/* Предупреждение о пересортице по ячейке */}
      {isMismatch && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12, fontSize: 12 }}
          message={
            <span>
              По учёту числится в <b>{line.location_code}</b>, но найден в <b>{currentCell}</b>!
            </span>
          }
          action={canRelocate && (
            <Button size="large" type="primary" onClick={onRelocate} loading={loading}>
              Переместить сюда
            </Button>
          )}
        />
      )}

      {onOpenMove && (
        <Button type="link" size="large" onClick={onOpenMove}>Переместить</Button>
      )}

      {/* Крупные сенсорные кнопки действий (Touch Targets >= 44px) */}
      {!isCounted ? (
        <Row gutter={[8, 8]}>
          <Col xs={24} lg={10}>
            <Button
              type="primary"
              size="large"
              icon={<CheckOutlined />}
              onClick={onConfirmFull}
              loading={loading}
              style={{
                width: "100%",
                height: 46,
                fontSize: 14,
                fontWeight: 600,
                background: "#52c41a",
                borderColor: "#52c41a",
                borderRadius: 8,
              }}
            >
              Подтвердить учёт
            </Button>
          </Col>
          <Col xs={12} lg={6}>
            <Button
              size="large"
              icon={<EditOutlined />}
              onClick={onOpenEdit}
              disabled={loading}
              style={{ width: "100%", height: 46, fontSize: 13, borderRadius: 8 }}
            >
              Замер
            </Button>
          </Col>
          <Col xs={12} lg={8}>
            <Popconfirm
              title="Отметить как отсутствующий (0)?"
              okText="Да, 0"
              cancelText="Нет"
              onConfirm={onSetZero}
            >
              <Button
                danger
                size="large"
                disabled={loading}
                style={{ width: "100%", height: 46, borderRadius: 8 }}
              >
                Не найдено
              </Button>
            </Popconfirm>
          </Col>
        </Row>
      ) : (
        <Row gutter={8}>
          <Col span={14}>
            <Button
              size="large"
              icon={<EditOutlined />}
              onClick={onOpenEdit}
              disabled={loading}
              style={{ width: "100%", height: 44, borderRadius: 8 }}
            >
              Изменить факт ({fmt(line.counted_qty)})
            </Button>
          </Col>
          <Col span={10}>
            <Button
              size="large"
              type="text"
              icon={<ReloadOutlined />}
              onClick={onReset}
              disabled={loading}
              style={{ width: "100%", height: 44 }}
            >
              Сбросить
            </Button>
          </Col>
        </Row>
      )}
    </Card>
  );
}

// -------------------------------------------------------------
// Модалка сенсорного ввода остатка (Touch Keypad)
// -------------------------------------------------------------
function TouchQtyModal({
  line,
  onClose,
  onSave,
}: {
  line: PartCountLine;
  onClose: () => void;
  onSave: (qty: number) => void;
}) {
  const initial = line.counted_qty ?? line.expected_qty;
  const [val, setVal] = useState<number>(initial);

  const step = (delta: number) => {
    setVal((prev) => Math.max(0, Math.round((prev + delta) * 1000) / 1000));
  };

  return (
    <Modal
      open
      title={`Уточнение остатка · ${line.kind === "plenka" ? rollNo(line.material_unit_id) : line.name}`}
      okText="Сохранить факт"
      cancelText="Отмена"
      onCancel={onClose}
      onOk={() => onSave(val)}
      width={400}
      centered
      destroyOnClose
    >
      <div style={{ textAlign: "center", padding: "12px 0" }}>
        <Typography.Text type="secondary" style={{ fontSize: 13 }}>
          По учёту: <b>{fmt(line.expected_qty)} {line.unit}</b>
        </Typography.Text>

        <div style={{ margin: "16px 0" }}>
          <InputNumber
            size="large"
            value={val}
            onChange={(v) => setVal(v ?? 0)}
            min={0}
            step={line.kind === "plenka" ? 1 : 1}
            style={{ width: 200, fontSize: 24, textAlign: "center" }}
            addonAfter={line.unit}
            autoFocus
          />
        </div>

        {/* Быстрые сенсорные кнопки приращения */}
        <Typography.Text type="secondary" style={{ fontSize: 12, display: "block", marginBottom: 8 }}>
          Быстрая корректировка остатка:
        </Typography.Text>
        <Space wrap size={8} style={{ justifyContent: "center" }}>
          <Button size="large" onClick={() => step(-10)}>
            -10
          </Button>
          <Button size="large" onClick={() => step(-5)}>
            -5
          </Button>
          <Button size="large" onClick={() => step(-1)}>
            -1
          </Button>
          <Button size="large" onClick={() => step(1)}>
            +1
          </Button>
          <Button size="large" onClick={() => step(5)}>
            +5
          </Button>
          <Button size="large" onClick={() => step(10)}>
            +10
          </Button>
        </Space>

        <div style={{ marginTop: 16 }}>
          <Space size={8}>
            <Button onClick={() => setVal(line.expected_qty)}>Целиком ({fmt(line.expected_qty)})</Button>
            <Button danger onClick={() => setVal(0)}>
              Списать в 0
            </Button>
          </Space>
        </div>
      </div>
    </Modal>
  );
}

// -------------------------------------------------------------
// Модалка сличительной ведомости и завершения
// -------------------------------------------------------------
function SummaryModal({
  detail,
  onClose,
  onCloseSession,
  closing,
  actionsBusy,
  onMoveFound,
  onEditFact,
  onUndoMissing,
}: {
  detail: PartCountDetail;
  onClose: () => void;
  onCloseSession: () => void;
  closing: boolean;
  actionsBusy: boolean;
  onMoveFound?: (lineId: number, newCell: string) => void;
  onEditFact: (line: PartCountLine) => void;
  onUndoMissing: (lineId: number) => void;
}) {
  const diffs = detail.lines.filter((l) => l.counted_qty != null && l.diff !== 0);
  const left = detail.lines_total - detail.lines_counted;
  const foundFilm = detail.scope?.found_film ?? {};
  const found = Object.keys(foundFilm).length;
  const foundWithoutQty = detail.lines.filter((line) => line.counted_qty == null && Object.hasOwn(foundFilm, String(line.id))).length;
  const unchecked = left - foundWithoutQty;
  const moved = Object.keys(detail.scope?.moved_film ?? {}).length;
  const unknown = Object.keys(detail.scope?.unknown_barcodes ?? {}).length;
  const missingLines = detail.lines.filter((line) => line.expected_qty > 0 && line.counted_qty === 0);
  const foundElsewhere = detail.lines.filter((line) => {
    const id = String(line.id);
    const cell = foundFilm[id];
    return line.material_unit_id != null && (
      Object.hasOwn(detail.scope?.moved_film ?? {}, id) ||
      (Object.hasOwn(foundFilm, id) && (line.elsewhere || (cell && cell !== line.location_code?.toUpperCase())))
    );
  });

  return (
    <Modal
      open
      title={`📋 Сличительная ведомость · Инвентаризация №${detail.id}`}
      width={700}
      onCancel={onClose}
      footer={[
        <Button key="back" onClick={onClose}>
          Продолжить сканирование
        </Button>,
        <Popconfirm
          key="close"
          title={
            left > 0
              ? `Найдены без метража: ${foundWithoutQty}. Не проверены: ${unchecked}. Расхождений: ${diffs.length}. Закрыть ревизию?`
              : "Закрыть инвентаризацию? После закрытия сформируются акты расхождений."
          }
          okText="Да, закрыть"
          cancelText="Отмена"
          onConfirm={onCloseSession}
        >
          <Button type="primary" loading={closing}>
            Завершить ревизию
          </Button>
        </Popconfirm>,
      ]}
    >
      <Space orientation="vertical" size="middle" style={{ width: "100%" }}>
        <Row gutter={16}>
          <Col span={8}>
            <Statistic title="Всего позиций" value={detail.lines_total} />
          </Col>
          <Col span={8}>
            <Statistic
              title="Проверено"
              value={detail.lines_counted}
              valueStyle={{ color: "#52c41a" }}
              suffix={`/ ${detail.lines_total}`}
            />
          </Col>
          <Col span={8}>
            <Statistic
              title="Расхождений"
              value={diffs.length}
              valueStyle={{ color: diffs.length > 0 ? "#ff4d4f" : "#52c41a" }}
            />
          </Col>
        </Row>

        <Space wrap>
          <UiBadge>Найдено по бирке {found}</UiBadge>
          <UiBadge>Найдены без метража {foundWithoutQty}</UiBadge>
          <UiBadge>Не проверены {unchecked}</UiBadge>
          <UiBadge>Не найдено {missingLines.length}</UiBadge>
          <UiBadge>Перемещено {moved}</UiBadge>
          <UiBadge>Неизвестные бирки {unknown}</UiBadge>
        </Space>
        {foundElsewhere.length > 0 && (
          <section>
            <Typography.Title level={5}>Найдены по другому адресу ({foundElsewhere.length})</Typography.Title>
            <div style={{ maxHeight: 320, overflowY: "auto" }}>
              {foundElsewhere.map((line) => {
                const id = String(line.id);
                const cell = foundFilm[id];
                const movedTo = detail.scope?.moved_film?.[id];
                const source = movedTo ? detail.scope?.moved_film_from?.[id] : line.location_code;
                const canMove = cell && cell !== line.location_code?.toUpperCase() && !detail.closed_at;
                return (
                  <Card key={line.id} size="small" style={{ marginBottom: 8 }}>
                    <Space orientation="vertical">
                      <Typography.Text strong>{rollNo(line.material_unit_id)} · {line.name}</Typography.Text>
                      <Typography.Text>По учёту до сверки — {source ?? line.elsewhere ?? "адрес не записан"}</Typography.Text>
                      <Typography.Text>Найден — {cell ?? "ячейка не указана при скане"}</Typography.Text>
                      {movedTo && <UiBadge>Перемещён в {movedTo}</UiBadge>}
                      {!detail.closed_at && (
                        <Space wrap>
                          {canMove && onMoveFound && (
                            <Popconfirm title={`Переместить ${rollNo(line.material_unit_id)} в ${cell}?`}
                              disabled={actionsBusy} onConfirm={() => onMoveFound(line.id, cell)}>
                              <Button disabled={actionsBusy}>Переместить в найденную ячейку</Button>
                            </Popconfirm>
                          )}
                          <Button disabled={actionsBusy} onClick={() => onEditFact(line)}>Уточнить метраж</Button>
                        </Space>
                      )}
                    </Space>
                  </Card>
                );
              })}
            </div>
          </section>
        )}
        {missingLines.length > 0 && (
          <section>
            <Typography.Title level={5}>Отмечены как ненайденные ({missingLines.length})</Typography.Title>
            <div style={{ maxHeight: 320, overflowY: "auto" }}>
              {missingLines.map((line) => (
                <Card key={line.id} size="small" style={{ marginBottom: 8 }}>
                  <Space orientation="vertical">
                    <Typography.Text strong>{line.material_unit_id != null ? `${rollNo(line.material_unit_id)} · ` : ""}{line.name}</Typography.Text>
                    <Typography.Text>Искать в {line.location_code ?? "ячейке по учёту"} · По учёту {fmt(line.expected_qty)} {line.unit} · Факт 0</Typography.Text>
                    {!detail.closed_at && (
                      <Space wrap>
                        <Button disabled={actionsBusy} onClick={() => onUndoMissing(line.id)}>Вернуть в непроверенные</Button>
                        <Button disabled={actionsBusy} onClick={() => onEditFact(line)}>Уточнить факт</Button>
                      </Space>
                    )}
                  </Space>
                </Card>
              ))}
            </div>
          </section>
        )}
        <Divider style={{ margin: "12px 0" }} />

        {diffs.length === 0 && detail.lines_counted > 0 ? (
          <Alert
            type="success"
            showIcon
            message="По подтверждённому количеству расхождений нет"
          />
        ) : diffs.length > 0 ? (
          <div>
            <Typography.Title level={5} style={{ marginBottom: 8, color: "#cf1322" }}>
              Обнаруженные расхождения ({diffs.length}):
            </Typography.Title>
            <div style={{ maxHeight: 260, overflowY: "auto" }}>
              {diffs.map((l) => (
                <Card
                  key={l.id}
                  size="small"
                  style={{ marginBottom: 6, background: "#fff1f0", borderColor: "#ffa39e" }}
                >
                  <Row justify="space-between" align="middle">
                    <Col span={14}>
                      <Typography.Text strong>
                        {l.kind === "plenka" ? rollNo(l.material_unit_id) : l.name}
                      </Typography.Text>
                      {l.location_code && <UiBadge style={{ marginLeft: 6 }}>📍 {l.location_code}</UiBadge>}
                      <div style={{ fontSize: 12, color: "#666" }}>{l.name}</div>
                    </Col>
                    <Col span={10} style={{ textAlign: "right" }}>
                      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                        Учёт: {fmt(l.expected_qty)} → Факт: {fmt(l.counted_qty)}
                      </Typography.Text>
                      <div>
                        <UiBadge color={l.diff! < 0 ? "red" : "orange"} style={{ fontWeight: 600 }}>
                          {l.diff! < 0 ? `Недостача ${fmt(-l.diff!)}` : `Излишек +${fmt(l.diff!)}`} {l.unit}
                        </UiBadge>
                      </div>
                    </Col>
                  </Row>
                </Card>
              ))}
            </div>
          </div>
        ) : null}
      </Space>
    </Modal>
  );
}

// -------------------------------------------------------------
// Модалка открытия новой сессии для экспресс-ревизии
// -------------------------------------------------------------
type QuickRackValues = {
  warehouse_id: number;
  code: string;
  shelf_count: number;
  strip_capacity?: number;
};

function QuickRackForm({ warehouseId, isStrip, onCancel, onCreated }: {
  warehouseId?: number;
  isStrip: boolean;
  onCancel: () => void;
  onCreated: (cell: string) => void;
}) {
  const queryClient = useQueryClient();
  const submitting = useRef(false);
  const warehouses = useQuery({ queryKey: ["warehouses"], queryFn: listWarehouses });
  const create = useMutation({
    mutationFn: (values: QuickRackValues) => createRack({
      ...values,
      code: values.code.trim(),
      type: isStrip ? "strip" : "roll",
      strip_capacity: isStrip ? values.strip_capacity : null,
    }),
    onSuccess: async (rack) => {
      await queryClient.invalidateQueries({ queryKey: ["racks"] });
      onCreated(`${rack.code}-01`);
      message.success(`Стеллаж ${rack.code} создан, выбрана первая ячейка`);
    },
    onError: (error) => message.error(apiErrorMessage(error, "Не удалось создать стеллаж")),
    onSettled: () => { submitting.current = false; },
  });

  return (
    <Card size="small" title={isStrip ? "Новый штрипсовый стеллаж" : "Новый рулонный стеллаж"}>
      <Form<QuickRackValues>
        layout="vertical"
        initialValues={{ warehouse_id: warehouseId, shelf_count: 1, strip_capacity: 10 }}
        disabled={create.isPending}
        onFinish={(values) => {
          if (submitting.current) return;
          submitting.current = true;
          create.mutate(values);
        }}
      >
        <Form.Item name="warehouse_id" label="Склад" rules={[{ required: true }]}>
          <Select size="large" loading={warehouses.isPending}
            options={(warehouses.data ?? []).filter((warehouse) => warehouse.is_active)
              .map((warehouse) => ({ value: warehouse.id, label: warehouse.name }))} />
        </Form.Item>
        {warehouses.isError && (
          <Alert type="error" title="Не удалось загрузить склады"
            action={<Button onClick={() => void warehouses.refetch()}>Повторить</Button>} />
        )}
        <Form.Item name="code" label="Код стеллажа" rules={[{ required: true, whitespace: true, max: 128 }]}>
          <Input size="large" maxLength={128} placeholder="Например, ПМ-1" />
        </Form.Item>
        <Form.Item name="shelf_count" label="Сколько ячеек создать" rules={[{ required: true, type: "integer", min: 1 }]}>
          <InputNumber size="large" min={1} precision={0} style={{ width: "100%" }} />
        </Form.Item>
        {isStrip && (
          <Form.Item name="strip_capacity" label="Вместимость ячейки, штрипсов" rules={[{ required: true, type: "integer", min: 1 }]}>
            <InputNumber size="large" min={1} precision={0} style={{ width: "100%" }} />
          </Form.Item>
        )}
        <Space wrap>
          <Button type="primary" size="large" htmlType="submit" loading={create.isPending} disabled={warehouses.isError}>
            Создать стеллаж
          </Button>
          <Button size="large" onClick={onCancel}>Отмена</Button>
        </Space>
      </Form>
    </Card>
  );
}

function NewExpressModal({
  onClose,
  onStarted,
}: {
  onClose: () => void;
  onStarted: (id: number) => void;
}) {
  const { user } = useAuth();
  const [form] = Form.useForm<{ place: string; rackId?: number; cells?: string[]; note?: string }>();
  const place = Form.useWatch("place", form);
  const rackId = Form.useWatch("rackId", form);
  const cells = Form.useWatch("cells", form);
  const warehouseId = place?.startsWith("warehouse|") ? Number(place.split("|")[1]) : undefined;
  const racksQuery = useQuery({
    queryKey: ["racks", warehouseId],
    queryFn: () => listRacks(warehouseId),
    enabled: warehouseId != null,
  });
  const racks = (racksQuery.data ?? []).filter((rack) => rack.is_active);
  const rack = racks.find((candidate) => candidate.id === rackId);
  const preview = useQuery({
    queryKey: ["warehouse-count-preview", warehouseId, rackId, cells],
    queryFn: () => previewWarehouseCount(warehouseId!, rackId, cells),
    enabled: warehouseId != null,
  });
  const placesQuery = useQuery({ queryKey: ["count-places"], queryFn: listCountPlaces });
  const places = placesQuery.data ?? [];

  const grouped = useMemo(() => {
    const m = new Map<string, CountPlace[]>();
    for (const p of places) m.set(p.group, [...(m.get(p.group) ?? []), p]);
    return [...m.entries()].map(([label, ps]) => ({
      label,
      options: ps.map((p) => ({ value: `${p.place_type}|${p.place_ref ?? ""}`, label: p.name })),
    }));
  }, [places]);

  const defaultPlace = useMemo(() => {
    if (user?.area) {
      const match = places.find((p) => p.place_type === "area" && p.place_ref === user.area);
      if (match) return `${match.place_type}|${match.place_ref ?? ""}`;
    }
    return undefined;
  }, [user, places]);

  const start = useMutation({
    mutationFn: (v: { place: string; rackId?: number; cells?: string[]; note?: string }) => {
      const [type, ref] = v.place.split("|");
      return startPartCount({
        place_type: type as any,
        place_ref: ref || null,
        scope: { group_ids: [], stages: [], ...(type === "warehouse" && v.rackId ? { rack_id: v.rackId, cell_codes: v.cells } : {}) },
        note: v.note || "Экспресс-ревизия с планшета",
      });
    },
    onSuccess: (d) => {
      message.success(`Ревизия №${d.id} начата!`);
      onStarted(d.id);
    },
    onError: (e) => message.error(apiErrorMessage(e, "Не удалось начать инвентаризацию")),
  });

  return (
    <Modal
      open
      title="Начать экспресс-ревизию у стеллажа"
      okText="Начать ревизию"
      cancelText="Отмена"
      onCancel={onClose}
      onOk={() => form.submit()}
      okButtonProps={{ loading: start.isPending }}
    >
      <Form
        form={form}
        layout="vertical"
        initialValues={{ place: defaultPlace }}
        onFinish={(v) => start.mutate(v)}
      >
        <Form.Item
          name="place"
          label="Где проводим ревизию"
          rules={[{ required: true, message: "Выберите склад или участок" }]}
        >
          <Select
            size="large"
            showSearch
            optionFilterProp="label"
            placeholder="Выберите склад или участок"
            options={grouped}
            onChange={() => form.setFieldsValue({ rackId: undefined, cells: undefined })}
          />
        </Form.Item>
        {warehouseId != null && (
          <Form.Item name="rackId" label="Стеллаж" extra="Без выбора в ревизию попадёт весь склад">
            <Select size="large" allowClear showSearch optionFilterProp="label"
              loading={racksQuery.isPending} placeholder="Весь склад"
              options={racks.map((entry) => ({ value: entry.id, label: entry.code }))}
              onChange={() => form.setFieldValue("cells", undefined)} />
          </Form.Item>
        )}
        {rack && (
          <Form.Item name="cells" label="Ячейки" extra="Без выбора в ревизию попадёт весь стеллаж">
            <Select size="large" mode="multiple" placeholder="Весь стеллаж"
              options={Array.from({ length: rack.shelf_count }, (_, index) => {
                const value = `${rack.code}-${String(index + 1).padStart(2, "0")}`;
                return { value, label: value };
              })} />
          </Form.Item>
        )}
        {warehouseId != null && (
          <Alert type={preview.isError ? "warning" : "info"} showIcon style={{ marginBottom: 16 }}
            title={preview.isPending ? "Считаем позиции…" : preview.isError
              ? "Не удалось загрузить число позиций"
              : `По учёту ожидается ${preview.data?.expected_units ?? 0} ед.`} />
        )}
        <Form.Item name="note" label="Заметка (необязательно)">
          <Input placeholder="Например: Стеллажи Д и А (еженедельная проверка)" />
        </Form.Item>
      </Form>
    </Modal>
  );
}
