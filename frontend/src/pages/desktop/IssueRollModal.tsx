import { useEffect, useState } from "react";
import {
  Button,
  InputNumber,
  Modal,
  Select,
  Space,
  Spin,
  Table,
  Tag,
  Typography,
  message,
} from "antd";
import { ThunderboltOutlined } from "@ant-design/icons";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { issueUnitDirect, searchUnits, type MaterialUnit } from "../../api/units";
import { UnitLink } from "../../components/EntityLink";
import QrScanButton from "../../components/QrScanButton";
import { apiErrorMessage } from "../../utils/apiError";
import { isWidthMatch, listWidthAnalogGroups } from "../../api/widthAnalogs";

const { Text } = Typography;

// Допуск по ширине штрипса — как на сервере (backend/app/core/constants.py).
const WIDTH_TOLERANCE_MM = 10;

interface IssueModalProps {
  open: boolean;
  onClose: () => void;
  // Если строка задания задана — выдача под потребность; иначе — свободная выдача
  targetLine?: {
    lineId: number;
    taskId: number;
    taskName: string;
    area: string;
    areaName: string;
    film: string;
    stripWidthMm: number;
    toIssueM: number;
    /** Ключ номенклатуры строки «материал-цвет-толщина» — точное совпадение плёнки (09.12.2026). */
    specKey?: string | null;
  } | null;
  defaultArea?: string | null;
  areas?: Array<{ area: string; area_name: string }>;
}

export default function IssueRollModal({
  open,
  onClose,
  targetLine,
  defaultArea,
  areas = [],
}: IssueModalProps) {
  const qc = useQueryClient();
  const [selectedArea, setSelectedArea] = useState<string | null>(
    targetLine?.area ?? defaultArea ?? (areas[0]?.area ?? null)
  );
  const [manualRollId, setManualRollId] = useState<number | null>(null);

  // Подбор плёнки под строку задания (09.12.2026): только та же номенклатура
  // (материал, цвет, толщина) и та же ширина штрипса — с допуском и аналогами,
  // как принимает сервер. Раньше условие было «ширина ИЛИ плёнка», и в список
  // попадали чужие цвета и чужие ширины, которые сервер всё равно отклонял.
  const availableQuery = useQuery({
    queryKey: ["warehouse-available-rolls", targetLine?.film, targetLine?.stripWidthMm, targetLine?.specKey],
    queryFn: async () => {
      const [units, analogGroups] = await Promise.all([
        searchUnits({
          status: "На_хранении",
          unassigned_only: true,
        }),
        listWidthAnalogGroups(),
      ]);
      if (!targetLine) return units;
      const targetWidth = targetLine.stripWidthMm;
      return units.filter((u) => {
        const sku = u.material_sku;
        if (!sku) return false;
        if (targetLine.specKey) {
          // точное совпадение материала, цвета и толщины
          if (`${sku.material.id}-${sku.color.id}` !== targetLine.specKey.split("-").slice(0, 2).join("-")) return false;
        } else if (targetLine.film) {
          // без структурного ключа — запасная проверка по названию «материал цвет»
          const filmTitle = `${sku.material.name} ${sku.color.name}`.trim().toLowerCase();
          if (!targetLine.film.toLowerCase().includes(filmTitle)) return false;
        }
        return (
          isWidthMatch(analogGroups, u.width_mm, targetWidth) ||
          Math.abs(u.width_mm - targetWidth) <= WIDTH_TOLERANCE_MM
        );
      });
    },
    enabled: open,
  });

  const issueDirectMutation = useMutation({
    mutationFn: async ({ unitId, lineId, area }: { unitId: number; lineId?: number; area: string }) => {
      return await issueUnitDirect(unitId, area, lineId);
    },
    onSuccess: (unit) => {
      message.success(`Рулон №${unit.id} успешно выдан на участок!`);
      qc.invalidateQueries({ queryKey: ["film-issue-board"] });
      qc.invalidateQueries({ queryKey: ["production-tasks"] });
      onClose();
    },
    onError: (err) => {
      message.error(apiErrorMessage(err, "Не удалось выдать рулон"));
    },
  });

  // Выбор рулона (09.12.2026): ввод номера, сканирование QR, «Выбрать» в списке
  // и «Автоподбор FIFO» только подставляют рулон. Сама выдача — отдельным
  // нажатием «Выдать на участок»: случайное касание на планшете ничего не выдаёт.
  const handleAutoFifo = () => {
    if (!targetLine) return;
    const candidates = availableQuery.data ?? [];
    if (!candidates.length) {
      message.warning("На складе нет свободных рулонов этой плёнки.");
      return;
    }
    // Самый старый рулон по FIFO (минимальный ID / дата прихода)
    const oldest = candidates.reduce((prev, curr) => (curr.id < prev.id ? curr : prev));
    setManualRollId(oldest.id);
  };

  // Сброс выбора при открытии окна: рулон, выбранный в прошлый раз, выдавать нельзя.
  useEffect(() => {
    if (open) setManualRollId(null);
  }, [open]);

  const availableUnits = availableQuery.data ?? [];
  const selectedUnit = availableUnits.find((u) => u.id === manualRollId) ?? null;
  const isStripUnit = (u: MaterialUnit) =>
    u.is_strip || !!u.parent_id || (u.width_mm != null && u.width_mm < 500);

  const areaCode = targetLine?.area ?? selectedArea;
  const isLineMode = !!targetLine;

  return (
    <Modal
      open={open}
      onCancel={onClose}
      footer={null}
      width={720}
      title={
        isLineMode
          ? `⚡ Выдача плёнки под задание: ${targetLine?.taskName}`
          : "➕ Свободная выдача плёнки на участок (рулон / штрипс)"
      }
      destroyOnHidden
    >
      <Space orientation="vertical" size="middle" style={{ width: "100%" }}>
        {isLineMode ? (
          <div style={{ background: "#f5f5f5", padding: "10px 14px", borderRadius: 8 }}>
            <Space size={16} wrap>
              <div>
                <Text type="secondary" style={{ fontSize: 12 }}>Участок-получатель:</Text>
                <div><Text strong>{targetLine?.areaName}</Text></div>
              </div>
              <div>
                <Text type="secondary" style={{ fontSize: 12 }}>Плёнка:</Text>
                <div><Text strong>{targetLine?.film}</Text></div>
              </div>
              <div>
                <Text type="secondary" style={{ fontSize: 12 }}>Штрипс:</Text>
                <div><Tag color="blue">{targetLine?.stripWidthMm} мм</Tag></div>
              </div>
              <div>
                <Text type="secondary" style={{ fontSize: 12 }}>К выдаче:</Text>
                <div><Text strong style={{ color: "#cf1322" }}>{Math.round(targetLine?.toIssueM ?? 0)} м</Text></div>
              </div>
            </Space>
          </div>
        ) : (
          <div>
            <Text style={{ fontSize: 13, marginBottom: 4, display: "block" }}>
              Выберите участок-получатель:
            </Text>
            <Select
              style={{ width: "100%" }}
              placeholder="Участок"
              value={selectedArea ?? undefined}
              onChange={(val) => setSelectedArea(val)}
              options={areas.map((a) => ({ value: a.area, label: a.area_name }))}
            />
          </div>
        )}

        {/* Быстрый ввод / сканирование номера рулона */}
        <div style={{ background: "#fafafa", padding: "12px", borderRadius: 8, border: "1px dashed #d9d9d9" }}>
          <Text strong style={{ fontSize: 13, display: "block", marginBottom: 6 }}>
            {isLineMode ? "Ввести или отсканировать конкретный рулон:" : "Номер рулона со склада:"}
          </Text>
          <Space wrap align="center">
            <InputNumber
              placeholder="№ рулона / ID"
              style={{ width: 160, minHeight: 44 }}
              value={manualRollId}
              onChange={(val) => setManualRollId(val)}
            />
            <QrScanButton
              size="middle"
              tooltip="Сканировать QR с бирки рулона"
              onScan={(code) => {
                const digits = String(code)
                  .split("")
                  .filter((ch) => ch >= "0" && ch <= "9")
                  .join("");
                const num = parseInt(digits, 10);
                if (!isNaN(num)) {
                  setManualRollId(num);
                } else {
                  message.warning("В QR не найден номер рулона.");
                }
              }}
            />
            {isLineMode && (
              <Button
                icon={<ThunderboltOutlined style={{ color: "#faad14" }} />}
                disabled={!availableUnits.length}
                style={{ minHeight: 44 }}
                onClick={handleAutoFifo}
              >
                Автоподбор FIFO
              </Button>
            )}
          </Space>

          {/* Что именно будет выдано — видно до нажатия */}
          <div
            style={{
              marginTop: 10,
              padding: "10px 12px",
              borderRadius: 8,
              background: !manualRollId ? "#f5f5f5" : selectedUnit ? "#f6ffed" : "#fffbe6",
              border:
                "1px solid " +
                (!manualRollId ? "#e8e8e8" : selectedUnit ? "#b7eb8f" : "#ffe58f"),
            }}
          >
            {!manualRollId ? (
              <Text type="secondary">
                Выберите рулон: введите номер, отсканируйте QR, нажмите «Выбрать» в списке
                или «Автоподбор FIFO». Выдача произойдёт только по кнопке «Выдать на участок».
              </Text>
            ) : selectedUnit ? (
              <Space size={12} wrap>
                <Text strong>Будет выдан:</Text>
                <Tag color={isStripUnit(selectedUnit) ? "orange" : "blue"}>
                  {isStripUnit(selectedUnit) ? "Штрипс" : "Рулон"}
                </Tag>
                <UnitLink id={selectedUnit.id} />
                <Text>
                  {(selectedUnit.material_sku?.material?.name ?? "").trim() +
                    " " +
                    (selectedUnit.material_sku?.color?.name ?? "").trim()}
                </Text>
                <Text>{selectedUnit.width_mm} мм</Text>
                <Text strong>{Math.round(selectedUnit.length_m)} м</Text>
                {selectedUnit.location_code ? (
                  <Tag color="geekblue">{selectedUnit.location_code}</Tag>
                ) : null}
              </Space>
            ) : (
              <Text>
                Рулон №{manualRollId} не найден среди свободных на складе — проверьте номер
                перед выдачей.
              </Text>
            )}
          </div>

          <Button
            type="primary"
            size="large"
            block
            style={{ marginTop: 10, minHeight: 48, fontWeight: 600 }}
            disabled={!manualRollId || !areaCode}
            loading={issueDirectMutation.isPending}
            onClick={() => {
              if (manualRollId && areaCode) {
                issueDirectMutation.mutate({
                  unitId: manualRollId,
                  lineId: targetLine?.lineId,
                  area: areaCode,
                });
              }
            }}
          >
            Выдать на участок
          </Button>
        </div>
        {/* Подходящие рулоны и штрипсы на складе */}
        {isLineMode && (
          <div>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
              <Text strong style={{ fontSize: 13 }}>
                Плёнка в наличии на складе (рулоны и нарезанные штрипсы):
              </Text>
              {availableQuery.isFetching && <Spin size="small" />}
            </div>

            <Table<MaterialUnit>
              size="small"
              rowKey="id"
              dataSource={availableQuery.data ?? []}
              loading={availableQuery.isLoading}
              pagination={{ pageSize: 5 }}
              onRow={(u) => ({
                style: u.id === manualRollId ? { background: "#f6ffed" } : undefined,
              })}
              columns={[
                {
                  title: "Тип и №",
                  dataIndex: "id",
                  render: (id: number, u) => {
                    const isStrip = isStripUnit(u);
                    return (
                      <Space size={4}>
                        <Tag color={isStrip ? "orange" : "blue"}>{isStrip ? "Штрипс" : "Рулон"}</Tag>
                        <UnitLink id={id} />
                      </Space>
                    );
                  },
                },
                {
                  title: "Плёнка",
                  render: (_, u) =>
                    `${u.material_sku?.material?.name ?? ""} ${u.material_sku?.color?.name ?? ""}`.trim() || "—",
                },
                {
                  title: "Ширина",
                  dataIndex: "width_mm",
                  align: "right",
                  render: (w: number) => `${w} мм`,
                },
                {
                  title: "Остаток",
                  dataIndex: "length_m",
                  align: "right",
                  render: (l: number) => `${Math.round(l)} м`,
                },
                {
                  title: "Ячейка",
                  dataIndex: "location_code",
                  render: (loc: string | null) => (loc ? <Tag color="geekblue">{loc}</Tag> : "—"),
                },
                {
                  title: "Действие",
                  align: "right",
                  render: (_, u) =>
                    u.id === manualRollId ? (
                      <Tag color="green">Выбрано</Tag>
                    ) : (
                      <Button
                        size="middle"
                        style={{ minHeight: 44, minWidth: 96 }}
                        onClick={() => setManualRollId(u.id)}
                      >
                        Выбрать
                      </Button>
                    ),
                },
              ]}
              locale={{
                emptyText: "На складе нет свободных штрипсов этой плёнки и ширины. Требуется нарезка целого рулона на штрипсы.",
              }}
            />
          </div>
        )}
      </Space>
    </Modal>
  );
}
