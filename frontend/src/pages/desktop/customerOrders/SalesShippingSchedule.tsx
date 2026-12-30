import { useState, type ReactNode } from "react";
import { DndContext, DragOverlay, PointerSensor, pointerWithin, useDraggable, useDroppable, useSensor, type DragEndEvent } from "@dnd-kit/core";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, App, Button, DatePicker, Dropdown, Empty, Form, Input, InputNumber, Modal, Segmented, Select, Space, Spin, Switch, Table, Tag, type MenuProps } from "antd";
import { CheckOutlined, DownloadOutlined, DownOutlined } from "@ant-design/icons";
import dayjs, { type Dayjs } from "dayjs";
import { Link } from "react-router-dom";
import { getShippingCapacity, listSalesShippingOrders, returnShippingSlot, saveShippingSlot, setSalesShippingReadiness, setShippingCapacity, type SalesShippingOrder, type ShippingCapacity, type ShippingDirection, type ShippingSlot } from "../../../api/customerOrders";
import { apiErrorMessage } from "../../../utils/apiError";
import { useAuth } from "../../../auth/AuthContext";
import { hasPerm } from "../../../auth/permissions";
import OrderDeadlines from "../production/OrderDeadlines";
import ScheduleImportModal from "../production/ScheduleImportModal";
import { CustomerOrderModal } from "./parts";
import "./salesShippingSchedule.css";

const iso = (day: Dayjs) => day.format("YYYY-MM-DD");
const monday = (day: Dayjs) => day.subtract((day.day() + 6) % 7, "day").startOf("day");
const numberFormat = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });
const qty = (n: number) => numberFormat.format(n);
const dateLabel = (date: string) => dayjs(date).format("DD.MM.YYYY");
const dayFormat = new Intl.DateTimeFormat("ru-RU", { weekday: "short", day: "numeric", month: "short" });
const directions = [
  { label: "Щитовые", value: "shield", color: "blue" },
  { label: "Царговые", value: "tsarg", color: "green" },
  { label: "Погонаж", value: "trim", color: "purple" },
] as const;
const orderKey = ["sales-shipping-orders"] as const;
const capacityKey = ["sales-shipping-capacity"] as const;

type Filter = "all" | ShippingDirection;
type SlotInput = Parameters<typeof saveShippingSlot>[1];

interface Entry {
  order: SalesShippingOrder;
  direction?: ShippingDirection;
  slot?: ShippingSlot;
  quantity: number;
  total: number;
}

function entriesFor(order: SalesShippingOrder) {
  const slots = order.shipping_slots ?? [];
  const lineDirections = new Set(order.lines.map((line) => line.direction));
  const only = directions.find(({ value }) => lineDirections.size === 1 && lineDirections.has(value))?.value;
  const queued: Entry[] = [];
  const scheduled: Entry[] = [];
  const summary: Entry[] = [];
  for (const { value: direction } of directions) {
    const lines = order.lines.filter((line) => line.direction === direction);
    if (!lines.length) continue;
    const total = lines.reduce((sum, line) => sum + line.quantity, 0);
    const planned = slots.filter((slot) => (slot.direction ?? only) === direction);
    const common = { order, direction, total };
    summary.push({ ...common, quantity: total });
    for (const slot of planned) scheduled.push({ ...common, slot, quantity: slot.quantity });
    const balance = Math.round((total - planned.reduce((sum, slot) => sum + slot.quantity, 0)) * 100) / 100;
    if (balance > 0) queued.push({ ...common, quantity: balance });
  }
  const unassigned = only ? [] : slots.filter((slot) => !slot.direction).map((slot) => ({
    order, slot, quantity: slot.quantity, total: 0,
  }));
  return { queued, scheduled, unassigned, summary };
}

function DirectionTag({ direction }: { direction?: ShippingDirection }) {
  const meta = directions.find(({ value }) => value === direction);
  return <Tag color={meta?.color}>{meta?.label ?? "Без направления"}</Tag>;
}

function DragHandle({ entry, disabled, menu }: { entry: Entry; disabled: boolean; menu?: MenuProps }) {
  const { setNodeRef, attributes, listeners, isDragging } = useDraggable({
    id: entry.slot?.id ?? [entry.order.id, entry.direction].join("-"),
    data: { entry },
    disabled,
  });
  const handle = <button ref={setNodeRef} type="button" className="sales-drag-handle" {...listeners} {...attributes}
    aria-label={"Действия и перетаскивание · " + entry.order.invoice_no}
    title="Нажмите для действий или перетащите на дату" data-dragging={isDragging}>⠿</button>;
  return menu ? <Dropdown menu={menu} trigger={["click"]}>{handle}</Dropdown> : disabled ? null : handle;
}

function ReadyInput({ entry, ready, editable, busy, onSave }: {
  entry: Entry; ready?: number; editable: boolean; busy: boolean; onSave: (quantity: number) => void;
}) {
  const [draft, setDraft] = useState<number | null>();
  const value = draft === undefined ? ready ?? 0 : draft;
  const valid = value != null && value >= 0 && value <= entry.total;
  return <div className="sales-ready">
    <span>В работе <strong>{qty(Math.max(0, entry.total - (ready ?? 0)))}</strong></span>
    <span>Готово {editable ? <InputNumber size="small" controls={false} min={0} max={entry.total} precision={2}
      value={value} onChange={setDraft} aria-label="Готовое количество" /> : <strong>{qty(ready ?? 0)}</strong>}</span>
    {editable && <Button type="text" size="small" loading={busy} icon={<CheckOutlined />}
      disabled={!valid || value === ready} aria-label="Сохранить готовность" title="Сохранить готовность"
      onClick={() => { if (valid) onSave(value); }} />}
  </div>;
}

function CalendarDay({ day, capacity, filter, children }: { day: Dayjs; capacity?: ShippingCapacity; filter: Filter; children: ReactNode }) {
  const key = iso(day);
  const { setNodeRef, isOver } = useDroppable({ id: key });
  return <section ref={setNodeRef} className="sales-shipping-day" data-over={isOver}>
    <h3>{dayFormat.format(day.toDate())}</h3>
    <div className="sales-day-capacities">
      {directions.filter(({ value }) => filter === "all" || filter === value).map(({ value, label }) => {
        const limit = capacity?.days[key]?.[value] ?? capacity?.defaults[value];
        const used = capacity?.used[key]?.[value] ?? 0;
        return <div key={value} data-full={limit != null && used >= limit}>
          <span>{label}</span>
          <strong>{capacity ? qty(used) + (limit == null ? " шт." : " / " + qty(limit)) : "—"}</strong>
        </div>;
      })}
    </div>
    {children}
  </section>;
}

function WeekSchedule({ readinessOnly = false }: { readinessOnly?: boolean }) {
  const { user } = useAuth();
  const { message, modal } = App.useApp();
  const qc = useQueryClient();
  const [week, setWeek] = useState(() => monday(dayjs()));
  const [search, setSearch] = useState("");
  const [mine, setMine] = useState(false);
  const [filter, setFilter] = useState<Filter>("all");
  const [editing, setEditing] = useState<{ entry: Entry; day?: string; fit?: boolean }>();
  const [dragged, setDragged] = useState<Entry>();
  const [creating, setCreating] = useState(false);
  const [importing, setImporting] = useState(false);
  const [norms, setNorms] = useState(false);
  const [readinessFilter, setReadinessFilter] = useState<"all" | "work" | "ready">("all");
  const [exporting, setExporting] = useState(false);
  const sensor = useSensor(PointerSensor, { activationConstraint: { distance: 6 } });
  const canManage = hasPerm(user, "production_tasks.manage");
  const canCreate = hasPerm(user, "production_tasks.manage", "orders.request");
  const canEdit = (order: SalesShippingOrder) => canManage || (canCreate && order.shipping_owner_id === user?.id);
  const days = Array.from({ length: 7 }, (_, i) => week.add(i, "day"));
  const first = iso(week);
  const last = iso(days[6]);
  const query = useQuery({ queryKey: orderKey, queryFn: listSalesShippingOrders });
  const capacity = useQuery({ queryKey: [...capacityKey, first, last], queryFn: () => getShippingCapacity(first, last) });
  const save = useMutation({
    mutationFn: ({ orderId, slot }: { orderId: number; slot: SlotInput }) => saveShippingSlot(orderId, slot),
    onSuccess: (slots, { orderId, slot }) => {
      qc.setQueryData<SalesShippingOrder[]>(orderKey, (orders) =>
        orders?.map((order) => order.id === orderId ? { ...order, shipping_slots: slots } : order));
      const saved = slots[slots.length - 1];
      if (saved && saved.quantity < slot.quantity) {
        void message.success("Запланировано " + qty(saved.quantity) + " шт. Остаток в очереди: " + qty(slot.quantity - saved.quantity) + " шт.");
      }
      setEditing(undefined);
      if (slot.day < first || slot.day > last) setWeek(monday(dayjs(slot.day)));
    },
    onError: (error) => {
      if (!editing) void message.error(apiErrorMessage(error, "Не удалось запланировать отгрузку"));
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: orderKey });
      void qc.invalidateQueries({ queryKey: capacityKey });
    },
  });
  const saveNorm = useMutation({
    mutationFn: setShippingCapacity,
    onSuccess: () => { void qc.invalidateQueries({ queryKey: capacityKey }); setNorms(false); },
  });
  const returnSlot = useMutation({
    mutationFn: ({ orderId, slotId }: { orderId: number; slotId: string }) => returnShippingSlot(orderId, slotId),
    onSuccess: (slots, { orderId }) => {
      qc.setQueryData<SalesShippingOrder[]>(orderKey, (orders) =>
        orders?.map((order) => order.id === orderId ? { ...order, shipping_slots: slots } : order));
      void qc.invalidateQueries({ queryKey: orderKey });
      void qc.invalidateQueries({ queryKey: capacityKey });
      void message.success("Объём возвращён в очередь");
    },
    onError: (error) => void message.error(apiErrorMessage(error, "Не удалось вернуть объём в очередь")),
  });
  const saveReadiness = useMutation({
    mutationFn: ({ entry, quantity }: { entry: Entry; quantity: number }) =>
      setSalesShippingReadiness(entry.order.id, entry.direction!, quantity),
    onSuccess: (value, { entry }) => {
      qc.setQueriesData<ShippingCapacity>({ queryKey: capacityKey }, (current) => current && {
        ...current, readiness: { ...current.readiness, [entry.order.id]: value },
      });
      void qc.invalidateQueries({ queryKey: capacityKey });
    },
    onError: (error) => void message.error(apiErrorMessage(error, "Не удалось сохранить готовность")),
  });
  const readyQty = (entry: Entry) => entry.direction
    ? capacity.data?.readiness?.[String(entry.order.id)]?.[entry.direction] : undefined;

  const term = search.trim().toLocaleLowerCase("ru-RU");
  const backlog = [];
  const unassigned: Entry[] = [];
  const readinessRows: (Entry & { plan: ShippingSlot[]; ready: number; inWork: number; planned: number })[] = [];
  const byDay = new Map(days.map((day) => [iso(day), [] as Entry[]]));
  for (const order of query.data ?? []) {
    if (mine && order.shipping_owner_id !== user?.id) continue;
    if (term && !(order.invoice_no + " " + (order.customer ?? "")).toLocaleLowerCase("ru-RU").includes(term)) continue;
    const { queued, scheduled, unassigned: unresolved, summary } = entriesFor(order);
    if (readinessOnly) for (const entry of summary) {
      if (filter !== "all" && entry.direction !== filter) continue;
      const ready = readyQty(entry) ?? 0;
      const inWork = Math.max(0, Math.round((entry.total - ready) * 100) / 100);
      if ((readinessFilter === "work" && inWork === 0) || (readinessFilter === "ready" && inWork > 0)) continue;
      const plan = scheduled.filter((row) => row.direction === entry.direction).map((row) => row.slot!)
        .sort((a, b) => a.day.localeCompare(b.day));
      readinessRows.push({ ...entry, plan, ready, inWork, planned: plan.reduce((sum, slot) => sum + slot.quantity, 0) });
    }
    const visible = queued.filter((entry) => filter === "all" || entry.direction === filter);
    if (visible.length) backlog.push({ order, entries: visible });
    if (filter === "all") unassigned.push(...unresolved);
    for (const entry of scheduled) {
      if (filter === "all" || entry.direction === filter) byDay.get(entry.slot!.day)?.push(entry);
    }
  }

  function handleDrop({ active, over }: DragEndEvent) {
    setDragged(undefined);
    const entry = active.data.current?.entry as Entry | undefined;
    if (!entry?.direction || !over || save.isPending) return;
    const day = String(over.id);
    if (entry.slot) {
      if (entry.slot.day !== day) {
        save.reset();
        setEditing({ entry, day, fit: true });
      }
      return;
    }
    save.mutate({ orderId: entry.order.id, slot: { day, direction: entry.direction, quantity: entry.quantity, fit_capacity: true } });
  }

  function openEditor(entry: Entry) {
    save.reset();
    setEditing({ entry, day: entry.slot?.day ?? entry.order.ship_date ?? first });
  }

  function entryMenu(entry: Entry): MenuProps {
    const slot = entry.slot;
    return { items: [
      { key: "edit", label: !slot ? "Назначить дату" : entry.direction ? "Изменить план" : "Указать направление" },
      ...(slot ? [{ key: "return", label: "Вернуть в очередь", disabled: returnSlot.isPending }] : []),
    ], onClick: ({ key }) => {
      if (key === "edit") openEditor(entry);
      if (key === "return" && slot) modal.confirm({
        title: "Вернуть весь объём этой записи в очередь?",
        content: qty(slot.quantity) + " шт. · " + dateLabel(slot.day),
        okText: "Вернуть", cancelText: "Отмена",
        onOk: () => returnSlot.mutateAsync({ orderId: entry.order.id, slotId: slot.id }),
      });
    } };
  }

  function plannedCard(entry: Entry) {
    const deadline = entry.order.ship_to ?? entry.order.ship_date;
    const day = entry.slot?.day;
    const canChange = canEdit(entry.order);
    return <article className="sales-plan-card" key={entry.slot?.id}>
      <div className="sales-card-top"><Link to={"/customer-orders/" + entry.order.id}>{entry.order.invoice_no}</Link>
        {canChange && <DragHandle entry={entry} disabled={!entry.direction || save.isPending} menu={entryMenu(entry)} />}</div>
      <div className="sales-card-top"><DirectionTag direction={entry.direction} /><strong>{qty(entry.quantity)} шт.</strong></div>
      {entry.order.customer && <div>{entry.order.customer}</div>}
      {day && deadline && day > deadline && <div><Tag color="red">Позже срока</Tag></div>}
      {entry.direction && readinessLabel(entry)}
      {!entry.direction && day && <div>{dateLabel(day)}</div>}
    </article>;
  }

  function readinessLabel(entry: Entry) {
    const ready = readyQty(entry);
    return <ReadyInput key={ready ?? "unset"} entry={entry} ready={ready} editable={canEdit(entry.order)}
      busy={saveReadiness.isPending && saveReadiness.variables?.entry.order.id === entry.order.id
        && saveReadiness.variables?.entry.direction === entry.direction}
      onSave={(quantity) => saveReadiness.mutate({ entry, quantity })} />;
  }

  const planText = (plan: ShippingSlot[]) => plan.map((slot) => dateLabel(slot.day) + " · " + qty(slot.quantity) + " шт.").join("\n");
  async function exportReadiness() {
    setExporting(true);
    try {
      const { utils, writeFile } = await import("xlsx");
      const rows = readinessRows.map(({ order, direction, total, planned, ready, inWork, plan }) => ({
        "Счёт": order.invoice_no,
        "Клиент": order.customer ?? "",
        "Направление": directions.find(({ value }) => value === direction)?.label ?? "",
        "Дата счёта": order.invoice_date ? dateLabel(order.invoice_date) : "",
        "Срок отгрузки": order.ship_date || order.ship_to ? dateLabel((order.ship_date ?? order.ship_to)!) : "",
        "Даты по графику": planText(plan).replaceAll("\n", "; "),
        "Всего, шт.": total,
        "В графике, шт.": planned,
        "Готово, шт.": ready,
        "В работе, шт.": inWork,
      }));
      const sheet = utils.json_to_sheet(rows);
      sheet["!cols"] = [18, 28, 17, 14, 17, 44, 13, 16, 14, 14].map((wch) => ({ wch }));
      sheet["!autofilter"] = { ref: sheet["!ref"]! };
      const workbook = utils.book_new();
      utils.book_append_sheet(workbook, sheet, "Готовность");
      writeFile(workbook, "Готовность заказов " + iso(dayjs()) + ".xlsx");
    } catch {
      void message.error("Не удалось выгрузить отчёт в Excel");
    } finally {
      setExporting(false);
    }
  }

  if (readinessOnly) return <div className="sales-shipping">
    <div className="sales-tools"><Space wrap>
      <Input allowClear placeholder="Счёт или клиент" value={search} onChange={(event) => setSearch(event.target.value)} />
      <Segmented className="sales-direction-filter" value={filter} onChange={setFilter}
        options={[{ label: "Все направления", value: "all" }, ...directions]} />
      <label className="sales-mine"><Switch checked={mine} onChange={setMine} /> Мои заказы</label>
      <Select aria-label="Статус готовности" value={readinessFilter} onChange={setReadinessFilter} options={[
        { value: "all", label: "Любая готовность" }, { value: "work", label: "В работе" }, { value: "ready", label: "Готово полностью" },
      ]} />
    </Space><Button icon={<DownloadOutlined />} disabled={!readinessRows.length || capacity.isPending || capacity.isError}
      loading={exporting} onClick={() => void exportReadiness()}>Excel</Button></div>
    {query.isError || capacity.isError ? <Alert type="error" title="Не удалось загрузить готовность"
      action={<Button onClick={() => { void query.refetch(); void capacity.refetch(); }}>Повторить</Button>} />
      : query.isPending || capacity.isPending ? <Spin /> : !readinessRows.length ? <Empty description="Нет заказов" />
      : <Table size="small" rowKey={(entry) => entry.order.id + "-" + entry.direction} dataSource={readinessRows}
        pagination={{ pageSize: 25, showSizeChanger: true }} scroll={{ x: 960 }}
        columns={[
          { title: "Счёт / клиент", width: 180, render: (_, { order }) => <>
            <Link to={"/customer-orders/" + order.id}>{order.invoice_no}</Link>
            {order.customer && <div>{order.customer}</div>}</> },
          { title: "Направление", width: 110, render: (_, entry) => <DirectionTag direction={entry.direction} /> },
          { title: "Дата счёта", width: 95, render: (_, { order }) => order.invoice_date ? dateLabel(order.invoice_date) : "—" },
          { title: "Срок отгрузки", width: 100, render: (_, { order }) =>
            order.ship_date || order.ship_to ? dateLabel((order.ship_date ?? order.ship_to)!) : "—" },
          { title: "Даты по графику", width: 160, render: (_, entry) => <div className="sales-report-dates">{planText(entry.plan) || "—"}</div> },
          { title: "Всего, шт.", width: 75, align: "right", render: (_, entry) => qty(entry.total) },
          { title: "В графике", width: 75, align: "right", render: (_, entry) => qty(entry.planned) },
          { title: "Готово / в работе", width: 165, render: (_, entry) => readinessLabel(entry) },
        ]} />}
  </div>;

  return <div className="sales-shipping">
    <div className="sales-tools">
      <Space wrap>
        <Button aria-label="Предыдущая неделя" onClick={() => setWeek(week.subtract(7, "day"))}>←</Button>
        <strong>{week.format("DD.MM")} – {days[6].format("DD.MM.YYYY")}</strong>
        <Button aria-label="Следующая неделя" onClick={() => setWeek(week.add(7, "day"))}>→</Button>
        <Button onClick={() => setWeek(monday(dayjs()))}>Сегодня</Button>
        <Segmented className="sales-direction-filter" value={filter} onChange={setFilter}
          options={[{ label: "Все направления", value: "all" }, ...directions]} />
      </Space>
      <Space wrap>
        {canManage && <Button onClick={() => { saveNorm.reset(); setNorms(true); }}>Нормативы</Button>}
        {canCreate && <Dropdown trigger={["click"]} menu={{
          items: [{ key: "manual", label: "Вручную" }, { key: "file", label: "Из файла Excel" }],
          onClick: ({ key }) => { if (key === "file") setImporting(true); else setCreating(true); },
        }}>
          <Button type="primary">Добавить заказ <DownOutlined /></Button>
        </Dropdown>}
      </Space>
    </div>
    {(query.isError || capacity.isError) && <Alert type="error" title="Не удалось загрузить график или нормативы" action={
      <Button onClick={() => { void query.refetch(); void capacity.refetch(); }}>Повторить</Button>} />}
    {query.isPending ? <Spin /> : !query.isError &&
      <DndContext sensors={[sensor]} collisionDetection={pointerWithin} autoScroll
        onDragStart={({ active }) => setDragged(active.data.current?.entry)} onDragCancel={() => setDragged(undefined)} onDragEnd={handleDrop}>
        <div className="sales-shipping-board">
          <aside className="sales-shipping-queue">
            <h3>К планированию</h3>
            <Input allowClear placeholder="Счёт или клиент" value={search} onChange={(event) => setSearch(event.target.value)} />
            <label className="sales-mine"><Switch checked={mine} onChange={setMine} aria-label="Мои заказы" /> Мои заказы</label>
            {backlog.length === 0 && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="Нет заказов к планированию" />}
            {backlog.map(({ order, entries }) => <article className="sales-queue-card" key={order.id}>
              <div className="sales-card-top"><Link to={"/customer-orders/" + order.id}>{order.invoice_no}</Link>
                <strong>{qty(entries.reduce((sum, entry) => sum + entry.quantity, 0))} шт.</strong></div>
              {order.customer && <div>{order.customer}</div>}
              {(order.ship_to ?? order.ship_date) && <small>Срок {dateLabel((order.ship_to ?? order.ship_date)!)}</small>}
              {entries.map((entry) => <div key={entry.direction}>
                <div className="sales-queue-line">
                  <DirectionTag direction={entry.direction} /><strong>{qty(entry.quantity)}</strong>
                  {canEdit(order) && <DragHandle entry={entry} disabled={save.isPending} menu={entryMenu(entry)} />}
                </div>
                {readinessLabel(entry)}
              </div>)}
            </article>)}
            {unassigned.length > 0 && <><h3>Записи без направления</h3>{unassigned.map(plannedCard)}</>}
          </aside>
          <div className="sales-calendar-scroll">
            <div className="sales-shipping-week">
              {days.map((day) => <CalendarDay key={iso(day)} day={day} filter={filter} capacity={capacity.data}>
                {(byDay.get(iso(day)) ?? []).map(plannedCard)}
              </CalendarDay>)}
            </div>
          </div>
        </div>
        <DragOverlay>{dragged && <div className="sales-plan-card">
          <strong>{dragged.order.invoice_no} · {qty(dragged.quantity)} шт.</strong><div><DirectionTag direction={dragged.direction} /></div>
        </div>}</DragOverlay>
      </DndContext>}
    {creating && <CustomerOrderModal order={null} onClose={() => setCreating(false)} onSaved={(order) => {
      setCreating(false); setFilter("all"); setSearch(order.invoice_no);
      void qc.invalidateQueries({ queryKey: orderKey });
    }} />}
    {importing && <ScheduleImportModal target="customer" onClose={() => setImporting(false)}
      onCustomerCreated={(ids) => {
        setImporting(false);
        setFilter("all");
        setMine(false);
        setSearch("");
        void query.refetch().then(({ data }) => {
          if (ids.length === 1) setSearch(data?.find((order) => order.id === ids[0])?.invoice_no ?? "");
        });
      }} />}
    {editing && <Modal open title={"График отгрузки · " + editing.entry.order.invoice_no}
      onCancel={() => !save.isPending && setEditing(undefined)} footer={null}>
      <Form layout="vertical" initialValues={{
        day: dayjs(editing.day), quantity: editing.entry.quantity, direction: editing.entry.direction,
      }} onFinish={(values: { day: Dayjs; quantity: number; reason?: string; direction: ShippingDirection }) => {
        if (!save.isPending) save.mutate({
          orderId: editing.entry.order.id,
          slot: { id: editing.entry.slot?.id, ...values, day: iso(values.day), fit_capacity: !editing.entry.slot || editing.fit },
        });
      }}>
        <Form.Item name="direction" label="Направление" rules={[{ required: true }]}>
          <Select disabled={Boolean(editing.entry.direction)} options={directions.filter(({ value }) =>
            editing.entry.order.lines.some((line) => line.direction === value))} />
        </Form.Item>
        <Form.Item name="day" label="Дата отгрузки" rules={[{ required: true }]}><DatePicker format="DD.MM.YYYY" /></Form.Item>
        <Form.Item name="quantity" label="Количество, шт." rules={[{ required: true }]}><InputNumber min={0.01} precision={2} /></Form.Item>
        {editing.entry.slot && <Form.Item name="reason" label="Причина переноса" dependencies={["day"]} rules={[
          ({ getFieldValue }) => ({ validator: (_, value) =>
            getFieldValue("day") && iso(getFieldValue("day")) !== editing.entry.slot?.day && !value?.trim()
              ? Promise.reject(new Error("Укажите причину переноса")) : Promise.resolve() }),
        ]}><Input.TextArea maxLength={500} /></Form.Item>}
        {save.isError && <Alert type="error" title={apiErrorMessage(save.error, "Не удалось сохранить график")} />}
        <Button type="primary" htmlType="submit" loading={save.isPending}>Сохранить</Button>
      </Form>
    </Modal>}
    {norms && <Modal open title="Дневные нормативы" onCancel={() => !saveNorm.isPending && setNorms(false)} footer={null}>
      <Form layout="vertical" initialValues={{ direction: filter === "all" ? "shield" : filter }}
        onFinish={(values: { direction: ShippingDirection; day?: Dayjs; quantity?: number | null }) =>
          saveNorm.mutate({ direction: values.direction, day: values.day && iso(values.day), quantity: values.quantity ?? null })}>
        <Form.Item name="direction" label="Направление" rules={[{ required: true }]}><Select options={[...directions]} /></Form.Item>
        <Form.Item name="day" label="Дата" extra="Без даты меняется норматив по умолчанию."><DatePicker format="DD.MM.YYYY" /></Form.Item>
        <Form.Item name="quantity" label="Норматив, шт." extra="0 закрывает день. Пустое поле возвращает норматив по умолчанию для даты или снимает общий лимит.">
          <InputNumber min={0} max={1000000} precision={0} />
        </Form.Item>
        {saveNorm.isError && <Alert type="error" title={apiErrorMessage(saveNorm.error, "Не удалось сохранить норматив")} />}
        <Button type="primary" htmlType="submit" loading={saveNorm.isPending}>Сохранить</Button>
      </Form>
    </Modal>}
  </div>;
}

export default function SalesShippingSchedule({ readinessOnly = false }: { readinessOnly?: boolean }) {
  const [mode, setMode] = useState<"week" | "list">("week");
  if (readinessOnly) return <WeekSchedule readinessOnly />;
  return <div className="sales-shipping">
    <Segmented value={mode} onChange={setMode} options={[{ label: "Неделя", value: "week" }, { label: "Список", value: "list" }]} />
    {mode === "week" ? <WeekSchedule /> : <OrderDeadlines />}
  </div>;
}
