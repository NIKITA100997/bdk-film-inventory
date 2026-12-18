import { operationalFilmLabel } from "./model";
import { Alert } from "antd";
import { useDoubleSubmitGuard } from "../../../utils/useDoubleSubmitGuard";
import { useOpKeys } from "../../../utils/opKey";
import { invalidateStockQueries } from "../../../api/queryKeys";
import { useState, useMemo } from "react";
import { useMutation } from "@tanstack/react-query";
import {
  Button,
  Form,
  InputNumber,
  Popconfirm,
  Select,
  Space,
  Tag,
  Tooltip,
  Typography,
  message,
} from "antd";
import {
  batchIssueToArea,
  type MaterialUnit,
} from "../../../api/units";
import ResponsiveTable from "../../../components/ResponsiveTable";
import { rollNo } from "../../../utils/lotNo";
import { makeDonorUnit } from "./model";
import { type IssueState } from "./useIssue";

/** «Выдать без задания» — ручной подбор (06.10: из Issue.tsx). */
export default function ManualPanel({ s }: { s: IssueState }) {
  const { navigate, qc, setCuttingSession, manualSkuId, setManualSkuId, manualArea, setManualArea, manualForm, manualDonor, setManualDonor, manualElsewhere, manualSkusQuery, manualSkus, manualSpec, factoryBatch, sourceWarehouseId, sitesQuery, areaOptions, confirmIfWrongWarehouse, finishSingleCut, manualSku, manualAvailableQuery, manualDirectMutation, issueManualUnit, manualFindMutation, issueBySize } = s;
  const [selectedUnitIds, setSelectedUnitIds] = useState<number[]>([]);
  const availableUnits = manualAvailableQuery.data ?? [];
  const areaLabel = areaOptions.find((option) => option.value === manualArea)?.label ?? manualArea;

  const selectedTotalM = useMemo(() => {
    const set = new Set(selectedUnitIds);
    return availableUnits.filter((u) => set.has(u.id)).reduce((sum, u) => sum + Number(u.length_m || 0), 0);
  }, [availableUnits, selectedUnitIds]);

  const keys = useOpKeys();
  const scope = JSON.stringify([manualArea, sourceWarehouseId, [...selectedUnitIds].sort((a, b) => a - b)]);
  const batchIssueMutation = useMutation({
    mutationFn: async () => {
      if (!manualArea) throw new Error("Выберите участок выдачи");
      if (factoryBatch && sourceWarehouseId === undefined) throw new Error("Склад Северный не определён");
      if (selectedUnitIds.length === 0) throw new Error("Выберите хотя бы один рулон или штрипс");
      return batchIssueToArea({
        unit_ids: selectedUnitIds,
        area: manualArea,
        source_warehouse_id: sourceWarehouseId,
        note: "Массовое перемещение пачки в цех",
      }, keys.get(scope));
    },
    onSuccess: (res) => {
      keys.done(scope);
      message.success(`Перемещено ${res.issued_count} шт. (${res.total_meters} м) на участок ${areaLabel}`);
      setSelectedUnitIds([]);
      void invalidateStockQueries(qc);
      qc.invalidateQueries({ queryKey: ["film-issue-board"] });
      qc.invalidateQueries({ queryKey: ["production-tasks"] });
    },
    onError: (e: any) => {
      message.error(e?.response?.data?.detail || e?.message || "Ошибка массового перемещения");
      if (factoryBatch && e?.response?.status === 409) {
        setSelectedUnitIds([]);
        void manualAvailableQuery.refetch();
      }
    },
  });

  const { isSubmitting, guardedAction } = useDoubleSubmitGuard(async () => {
    await batchIssueMutation.mutateAsync().catch(() => { /* onError displays the failure */ });
  });

  return (
              <Space orientation="vertical" style={{ width: "100%" }}>
                {manualSpec ? (
                  <Typography.Text type="secondary">Плёнка выбрана на доске Фабрики. Для пачки доступны остатки с Северного.</Typography.Text>
                ) : (
                  <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
                    Для случаев, когда плёнка не относится ни к одному заданию — проба, списание и т.п. Строгая
                    проверка соответствия здесь не действует.
                  </Typography.Text>
                )}
                {factoryBatch && !sitesQuery.isPending && sourceWarehouseId === undefined && (
                  <Alert type="error" showIcon title="Не удалось определить склад Северного" />
                )}
                {manualSkusQuery.isError && <Alert type="error" showIcon title="Не удалось загрузить позиции плёнки"
                  action={<Button onClick={() => void manualSkusQuery.refetch()}>Повторить</Button>} />}
                {manualSpec && manualSkusQuery.isSuccess && manualSkus.length === 0 &&
                  <Alert type="warning" showIcon title="По выбранной плёнке нет складского остатка" />}
                <Select
                  showSearch
                  style={{ width: "100%" }}
                  placeholder="Позиция материала"
                  loading={manualSkusQuery.isLoading}
                  options={manualSkus.map((s) => ({ value: s.id, label: operationalFilmLabel(s) }))}
                  filterOption={(input, option) => String(option?.label ?? "").toLowerCase().includes(input.toLowerCase())}
                  value={manualSkuId ?? undefined}
                  onChange={(v) => {
                    setSelectedUnitIds([]);
                    setManualSkuId(v);
                    setManualDonor(null);
                  }}
                />
                <Select
                  style={{ width: "100%" }}
                  placeholder="Участок выдачи"
                  options={areaOptions}
                  value={manualArea ?? undefined}
                  disabled={factoryBatch}
                  onChange={(v) => setManualArea(v)}
                />
                {manualSku && (
                  <>
                    {manualAvailableQuery.isError && (
                      <Alert type="error" showIcon title="Не удалось загрузить остатки плёнки"
                        action={<Button onClick={() => void manualAvailableQuery.refetch()}>Повторить</Button>} />
                    )}
                    {availableUnits.length > 0 && (
                      <Space size={8} wrap style={{ marginBottom: 8, marginTop: 4 }}>
                        <Button
                          size="middle"
                          style={{ minHeight: 44 }}
                          onClick={() => setSelectedUnitIds(availableUnits.map((u) => u.id))}
                        >
                          Выбрать все ({availableUnits.length} шт.)
                        </Button>
                        {selectedUnitIds.length > 0 && (
                          <Button size="middle" style={{ minHeight: 44 }} onClick={() => setSelectedUnitIds([])}>
                            Снять выбор
                          </Button>
                        )}
                      </Space>
                    )}
                    <ResponsiveTable<MaterialUnit>
                      size="small"
                      rowKey="id"
                      loading={manualAvailableQuery.isLoading || (factoryBatch && sitesQuery.isPending)}
                      dataSource={manualAvailableQuery.data ?? []}
                      rowSelection={{
                        selectedRowKeys: selectedUnitIds,
                        onChange: (keys) => setSelectedUnitIds(keys as number[]),
                      }}
                      pagination={false}
                      scroll={{ x: "max-content" }}
                      locale={{ emptyText: factoryBatch ? "Этой плёнки нет на складе Северного" : "Ничего нет на хранении" }}
                      columns={[
                        { title: "№", dataIndex: "id", render: (v: number) => rollNo(v) },
                        { title: "Ширина×длина", render: (_, u) => `${u.width_mm} мм × ${u.length_m} м` },
                        { title: "Ячейка", dataIndex: "location_code", render: (v) => v ?? "—" },
                        {
                          title: "",
                          render: (_, u) => factoryBatch ? (
                            <Button
                              size="middle"
                              style={{ minHeight: 44 }}
                              aria-pressed={selectedUnitIds.includes(u.id)}
                              onClick={() => setSelectedUnitIds((ids) => ids.includes(u.id)
                                ? ids.filter((id) => id !== u.id)
                                : [...ids, u.id])}
                            >
                              {selectedUnitIds.includes(u.id) ? "Снять отметку" : "В пачку"}
                            </Button>
                          ) : (
                            <Button
                              size="middle"
                              type="primary"
                              disabled={!manualArea}
                              loading={manualDirectMutation.isPending}
                              style={{ minHeight: 44 }}
                              onClick={() =>
                                confirmIfWrongWarehouse(u.warehouse_name, manualArea, () => void issueManualUnit(u.id))
                              }
                            >
                              Выдать целиком
                            </Button>
                          ),
                        },
                      ]}
                    />
                    {selectedUnitIds.length > 0 && (
                      <div
                        style={{
                          marginTop: 8,
                          marginBottom: 8,
                          padding: "10px 14px",
                          background: "#F6FFED",
                          border: "1px solid #B7EB8F",
                          borderRadius: 8,
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                          flexWrap: "wrap",
                          gap: 8,
                        }}
                      >
                        <Space size={8} wrap>
                          <Typography.Text strong>Выбрано для отправки:</Typography.Text>
                          <Tag color="green" style={{ fontSize: 13, padding: "2px 8px" }}>
                            {selectedUnitIds.length} шт. · {Math.round(selectedTotalM * 10) / 10} м
                          </Tag>
                        </Space>
                        <Popconfirm
                          title={`Переместить пачку из ${selectedUnitIds.length} шт. (${Math.round(selectedTotalM * 10) / 10} м) на участок ${areaLabel ?? "—"}?`}
                          disabled={!manualArea}
                          okText="Да, переместить"
                          cancelText="Отмена"
                          onConfirm={guardedAction}
                        >
                          <Button
                            type="primary"
                            disabled={!manualArea}
                            loading={isSubmitting}
                            style={{ background: "#389e0d", minHeight: 48, paddingInline: 18 }}
                          >
                            🚀 Переместить пачку на {areaLabel ?? "участок"}
                          </Button>
                        </Popconfirm>
                      </div>
                    )}
                    {!factoryBatch && <Form form={manualForm} layout="inline" onFinish={(v) => void issueBySize(v)}>
                      <Form.Item name="width_mm" rules={[{ required: true }]}>
                        <InputNumber placeholder="Ширина, мм" min={1} style={{ width: 120 }} />
                      </Form.Item>
                      <Form.Item name="length_m" rules={[{ required: true }]}>
                        <InputNumber placeholder="Длина, м" min={0.1} step={0.1} style={{ width: 120 }} />
                      </Form.Item>
                      <Button htmlType="submit" disabled={!manualArea} loading={manualFindMutation.isPending}>
                        Найти и выдать
                      </Button>
                    </Form>}
                    {manualElsewhere && (
                      <div style={{ background: "#FBEAE7", border: "1px solid #E3B5AC", borderRadius: 10, padding: 12 }}>
                        <div style={{ fontWeight: 700, color: "#B8483C" }}>Материал есть на другом складе</div>
                        <div style={{ fontSize: 12.5, color: "#8C4238", marginTop: 4 }}>
                          Есть на складе «{manualElsewhere}» — подготовьте (нарежьте) там и отправьте через «Перемещения
                          между складами», затем выдайте уже с домашнего склада.
                        </div>
                        <Button size="small" style={{ marginTop: 8 }} onClick={() => navigate("/warehouse-transfers")}>
                          Перейти к перемещениям
                        </Button>
                      </div>
                    )}
                    {manualDonor && (
                      <div style={{ background: "#FBF0E3", border: "1px solid #ECC79B", borderRadius: 10, padding: 12 }}>
                        <div style={{ fontWeight: 700, color: "#A8631E" }}>
                          ⚡ Точного совпадения нет — есть донор {rollNo(manualDonor.unit_id)}
                        </div>
                        <div style={{ fontSize: 12.5, marginTop: 4 }}>
                          {manualDonor.width_mm} мм, класс{" "}
                          <Tooltip title="ABC по расходу: A — самые ходовые ширины (80% расхода), B — следующие до 95%, C — редкие, донор режут в первую очередь именно из C/B">
                            <span style={{ textDecoration: "underline dotted" }}>{manualDonor.width_class}</span>
                          </Tooltip>
                          {manualDonor.days_in_storage !== undefined && manualDonor.days_in_storage > 0 && (
                            <Tag color="volcano" style={{ marginLeft: 6 }}>лежалый {manualDonor.days_in_storage} дн.</Tag>
                          )}
                          <br />
                          Отрежем {manualDonor.recommended_cut_mm} мм, отход {manualDonor.waste_mm} мм.
                        </div>
                        <Button
                          type="primary"
                          block
                          style={{ marginTop: 10 }}
                          disabled={!manualArea}
                          onClick={() => {
                            if (!manualSku || !manualArea) return;
                            setCuttingSession({
                              donor: makeDonorUnit(
                                manualDonor.unit_id,
                                manualDonor.width_mm,
                                manualDonor.length_m,
                                manualDonor.warehouse_name,
                                manualSku,
                              ),
                              widthCuts: [
                                {
                                  width_mm: manualDonor.recommended_cut_mm,
                                  area: manualArea,
                                  label: "Ручной подбор",
                                  locked: false,
                                },
                              ],
                              onDone: (res) => {
                                finishSingleCut(res);
                                setManualDonor(null);
                                qc.invalidateQueries({ queryKey: ["issue-manual-available"] });
                              },
                            });
                          }}
                        >
                          ⚡ Разрезать и выдать
                        </Button>
                      </div>
                    )}
                  </>
                )}
              </Space>
  );

}
