import { useState } from "react";
import { Button, Empty, Segmented, Select, Space, Tag } from "antd";
import { useQuery } from "@tanstack/react-query";
import { apiClient } from "../../../../api/client";
import QueryBoundary from "../../../../components/QueryBoundary";
import ResponsiveTable from "../../../../components/ResponsiveTable";
import { fmtDateTime } from "../../../../utils/dates";
import { ReplacementDialog } from "./DefectReports";

interface Defect {
  report_id: number;
  order_id: number;
  order_name: string;
  task_id: number;
  position: string;
  operation: string;
  reported_at: string;
  note: string | null;
  quantity: number;
  launched: number;
  remaining: number;
  returned: number;
  replacements: {
    id: number;
    quantity: number;
    source_line_id: number;
    invoice_no: string | null;
    returned: number;
    steps: { task_id: number; line_id: number; previous_line_id: number | null; position: string; operation: string; area: string; plan: number; good: number; defects: number }[];
  }[];
}

export default function DefectHub({ orderId, taskId, onOpenTask }: { orderId?: number; taskId?: number; onOpenTask: (id: number) => void }) {
  const query = useQuery({
    queryKey: ["production-defects", orderId, taskId],
    queryFn: async ({ signal }) => (await apiClient.get<Defect[]>("/production-defects", {
      params: { order_id: orderId, task_id: taskId }, signal,
    })).data,
  });
  const [status, setStatus] = useState(orderId || taskId ? "all" : "open");
  const [filterOrder, setFilterOrder] = useState<number>();
  const [reportId, setReportId] = useState<number | null>(null);
  const data = query.data ?? [];
  const orderOptions = [...new Map(data.map((row) => [
    row.order_id, { value: row.order_id, label: `№${row.order_id} · ${row.order_name}` },
  ])).values()];
  const rows = data.filter((row) => (filterOrder == null || row.order_id === filterOrder) &&
    (status === "all" || (status === "pending" ? row.remaining > 0 : row.returned < row.quantity)));

  return (
    <QueryBoundary query={query} title="Не удалось загрузить брак">
      <Space orientation="vertical" size="middle" style={{ width: "100%" }}>
        <Space wrap>
          <Segmented value={status} onChange={setStatus} options={[
            { value: "open", label: "Открытые" }, { value: "pending", label: "К запуску" }, { value: "all", label: "Все" },
          ]} />
          {orderId == null && taskId == null && <Select allowClear showSearch optionFilterProp="label"
            value={filterOrder} onChange={setFilterOrder} options={orderOptions}
            placeholder="Производственный заказ" aria-label="Производственный заказ" style={{ minWidth: 235 }} />}
        </Space>
        <ResponsiveTable<Defect>
          tableKey="production-defect-hub" rowKey="report_id" cardBreakpoint="lg" dataSource={rows}
          locale={{ emptyText: <Empty description="По выбранным условиям брака нет" /> }}
          columns={[
            { title: "Заказ и деталь", render: (_, row) => <Space orientation="vertical" size={2}>
              <b>№{row.order_id} · {row.order_name}</b><span>{row.position}</span>
            </Space> },
            { title: "Где обнаружен", render: (_, row) => <Space orientation="vertical" size={2}>
              <b>{row.operation}</b>
              <Button type="link" size="small" onClick={() => onOpenTask(row.task_id)}>Исходное задание №{row.task_id}</Button>
              <span>Отчёт №{row.report_id} · {fmtDateTime(row.reported_at)}</span>
              {row.note && <span>{row.note}</span>}
            </Space> },
            { title: "Количество, шт", render: (_, row) => <Space wrap>
              <Tag color="error">Брак {row.quantity}</Tag>
              <Tag>Не запущено {row.remaining}</Tag>
              <Tag color="processing">Запущено {row.launched}</Tag>
              <Tag color="success">Возвращено {row.returned}</Tag>
            </Space> },
            { title: "Маршрут замены", render: (_, row) => <Space orientation="vertical" size={4}>
              {row.replacements.map((replacement) => (
                <Space key={replacement.id} orientation="vertical" style={{ width: "100%" }}>
                  <Tag color={replacement.returned >= replacement.quantity ? "success" : "processing"}>
                    {replacement.returned >= replacement.quantity ? "Переделано" : "В работе"} · возвращено {replacement.returned}/{replacement.quantity} шт
                  </Tag>
                  {replacement.steps.map((step, i) => {
                    const predecessor = replacement.steps.find((candidate) => candidate.line_id === step.previous_line_id);
                    return <div key={step.line_id}>
                      <Button type={taskId === step.task_id ? "primary" : "default"} onClick={() => onOpenTask(step.task_id)}>
                        {i + 1}. {step.operation} · №{step.task_id}
                      </Button>
                      <div>{step.position} · {step.good}/{step.plan} шт{step.defects > 0 ? ` · брак ${step.defects}` : ""}</div>
                      <div>{step.good >= step.plan ? "Выполнено" : predecessor && predecessor.good <= step.good ? `Ждёт этап «${predecessor.operation}»` : "К выполнению"}</div>
                      {i === replacement.steps.length - 1 && <div>Возврат в исходный запуск №{row.order_id} · {replacement.invoice_no ? `счёт ${replacement.invoice_no}` : `строка №${replacement.source_line_id}`}</div>}
                    </div>;
                  })}
                </Space>
              ))}
              {row.remaining > 0 && <Button onClick={() => setReportId(row.report_id)}>Замена брака</Button>}
            </Space> },
          ]}
        />
        {reportId != null && <ReplacementDialog reportId={reportId}
          onClose={() => setReportId(null)} onGo={() => setReportId(null)} />}
      </Space>
    </QueryBoundary>
  );
}
