import { useState } from "react";
import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Button, Empty, InputNumber, Modal, Select, Space } from "antd";
import { Link } from "react-router-dom";
import { useAuth } from "../../../../auth/AuthContext";
import { hasPerm } from "../../../../auth/permissions";
import { apiClient } from "../../../../api/client";
import { apiErrorMessage } from "../../../../utils/apiError";
import { listTaskLineReports } from "../../../../api/production";
import type { MonitorRow } from "../../../../api/productionMonitor";
import { listWriteOffReasons } from "../../../../api/writeOffReasons";
import ResponsiveTable from "../../../../components/ResponsiveTable";
import { fmtDateTime } from "../../../../utils/dates";

interface ReplacementInfo {
  remaining: number;
  pooled?: boolean;
  sources: { id: number; name: string; invoice: string | null; quantity: number }[];
  replacements: { id: number; quantity: number; order_id?: number | null; task_ids: number[] }[];
}

export function ReplacementDialog({ reportId, onClose, onGo }: { reportId: number; onClose: () => void; onGo: () => void }) {
  const { user } = useAuth();
  const cache = useQueryClient();
  const path = `/production-defects/${reportId}/replacement`;
  const key = ["defect-replacement", reportId];
  const [source, setSource] = useState<number>();
  const [qty, setQty] = useState<number | null>(null);
  const query = useQuery({
    queryKey: key,
    queryFn: async () => (await apiClient.get<ReplacementInfo>(path)).data,
  });
  const save = useMutation({
    mutationFn: async (payload: { source_id?: number; quantity: number }) =>
      (await apiClient.post<ReplacementInfo>(path, payload)).data,
    onSuccess: (info) => {
      cache.setQueryData(key, info);
      for (const prefix of ["production-monitor", "production-tasks", "production-defects", "production-orders", "production-report-input-preview"]) {
        void cache.invalidateQueries({ queryKey: [prefix] });
      }
      setSource(undefined);
      setQty(null);
    },
  });
  const info = query.data;
  const selected = info?.sources.find((item) => item.id === source) ??
    (info?.sources.length === 1 ? info.sources[0] : undefined);
  const max = Math.min(info?.remaining ?? 0, selected?.quantity ?? 0);
  const pooledCapacity = info?.sources.reduce((sum, item) => sum + item.quantity, 0) ?? 0;
  const launchQuantity = info?.pooled ? info.remaining : qty;
  const ready = info?.pooled ? pooledCapacity >= info.remaining : !!selected && !!qty && qty <= max;
  const canLaunch = hasPerm(user, "production_tasks.manage") && !!info?.remaining && !!info.sources.length;

  return (
    <Modal open title={`Замена брака · отчёт №${reportId}`} footer={null} onCancel={onClose}>
      {query.isPending && <p>Загрузка…</p>}
      {query.isError && <Alert type="error" message="Не удалось загрузить данные о замене"
        action={<Button onClick={() => void query.refetch()}>Повторить</Button>} />}
      {info && (
        <Space orientation="vertical" style={{ width: "100%" }}>
          <span>Осталось запустить в замену: {info.remaining} шт</span>
          {info.replacements.map((replacement) => (
            <Space key={replacement.id} wrap>
              Замена {replacement.quantity} шт
              {replacement.order_id ? <Link to={`/production-orders/${replacement.order_id}`} onClick={onGo}>Заказ №{replacement.order_id}</Link> : replacement.task_ids.map((id) => (
                <Link key={id} to={`/production-tasks?task=${id}`} onClick={onGo}>Задание №{id}</Link>
              ))}
            </Space>
          ))}
          {canLaunch && (
            <>
              {info.pooled ? <p>Панели и каркасы до склейки запускаются в замену общим количеством по отчёту.</p> : <>
              <Select aria-label="Исходная позиция заказа" placeholder="Исходная позиция заказа"
                style={{ width: "100%" }} value={selected?.id}
                onChange={(id) => { setSource(id); setQty(null); }}
                options={info.sources.map((item) => ({
                  value: item.id, label: [item.invoice, item.name].filter(Boolean).join(" · "),
                }))} />
              <InputNumber aria-label="Количество на замену" placeholder="Количество, шт" min={1} max={max}
                precision={0} value={qty} onChange={setQty} disabled={!selected || save.isPending} />
              </>}
              <p>Задания на замену пройдут операции изготовления детали до этапа брака. Зависимые этапы дождутся годных деталей.</p>
              <Button type="primary" loading={save.isPending} disabled={!ready}
                onClick={() => { if (ready && launchQuantity && !save.isPending) save.mutate({ source_id: info.pooled ? undefined : selected?.id, quantity: launchQuantity }); }}>
                {info.pooled ? `Запустить замену · ${info.remaining} шт` : "Запустить замену"}
              </Button>
            </>
          )}
          {info.pooled && canLaunch && !ready && <Alert type="warning" message="Доступных позиций недостаточно для замены всего остатка брака" />}
          {!info.sources.length && info.remaining > 0 && <Alert type="info" message="Для отчёта не найдена исходная позиция производственного заказа" />}
          {save.isError && <Alert type="error" message={apiErrorMessage(save.error, "Не удалось запустить замену")} />}
        </Space>
      )}
    </Modal>
  );
}

function DefectReportList({ rows, onClose }: { rows: MonitorRow[]; onClose: () => void }) {
  const [replacementReport, setReplacementReport] = useState<number | null>(null);
  const affected = [...new Map(rows.filter((row) => row.defect > 0)
    .map((row) => [row.task_line_id, row])).values()];
  const queries = useQueries({
    queries: affected.map((row) => ({
      queryKey: ["task-line-reports", row.task_id, row.task_line_id],
      queryFn: () => listTaskLineReports(row.task_id, row.task_line_id),
      refetchOnMount: "always" as const,
    })),
  });
  const reasons = useQuery({
    queryKey: ["write-off-reasons", "production"],
    queryFn: () => listWriteOffReasons("production"),
    staleTime: 300_000,
  });
  const reports = queries.flatMap((query, index) => (query.data ?? [])
    .filter((report) => report.defect_pieces > 0)
    .map((report) => ({ ...report, row: affected[index] })))
    .sort((a, b) => Date.parse(b.reported_at) - Date.parse(a.reported_at));
  const failed = queries.filter((query) => query.isError);

  return (
    <>
      {failed.length > 0 && (
        <Alert type="error" showIcon message="Часть отчётов о браке не загрузилась"
          action={<Button onClick={() => void Promise.all(failed.map((query) => query.refetch()))}>Повторить</Button>} />
      )}
      <ResponsiveTable
        tableKey="production-monitor-defect-reports"
        cardBreakpoint="lg"
        size="small"
        rowKey="id"
        dataSource={reports}
        loading={queries.some((query) => query.isPending)}
        locale={{ emptyText: <Empty description={failed.length ? "Нет доступных отчётов" : "Отчётов о браке нет"} /> }}
        columns={[
          { title: "Деталь", render: (_, report) => report.row.position },
          { title: "Брак, шт", dataIndex: "defect_pieces" },
          { title: "Причина", render: (_, report) =>
            reasons.data?.find((reason) => reason.code === report.defect_reason)?.name ?? report.defect_reason ?? "—" },
          { title: "Комментарий", dataIndex: "note", render: (note) => note || "—" },
          { title: "Дата", dataIndex: "reported_at", render: fmtDateTime },
          { title: "Замена", render: (_, report) => <Button onClick={() => setReplacementReport(report.id)}>Замена брака</Button> },
          { title: "Отчёт и задание", render: (_, report) => (
            <>№{report.id} · <Link to={`/production-tasks?task=${report.row.task_id}`} onClick={onClose}>Задание №{report.row.task_id}</Link></>
          ) },
        ]}
      />
      {replacementReport != null && <ReplacementDialog reportId={replacementReport}
        onClose={() => setReplacementReport(null)} onGo={onClose} />}
    </>
  );
}

export default function DefectReports({ rows, quantity }: { rows: MonitorRow[]; quantity: number }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button danger type="link" size="small" onClick={() => setOpen(true)}>Брак {Math.round(quantity * 100) / 100}</Button>
      {open && (
        <Modal open footer={null} title="Отчёты о браке" width={920} onCancel={() => setOpen(false)}>
          <DefectReportList rows={rows} onClose={() => setOpen(false)} />
        </Modal>
      )}
    </>
  );
}
