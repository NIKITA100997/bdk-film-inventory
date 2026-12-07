import { useState } from "react";
import { Alert, Button, Card, DatePicker, Form, InputNumber, Select, Space, Switch, Typography, List, Row, Col, message } from "antd";
import dayjs, { type Dayjs } from "dayjs";
import Statistic from "../../components/Statistic";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { receiveUnits, printLabel, printLabelsBatch, skuLabel, type MaterialUnit, type ReceiveRequest } from "../../api/units";
import { listRacks, getRackOccupancy } from "../../api/storage";
import QueryErrorNotice from "../../components/QueryErrorNotice";
import DictAutoComplete from "../../components/DictAutoComplete";
import ExistingSkuPicker from "../../components/ExistingSkuPicker";
import { toOccurredAtIso } from "../../utils/occurredAt";
import { rollNo } from "../../utils/lotNo";

type LineValues = {
  shelf: number;
  material: string;
  color: string;
  thickness: string;
  manufacturer: string;
  width_mm: number;
  length_m: number;
  quantity: number;
  marked_illiquid?: boolean;
};

// Плейсхолдеры вместо УПД/паллеты — эта плёнка физически уже стоит на
// складе с момента до перехода на систему, реального документа поставки
// нет и не будет; тот же приём, что уже используется для регистрации
// единицы вне сессии приёмки (MaterialsExplorer.tsx).
const NO_DOCUMENT_UPD = "Без документа";
const NO_DOCUMENT_PALLET = "-";

/** Ввод первоначальных остатков (раздел про уже заполненные стеллажи) —
 * отдельный от обычной приёмки сценарий: не "пришла партия от
 * поставщика, найти место", а "стою у стеллажа, который уже полон,
 * считаю и заношу по полкам". Тот же бэкенд, что у приёмки (POST
 * /units/receive поддерживает явный location_code — единица сразу
 * встаёт на нужную полку без отдельного вызова автоподбора места), та
 * же печать этикеток пачкой в конце (printLabelsBatch), что в
 * Receive.tsx — просто организовано вокруг стеллажа, а не вокруг УПД. */
export default function InitialStock({ embedded = false }: { embedded?: boolean }) {
  const qc = useQueryClient();
  const [rackId, setRackId] = useState<number | null>(null);
  const [sessionUnits, setSessionUnits] = useState<MaterialUnit[]>([]);
  const [lastAdded, setLastAdded] = useState<MaterialUnit[] | null>(null);
  const [finished, setFinished] = useState(false);
  const [occurredAt, setOccurredAt] = useState<Dayjs | null>(null);
  const [lineForm] = Form.useForm<LineValues>();

  const racksQuery = useQuery({ queryKey: ["racks"], queryFn: ({ signal }) => listRacks(undefined, signal) });
  const activeRacks = (racksQuery.data ?? []).filter((r) => r.is_active);
  const selectedRack = activeRacks.find((r) => r.id === rackId) ?? null;

  const occupancyQuery = useQuery({
    queryKey: ["rack-occupancy", rackId],
    queryFn: ({ signal }) => getRackOccupancy(rackId!, signal),
    enabled: rackId != null,
  });
  const availableShelves = (occupancyQuery.data ?? []).filter((c) => c.units.length < c.capacity);

  const selectedShelfNumber = Form.useWatch("shelf", lineForm);
  const selectedShelf = (occupancyQuery.data ?? []).find((c) => c.shelf === selectedShelfNumber);
  const remainingCapacity = selectedShelf ? selectedShelf.capacity - selectedShelf.units.length : 1;
  const isIlliquid = Form.useWatch("marked_illiquid", lineForm);

  const addLineMutation = useMutation({
    mutationFn: (values: LineValues) => {
      const shelfCell = (occupancyQuery.data ?? []).find((c) => c.shelf === values.shelf)!;
      const payload: ReceiveRequest = {
        upd_number: NO_DOCUMENT_UPD,
        pallet_number: NO_DOCUMENT_PALLET,
        material: values.material,
        color: values.color,
        thickness: Number(values.thickness),
        manufacturer: values.manufacturer,
        width_mm: values.width_mm,
        length_m: values.length_m,
        quantity: values.quantity,
        location_code: shelfCell.location_code,
        occurred_at: toOccurredAtIso(occurredAt),
        marked_illiquid: !!values.marked_illiquid,
      };
      return receiveUnits(payload);
    },
    onSuccess: (units) => {
      setSessionUnits((s) => [...s, ...units]);
      setLastAdded(units);
      qc.invalidateQueries({ queryKey: ["rack-occupancy", rackId] });
      // Штрипсовый стеллаж — на одной полке хранится много штрипсов
      // (strip_capacity), при вводе начальных остатков туда обычно
      // заносят несколько строк подряд на ту же полку — сброс полки
      // после каждой строки заставлял выбирать её заново без нужды.
      // Рулонный — как правило один рулон на полку, там сброс на месте
      // (следующая строка почти всегда уже про другую полку).
      lineForm.resetFields(selectedRack?.type === "strip" ? ["quantity"] : ["shelf", "quantity"]);
    },
    onError: () => message.error("Не удалось внести остаток — проверьте данные"),
  });

  const newRack = () => {
    setRackId(null);
    setSessionUnits([]);
    setLastAdded(null);
    setFinished(false);
    setOccurredAt(null);
    lineForm.resetFields();
  };

  const Wrap = embedded ? "div" : Card;
  return (
    <Wrap>
      <QueryErrorNotice query={[racksQuery, occupancyQuery]} title="Не удалось загрузить стеллажи" />
      {!embedded && <Typography.Title level={4}>Начальные остатки</Typography.Title>}

      {/* Шапка: выбор стеллажа и даты — остаётся стабильно на месте и не скачет */}
      <div style={{ marginBottom: 16 }}>
        <Typography.Paragraph type="secondary" style={{ marginBottom: 10 }}>
          Для плёнки, которая уже стоит на складе без документа поставки (например, законсервированная на дальнем складе).
        </Typography.Paragraph>
        <Row gutter={[12, 12]}>
          <Col xs={24} sm={14}>
            <div>
              <Typography.Text strong style={{ display: "block", marginBottom: 4 }}>
                Стеллаж
              </Typography.Text>
              <Select
                size="large"
                style={{ width: "100%" }}
                placeholder="Выберите стеллаж..."
                value={rackId ?? undefined}
                showSearch
                optionFilterProp="label"
                loading={racksQuery.isLoading}
                options={activeRacks.map((r) => ({
                  value: r.id,
                  label: `${r.code} (${r.type === "roll" ? "рулонный" : "штрипсовый"}, ${r.shelf_count} полок)`,
                }))}
                onChange={(v) => {
                  setRackId(v);
                  lineForm.resetFields();
                  setFinished(false);
                }}
              />
            </div>
          </Col>
          <Col xs={24} sm={10}>
            <div>
              <Typography.Text strong style={{ display: "block", marginBottom: 4 }}>
                Дата наличия (необязательно)
              </Typography.Text>
              <DatePicker
                style={{ width: "100%" }}
                size="large"
                format="DD.MM.YYYY"
                placeholder="Сейчас"
                value={occurredAt}
                onChange={setOccurredAt}
                disabledDate={(d) => d.isAfter(dayjs(), "day")}
              />
            </div>
          </Col>
        </Row>
      </div>

      {!rackId && (
        <Alert
          type="info"
          showIcon
          message="Выберите стеллаж выше"
          description="После выбора стеллажа откроется форма с доступными полками для быстрого внесения рулонов."
        />
      )}

      {rackId && !finished && (
        <>
          <Typography.Paragraph type="secondary" style={{ marginBottom: 12 }}>
            Стеллаж <b>{selectedRack?.code}</b>.{" "}
            {selectedRack?.type === "strip"
              ? "Штрипсовый: на одной полке хранится несколько штрипсов подряд, полка остаётся выбранной для следующей строки."
              : "Рулонный: один рулон на полку, выбирайте свободную полку."}
          </Typography.Paragraph>

          <Form form={lineForm} layout="vertical" onFinish={(v) => addLineMutation.mutate(v)} initialValues={{ quantity: 1, marked_illiquid: false }}>
            <Form.Item name="shelf" label="Полка" rules={[{ required: true }]}>
              <Select
                size="large"
                loading={occupancyQuery.isLoading}
                placeholder={
                  occupancyQuery.isLoading
                    ? "Загрузка полок..."
                    : availableShelves.length === 0
                    ? "Нет свободных полок на этом стеллаже"
                    : "Выберите полку"
                }
                disabled={occupancyQuery.isLoading || availableShelves.length === 0}
                options={availableShelves.map((c) => ({
                  value: c.shelf,
                  label: c.capacity > 1 ? `Полка ${c.shelf} — ${c.units.length} из ${c.capacity}` : `Полка ${c.shelf} — свободно`,
                }))}
              />
            </Form.Item>
            <Form.Item name="marked_illiquid" valuePropName="checked" label="Статус фонда" style={{ marginBottom: 12 }}>
              <Switch checkedChildren="Неликвид" unCheckedChildren="Основной" />
            </Form.Item>
            {isIlliquid && (
              <Alert
                type="warning"
                showIcon
                style={{ marginBottom: 12 }}
                message="Плёнка будет помечена как «Неликвид»"
                description="Она будет видна со статусом «неликвид» и не пойдёт в автоматическую выдачу под обычные заказы."
              />
            )}
            <Form.Item style={{ marginBottom: 16 }}>
              <ExistingSkuPicker
                onSelect={(sku) =>
                  lineForm.setFieldsValue({
                    material: sku.material.name,
                    color: sku.color.name,
                    thickness: String(sku.thickness.value_mm),
                    manufacturer: sku.manufacturer.name,
                  })
                }
              />
            </Form.Item>
            <Form.Item name="material" label="Материал" rules={[{ required: true }]}>
              <DictAutoComplete kind="materials" />
            </Form.Item>
            <Form.Item name="color" label="Цвет" rules={[{ required: true }]}>
              <DictAutoComplete kind="colors" />
            </Form.Item>
            <Form.Item name="thickness" label="Толщина, мм" rules={[{ required: true }]}>
              <DictAutoComplete kind="thicknesses" />
            </Form.Item>
            <Form.Item name="manufacturer" label="Производитель" rules={[{ required: true }]}>
              <DictAutoComplete kind="manufacturers" />
            </Form.Item>
            <Form.Item name="width_mm" label="Ширина, мм" rules={[{ required: true }]}>
              <InputNumber size="large" min={1} style={{ width: "100%" }} />
            </Form.Item>
            <Form.Item name="length_m" label="Длина, м" rules={[{ required: true }]}>
              <InputNumber size="large" min={0.1} step={0.1} style={{ width: "100%" }} />
            </Form.Item>
            <Form.Item name="quantity" label="Количество на эту полку" rules={[{ required: true }]}>
              <InputNumber size="large" min={1} max={remainingCapacity} style={{ width: "100%" }} />
            </Form.Item>
            <Button
              size="large"
              type="primary"
              htmlType="submit"
              block
              loading={addLineMutation.isPending}
              disabled={availableShelves.length === 0}
            >
              Добавить и дальше
            </Button>
          </Form>

          {lastAdded && (
            <Alert
              style={{ marginTop: 16 }}
              showIcon
              type="success"
              message={
                lastAdded.length === 1
                  ? `${rollNo(lastAdded[0].id)} → ${lastAdded[0].location_code}`
                  : `${lastAdded.length} шт → ${lastAdded[0].location_code}`
              }
            />
          )}

          {sessionUnits.length > 0 && (
            <>
              <Typography.Title level={5} style={{ marginTop: 24 }}>
                На этом стеллаже внесено: {sessionUnits.length}
              </Typography.Title>
              <List
                size="small"
                bordered
                dataSource={sessionUnits}
                renderItem={(u) => (
                  <List.Item
                    actions={[
                      <Button key="print" size="small" onClick={() => printLabel(u.id)}>
                        Печать
                      </Button>,
                    ]}
                  >
                    <div>
                      <span>
                        № {u.id} — {skuLabel(u.material_sku)}, {u.width_mm}×{u.length_m} — {u.location_code}
                      </span>
                      {u.marked_illiquid && (
                        <span
                          style={{
                            marginLeft: 6,
                            fontSize: 11,
                            background: "#fff7e6",
                            color: "#d46b08",
                            border: "1px solid #ffd591",
                            borderRadius: 3,
                            padding: "1px 5px",
                            fontWeight: 500,
                          }}
                        >
                          неликвид
                        </span>
                      )}
                    </div>
                  </List.Item>
                )}
              />
              <Space style={{ width: "100%", marginTop: 16 }} orientation="vertical">
                <Button block onClick={() => printLabelsBatch(sessionUnits.map((u) => u.id))}>
                  Печать этикеток на всё внесённое
                </Button>
                <Button block onClick={() => setFinished(true)}>
                  Завершить стеллаж
                </Button>
              </Space>
            </>
          )}
        </>
      )}

      {finished && (
        <>
          <Row gutter={[16, 16]} style={{ marginBottom: 16 }}>
            <Col xs={12} sm={12}>
              <Statistic title="Единиц внесено" value={sessionUnits.length} />
            </Col>
            <Col xs={12} sm={12}>
              <Statistic title="Стеллаж" value={selectedRack?.code ?? "—"} />
            </Col>
          </Row>
          <Button type="primary" block onClick={() => printLabelsBatch(sessionUnits.map((u) => u.id))}>
            Печать всех этикеток
          </Button>
          <Button block style={{ marginTop: 8 }} onClick={newRack}>
            Следующий стеллаж
          </Button>
        </>
      )}
    </Wrap>
  );
}
