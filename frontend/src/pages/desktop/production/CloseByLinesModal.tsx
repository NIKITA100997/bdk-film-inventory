import { useState } from "react";
import { Button, Checkbox, Modal, Space, Table, Typography, message } from "antd";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { completeProductionTaskLines, type ProductionTask, type ProductionTaskLine } from "../../../api/production";
import { apiErrorMessage } from "../../../utils/apiError";

type Row = { line: ProductionTaskLine; already: number; close: boolean };
const n = (v: number) => Math.round(v * 100) / 100;
const lineName = (l: ProductionTaskLine) =>
  [l.part_name ?? l.operation_name ?? "Строка", [l.material, l.color].filter(Boolean).join(" ")].filter(Boolean).join(" · ");

export default function CloseByLinesModal({ task, onClose }: { task: ProductionTask; onClose: () => void }) {
  const qc = useQueryClient();
  const [rows, setRows] = useState<Row[]>(() =>
    task.lines
      .filter((l) => !l.is_closed)
      .map((l) => {
        const already = n(l.produced_good_pieces + l.defect_pieces);
        return { line: l, already, close: true };
      }),
  );
  const set = (id: number, patch: Partial<Row>) => setRows((rs) => rs.map((r) => (r.line.id === id ? { ...r, ...patch } : r)));
  const all = (f: (r: Row) => Partial<Row>) => setRows((rs) => rs.map((r) => ({ ...r, ...f(r) })));
  const save = useMutation({
    mutationFn: () => completeProductionTaskLines(
      task.id, rows.filter((r) => r.close).map((r) => ({ line_id: r.line.id, close: true })),
    ),
    onSuccess: (t) => {
      qc.invalidateQueries({ queryKey: ["production-tasks"] });
      qc.invalidateQueries({ queryKey: ["production-orders"] });
      qc.invalidateQueries({ queryKey: ["production-monitor"] });
      message.success(t.is_active ? "Строки закрыты, задание остаётся открытым" : "Все строки закрыты — задание в архиве");
      onClose();
    },
    onError: (e) => message.error(apiErrorMessage(e, "Не удалось закрыть")),
  });
  const toClose = rows.filter((r) => r.close).length;
  return (
    <Modal
      open
      width={900}
      title="Закрыть по позициям"
      okText={`Закрыть строк: ${toClose}`}
      okButtonProps={{ disabled: toClose === 0 }}
      confirmLoading={save.isPending}
      onOk={() => save.mutate()}
      onCancel={onClose}
    >
      <Space orientation="vertical" style={{ width: "100%" }}>
        <Typography.Text type="secondary">
          Отмеченные строки будут закрыты. Уже сданное количество сохранится. Выпуск и расход не изменятся.
        </Typography.Text>
        <Space wrap>
          <Button size="small" onClick={() => all(() => ({ close: true }))}>
            Отметить все
          </Button>
          <Button size="small" onClick={() => all(() => ({ close: false }))}>
            Снять все
          </Button>
        </Space>
        <Table<Row>
          size="small"
          rowKey={(r) => r.line.id}
          dataSource={rows}
          pagination={false}
          scroll={{ x: "max-content", y: 420 }}
          columns={[
            {
              title: "Закрыть",
              width: 70,
              render: (_, r) => <Checkbox checked={r.close} onChange={(e) => set(r.line.id, { close: e.target.checked })} aria-label="Закрыть строку" />,
            },
            { title: "Позиция", render: (_, r) => lineName(r.line) },
            { title: "План, шт", align: "right", render: (_, r) => n(r.line.quantity_pieces) },
            { title: "Отчитано, шт", align: "right", render: (_, r) => r.already },
            {
              title: "Не сделано",
              align: "right",
              render: (_, r) => {
                const short = n(r.line.quantity_pieces - r.already);
                return short > 0 ? <Typography.Text type="warning">{short}</Typography.Text> : "—";
              },
            },
          ]}
        />
        <Typography.Text>
          Будет закрыто строк: <b>{toClose}</b> из {rows.length}
          {toClose === rows.length ? " — задание уйдёт в архив" : ""}.
        </Typography.Text>
      </Space>
    </Modal>
  );
}
