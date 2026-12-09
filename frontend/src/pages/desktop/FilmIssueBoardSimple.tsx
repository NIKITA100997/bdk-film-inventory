import { useMemo, useState } from "react";
import { Alert, Button, Card, Col, Empty, Input, Row, Segmented, Select, Space, Spin, Statistic, Tag, Typography } from "antd";
import { PlusOutlined, ThunderboltOutlined } from "@ant-design/icons";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import dayjs from "dayjs";
import ResponsiveTable from "../../components/ResponsiveTable";
import { getFilmIssueBoard, type AreaRoll, type FilmIssueLine, type SiteStock } from "../../api/filmIssue";
import type { ProductionTaskLineIssuedUnit } from "../../api/production";
import { UnitLink } from "../../components/EntityLink";
import AreaBasketsPanel, { useAreaBaskets } from "../../components/areaSupply/AreaBasketsPanel";
import IssueRollModal from "./IssueRollModal";
import { AcceptReturnModal } from "../mobile/issue/ReturnActions";
import { useAuth } from "../../auth/AuthContext";
import { hasPerm } from "../../auth/permissions";

const r1 = (n: number) => Math.round(n * 10) / 10;
const fmtD = (d: string | null) => (d ? dayjs(d).format("DD.MM") : "—");

type Row = FilmIssueLine & { area: string; area_name: string; site: string | null };
type Bucket = "overdue" | "today" | "week" | "later" | "none";

/** Очередь выдачи: сначала группа по сроку, внутри — по поступлению задания
 * (правило владельца 09.12.2026: приоритет — порядок поступления заданий). */
const BUCKETS: { key: Bucket; title: string }[] = [
  { key: "overdue", title: "Просрочено по плану" },
  { key: "today", title: "К сегодня" },
  { key: "week", title: "На неделю" },
  { key: "later", title: "Позже" },
  { key: "none", title: "Без срока" },
];

const bucketOf = (r: Row, today: string, week: string): Bucket => {
  if (!r.need_by) return "none";
  if (r.need_by < today) return "overdue";
  if (r.need_by === today) return "today";
  if (r.need_by <= week) return "week";
  return "later";
};

const byReceipt = (a: Row, b: Row) =>
  (a.task_created_at ?? "9999").localeCompare(b.task_created_at ?? "9999") || a.task_id - b.task_id || a.line_id - b.line_id;

const toIssuedUnit = (r: AreaRoll): ProductionTaskLineIssuedUnit => ({
  id: r.unit_id,
  width_mm: r.width_mm,
  length_m: r.length_m,
  material_sku_id: r.material_sku_id,
  parent_id: r.parent_id,
  is_strip: r.is_strip,
  status: r.status,
  remaining_length_m: r.remaining_m,
  area: r.area,
});

/** Сенсорный экран — кнопки не меньше 44 px. */
const useTouch = () =>
  typeof window !== "undefined" && !!window.matchMedia?.("(pointer: coarse)").matches;

/** Активная карточка сводки — нажатие ставит фильтр, повторное снимает. */
const cardStyle = (active: boolean) => ({
  cursor: "pointer" as const,
  borderColor: active ? "#c97b2d" : undefined,
  background: active ? "#fff7e6" : undefined,
});

/** Одна корзина участка в сводке: сколько корзин с нехваткой и сколько метров. */
function BasketStat({
  area,
  active,
  onClick,
}: {
  area: string;
  active: boolean;
  onClick: () => void;
}) {
  const q = useAreaBaskets(area);
  const baskets = q.data?.baskets ?? [];
  const short = baskets.filter((b) => b.to_issue_m > 0);
  const m = short.reduce((s, b) => s + b.to_issue_m, 0);
  return (
    <Card size="small" hoverable style={cardStyle(active)} onClick={onClick}>
      <Statistic
        title={`Корзины: ${q.data?.area_name ?? area}`}
        value={short.length}
        suffix="с нехваткой"
        styles={{ content: { fontSize: 20, color: short.length ? "#cf1322" : undefined } }}
      />
      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
        ещё выдать {r1(m)} м · всего корзин {baskets.length}
      </Typography.Text>
    </Card>
  );
}

function FabrikaBlock({ rows }: { rows: SiteStock[] }) {
  const [onlyTransfer, setOnlyTransfer] = useState(true);
  const shown = rows.filter((r) => !onlyTransfer || r.to_transfer_m2 > 0);
  const shortCount = rows.filter((r) => r.to_transfer_m2 > 0).length;
  return (
    <Card
      size="small"
      title={`Фабрика: собрать и переместить${shortCount ? ` · не хватает ${shortCount} поз.` : " · хватает"}`}
      extra={
        <Segmented
          value={onlyTransfer ? "transfer" : "all"}
          onChange={(v) => setOnlyTransfer(v === "transfer")}
          options={[
            { value: "transfer", label: "Только чего не хватает" },
            { value: "all", label: "Все позиции" },
          ]}
        />
      }
    >
      <ResponsiveTable<SiteStock>
        tableKey="film-issue-simple-fabrika"
        exportTitle="Фабрика: плёнка к перемещению"
        size="small"
        rowKey="spec_key"
        dataSource={shown}
        pagination={false}
        scroll={{ x: "max-content" }}
        locale={{ emptyText: "На складе Фабрики всё есть — перемещать нечего" }}
        columns={[
          { title: "Плёнка", dataIndex: "film" },
          { title: "Нужно, м²", dataIndex: "need_m2", align: "right", render: (v: number) => r1(v) },
          { title: "На складе Фабрики, м²", dataIndex: "free_stock_m2", align: "right", render: (v: number) => r1(v) },
          {
            title: "Переместить с Северного, м²",
            dataIndex: "to_transfer_m2",
            align: "right",
            render: (v: number) => (v > 0 ? <b>{r1(v)}</b> : <span style={{ color: "#389e0d", fontSize: 12 }}>✓ хватает</span>),
          },
          {
            title: "",
            key: "action",
            render: () => (
              <Link to="/film-operations?tab=issue&area=fabrika&manual=1">
                <Button size="small" type="primary" style={{ background: "#389e0d" }}>
                  Выдать пачку на Фабрику →
                </Button>
              </Link>
            ),
          },
        ]}
      />
    </Card>
  );
}

/** Простой рабочий экран начальника склада плёнки (09.12.2026): сводка,
 * очередь выдачи, корзины участков, что лежит на участках и Фабрика —
 * на одной странице, без вкладок. Полный вид со всеми вкладками остаётся
 * доступен переключателем сверху. */
export default function FilmIssueBoardSimple() {
  const { user } = useAuth();
  const canIssue = hasPerm(user, "units.issue");
  const canReturn = hasPerm(user, "units.return");
  const touch = useTouch();
  const btnStyle = touch ? { minHeight: 44, minWidth: 44 } : undefined;

  const q = useQuery({ queryKey: ["film-issue-board"], queryFn: getFilmIssueBoard, refetchInterval: 120000 });
  const [area, setArea] = useState<string | null>(null);
  const [only, setOnly] = useState<"need" | "all">("need");
  const [text, setText] = useState("");
  const [rollsFilter, setRollsFilter] = useState<"all" | "old" | "free">("all");
  const [bucket, setBucket] = useState<Bucket | "all">("all");
  const [issueTarget, setIssueTarget] = useState<Row | null>(null);
  const [manualIssueOpen, setManualIssueOpen] = useState(false);
  const [returnTarget, setReturnTarget] = useState<ProductionTaskLineIssuedUnit | null>(null);

  /** Переход к разделу без прокрутки двух экранов (09.12.2026). */
  const jumpTo = (id: string) => {
    document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  const rows: Row[] = useMemo(
    () => (q.data?.areas ?? []).flatMap((a) => a.lines.map((l) => ({ ...l, area: a.area, area_name: a.area_name, site: a.site }))),
    [q.data],
  );
  const rolls = q.data?.rolls_on_areas ?? [];
  const today = dayjs().format("YYYY-MM-DD");
  const week = dayjs().add(7, "day").format("YYYY-MM-DD");
  const needle = text.trim().toLowerCase();

  const inArea = (r: { area: string }) => !area || r.area === area;

  // Сводка считается по всем строкам выбранного участка, поиск её не сужает.
  const needRows = rows.filter(inArea).filter((r) => r.to_issue_m > 0 && r.status !== "site_stock");
  const needTasks = new Set(needRows.map((r) => r.task_id)).size;
  const needM = needRows.reduce((s, r) => s + r.to_issue_m, 0);
  const overdue = needRows.filter((r) => r.need_by && r.need_by < today).length;
  const areaRolls = rolls.filter(inArea);
  const oldRolls = areaRolls.filter((r) => r.leftover && !!r.task_name).length;
  const freeRolls = areaRolls.filter((r) => !r.task_name).length;
  const onAreaM2 = areaRolls.reduce((s, r) => s + r.remaining_m2, 0);

  const shown = rows
    .filter(inArea)
    .filter((r) => only === "all" || (r.to_issue_m > 0 && r.status !== "site_stock"))
    .filter((r) => !needle || `${r.task_name} ${r.order_name ?? ""} ${r.part_name ?? ""} ${r.film}`.toLowerCase().includes(needle));

  const groups = BUCKETS.map((b) => ({
    ...b,
    rows: shown.filter((r) => bucketOf(r, today, week) === b.key).sort(byReceipt),
  })).filter((g) => g.rows.length > 0 && (bucket === "all" || g.key === bucket));

  const rollsShown = areaRolls.filter((r) =>
    rollsFilter === "all" ? true : rollsFilter === "old" ? r.leftover && !!r.task_name : !r.task_name,
  );

  const basketAreas = q.data?.basket_areas ?? [];
  const fabrika = q.data?.fabrika ?? [];

  if (q.isLoading) return <Spin style={{ margin: 32 }} />;
  if (q.isError) return <Alert type="error" showIcon message="Не удалось загрузить доску выдачи" />;

  const queueColumns = [
    {
      title: "Задание",
      key: "task",
      render: (_: unknown, r: Row) => (
        <div>
          <Link to={`/production-tasks?task=${r.task_id}`}>{r.task_name}</Link>
          <div>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {r.area_name}
              {r.order_name && r.order_name !== r.task_name ? ` · ${r.order_name}` : ""}
            </Typography.Text>
          </div>
          {r.part_name ? (
            <div>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                {r.part_name}
              </Typography.Text>
            </div>
          ) : null}
        </div>
      ),
    },
    {
      title: "Плёнка",
      key: "film",
      render: (_: unknown, r: Row) => (
        <div>
          <div>{r.film}</div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            штрипс {r1(r.strip_width_mm)} мм
          </Typography.Text>
        </div>
      ),
    },
    {
      title: "Нужно / выдано / ещё выдать",
      key: "meters",
      align: "right" as const,
      render: (_: unknown, r: Row) => (
        <div>
          <div>
            {r1(r.need_m)} / {r1(r.issued_m)} /{" "}
            <b style={{ color: r.to_issue_m > 0 ? "#cf1322" : undefined }}>{r1(r.to_issue_m)} м</b>
          </div>
          {r.covered_by_area_m > 0 ? (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              покрыто остатком участка {r1(r.covered_by_area_m)} м
            </Typography.Text>
          ) : null}
          {r.reserved_m > 0 ? (
            <div>
              <Tag color="blue">закреплено на складе {r1(r.reserved_m)} м</Tag>
            </div>
          ) : null}
        </div>
      ),
    },
    {
      title: "Срок",
      key: "due",
      render: (_: unknown, r: Row) => (
        <div>
          <Typography.Text type={r.need_by && r.need_by < today && r.to_issue_m > 0 ? "danger" : undefined}>
            {fmtD(r.need_by)}
          </Typography.Text>
          <div>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              поступило {r.task_created_at ? dayjs(r.task_created_at).format("DD.MM") : "—"}
            </Typography.Text>
          </div>
        </div>
      ),
    },
    {
      title: "",
      key: "action",
      align: "right" as const,
      render: (_: unknown, r: Row) =>
        r.status === "site_stock" ? (
          <Tag color="purple">со склада Фабрики</Tag>
        ) : r.to_issue_m > 0 ? (
          canIssue ? (
            <Button
              size="small"
              type="primary"
              icon={<ThunderboltOutlined />}
              style={btnStyle}
              onClick={() => setIssueTarget(r)}
            >
              Выдать
            </Button>
          ) : (
            <Tag>нет прав на выдачу</Tag>
          )
        ) : (
          <Tag color="green">✓ обеспечено</Tag>
        ),
    },
  ];

  return (
    <>
    <div
      id="sec-nav"
      style={{
        position: "sticky",
        top: 8,
        zIndex: 20,
        background: "#fff",
        border: "1px solid #f0f0f0",
        borderRadius: 8,
        padding: "6px 8px",
        marginBottom: 12,
      }}
    >
      <Space wrap size={[8, 8]}>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          Перейти:
        </Typography.Text>
        <Button size="small" style={btnStyle} onClick={() => jumpTo("sec-issue")}>
          Выдать
        </Button>
        {fabrika.length > 0 && (
          <Button size="small" style={btnStyle} onClick={() => jumpTo("sec-fabrika")}>
            Фабрика
          </Button>
        )}
        {basketAreas.length > 0 && (
          <Button size="small" style={btnStyle} onClick={() => jumpTo("sec-baskets")}>
            Корзины
          </Button>
        )}
        <Button size="small" style={btnStyle} onClick={() => jumpTo("sec-rolls")}>
          На участках
        </Button>
        <Button size="small" style={btnStyle} onClick={() => jumpTo("sec-top")}>
          ↑ В начало
        </Button>
      </Space>
    </div>
    <Space orientation="vertical" size="middle" style={{ width: "100%" }}>
      <div id="sec-top">
      <Row gutter={[12, 12]}>
        <Col xs={12} lg={6}>
          <Card
            size="small"
            hoverable
            style={cardStyle(only === "need" && bucket === "all")}
            onClick={() => {
              setOnly("need");
              setBucket("all");
            }}
          >
            <Statistic
              title="К выдаче"
              value={needRows.length}
              suffix="строк"
              styles={{ content: { fontSize: 20, color: needRows.length ? "#d46b08" : undefined } }}
            />
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {needTasks} заданий · ещё выдать {r1(needM)} м
            </Typography.Text>
          </Card>
        </Col>
        <Col xs={12} lg={6}>
          <Card
            size="small"
            hoverable
            style={cardStyle(bucket === "overdue")}
            onClick={() => {
              if (bucket === "overdue") {
                setBucket("all");
              } else {
                setOnly("need");
                setBucket("overdue");
              }
            }}
          >
            <Statistic
              title="Просрочено по плану"
              value={overdue}
              suffix="строк"
              styles={{ content: { fontSize: 20, color: overdue ? "#cf1322" : undefined } }}
            />
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              срок по плану производства уже прошёл, плёнка не выдана
            </Typography.Text>
          </Card>
        </Col>
        <Col xs={12} lg={6}>
          <Card
            size="small"
            hoverable
            style={cardStyle(rollsFilter === "old")}
            onClick={() => setRollsFilter(rollsFilter === "old" ? "all" : "old")}
          >
            <Statistic
              title="На участках"
              value={areaRolls.length}
              suffix="ед."
              styles={{ content: { fontSize: 20 } }}
            />
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {r1(onAreaM2)} м² · прошлых заданий {oldRolls} · без задания {freeRolls}
            </Typography.Text>
          </Card>
        </Col>
        {basketAreas.map((code) => (
          <Col xs={12} lg={6} key={code}>
            <BasketStat area={code} active={area === code} onClick={() => setArea(area === code ? null : code)} />
          </Col>
        ))}
      </Row>
      </div>
      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
        Нажмите на карточку, чтобы отфильтровать список: «К выдаче» — все строки к выдаче, «Просрочено по плану» — только
        просроченные, «На участках» — остатки прошлых заданий, «Корзины» — участок корзины. Повторное нажатие снимает фильтр.
      </Typography.Text>


      <div id="sec-issue">
      <Card
        title="Выдать"
        extra={
          <Space wrap size={8}>
            <Link to="/film-operations?tab=issue">
              <Button size="small">✂️ Нарезка и подбор донора →</Button>
            </Link>
            {canIssue && (
              <Button size="small" icon={<PlusOutlined />} onClick={() => setManualIssueOpen(true)}>
                Свободная выдача
              </Button>
            )}
          </Space>
        }
      >
        <Space orientation="vertical" size="middle" style={{ width: "100%" }}>
          <Space wrap size={[12, 12]}>
            <Segmented
              value={only}
              onChange={(v) => setOnly(v as "need" | "all")}
              options={[
                { value: "need", label: "Только к выдаче" },
                { value: "all", label: "Все строки" },
              ]}
            />
            <Select
              allowClear
              placeholder="Участок"
              style={{ width: 240 }}
              value={area ?? undefined}
              onChange={(v) => setArea(v ?? null)}
              options={(q.data?.areas ?? []).map((a) => ({ value: a.area, label: a.area_name }))}
            />
            <Input.Search
              allowClear
              placeholder="Задание, заказ, деталь, плёнка"
              style={{ width: 280 }}
              value={text}
              onChange={(e) => setText(e.target.value)}
            />
            {(area || bucket !== "all" || only !== "need" || text) && (
              <Button
                size="small"
                onClick={() => {
                  setArea(null);
                  setBucket("all");
                  setOnly("need");
                  setText("");
                }}
              >
                Сбросить фильтры
              </Button>
            )}
          </Space>
          <Typography.Text type="secondary">
            Очередь: сначала срок по плану производства, внутри срока — по поступлению задания (старые первыми). Срок берётся из
            плана производства, своего плана выдачи в системе нет.
          </Typography.Text>
          {groups.length === 0 ? (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="Нечего выдавать по выбранным условиям" />
          ) : (
            groups.map((g) => (
              <div key={g.key}>
                <Typography.Title level={5} style={{ marginTop: 0 }}>
                  {g.title} · {g.rows.length} строк · ещё выдать {r1(g.rows.reduce((s, r) => s + r.to_issue_m, 0))} м
                </Typography.Title>
                <ResponsiveTable<Row>
                  tableKey={`film-issue-simple-${g.key}`}
                  cardBreakpoint="xl"
                  cardCollapsedColumns={["Плёнка", "Срок"]}
                  exportTitle="Задания на выдачу плёнки"
                  size="small"
                  rowKey="line_id"
                  dataSource={g.rows}
                  pagination={{ pageSize: 20, showSizeChanger: true }}
                  scroll={{ x: "max-content" }}
                  columns={queueColumns}
                />
              </div>
            ))
          )}
        </Space>
      </Card>
      </div>

      <div id="sec-fabrika">
        {fabrika.length > 0 && <FabrikaBlock rows={fabrika} />}
      </div>

      {basketAreas.length > 0 && (
        <div id="sec-baskets">
          <Card title="Корзины участков">
            <AreaBasketsPanel areaCodes={basketAreas} defaultArea={area} />
          </Card>
        </div>
      )}

      <div id="sec-rolls">
      <Card
        title={`На участках · ${rollsShown.length}`}
        extra={
          <Segmented
            value={rollsFilter}
            onChange={(v) => setRollsFilter(v as "all" | "old" | "free")}
            options={[
              { value: "all", label: "Все" },
              { value: "old", label: "Остатки прошлых заданий" },
              { value: "free", label: "Без задания" },
            ]}
          />
        }
      >
        <Space orientation="vertical" size="small" style={{ width: "100%" }}>
          <Typography.Text type="secondary">
            Плёнка, которая числится на участках. «Остаток прошлого задания» — задание уже закрыто, а плёнку не сдали: её
            стоит вернуть на склад или списать по факту. «Без задания» — выдано по запросу участка (прессы, ламинация).
          </Typography.Text>
          <ResponsiveTable<AreaRoll>
            tableKey="film-issue-simple-rolls"
            cardBreakpoint="xl"
            cardCollapsedColumns={["Ширина, мм", "м²", "Выдан"]}
            exportTitle="Плёнка на участках"
            size="small"
            rowKey="unit_id"
            dataSource={rollsShown}
            pagination={{ pageSize: 20, showSizeChanger: true }}
            scroll={{ x: "max-content" }}
            locale={{ emptyText: "На участках плёнки нет" }}
            columns={[
              { title: "Участок", dataIndex: "area_name" },
              {
                title: "№",
                dataIndex: "unit_id",
                render: (v: number, r: AreaRoll) => (
                  <Space size={4}>
                    <Typography.Text type="secondary">{r.is_strip ? "штрипс" : "рулон"}</Typography.Text>
                    <UnitLink id={v} />
                  </Space>
                ),
              },
              { title: "Плёнка", dataIndex: "film" },
              { title: "Ширина, мм", dataIndex: "width_mm", align: "right" },
              { title: "Остаток, м", dataIndex: "remaining_m", align: "right", render: (v: number) => r1(v) },
              { title: "м²", dataIndex: "remaining_m2", align: "right", render: (v: number) => r1(v) },
              { title: "Выдан", dataIndex: "issued_at", render: (v: string | null) => (v ? dayjs(v).format("DD.MM.YYYY") : "—") },
              {
                title: "Пометка",
                key: "mark",
                render: (_: unknown, r: AreaRoll) =>
                  !r.task_name ? (
                    <Tag>без задания</Tag>
                  ) : r.leftover ? (
                    <Tag color="warning">остаток прошлого задания</Tag>
                  ) : (
                    <Tag color="green">в работе</Tag>
                  ),
              },
              {
                title: "",
                key: "action",
                align: "right" as const,
                render: (_: unknown, r: AreaRoll) =>
                  canReturn ? (
                    <Button size="small" style={btnStyle} onClick={() => setReturnTarget(toIssuedUnit(r))}>
                      Вернуть / списать
                    </Button>
                  ) : null,
              },
            ]}
          />
        </Space>
      </Card>
      </div>

      {issueTarget && (
        <IssueRollModal
          open={!!issueTarget}
          onClose={() => setIssueTarget(null)}
          targetLine={{
            lineId: issueTarget.line_id,
            taskId: issueTarget.task_id,
            taskName: issueTarget.task_name,
            area: issueTarget.area,
            areaName: issueTarget.area_name,
            film: issueTarget.film,
            specKey: issueTarget.spec_key,
            stripWidthMm: issueTarget.strip_width_mm ?? 0,
            toIssueM: issueTarget.to_issue_m,
          }}
        />
      )}

      {manualIssueOpen && (
        <IssueRollModal
          open={manualIssueOpen}
          onClose={() => setManualIssueOpen(false)}
          defaultArea={area}
          areas={(q.data?.areas ?? []).map((a) => ({ area: a.area, area_name: a.area_name }))}
        />
      )}

      {returnTarget && (
        <AcceptReturnModal
          unit={returnTarget}
          onClose={() => {
            setReturnTarget(null);
            void q.refetch();
          }}
        />
      )}
    </Space>
    </>
  );
}
