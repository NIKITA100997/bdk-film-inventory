import { useEffect, useRef, useState } from "react";
import { Alert, Button, Card, DatePicker, Form, Input, InputNumber, List, Modal, Select, Space, Table, Tabs, Typography, message } from "antd";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import dayjs from "dayjs";
import { apiClient } from "../../api/client";
import { useAuth } from "../../auth/AuthContext";
import { createBookBlob } from "../../utils/excel";

type Position = { id: number; name: string; balance: number };
type Request = { id: number; position_id: number; quantity: number; received: number; need_by: string; status: string };
type Move = { id: number; day: string; name: string; kind: "opening" | "receipt" | "issue"; quantity: number; author: string; note: string | null; request_id: number | null; reversal_of: number | null; reversed: boolean };
type Week = { week: string; name: string; used: number; days: number; average: number };
type Operation = Move["kind"] | "position" | "purchase" | "reverse";
const operationLabels: Record<Operation, string> = {
  opening: "Начальный остаток", receipt: "Принять листы", issue: "Выдать в работу",
  position: "Добавить формат", purchase: "Заявка в закупки", reverse: "Отменить движение",
};
const movementLabels = { opening: "Начальный остаток", receipt: "Приход", issue: "Расход" };
const dateText = (date: string) => dayjs(date).format("DD.MM.YYYY");

export default function MdfNorth() {
  const { user } = useAuth();
  const can = (...codes: string[]) => !!user?.is_superuser || codes.some((code) => user?.permissions.includes(code));
  const operate = can("production_tasks.report", "production_tasks.manage", "materials.manage");
  const manage = can("production_tasks.manage", "materials.manage");
  const buy = can("production_tasks.manage", "purchasing.manage");
  const qc = useQueryClient();
  const [tab, setTab] = useState("stock");
  const [operation, setOperation] = useState<Operation>();
  const [target, setTarget] = useState<Move>();
  const [form] = Form.useForm();
  const [range, setRange] = useState<[dayjs.Dayjs, dayjs.Dayjs]>([dayjs().subtract(27, "day"), dayjs()]);
  const [selected, setSelected] = useState<number>();
  const key = useRef<string>("");
  const submitLock = useRef(false);
  const stock = useQuery({ queryKey: ["mdf-north", "stock"], queryFn: async () => (await apiClient.get<Position[]>("/mdf-north")).data });
  const requests = useQuery({ queryKey: ["mdf-north", "requests"], queryFn: async () => (await apiClient.get<Request[]>("/mdf-north/requests")).data });
  const catalog = useQuery({ queryKey: ["mdf-north", "catalog"], enabled: operation === "position",
    queryFn: async () => (await apiClient.get<{ id: number; name: string; thickness_mm: string | null }[]>("/mdf-north/catalog")).data });
  const start = range[0].format("YYYY-MM-DD");
  const end = range[1].format("YYYY-MM-DD");
  const report = useQuery({ queryKey: ["mdf-north", "report", start, end, selected], enabled: tab === "report",
    queryFn: async () => (await apiClient.get<{ moves: Move[]; weeks: Week[] }>("/mdf-north/report", {
      params: { start, end, position_id: selected },
    })).data });
  const options = (stock.data ?? []).map((p) => ({ value: p.id, label: p.name }));
  const names = new Map(options.map((p) => [p.value, p.label]));
  const open = (type: Operation, position?: number) => {
    key.current = crypto.randomUUID();
    form.resetFields();
    form.setFieldsValue({ day: dayjs(), need_by: dayjs(), position_id: position, lines: [{ position_id: position }] });
    setOperation(type);
  };
  const save = useMutation({
    mutationFn: async (v: { day: dayjs.Dayjs; need_by: dayjs.Dayjs; lines: unknown[]; position_id: number; quantity: number; note?: string; reason?: string }) => {
      const config = { headers: { "Idempotency-Key": key.current } };
      if (operation === "position") return apiClient.post("/mdf-north/positions", v, config);
      if (operation === "purchase") return apiClient.post("/mdf-north/requests", {
        position_id: v.position_id, quantity: v.quantity, need_by: v.need_by.format("YYYY-MM-DD"), note: v.note,
      }, config);
      if (operation === "reverse") return apiClient.post(`/mdf-north/moves/${target?.id}/reverse`, { reason: v.reason }, config);
      return apiClient.post("/mdf-north/moves", { kind: operation, day: v.day.format("YYYY-MM-DD"), lines: v.lines, note: v.note }, config);
    },
    onSuccess: async () => {
      setOperation(undefined);
      message.success("Сохранено");
      await Promise.all([
        qc.invalidateQueries({ queryKey: ["mdf-north"] }),
        qc.invalidateQueries({ queryKey: ["purchase-requests"] }),
      ]);
    },
    onError: (error: {response?: {data?: {detail?: unknown}}}) => {
      const detail = error.response?.data?.detail;
      message.error(typeof detail === "string" ? detail : "Не удалось сохранить. Проверьте введённые данные.");
    },
    onSettled: () => { submitLock.current = false; },
  });
  const [excel, setExcel] = useState<{ href?: string; error?: boolean }>({});
  const [excelAttempt, setExcelAttempt] = useState(0);
  useEffect(() => {
    setExcel({});
    if (tab !== "report" || !report.data || !stock.data) return;
    let active = true;
    let href: string | undefined;
    void createBookBlob([
      { name: "Остатки", rows: stock.data.filter((p) => selected == null || p.id === selected),
        columns: [{ key: "name", header: "Позиция" }, { key: "balance", header: "Остаток, листов" }] },
      { name: "Движения", rows: report.data.moves.map((m) => ({ ...m, kind: m.reversal_of ? "Отмена" : movementLabels[m.kind] })),
        columns: [{ key: "day", header: "Дата" }, { key: "name", header: "Позиция" }, { key: "kind", header: "Операция" },
          { key: "quantity", header: "Листов" }, { key: "author", header: "Автор" }, { key: "note", header: "Документ / примечание" }] },
      { name: "Расход по неделям", rows: report.data.weeks,
        columns: [{ key: "week", header: "Начало недели" }, { key: "name", header: "Позиция" },
          { key: "used", header: "Расход, листов" }, { key: "days", header: "Календарных дней" }, { key: "average", header: "Листов в день" }] },
    ]).then((file) => {
      if (active) {
        href = URL.createObjectURL(file);
        setExcel({ href });
      }
    }).catch(() => {
      if (active) setExcel({ error: true });
    });
    return () => {
      active = false;
      if (href) URL.revokeObjectURL(href);
    };
  }, [tab, report.data, stock.data, selected, start, end, excelAttempt]);
  const amount = <InputNumber min={1} max={1000000} precision={0} inputMode="numeric" style={{ width: "100%" }} />;
  return (
    <Space direction="vertical" size="middle" style={{ display: "flex" }}>
      <Typography.Title level={3}>МДФ Северный</Typography.Title>
      <Tabs activeKey={tab} onChange={setTab} items={[
        { key: "stock", label: "Остатки" }, { key: "report", label: "История и расход" }, { key: "requests", label: "Заявки" },
      ]} />
      {tab === "stock" && <>
        <Space wrap>
          {operate && <><Button size="large" type="primary" onClick={() => open("issue")} disabled={!options.length}>Выдать в работу</Button>
            <Button size="large" onClick={() => open("receipt")} disabled={!options.length}>Принять листы</Button></>}
          {manage && <><Button size="large" onClick={() => open("position")}>Добавить формат</Button>
            <Button size="large" onClick={() => open("opening")} disabled={!options.length}>Начальный остаток</Button></>}
        </Space>
        {stock.isError ? <Alert type="error" message="Не удалось загрузить остатки" action={<Button onClick={() => void stock.refetch()}>Повторить</Button>} /> :
          <List loading={stock.isPending} dataSource={stock.data ?? []} locale={{ emptyText: "В складском листе ещё нет форматов МДФ" }}
            renderItem={(p) => <List.Item key={p.id}>
              <Space direction="vertical" size={4}>
                <Typography.Text strong>{p.name}</Typography.Text><Typography.Text>{p.balance} л.</Typography.Text>
              </Space>
              {buy && <Button size="large" onClick={() => open("purchase", p.id)}>Заявка в закупки</Button>}
            </List.Item>} />}
      </>}
      {tab === "report" && <>
        <Space wrap>
          <DatePicker.RangePicker value={range} allowClear={false} format="DD.MM.YYYY" disabledDate={(d) => d.isAfter(dayjs(), "day")}
            onChange={(v) => { if (v?.[0] && v[1]) setRange([v[0], v[1]]); }} />
          <Select aria-label="Позиция МДФ" allowClear placeholder="Все позиции" value={selected} onChange={setSelected} options={options} style={{ minWidth: 170 }} />
          <Button href={excel.href} download={`МДФ Северный ${start} — ${end}.xlsx`}
            disabled={!excel.href || report.isFetching || stock.isFetching}>Скачать Excel</Button>
        </Space>
        {excel.error && <Alert type="error" message="Не удалось подготовить файл Excel" action={<Button onClick={() => setExcelAttempt((attempt) => attempt + 1)}>Повторить</Button>} />}
        {report.isError && <Alert type="error" message="Не удалось загрузить отчёт. Проверьте период." action={<Button onClick={() => void report.refetch()}>Повторить</Button>} />}
        <Typography.Title level={5}>Расход по неделям</Typography.Title>
        <Table size="small" loading={report.isFetching} rowKey={(row) => row.week + row.name} scroll={{ x: 550 }}
          dataSource={report.data?.weeks ?? []} columns={[
            { title: "С понедельника", dataIndex: "week", render: dateText }, { title: "Позиция", dataIndex: "name" },
            { title: "Расход, л.", dataIndex: "used" }, { title: "Дней", dataIndex: "days" }, { title: "Листов в день", dataIndex: "average" },
          ]} />
        <Typography.Title level={5}>Журнал операций</Typography.Title>
        <List dataSource={report.data?.moves ?? []} pagination={{ pageSize: 20 }} locale={{ emptyText: "За этот период движений нет" }}
          renderItem={(m) => <List.Item key={m.id}>
            <Space direction="vertical" size={2}><Typography.Text strong>{m.name}</Typography.Text>
              <Typography.Text>{dateText(m.day)} · {m.reversal_of ? "Отмена" : movementLabels[m.kind]} · {m.quantity} л. · {m.author}</Typography.Text>
              {(m.note || m.request_id || m.reversed) && <Typography.Text type="secondary">
                {[m.note, m.request_id && `Заявка №${m.request_id}`, m.reversed && "Отменено"].filter(Boolean).join(" · ")}
              </Typography.Text>}
            </Space>
            {operate && !m.reversal_of && !m.reversed && <Button onClick={() => { setTarget(m); open("reverse"); }}>Отменить</Button>}
          </List.Item>} />
      </>}
      {tab === "requests" && <>
        {requests.isError && <Alert type="error" message="Не удалось загрузить заявки" action={<Button onClick={() => void requests.refetch()}>Повторить</Button>} />}
        <List loading={requests.isPending} dataSource={requests.data ?? []} locale={{ emptyText: "Заявок пока нет" }}
          renderItem={(r) => <List.Item key={r.id}>
            <Space direction="vertical" size={4}><Typography.Text strong>№{r.id} · {names.get(r.position_id)}</Typography.Text>
              <Typography.Text>Принято {r.received} из {r.quantity} л. · нужно к {dateText(r.need_by)}</Typography.Text>
            </Space>
            {operate && r.status === "open" && <Button size="large" onClick={() => {
              open("receipt", r.position_id);
              form.setFieldValue("lines", [{ position_id: r.position_id, request_id: r.id, quantity: r.quantity - r.received }]);
            }}>Принять</Button>}
          </List.Item>} />
      </>}
      <Modal title={operation && operationLabels[operation]} open={!!operation} destroyOnHidden
        footer={null} closable={!save.isPending} maskClosable={false} onCancel={() => setOperation(undefined)}>
        <Form form={form} layout="vertical" size="large" onFinish={(v) => {
          if (submitLock.current) return;
          submitLock.current = true;
          save.mutate(v);
        }}>
          {operation === "position" && <>
            {catalog.isError && <Alert type="error" message="Не удалось загрузить список МДФ" action={<Button onClick={() => void catalog.refetch()}>Повторить</Button>} />}
            <Form.Item name="item_id" label="Позиция МДФ" rules={[{ required: true }]}>
              <Select showSearch optionFilterProp="label" loading={catalog.isFetching} options={catalog.data?.map((i) => ({ value: i.id, label: i.name }))}
                onChange={() => form.setFieldValue("thickness_mm", undefined)} />
            </Form.Item>
            <Form.Item noStyle shouldUpdate={(before, after) => before.item_id !== after.item_id}>
              {() => {
                const item = catalog.data?.find((row) => row.id === form.getFieldValue("item_id"));
                if (!item) return null;
                return item.thickness_mm == null
                  ? <Form.Item name="thickness_mm" label="Толщина, мм" preserve={false} rules={[{ required: true }]}>
                      <InputNumber min={0.01} max={1000} precision={2} inputMode="decimal" />
                    </Form.Item>
                  : <Form.Item label="Толщина, мм"><Typography.Text>{Number(item.thickness_mm).toLocaleString("ru-RU")}</Typography.Text></Form.Item>;
              }}
            </Form.Item>
            <Form.Item name="width_mm" label="Ширина листа, мм" rules={[{ required: true }]}>{amount}</Form.Item>
            <Form.Item name="length_mm" label="Длина листа, мм" rules={[{ required: true }]}>{amount}</Form.Item>
          </>}
          {operation === "purchase" && <>
            <Form.Item name="position_id" label="Позиция" rules={[{ required: true }]}><Select options={options} /></Form.Item>
            <Form.Item name="quantity" label="Заказать, листов" rules={[{ required: true }]}>{amount}</Form.Item>
            <Form.Item name="need_by" label="Нужно к" rules={[{ required: true }]}><DatePicker format="DD.MM.YYYY" /></Form.Item>
          </>}
          {operation === "reverse" && <>
            <Typography.Paragraph>{target?.name} · {target?.quantity} л.</Typography.Paragraph>
            <Form.Item name="reason" label="Причина отмены" rules={[{ required: true, whitespace: true }]}><Input maxLength={255} /></Form.Item>
          </>}
          {(operation === "opening" || operation === "receipt" || operation === "issue") && <>
            <Form.Item name="day" label="Дата операции" rules={[{ required: true }]}><DatePicker format="DD.MM.YYYY" disabledDate={(d) => d.isAfter(dayjs(), "day")} /></Form.Item>
            <Form.List name="lines">
              {(fields, { add, remove }) => <>
                {fields.map(({ key: rowKey, name }) => <Card key={rowKey} size="small" style={{ marginBottom: 12 }}>
                  <Form.Item name={[name, "position_id"]} label="Позиция" rules={[{ required: true }]}>
                    <Select showSearch optionFilterProp="label" options={options} onChange={() => form.setFieldValue(["lines", name, "request_id"], undefined)} />
                  </Form.Item>
                  <Form.Item shouldUpdate noStyle>{() => {
                    const position = form.getFieldValue(["lines", name, "position_id"]);
                    const balance = stock.data?.find((row) => row.id === position)?.balance;
                    const count: number | undefined = form.getFieldValue(["lines", name, "quantity"]);
                    return <>
                      {operation === "receipt" && <Form.Item name={[name, "request_id"]} label="Заявка, если есть">
                        <Select allowClear placeholder="Без заявки" options={(requests.data ?? []).filter((r) => r.status === "open" && r.position_id === position)
                          .map((r) => ({ value: r.id, label: `№${r.id} · осталось принять ${r.quantity - r.received} л.` }))} />
                      </Form.Item>}
                      {operation === "issue" && balance != null && <Typography.Text type={count != null && count > balance ? "danger" : "secondary"}>
                        Остаток {balance} л.{count != null && ` · после выдачи ${balance - count} л.`}
                      </Typography.Text>}
                    </>;
                  }}</Form.Item>
                  <Form.Item name={[name, "quantity"]} label="Количество листов" rules={[{ required: true }]}>{amount}</Form.Item>
                  {fields.length > 1 && <Button onClick={() => remove(name)}>Убрать строку</Button>}
                </Card>)}
                <Button onClick={() => add()} style={{ marginBottom: 12 }}>Добавить строку</Button>
              </>}
            </Form.List>
          </>}
          {operation !== "position" && operation !== "reverse" && <Form.Item name="note" label={operation === "receipt" ? "Накладная или примечание" : "Примечание"}>
            <Input maxLength={operation === "purchase" ? 160 : 255} />
          </Form.Item>}
          <Button type="primary" htmlType="submit" loading={save.isPending} block>{operation === "reverse" ? "Подтвердить отмену" : "Сохранить"}</Button>
        </Form>
      </Modal>
    </Space>
  );
}
