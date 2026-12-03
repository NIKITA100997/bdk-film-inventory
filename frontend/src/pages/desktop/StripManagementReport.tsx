import { useState } from "react";
import { Alert, Button, DatePicker, Input, Segmented, Select, Space, Spin, Typography } from "antd";
import { useQuery } from "@tanstack/react-query";
import dayjs, { type Dayjs } from "dayjs";
import { apiClient } from "../../api/client";
import ReportTable, { type ReportColumn } from "../../components/ReportTable";
import { UnitLink } from "../../components/EntityLink";
import { fmtDateTime } from "../../utils/dates";
import { apiErrorMessage } from "../../utils/apiError";

interface Strip { id: number; film: string; width: number; scope: string; place: string; area: string | null }
interface Stock extends Strip {
  status: string; issued: boolean; remaining: number; reserved: number; moved: string | null;
  reported: string | null; task: number | null; action: string;
}
interface Move extends Strip {
  key: number; at: string; operation: string; before: number | null; after: number | null;
  meters: number | null; source: string | null; destination: string | null;
  reason: string | null; conflict: boolean; manual: boolean; full: boolean;
}
interface Balance { zone: string; count: number; remaining: number; reserved: number }
const stockZone = (r: Stock) => r.issued ? r.place : r.place.replace(/-\d+$/, "");
const meters = (n: number) => n.toLocaleString("ru-RU", {maximumFractionDigits: 3});
function field<T>(key: keyof T & string, header: string, value: (r: T) => string | number): ReportColumn<T> {
  return { key, header, render: value, printValue: value };
}
function common<T extends Strip>(): ReportColumn<T>[] {
  return [
    {key: "id", header: "Бирка", render: r => <UnitLink id={r.id} />, printValue: r => r.id},
    field("film", "Плёнка", r => r.film), field("width", "Ширина, мм", r => r.width),
    field("scope", "Склад площадки", r => r.scope), field("place", "Место", r => r.place),
  ];
}
const stockColumns: ReportColumn<Stock>[] = [...common<Stock>(),
  field("remaining", "Остаток, м", r => r.remaining), field("reserved", "Резерв, м", r => r.reserved),
  field("status", "Статус", r => r.status), field("area", "Участок", r => r.area ?? "—"),
  field("task", "Задание", r => r.task ?? "—"), field("moved", "Последнее движение", r => fmtDateTime(r.moved)),
  field("reported", "Последний отчёт", r => fmtDateTime(r.reported)), field("action", "Действие", r => r.action),
];
const moveColumns: ReportColumn<Move>[] = [field("at", "Дата", r => fmtDateTime(r.at)), ...common<Move>(),
  field("operation", "Операция", r => r.operation), field("before", "До, м", r => r.before ?? "—"),
  field("after", "После, м", r => r.after ?? "—"), field("meters", "Расход / списание, м", r => r.meters ?? "—"),
  field("source", "Откуда", r => r.source ?? "—"), field("destination", "Куда", r => r.destination ?? "—"),
  field("area", "Участок события", r => r.area ?? "—"), field("reason", "Причина списания", r => r.reason ?? "—"),
  field("conflict", "Проверка места", r => r.conflict ? "Участок и склад расходятся" : "—"),
];
export default function StripManagementReport() {
  const [mode, setMode] = useState<"stock" | "moves">("stock");
  const [scope, setScope] = useState<string | undefined>("Фабрика");
  const [place, setPlace] = useState<string>();
  const [zone, setZone] = useState<string>();
  const [operation, setOperation] = useState<string>();
  const [search, setSearch] = useState("");
  const [range, setRange] = useState<[Dayjs, Dayjs]>(() => [dayjs().subtract(7,"day"), dayjs().subtract(1,"day")]);
  const first = range[0].format("YYYY-MM-DD"), last = range[1].format("YYYY-MM-DD");
  const stock = useQuery({ queryKey:["strip-management-stock"], enabled:mode === "stock",
    queryFn:async () => (await apiClient.get<Stock[]>("/reports/strip-stock")).data });
  const moves = useQuery({ queryKey:["strip-management-moves",first,last], enabled:mode === "moves",
    queryFn:async () => (await apiClient.get<Move[]>("/reports/strip-movements",{params:{date_from:first,date_to:last}})).data });
  const query = mode === "stock" ? stock : moves;
  const data: Strip[] = query.data ?? [];
  const options = (xs: string[]) => [...new Set(xs)].sort((a,b) => a.localeCompare(b,"ru")).map(value => ({value,label:value}));
  const byScope = (r: Strip) => !scope || r.scope === scope;
  const match = (r: Strip) => byScope(r) && (!place || r.place === place)
    && (!search.trim() || [String(r.id), r.film, r.place, r.area ?? ""].join(" ").toLowerCase().includes(search.trim().toLowerCase()));
  const scopedUnits = (stock.data ?? []).filter(match);
  const balances = new Map<string, Balance>();
  for (const r of scopedUnits) {
    const key = stockZone(r);
    const line = balances.get(key) ?? { zone:key, count:0, remaining:0, reserved:0 };
    line.count++;
    line.remaining += r.remaining;
    line.reserved += r.reserved;
    balances.set(key,line);
  }
  const units = scopedUnits.filter(r => !zone || stockZone(r) === zone);
  const events = (moves.data ?? []).filter(r => match(r) && (!operation || r.operation === operation));
  const manual = events.filter(r => r.manual);
  const used = (v: Move[]) => meters(v.reduce((sum,r) => sum+(r.meters ?? 0),0));
  const full = manual.filter(r => r.full), partial = manual.filter(r => !r.full), ambiguous = manual.filter(r => r.conflict);
  return <Space orientation="vertical" size="middle" style={{width:"100%"}}>
    <Segmented value={mode} options={[{value:"stock",label:"Текущие остатки"},{value:"moves",label:"Движения за период"}]}
      onChange={v => {setMode(v as typeof mode);setPlace(undefined);setZone(undefined);}} />
    <Space wrap>
      <Select aria-label="Склад площадки" allowClear placeholder="Все склады и участки" style={{minWidth:200}} value={scope}
        options={options(data.map(r => r.scope))} onChange={v => {setScope(v);setPlace(undefined);setZone(undefined);}} />
      <Select aria-label="Место" allowClear showSearch placeholder="Все ячейки и участки" style={{minWidth:210}}
        value={place} options={options(data.filter(byScope).map(r => r.place))} onChange={v=>{setPlace(v);setZone(undefined);}} />
      {mode === "moves" && <>
        <DatePicker.RangePicker value={range} allowClear={false} format="DD.MM.YYYY" onChange={v => {
          if(v?.[0] && v[1]) {setRange([v[0],v[1]]);setPlace(undefined);setOperation(undefined);}
        }} />
        <Select aria-label="Операция" allowClear placeholder="Все операции" style={{minWidth:195}} value={operation}
          options={options((moves.data ?? []).map(r => r.operation))} onChange={setOperation} />
      </>}
      <Input aria-label="Поиск по бирке или плёнке" allowClear placeholder="Бирка, плёнка, участок" style={{width:220}} value={search} onChange={e=>setSearch(e.target.value)}/>
      <Button onClick={() => query.refetch()} loading={query.isFetching}>Обновить</Button>
    </Space>
    {query.isError ? <Alert type="error" showIcon title={apiErrorMessage(query.error,"Не удалось загрузить отчёт")} />
    : query.isPending ? <Spin /> : mode === "stock" ? <>
      <ReportTable<Balance> title="Остатки по местам хранения и участкам" filename="strip-management-balances.csv" rowKey="zone"
        data={[...balances.values()].sort((a,b)=>b.count-a.count)} columns={[
          {key:"zone",header:"Место хранения / участок",render:r=><Button type="link" onClick={()=>setZone(r.zone)}>{r.zone}</Button>,printValue:r=>r.zone},
          field("count","Штрипсов, шт.",r=>r.count),
          field("remaining","Остаток, м",r=>Number(r.remaining.toFixed(3))),
          field("reserved","Резерв, м",r=>Number(r.reserved.toFixed(3))),
        ]}/>
      {zone && <Button onClick={()=>setZone(undefined)}>{zone} · Показать все бирки</Button>}
      <Typography.Text strong>{units.length} штрипсов · {meters(units.reduce((n,r)=>n+r.remaining,0))} м остатка</Typography.Text>
      <Typography.Text>Выдано участкам: {units.filter(r=>r.issued).length} шт. · В резерве: {units.filter(r=>r.reserved>0).length} шт. / {meters(units.reduce((n,r)=>n+r.reserved,0))} м · На перемотке: {units.filter(r=>r.place.startsWith("Перемотка-")).length} шт.</Typography.Text>
      <ReportTable title="Текущие остатки штрипсов" filename="strip-management-stock.csv" rowKey={r=>String(r.id)} data={units} columns={stockColumns} />
    </> : <>
      <Typography.Text strong>Ручной расход: {used(manual)} м · {manual.length} операций · {new Set(manual.map(r=>r.id)).size} штрипсов</Typography.Text>
      <Typography.Text>Частичный: {partial.length} операций / {used(partial)} м · До нуля: {full.length} операций / {used(full)} м</Typography.Text>
      {ambiguous.length>0 && <Alert type="warning" showIcon title={`В расход включены ${ambiguous.length} операций на ${used(ambiguous)} м с расхождением склада и участка.`} />}
      <ReportTable title={`Движения штрипсов ${first} — ${last}`} filename="strip-management-movements.csv" rowKey={r=>String(r.key)} data={events} columns={moveColumns} />
    </>}
  </Space>;
}
