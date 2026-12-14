import { Button, Empty, Modal, Space, Typography } from "antd";
import { useQuery } from "@tanstack/react-query";
import { apiClient } from "../../../api/client";
import QueryBoundary from "../../../components/QueryBoundary";
import { fmtDateTime } from "../../../utils/dates";

type PartMovement = {
  id: number; kind: string; occurred_at: string; quantity: string | number;
  source_unit_id: number | null; result_unit_id: number | null; moved_pieces: string | number | null;
  from_area: string | null; to_area: string | null; area: string | null;
  from_cell: string | null; to_cell: string | null;
};
type FilmMovement = {
  id: number; unit_id: number; parent_unit_id?: number | null; kind: string; quantity_m: string | number;
  from_cell?: string | null; to_cell?: string | null; to_length?: string | number | null;
};
type Trace = {
  film_report_unit_id: number | null; film_report_used_m: number | string | null; film_history: FilmMovement[];
  area_names: Record<string, string>; site_names: Record<number, string>;
  report_id: number; task_id: number; task_line_id: number; order_id: number | null; area: string;
  part_movements: PartMovement[]; part_history: PartMovement[];
  related_report_ids: number[]; route_report_ids: number[];
  film_movements: FilmMovement[];
  material_movements: { id: number; item_id: number; kind: string; quantity: string | number }[];
  finished_goods: {
    id: number; kind: string; quantity: string | number; site_id: number | null; shipment_id: number | null;
    transfer_key: string | null; from_report: boolean;
  }[];
};

const movementNames: Record<string, string> = {
  receipt: "Приход", shipment: "Отгрузка", transfer: "Перемещение", unship: "Отмена отгрузки",
  return: "Возврат", adjust: "Корректировка", consumption: "Расход в производство",
};
const kindLabel = (kind: string) => movementNames[kind] ?? kind.replaceAll("_", " ");
const amount = (value: number | string) => Number(value).toLocaleString("ru-RU");

export default function ReportMovements({ id, onClose, onOpenReport }: {
  id: number; onClose: () => void; onOpenReport: (id: number) => void;
}) {
  const query = useQuery({
    queryKey: ["production-report-movements", id],
    queryFn: async ({ signal }) => (await apiClient.get<Trace>(`/production-reports/${id}/movements`, { signal })).data,
  });
  const row = query.data;
  const partRow = (m: PartMovement, fromReport: boolean) => (
    <div key={m.id}>
      <b>{kindLabel(m.kind)}</b> · {fmtDateTime(m.occurred_at)} · {amount(m.moved_pieces ?? m.quantity)} шт.
      {m.moved_pieces != null && Number(m.quantity) !== 0 && ` · изменение остатка ${amount(m.quantity)} шт.`}
      <div>
        {m.source_unit_id != null && m.source_unit_id !== m.result_unit_id && `ПФ №${m.source_unit_id} → `}
        ПФ №{m.result_unit_id}
        {m.from_area && ` · из ${row?.area_names[m.from_area] ?? m.from_area}`}{m.to_area && ` · в ${row?.area_names[m.to_area] ?? m.to_area}`}
        {!m.from_area && !m.to_area && m.area && ` · ${row?.area_names[m.area] ?? m.area}`}
        {!m.from_area && !m.to_area && !m.area && fromReport && row?.area && (
          <span> · Участок отчёта: {row.area_names[row.area] ?? row.area}</span>
        )}
        {m.from_cell && ` · с адреса ${m.from_cell}`}{m.to_cell && ` · на адрес ${m.to_cell}`}
      </div>
    </div>
  );
  return <Modal open width={840} title={`Движения по отчёту №${id}`} footer={null} onCancel={onClose}>
    <QueryBoundary query={query} title="Не удалось загрузить движения">
      {row && <Space orientation="vertical" size="middle" style={{ width: "100%" }}>
        <Typography.Text>
          {row.order_id != null && `Запуск №${row.order_id} · `}Задание №{row.task_id} · Строка №{row.task_line_id} · {row.area_names[row.area] ?? row.area}
        </Typography.Text>
        {!row.part_movements.length && !row.film_movements.length && !row.material_movements.length
          && !row.finished_goods.length && !row.film_report_unit_id && <Empty description="У этого отчёта нет сохранённых связей с движениями" />}
        {row.material_movements.length > 0 && <section>
          <h4>Материалы</h4>
          {row.material_movements.map((m) => <div key={m.id}>{kindLabel(m.kind)} · позиция №{m.item_id} · {amount(m.quantity)}</div>)}
        </section>}
        {row.film_report_unit_id != null && <Typography.Text>
          Плёнка в отчёте · единица №{row.film_report_unit_id}
          {row.film_report_used_m != null && ` · расход ${amount(row.film_report_used_m)} м`}
        </Typography.Text>}
        {row.film_history.length > 0 && <section>
          <h4>Выдача, перемещения и возвраты плёнки</h4>
          {row.film_history.map((m) => <div key={m.id}>
            {kindLabel(m.kind)} · единица №{m.unit_id} · {amount(m.kind === "Возврат" && m.to_length != null ? m.to_length : m.quantity_m)} м
            {m.from_cell && ` · с адреса ${m.from_cell}`}{m.to_cell && ` · на адрес ${m.to_cell}`}
          </div>)}
        </section>}
        {row.film_movements.length > 0 && <section>
          <h4>Плёнка</h4>
          {row.film_movements.map((m) => <div key={m.id}>
            {kindLabel(m.kind)} · единица №{m.unit_id}{m.parent_unit_id && ` из №${m.parent_unit_id}`} · {amount(m.quantity_m)} м
          </div>)}
        </section>}
        {row.part_movements.length > 0 && <section><h4>Партии ПФ в этом отчёте</h4>{row.part_movements.map((movement) => partRow(movement, true))}</section>}
        {row.part_history.length > 0 && <section><h4>Связанные перемещения и возвраты ПФ</h4>{row.part_history.map((movement) => partRow(movement, false))}</section>}
        {row.related_report_ids.length > 0 && <Space wrap>
          Ранее по этим партиям
          {row.related_report_ids.map((ref) => <Button key={ref} onClick={() => onOpenReport(ref)}>Отчёт №{ref}</Button>)}
        </Space>}
        {row.route_report_ids.length > 0 && <Space wrap>
          Предыдущий этап по маршруту
          {row.route_report_ids.map((ref) => <Button key={ref} onClick={() => onOpenReport(ref)}>Отчёт №{ref}</Button>)}
        </Space>}
        {row.finished_goods.length > 0 && <section>
          <h4>Готовые изделия</h4>
          {row.finished_goods.map((m) => <div key={m.id}>
            {kindLabel(m.kind)} · {amount(m.quantity)} шт. · {m.site_id == null ? "без площадки" : (row.site_names[m.site_id] ?? `площадка №${m.site_id}`)}
            {m.shipment_id != null && ` · отгрузка №${m.shipment_id}`}
            {!m.from_report && " · по той же строке заказа"}
          </div>)}
        </section>}
      </Space>}
    </QueryBoundary>
  </Modal>;
}
