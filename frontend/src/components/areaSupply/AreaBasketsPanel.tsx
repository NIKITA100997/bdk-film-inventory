import { useState } from "react";
import { Alert, Button, Empty, Modal, Select, Space, Spin, Table, Tag, Typography } from "antd";
import { HistoryOutlined } from "@ant-design/icons";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import dayjs from "dayjs";
import {
  getAreaBaskets,
  getAreaBasketJournal,
  type FilmBasket,
  type FilmBasketJournalEntry,
  type FilmBasketJournalKind,
  type FilmBasketLine,
  type FilmBasketUnit,
  type FilmBaskets,
} from "../../api/filmIssue";
import { listAreas } from "../../api/areas";
import { UnitLink } from "../EntityLink";

const r1 = (n: number) => Math.round(n * 10) / 10;

/** Ключ корзины для react-query и rowKey таблицы. */
export const basketKey = (b: Pick<FilmBasket, "material_id" | "color_id" | "thickness_id" | "width_key">) =>
  `${b.material_id ?? "-"}:${b.color_id ?? "-"}:${b.thickness_id ?? "-"}:${b.width_key}`;

/** Ширина штрипса корзины; 0 — участок режет плёнку сам, ширина не важна. */
export const basketWidthLabel = (widthKey: number) => (widthKey > 0 ? `${r1(widthKey)} мм` : "любая ширина");

/** Корзины участка (09.12.2026). enabled=false — участок считается построчно. */
export function useAreaBaskets(area: string | null | undefined) {
  return useQuery<FilmBaskets>({
    queryKey: ["film-area-baskets", area],
    queryFn: () => getAreaBaskets(area as string),
    enabled: !!area,
    staleTime: 30_000,
  });
}

const KIND: Record<FilmBasketJournalKind, { label: string; color: string }> = {
  issue: { label: "выдача", color: "green" },
  return: { label: "возврат", color: "orange" },
  consume: { label: "расход", color: "blue" },
};

function BasketJournalModal({ area, basket, onClose }: { area: string; basket: FilmBasket; onClose: () => void }) {
  const q = useQuery({
    queryKey: ["film-area-basket-journal", area, basketKey(basket)],
    queryFn: () =>
      getAreaBasketJournal({
        area,
        material_id: basket.material_id,
        color_id: basket.color_id,
        thickness_id: basket.thickness_id,
        width_key: basket.width_key,
      }),
  });
  return (
    <Modal
      open
      onCancel={onClose}
      footer={null}
      width={900}
      destroyOnHidden
      title={`Журнал корзины: ${basket.film} · штрипс ${basketWidthLabel(basket.width_key)}`}
    >
      <Typography.Paragraph type="secondary">
        Израсходовано {r1(basket.consumed_m)} м из {r1(basket.issued_m)} м выданного. Показаны события за текущую выдачу единиц
        корзины: выдача на участок, возврат на склад и расход по отчётам мастера.
      </Typography.Paragraph>
      {q.isLoading ? (
        <Spin />
      ) : q.isError ? (
        <Alert type="error" showIcon message="Не удалось загрузить журнал корзины" />
      ) : (
        <Table<FilmBasketJournalEntry>
          rowKey={(_, i) => String(i)}
          size="small"
          dataSource={q.data ?? []}
          pagination={{ pageSize: 50, showSizeChanger: true }}
          scroll={{ x: "max-content" }}
          locale={{ emptyText: "Событий по этой корзине нет" }}
          columns={[
            {
              title: "Когда",
              dataIndex: "at",
              render: (v: string | null) => (v ? dayjs(v).format("DD.MM.YYYY HH:mm") : "—"),
            },
            {
              title: "Что",
              dataIndex: "kind",
              render: (v: FilmBasketJournalKind) => <Tag color={KIND[v]?.color}>{KIND[v]?.label ?? v}</Tag>,
            },
            { title: "Метры", dataIndex: "m", align: "right", render: (v: number) => r1(v) },
            { title: "Единица", dataIndex: "unit_id", render: (v: number | null) => (v ? <UnitLink id={v} /> : "—") },
            { title: "Ширина, мм", dataIndex: "width_mm", align: "right", render: (v: number) => (v ? r1(v) : "—") },
            {
              title: "Задание / деталь",
              render: (_, r) =>
                r.task_id ? (
                  <span>
                    <Link to={`/production-tasks?task=${r.task_id}`}>{r.task_name ?? `Задание ${r.task_id}`}</Link>
                    {r.part_name ? <Typography.Text type="secondary"> · {r.part_name}</Typography.Text> : null}
                  </span>
                ) : (
                  <Typography.Text type="secondary">без строки задания</Typography.Text>
                ),
            },
            { title: "Кто", dataIndex: "user_name", render: (v: string | null) => v ?? "—" },
            { title: "Заметка", dataIndex: "note", render: (v: string | null) => v ?? "—" },
          ]}
        />
      )}
    </Modal>
  );
}

function BasketDetails({ basket }: { basket: FilmBasket }) {
  return (
    <Space orientation="vertical" size="small" style={{ width: "100%" }}>
      <Typography.Text strong>Строки заданий в корзине ({basket.lines.length})</Typography.Text>
      <Table<FilmBasketLine>
        rowKey="line_id"
        size="small"
        pagination={false}
        dataSource={basket.lines}
        scroll={{ x: "max-content" }}
        locale={{ emptyText: "Открытых строк нет — корзина держит только выданное" }}
        columns={[
          {
            title: "Задание",
            dataIndex: "task_name",
            render: (v: string | null, r) =>
              r.task_id ? <Link to={`/production-tasks?task=${r.task_id}`}>{v ?? `Задание ${r.task_id}`}</Link> : "—",
          },
          { title: "Деталь", dataIndex: "part_name", render: (v: string | null) => v ?? "—" },
          { title: "Нужно, м", dataIndex: "need_m", align: "right", render: (v: number) => r1(v) },
          { title: "Выдано, м", dataIndex: "issued_m", align: "right", render: (v: number) => (v ? r1(v) : "—") },
          {
            title: "Ещё выдать, м",
            dataIndex: "to_issue_m",
            align: "right",
            render: (v: number) => (v > 0 ? <b>{r1(v)}</b> : "—"),
          },
        ]}
      />
      <Typography.Text strong>Единицы в корзине ({basket.units.length})</Typography.Text>
      <Table<FilmBasketUnit>
        rowKey="unit_id"
        size="small"
        pagination={false}
        dataSource={basket.units}
        scroll={{ x: "max-content" }}
        columns={[
          { title: "№", dataIndex: "unit_id", render: (v: number) => <UnitLink id={v} /> },
          { title: "Ширина, мм", dataIndex: "width_mm", align: "right", render: (v: number) => r1(v) },
          { title: "Выдано, м", dataIndex: "issued_m", align: "right", render: (v: number) => r1(v) },
          {
            title: "Возвращено, м",
            dataIndex: "returned_m",
            align: "right",
            render: (v: number) => (v ? r1(v) : "—"),
          },
          { title: "Расход, м", dataIndex: "consumed_m", align: "right", render: (v: number) => (v ? r1(v) : "—") },
          { title: "На участке, м", dataIndex: "on_area_m", align: "right", render: (v: number) => (v ? r1(v) : "нет") },
          {
            title: "Привязка",
            dataIndex: "bound_line_id",
            render: (v: number | null) => (v ? `строка ${v}` : "без строки задания"),
          },
        ]}
      />
    </Space>
  );
}

/** Вкладка «Корзины участка» на доске выдачи плёнки. */
export default function AreaBasketsPanel({
  areaCodes,
  defaultArea,
}: {
  areaCodes: string[];
  defaultArea?: string | null;
}) {
  const areasQuery = useQuery({ queryKey: ["areas"], queryFn: listAreas });
  const [area, setArea] = useState<string | null>(
    defaultArea && areaCodes.includes(defaultArea) ? defaultArea : (areaCodes[0] ?? null),
  );
  const q = useAreaBaskets(area);
  const [journalFor, setJournalFor] = useState<FilmBasket | null>(null);

  if (areaCodes.length === 0) {
    return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="Участков с корзинным учётом плёнки нет" />;
  }

  const options = areaCodes.map((code) => ({
    value: code,
    label: areasQuery.data?.find((a) => a.code === code)?.name ?? code,
  }));

  return (
    <Space orientation="vertical" size="middle" style={{ width: "100%" }}>
      <Typography.Text type="secondary">
        Корзина = участок + плёнка + ширина штрипса. Плёнка, выданная на участок (в любую строку задания или вообще без
        строки), общая для всех заданий корзины: «выдано» — это выдачи минус возвраты, а расход по отчётам мастера
        потребность не возвращает, он уже покрыт выданным. Новое задание подхватывает то, что уже лежит в корзине.
      </Typography.Text>
      <Select style={{ width: 320 }} value={area ?? undefined} onChange={(v) => setArea(v)} options={options} />
      {q.isLoading ? (
        <Spin />
      ) : q.isError ? (
        <Alert type="error" showIcon message="Не удалось загрузить корзины участка" />
      ) : !q.data?.enabled ? (
        <Alert
          type="info"
          showIcon
          message="На этом участке корзинный учёт не ведётся — плёнка считается построчно, по каждой строке задания."
        />
      ) : (
        <Table<FilmBasket>
          rowKey={basketKey}
          size="small"
          dataSource={q.data.baskets}
          pagination={{ pageSize: 20, showSizeChanger: true }}
          scroll={{ x: "max-content" }}
          expandable={{ expandedRowRender: (b) => <BasketDetails basket={b} /> }}
          locale={{ emptyText: "Корзин на участке нет" }}
          columns={[
            { title: "Плёнка", dataIndex: "film" },
            { title: "Штрипс", dataIndex: "width_key", render: (v: number) => basketWidthLabel(v) },
            { title: "Нужно, м", dataIndex: "need_m", align: "right", render: (v: number) => r1(v) },
            { title: "Выдано, м", dataIndex: "issued_m", align: "right", render: (v: number) => (v ? r1(v) : "—") },
            { title: "Израсходовано, м", dataIndex: "consumed_m", align: "right", render: (v: number) => (v ? r1(v) : "—") },
            { title: "На участке, м", dataIndex: "on_area_m", align: "right", render: (v: number) => (v ? r1(v) : "—") },
            {
              title: "Ещё выдать, м",
              dataIndex: "to_issue_m",
              align: "right",
              render: (v: number) => (v > 0 ? <b style={{ color: "#cf1322" }}>{r1(v)}</b> : "—"),
            },
            { title: "Строк", dataIndex: "lines", align: "right", render: (v: FilmBasketLine[]) => v.length },
            { title: "Единиц", dataIndex: "units", align: "right", render: (v: FilmBasketUnit[]) => v.length },
            {
              title: "",
              key: "journal",
              render: (_, b) => (
                <Button size="small" icon={<HistoryOutlined />} onClick={() => setJournalFor(b)}>
                  Журнал
                </Button>
              ),
            },
          ]}
        />
      )}
      {journalFor && area && <BasketJournalModal area={area} basket={journalFor} onClose={() => setJournalFor(null)} />}
    </Space>
  );
}

/** Корзина строки в окне отчёта мастера: сколько нужно, выдано, израсходовано
 * и лежит на участке по всей корзине, а не только по этой строке. */
export function LineBasketInfo({ area, lineId }: { area?: string; lineId: number }) {
  const q = useAreaBaskets(area);
  const data = q.data;
  if (!area || !data?.enabled) return null;
  const basket = data.baskets.find((b) => b.lines.some((l) => l.line_id === lineId));
  if (!basket) return null;
  const line = basket.lines.find((l) => l.line_id === lineId);
  return (
    <Alert
      type={basket.to_issue_m > 0 ? "warning" : "info"}
      showIcon
      style={{ marginBottom: 12 }}
      message={
        <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <div>
            <strong>Корзина участка:</strong> {basket.film} · штрипс {basketWidthLabel(basket.width_key)}
          </div>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
            <Tag>нужно {r1(basket.need_m)} м</Tag>
            <Tag color="processing">выдано {r1(basket.issued_m)} м</Tag>
            <Tag color="blue">израсходовано {r1(basket.consumed_m)} м</Tag>
            <Tag color={basket.on_area_m > 0 ? "success" : "warning"}>на участке {r1(basket.on_area_m)} м</Tag>
            {basket.to_issue_m > 0 ? (
              <Tag color="error">ещё выдать {r1(basket.to_issue_m)} м</Tag>
            ) : (
              <Tag color="success">корзина обеспечена</Tag>
            )}
          </div>
          {line && (
            <Typography.Text type="secondary">
              По этой строке: нужно {r1(line.need_m)} м, выдано {r1(line.issued_m)} м, ещё выдать {r1(line.to_issue_m)} м.
            </Typography.Text>
          )}
        </div>
      }
    />
  );
}
