import { useMemo, useState } from "react";
import { InputNumber, Card, Button, Modal, Form, Input, Select, Space, Typography, Checkbox, message } from "antd";
import { UiBadge } from "../../components/UiBadge";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { listAreas, createArea, updateArea, FILM_REPORT_OPTIONS, FILM_STAGE_OPTIONS, FILM_SOURCE_OPTIONS, type Area, type MasterProfile, type GroupByAttribute } from "../../api/areas";
import { listSites, createSite, updateSite, type Site } from "../../api/sites";
import { listWarehouses } from "../../api/storage";
import { listItemTypes } from "../../api/itemTypes";
import { listProductionLines } from "../../api/production";
import ResponsiveTable from "../../components/ResponsiveTable";
import { apiErrorMessage } from "../../utils/apiError";

const MASTER_PROFILE_OPTIONS: { value: MasterProfile; label: string; desc: string }[] = [
  { value: "auto", label: "Автоопределение (по названию)", desc: "Автоматически подбирает профиль по названию участка" },
  { value: "wrapping", label: "Окутка / ламинация (плёнка, рулоны, пусковые)", desc: "Контроль рулонов, метраж плёнки, припуск, пусковые детали" },
  { value: "milling", label: "Фрезеровка / ЧПУ (программы, размеры, фрезы)", desc: "Программы ЧПУ, толщины, чертежи, наряды без рулонов" },
  { value: "edgebanding", label: "Кромкооблицовка (кромка, толщина, стороны)", desc: "Тип кромки, цвет, присадка сторон (2x/4x)" },
  { value: "assembly", label: "Сборка полотен / каркасов (габариты, серии)", desc: "Серии, модели, габариты, комплектующие" },
  { value: "packaging", label: "Упаковка / ОТК (комплектация, ярлыки)", desc: "Проверка комплектности, маркировка, паллетирование" },
  { value: "universal", label: "Универсальный цеховой (без рулонов)", desc: "Чистый список без плёночных контролей" },
];

const GROUP_BY_OPTIONS: { value: GroupByAttribute; label: string }[] = [
  { value: "auto", label: "Автоматически по профилю участка" },
  { value: "film", label: "По декору / цвету плёнки" },
  { value: "program", label: "По программе ЧПУ" },
  { value: "edge", label: "По типу и цвету кромки" },
  { value: "series", label: "По серии / модели изделия" },
  { value: "thickness", label: "По толщине заготовки" },
  { value: "order", label: "По заказам покупателей" },
  { value: "none", label: "Без группировки (сплошной список)" },
];

/** Участки (раздел про адаптацию под планшет — "администрирование
 * участков, какие есть и т.п.") — раньше жёсткий enum, теперь создаваемая
 * администратором сущность, тот же паттерн, что "Роли и права": название
 * редактируется, код (стабильный идентификатор в базе) выводится сервером
 * из названия и не меняется.
 *
 * Площадки (раздел про площадки, 2026-08-28) — у компании физически две
 * площадки (Северный/Фабрика), каждая с ровно одним домашним складом;
 * участок опционально привязан к площадке, чтобы при выдаче плёнки можно
 * было предупредить, если она физически лежит не на "своём" складе (см.
 * Issue.tsx). Площадки администрируются на этой же странице, тем же
 * паттерном CRUD, что и сами участки. */
export default function AreaAdmin() {
  const qc = useQueryClient();
  const [createOpen, setCreateOpen] = useState(false);
  const [createForm] = Form.useForm<{
    name: string;
    site_id?: number;
    requires_daily_plan?: boolean;
    requires_roll_on_report?: boolean;
    master_profile?: MasterProfile;
    group_by_attribute?: GroupByAttribute;
    show_dimensions?: boolean;
    show_cnc_program?: boolean;
    show_edge_specs?: boolean;
    has_pusk_pieces?: boolean;
  }>();
  const [editing, setEditing] = useState<Area | null>(null);
  const [editForm] = Form.useForm<{
    name: string;
    site_id?: number;
    requires_daily_plan?: boolean;
    requires_roll_on_report?: boolean;
    film_cut_on_site?: boolean;
    lead_days?: number;
    capacity_per_shift?: number | null;
    shifts_per_day?: number;
    film_allowance_mm?: number | null;
    big_batch_area?: string;
    big_batch_min_pieces?: number | null;
    close_without_reports?: boolean;
    film_report_mode?: Area["film_report_mode"];
    film_stage_mode?: Area["film_stage_mode"];
    film_stock_source?: Area["film_stock_source"];
    film_issue_from_home?: boolean;
    film_basket_accounting?: boolean;
    film_issue_width_tolerance_mm?: number | null;
    film_return_rule?: "inherit" | "report" | "free";
    film_no_return?: boolean;
    film_issue_point?: boolean;
    group_props?: string[];
    pay_mode?: "piece" | "shift" | null;
    piece_rate?: number | null;
    shift_rate?: number | null;
    shift_headcount?: number | null;
    master_profile?: MasterProfile;
    group_by_attribute?: GroupByAttribute;
    show_dimensions?: boolean;
    show_cnc_program?: boolean;
    show_edge_specs?: boolean;
    has_pusk_pieces?: boolean;
  }>();
  // признаки для объединения строк — свойства типов позиций + «позиция» (08.10)
  const typesQuery = useQuery({ queryKey: ["item-types"], queryFn: () => listItemTypes() });
  const groupPropOptions = useMemo(() => {
    const m = new Map<string, string>([["позиция", "Позиция целиком"]]);
    for (const t of typesQuery.data ?? []) for (const p of t.properties) if (!m.has(p.code)) m.set(p.code, p.name);
    return [...m.entries()].map(([value, label]) => ({ value, label }));
  }, [typesQuery.data]);
  const [showArchived, setShowArchived] = useState(false);

  const [siteCreateOpen, setSiteCreateOpen] = useState(false);
  const [siteCreateForm] = Form.useForm<{ name: string; warehouse_id: number }>();
  const [editingSite, setEditingSite] = useState<Site | null>(null);
  const [siteEditForm] = Form.useForm<{ name: string; warehouse_id: number; is_fg_main?: boolean }>();

  const areasQuery = useQuery({ queryKey: ["areas"], queryFn: listAreas });
  const sitesQuery = useQuery({ queryKey: ["sites"], queryFn: listSites });
  const warehousesQuery = useQuery({ queryKey: ["warehouses"], queryFn: listWarehouses });
  // Мощность по линиям (09.10): если задана у линий — участок считается их суммой.
  const linesQuery = useQuery({ queryKey: ["production-lines"], queryFn: listProductionLines });
  const lineCapacity = useMemo(() => {
    const m = new Map<string, { sum: number; n: number }>();
    for (const l of linesQuery.data ?? []) {
      if (!l.is_active || !l.capacity_per_shift) continue;
      const cur = m.get(l.area) ?? { sum: 0, n: 0 };
      m.set(l.area, { sum: cur.sum + Number(l.capacity_per_shift), n: cur.n + 1 });
    }
    return m;
  }, [linesQuery.data]);

  const siteLabel = (siteId: number | null) => (sitesQuery.data ?? []).find((s) => s.id === siteId)?.name ?? "—";
  const warehouseLabel = (warehouseId: number) => (warehousesQuery.data ?? []).find((w) => w.id === warehouseId)?.name ?? "—";

  const createMutation = useMutation({
    mutationFn: (v: {
      name: string;
      site_id?: number;
      requires_daily_plan?: boolean;
      requires_roll_on_report?: boolean;
      master_profile?: MasterProfile;
      group_by_attribute?: GroupByAttribute;
      show_dimensions?: boolean;
      show_cnc_program?: boolean;
      show_edge_specs?: boolean;
      has_pusk_pieces?: boolean;
    }) =>
      createArea(v.name, v.site_id, v.requires_daily_plan, v.requires_roll_on_report, {
        master_profile: v.master_profile ?? "auto",
        group_by_attribute: v.group_by_attribute ?? "auto",
        show_dimensions: v.show_dimensions ?? true,
        show_cnc_program: v.show_cnc_program ?? false,
        show_edge_specs: v.show_edge_specs ?? false,
        has_pusk_pieces: v.has_pusk_pieces ?? false,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["areas"] });
      setCreateOpen(false);
      createForm.resetFields();
      message.success("Участок создан");
    },
    onError: (e) => message.error(apiErrorMessage(e, "Не удалось создать участок")),
  });

  const archiveMutation = useMutation({
    mutationFn: ({ code, is_active }: { code: string; is_active: boolean }) => updateArea(code, { is_active }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["areas"] });
      message.success("Сохранено");
    },
  });

  const editMutation = useMutation({
    mutationFn: (v: {
      name: string;
      site_id?: number;
      requires_daily_plan?: boolean;
      requires_roll_on_report?: boolean;
      film_cut_on_site?: boolean;
      film_report_mode?: Area["film_report_mode"];
      film_stage_mode?: Area["film_stage_mode"];
      film_stock_source?: Area["film_stock_source"];
      film_issue_from_home?: boolean;
      film_basket_accounting?: boolean;
      film_issue_width_tolerance_mm?: number | null;
      film_return_rule?: "inherit" | "report" | "free";
      lead_days?: number;
      capacity_per_shift?: number | null;
      shifts_per_day?: number;
      film_allowance_mm?: number | null;
      big_batch_area?: string | null;
      big_batch_min_pieces?: number | null;
      close_without_reports?: boolean;
      film_no_return?: boolean;
      film_issue_point?: boolean;
      group_props?: string[];
      pay_mode?: "piece" | "shift" | null;
      piece_rate?: number | null;
      shift_rate?: number | null;
      shift_headcount?: number | null;
      master_profile?: MasterProfile;
      group_by_attribute?: GroupByAttribute;
      show_dimensions?: boolean;
      show_cnc_program?: boolean;
      show_edge_specs?: boolean;
      has_pusk_pieces?: boolean;
    }) =>
      updateArea(editing!.code, {
        // пусто — снять настройку (0 / "" на сервере — «не задано»)
        film_allowance_mm: v.film_allowance_mm ?? 0,
        big_batch_area: v.big_batch_area ?? "",
        big_batch_min_pieces: v.big_batch_min_pieces ?? 0,
        close_without_reports: v.close_without_reports,
        film_no_return: v.film_no_return,
        film_issue_point: v.film_issue_point,
        group_props: v.group_props ?? [],
        // пусто — снять (на сервере "" / 0 — «не задано»)
        pay_mode: v.pay_mode ?? "",
        piece_rate: v.piece_rate ?? 0,
        shift_rate: v.shift_rate ?? 0,
        shift_headcount: v.shift_headcount ?? 0,
        lead_days: v.lead_days,
        // пусто — снять мощность (0 на сервере — «не задана»)
        capacity_per_shift: v.capacity_per_shift ?? 0,
        shifts_per_day: v.shifts_per_day,
        name: v.name,
        site_id: v.site_id ?? null,
        requires_daily_plan: v.requires_daily_plan,
        requires_roll_on_report: v.requires_roll_on_report,
        film_cut_on_site: v.film_cut_on_site,
        film_report_mode: v.film_report_mode ?? null,
        film_stage_mode: v.film_stage_mode,
        film_stock_source: v.film_stock_source,
        film_issue_from_home: v.film_issue_from_home,
        film_basket_accounting: v.film_basket_accounting,
        film_issue_width_tolerance_mm: v.film_issue_width_tolerance_mm ?? null,
        film_return_requires_report: v.film_return_rule === "report" ? true : v.film_return_rule === "free" ? false : null,
        master_profile: v.master_profile,
        group_by_attribute: v.group_by_attribute,
        show_dimensions: v.show_dimensions,
        show_cnc_program: v.show_cnc_program,
        show_edge_specs: v.show_edge_specs,
        has_pusk_pieces: v.has_pusk_pieces,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["areas"] });
      qc.invalidateQueries({ queryKey: ["film-issue-board"] });
      qc.invalidateQueries({ queryKey: ["film-area-baskets"] });
      setEditing(null);
      message.success("Сохранено");
    },
    onError: (e) => message.error(apiErrorMessage(e, "Не удалось сохранить участок")),
  });

  const createSiteMutation = useMutation({
    mutationFn: (v: { name: string; warehouse_id: number }) => createSite(v.name, v.warehouse_id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["sites"] });
      setSiteCreateOpen(false);
      siteCreateForm.resetFields();
      message.success("Площадка создана");
    },
    onError: (e) => message.error(apiErrorMessage(e, "Не удалось создать площадку")),
  });

  const editSiteMutation = useMutation({
    mutationFn: (v: { name: string; warehouse_id: number; is_fg_main?: boolean }) => updateSite(editingSite!.id, v),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["sites"] });
      setEditingSite(null);
      message.success("Сохранено");
    },
    onError: (e) => message.error(apiErrorMessage(e, "Не удалось сохранить площадку")),
  });

  const archiveSiteMutation = useMutation({
    mutationFn: ({ id, is_active }: { id: number; is_active: boolean }) => updateSite(id, { is_active }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["sites"] });
      message.success("Сохранено");
    },
  });

  return (
    <Space orientation="vertical" size="large" style={{ width: "100%" }}>
      <Card
        title="Площадки"
        extra={
          <Button type="primary" onClick={() => setSiteCreateOpen(true)}>
            Добавить площадку
          </Button>
        }
      >
        <Typography.Paragraph type="secondary" style={{ marginBottom: 12 }}>
          Физическая площадка (Северный/Фабрика) — у каждой ровно один домашний склад. Участки ниже привязываются к
          площадке, чтобы на «Выдаче» можно было предупредить, если плёнка физически лежит не на своём складе.
        </Typography.Paragraph>
        <ResponsiveTable<Site>
          tableKey="sites"
          lockedColumns={["Название"]}
          rowKey="id"
          loading={sitesQuery.isLoading}
          dataSource={sitesQuery.data ?? []}
          pagination={false}
          scroll={{ x: "max-content" }}
          columns={[
            { title: "Название", dataIndex: "name" },
            { title: "Домашний склад", render: (_, s) => warehouseLabel(s.warehouse_id) },
            {
              title: "Готовая продукция",
              render: (_, s) => (s.is_fg_main ? <UiBadge color="blue">основной склад</UiBadge> : <Typography.Text type="secondary">перевалка</Typography.Text>),
            },
            {
              title: "Статус",
              dataIndex: "is_active",
              render: (v: boolean) => (v ? <UiBadge color="green">Активна</UiBadge> : <UiBadge>В архиве</UiBadge>),
            },
            {
              title: "",
              render: (_, s) => (
                <Space>
                  <Button
                    size="small"
                    onClick={() => {
                      setEditingSite(s);
                      siteEditForm.setFieldsValue({ name: s.name, warehouse_id: s.warehouse_id, is_fg_main: s.is_fg_main });
                    }}
                  >
                    Изменить
                  </Button>
                  <Button size="small" onClick={() => archiveSiteMutation.mutate({ id: s.id, is_active: !s.is_active })}>
                    {s.is_active ? "В архив" : "Восстановить"}
                  </Button>
                </Space>
              ),
            },
          ]}
        />
      </Card>

      <Card
        title="Участки"
        extra={
          <Space>
            <Checkbox checked={showArchived} onChange={(e) => setShowArchived(e.target.checked)}>
              Показывать архивные
            </Checkbox>
            <Button type="primary" onClick={() => setCreateOpen(true)}>
              Добавить участок
            </Button>
          </Space>
        }
      >
        <ResponsiveTable<Area>
          tableKey="areas"
          lockedColumns={["Название"]}
          rowKey="code"
          loading={areasQuery.isLoading}
          dataSource={(areasQuery.data ?? []).filter((a) => showArchived || a.is_active)}
          pagination={false}
          scroll={{ x: "max-content" }}
          columns={[
            { title: "Название", dataIndex: "name" },
            { title: "Код", dataIndex: "code", render: (v: string) => <Typography.Text type="secondary">{v}</Typography.Text> },
            { title: "Площадка", render: (_, a) => siteLabel(a.site_id) },
            {
              title: "Планирование",
              dataIndex: "requires_daily_plan",
              render: (v: boolean) => (v ? <UiBadge color="blue">По дням</UiBadge> : <UiBadge>Просто на участок</UiBadge>),
            },
            {
              title: "Срок операции",
              render: (_, a) => `${a.lead_days} раб. дн.`,
            },
            {
              title: "Мощность",
              render: (_, a) =>
                lineCapacity.get(a.code) ? (
                  `${lineCapacity.get(a.code)!.sum} шт × ${a.shifts_per_day} см. (линий: ${lineCapacity.get(a.code)!.n})`
                ) : a.capacity_per_shift ? (
                  `${a.capacity_per_shift} шт × ${a.shifts_per_day} см.`
                ) : (
                  <Typography.Text type="secondary">не задана</Typography.Text>
                ),
            },
            {
              title: "Рулон в отчёте",
              dataIndex: "requires_roll_on_report",
              render: (v: boolean, a: Area) => (
                <Space size={4} wrap>
                  {v ? <UiBadge color="orange">Обязателен</UiBadge> : <Typography.Text type="secondary">—</Typography.Text>}
                  {a.film_cut_on_site && <UiBadge color="blue">режут на участке</UiBadge>}
                  {!!a.film_allowance_mm && <UiBadge>припуск +{a.film_allowance_mm} мм</UiBadge>}
                  {a.close_without_reports && <UiBadge color="default">без отчётов — закрытие целиком</UiBadge>}
                  {a.film_no_return && <UiBadge color="default">остатки плёнки не возвращают</UiBadge>}
                  {a.film_issue_point && <UiBadge color="gold">режут и выдают плёнку</UiBadge>}
                  {(a.group_props ?? []).length > 0 && <UiBadge color="purple">объединяет по: {(a.group_props ?? []).join(", ")}</UiBadge>}
                  {a.pay_mode === "piece" && <UiBadge color="green">сдельно{a.piece_rate ? ` ${a.piece_rate} ₽/шт` : ""}</UiBadge>}
                  {a.pay_mode === "shift" && (
                    <UiBadge color="green">
                      за смену{a.shift_rate ? ` ${a.shift_rate} ₽ × ${a.shift_headcount ?? "?"} чел.` : ""}
                    </UiBadge>
                  )}
                  {a.big_batch_area && (
                    <UiBadge color="purple">
                      от {a.big_batch_min_pieces} шт →{" "}
                      {(areasQuery.data ?? []).find((x) => x.code === a.big_batch_area)?.name ?? a.big_batch_area}
                    </UiBadge>
                  )}
                </Space>
              ),
            },
            {
              title: "Экран мастера",
              render: (_, a: Area) => {
                const profileColors: Record<string, string> = {
                  auto: "default",
                  wrapping: "blue",
                  milling: "cyan",
                  edgebanding: "orange",
                  assembly: "green",
                  packaging: "purple",
                  universal: "geekblue",
                };
                const profileLabels: Record<string, string> = {
                  auto: "Авто",
                  wrapping: "Окутка/плёнка",
                  milling: "Фрезеровка/ЧПУ",
                  edgebanding: "Кромка",
                  assembly: "Сборка полотен",
                  packaging: "Упаковка/ОТК",
                  universal: "Универсальный",
                };
                const prof = a.master_profile || "auto";
                return (
                  <Space size={4} wrap>
                    <UiBadge color={profileColors[prof] || "default"}>
                      {profileLabels[prof] || prof}
                    </UiBadge>
                    {a.show_cnc_program && <UiBadge color="cyan">ЧПУ</UiBadge>}
                    {a.show_edge_specs && <UiBadge color="orange">Кромка</UiBadge>}
                    {a.has_pusk_pieces && <UiBadge color="magenta">Пусковые</UiBadge>}
                    {a.show_dimensions && <UiBadge color="default">Размеры</UiBadge>}
                  </Space>
                );
              },
            },
            {
              title: "Статус",
              dataIndex: "is_active",
              render: (v: boolean) => (v ? <UiBadge color="green">Активен</UiBadge> : <UiBadge>В архиве</UiBadge>),
            },
            {
              title: "",
              render: (_, a) => (
                <Space>
                  <Button
                    size="small"
                    onClick={() => {
                      setEditing(a);
                      editForm.setFieldsValue({
                        name: a.name,
                        site_id: a.site_id ?? undefined,
                        requires_daily_plan: a.requires_daily_plan,
                        requires_roll_on_report: a.requires_roll_on_report,
                        film_cut_on_site: a.film_cut_on_site,
                        film_report_mode: a.film_report_mode,
                        film_stage_mode: a.film_stage_mode,
                        film_stock_source: a.film_stock_source,
                        film_issue_from_home: a.film_issue_from_home,
                        film_basket_accounting: a.film_basket_accounting,
                        film_issue_width_tolerance_mm: a.film_issue_width_tolerance_mm,
                        film_return_rule: a.film_return_requires_report == null
                          ? "inherit"
                          : a.film_return_requires_report ? "report" : "free",
                        lead_days: a.lead_days,
                        capacity_per_shift: a.capacity_per_shift,
                        shifts_per_day: a.shifts_per_day,
                        film_allowance_mm: a.film_allowance_mm,
                        big_batch_area: a.big_batch_area ?? undefined,
                        big_batch_min_pieces: a.big_batch_min_pieces,
                        close_without_reports: a.close_without_reports,
                        film_no_return: a.film_no_return,
                        film_issue_point: a.film_issue_point,
                        group_props: a.group_props ?? [],
                        pay_mode: a.pay_mode,
                        piece_rate: a.piece_rate,
                        shift_rate: a.shift_rate,
                        shift_headcount: a.shift_headcount,
                        master_profile: a.master_profile ?? "auto",
                        group_by_attribute: a.group_by_attribute ?? "auto",
                        show_dimensions: a.show_dimensions ?? true,
                        show_cnc_program: a.show_cnc_program ?? false,
                        show_edge_specs: a.show_edge_specs ?? false,
                        has_pusk_pieces: a.has_pusk_pieces ?? false,
                      });
                    }}
                  >
                    Изменить
                  </Button>
                  <Button size="small" onClick={() => archiveMutation.mutate({ code: a.code, is_active: !a.is_active })}>
                    {a.is_active ? "В архив" : "Восстановить"}
                  </Button>
                </Space>
              ),
            },
          ]}
        />
      </Card>

      <Modal title="Новый участок" open={createOpen} onCancel={() => setCreateOpen(false)} footer={null} destroyOnHidden width={580}>
        <Form
          form={createForm}
          layout="vertical"
          initialValues={{
            requires_daily_plan: true,
            master_profile: "auto",
            group_by_attribute: "auto",
            show_dimensions: true,
            show_cnc_program: false,
            show_edge_specs: false,
            has_pusk_pieces: false,
          }}
          onFinish={(v) => createMutation.mutate(v)}
        >
          <Form.Item name="name" label="Название" rules={[{ required: true }]}>
            <Input autoFocus placeholder="Раскрой ПВХ" />
          </Form.Item>
          <Form.Item name="site_id" label="Площадка (опционально)">
            <Select
              allowClear
              loading={sitesQuery.isLoading}
              options={(sitesQuery.data ?? []).map((s) => ({ value: s.id, label: s.name }))}
            />
          </Form.Item>
          <Form.Item name="requires_daily_plan" valuePropName="checked">
            <Checkbox>Разбивка по дням/бригадам (мастер распределяет через «План на день»)</Checkbox>
          </Form.Item>
          <Typography.Paragraph type="secondary" style={{ marginTop: -8, fontSize: 12.5 }}>
            Если выключить — задания участка планируются просто на участок, без «Распределить»/«План на день»,
            и на выдаче не помечаются как «не распределено».
          </Typography.Paragraph>
          <Form.Item name="requires_roll_on_report" valuePropName="checked">
            <Checkbox>Рулон обязателен в отчёте о производстве</Checkbox>
          </Form.Item>
          <Typography.Paragraph type="secondary" style={{ marginTop: -8, fontSize: 12.5 }}>
            Отчёт по строке с плёнкой требует указания рулона, если способ списания не задан отдельно.
          </Typography.Paragraph>

          <Card size="small" title="🖥️ Экран мастера (планшет у станка)" style={{ marginBottom: 16 }}>
            <Form.Item
              name="master_profile"
              label="Профиль экрана участка"
              extra="Определяет состав колонок и внешний вид экрана (рулоны, ЧПУ, кромка, сборка, упаковка)."
            >
              <Select options={MASTER_PROFILE_OPTIONS} />
            </Form.Item>
            <Form.Item
              name="group_by_attribute"
              label="Основная группировка на экране"
              extra="По какому признаку собирать плитки деталей на экране мастера."
            >
              <Select options={GROUP_BY_OPTIONS} />
            </Form.Item>
            <Space direction="vertical" style={{ width: "100%" }}>
              <Form.Item name="show_dimensions" valuePropName="checked" noStyle>
                <Checkbox>Показывать габариты деталей (Д × Ш × Т мм) на плитках и в строках</Checkbox>
              </Form.Item>
              <Form.Item name="show_cnc_program" valuePropName="checked" noStyle>
                <Checkbox>Выделять программы ЧПУ и указания по обработке</Checkbox>
              </Form.Item>
              <Form.Item name="show_edge_specs" valuePropName="checked" noStyle>
                <Checkbox>Выделять параметры кромкооблицовки (тип, цвет, 2x/4x стороны)</Checkbox>
              </Form.Item>
              <Form.Item name="has_pusk_pieces" valuePropName="checked" noStyle>
                <Checkbox>Учитывать пусковые детали на наладку станка</Checkbox>
              </Form.Item>
            </Space>
          </Card>

          <Button type="primary" htmlType="submit" block loading={createMutation.isPending}>
            Создать
          </Button>
        </Form>
      </Modal>

      <Modal title={`Изменить «${editing?.name ?? ""}»`} open={!!editing} onCancel={() => setEditing(null)} footer={null} destroyOnHidden>
        <Form form={editForm} layout="vertical" onFinish={(v) => editMutation.mutate(v)}>
          <Form.Item name="name" label="Название" rules={[{ required: true }]}>
            <Input autoFocus />
          </Form.Item>
          <Form.Item name="site_id" label="Площадка (опционально)">
            <Select
              allowClear
              loading={sitesQuery.isLoading}
              options={(sitesQuery.data ?? []).map((s) => ({ value: s.id, label: s.name }))}
            />
          </Form.Item>
          <Form.Item name="requires_daily_plan" valuePropName="checked">
            <Checkbox>Разбивка по дням/бригадам (мастер распределяет через «План на день»)</Checkbox>
          </Form.Item>
          <Typography.Paragraph type="secondary" style={{ marginTop: -8, fontSize: 12.5 }}>
            Если выключить — задания участка планируются просто на участок, без «Распределить»/«План на день»,
            и на выдаче не помечаются как «не распределено».
          </Typography.Paragraph>
          <Form.Item name="requires_roll_on_report" valuePropName="checked">
            <Checkbox>Рулон обязателен в отчёте о производстве</Checkbox>
          </Form.Item>
          <Typography.Paragraph type="secondary" style={{ marginTop: -8, fontSize: 12.5 }}>
            Отчёт по строке с плёнкой требует указания рулона, если способ списания не задан отдельно.
          </Typography.Paragraph>
          <Form.Item name="film_cut_on_site" valuePropName="checked">
            <Checkbox>Плёнку режут на участке (выдаётся рулон целиком)</Checkbox>
          </Form.Item>
          <Typography.Paragraph type="secondary" style={{ marginTop: -8, fontSize: 12.5 }}>
            Как на мембранно-вакуумных прессах: склад не режет штрипсы, а выдаёт рулон любой ширины; отчёт списывает
            метры по норме (длина детали на штуку), фактический расход уточняется при возврате остатка.
          </Typography.Paragraph>
          <Form.Item name="pay_mode" label="Оплата работ (для себестоимости)">
            <Select
              allowClear
              placeholder="не задана — работа в себестоимость не входит"
              options={[
                { value: "piece", label: "Сдельно — за годную штуку" },
                { value: "shift", label: "За смену" },
              ]}
            />
          </Form.Item>
          <Form.Item noStyle shouldUpdate={(a, b) => a.pay_mode !== b.pay_mode}>
            {({ getFieldValue }) =>
              getFieldValue("pay_mode") === "piece" ? (
                <Form.Item
                  name="piece_rate"
                  label="Расценка по умолчанию, ₽ за штуку"
                  extra="Своя расценка операции (формулой в «Типах и правилах» или в маршруте позиции) — важнее этой."
                >
                  <InputNumber min={0} step={0.5} style={{ width: 160 }} />
                </Form.Item>
              ) : getFieldValue("pay_mode") === "shift" ? (
                <Space size={12} wrap>
                  <Form.Item name="shift_rate" label="Ставка смены на человека, ₽">
                    <InputNumber min={0} step={100} style={{ width: 160 }} />
                  </Form.Item>
                  <Form.Item name="shift_headcount" label="Людей в смене" extra="Считается за каждый день с выпуском × смен в день">
                    <InputNumber min={0} step={1} style={{ width: 120 }} />
                  </Form.Item>
                </Space>
              ) : null
            }
          </Form.Item>
          <Form.Item name="film_report_mode" label="Списание плёнки по обычным строкам" extra="Для новых заданий">
            <Select allowClear placeholder="По действующей настройке обязательного рулона" options={FILM_REPORT_OPTIONS} />
          </Form.Item>
          <Form.Item name="film_stage_mode" label="Списание плёнки по техоперациям">
            <Select options={FILM_STAGE_OPTIONS} />
          </Form.Item>
          <Form.Item name="film_stock_source" label="Источники остатка для FIFO">
            <Select options={FILM_SOURCE_OPTIONS} />
          </Form.Item>
          <Form.Item name="film_issue_from_home" valuePropName="checked"
            extra="Для расчёта обеспечения нужен домашний склад площадки. Способ списания в отчёте задаётся отдельно.">
            <Checkbox>Обеспечивать потребность со склада площадки</Checkbox>
          </Form.Item>
          <Form.Item name="film_basket_accounting" valuePropName="checked"
            extra="Фактическую выдачу можно привязать к строке. При расчёте потребности плёнка покрывает подходящие задания участка.">
            <Checkbox>Считать потребность в плёнке по корзинам участка</Checkbox>
          </Form.Item>
          <Form.Item name="film_issue_width_tolerance_mm" label="Допуск ширины при выдаче, мм"
            extra="Общий допуск 10 мм применяется, если поле пустое. Настроенные аналоги ширин также допускаются.">
            <InputNumber min={0} precision={2} max={99999999.99} />
          </Form.Item>
          <Form.Item name="film_return_rule" label="Возврат плёнки, выданной на строку задания"
            extra="При обязательном отчёте учитывается только текущая выдача.">
            <Select options={[
              { value: "inherit", label: "По настройке обязательного рулона" },
              { value: "report", label: "После отчёта по этой выдаче" },
              { value: "free", label: "Разрешён без отчёта" },
            ]} />
          </Form.Item>
          <Form.Item name="close_without_reports" valuePropName="checked">
            <Checkbox>По строкам не отчитываются — задание закрывают целиком</Checkbox>
          </Form.Item>
          <Typography.Paragraph type="secondary" style={{ marginTop: -8, fontSize: 12.5 }}>
            Как на Фабрике: мастер не вносит отчёты, плёнка списывается метражом; когда сделано — «Закрыть: всё
            сделано», строки засчитываются, задание уходит в архив.
          </Typography.Paragraph>
          <Form.Item
            name="group_props"
            label="Объединять строки заданий по"
            extra="Строки заказов с одинаковыми признаками — одна группа: в отчёте мастера, на печатном листе и в мониторе. Отчёт по группе раскладывается по строкам (сначала старшие задания). Пусто — каждая строка отдельно."
          >
            <Select mode="multiple" allowClear options={groupPropOptions} placeholder="не объединять" optionFilterProp="label" />
          </Form.Item>
          <Form.Item name="film_no_return" valuePropName="checked">
            <Checkbox>Остатки плёнки на склад не возвращаются</Checkbox>
          </Form.Item>
          <Typography.Paragraph type="secondary" style={{ marginTop: -8, fontSize: 12.5 }}>
            Рулоны и штрипсы расходуют до конца. В «Выдаче» вместо «Принять ПЛ-…» — «ПЛ-… израсходован»: рулон
            списывается до нуля как расход, не брак; возврата от участка не ждём.
          </Typography.Paragraph>
          <Form.Item name="film_issue_point" valuePropName="checked">
            <Checkbox>Здесь режут и выдают плёнку</Checkbox>
          </Form.Item>
          <Typography.Paragraph type="secondary" style={{ marginTop: -8, fontSize: 12.5 }}>
            Линии этого участка — станки резки: при резке можно указать станок, на доске выдачи — сколько нарезано и выдано
            по дням и станкам.
          </Typography.Paragraph>
          <Form.Item
            name="film_allowance_mm"
            label="Припуск плёнки к ширине детали, мм"
            extra="Штрипс под деталь без своей ширины штрипса = ширина детали + припуск (широкоформатная окутка на Фабрике — 7 мм). Пусто — в ширину детали."
          >
            <InputNumber min={0} max={200} style={{ width: 160 }} placeholder="без припуска" />
          </Form.Item>
          <Space size={12} wrap align="start">
            <Form.Item name="big_batch_area" label="Крупные партии — предлагать на участок">
              <Select
                allowClear
                style={{ width: 280 }}
                placeholder="не предлагать"
                options={(areasQuery.data ?? [])
                  .filter((x) => x.is_active && x.code !== editing?.code)
                  .map((x) => ({ value: x.code, label: x.name }))}
              />
            </Form.Item>
            <Form.Item name="big_batch_min_pieces" label="от, шт">
              <InputNumber min={0} style={{ width: 120 }} />
            </Form.Item>
          </Space>
          <Typography.Paragraph type="secondary" style={{ marginTop: -8, fontSize: 12.5 }}>
            Для операций с плёнкой: при запуске партия от этого количества предлагается на другой участок (ламинация
            панелей от 200 шт — окутка на Фабрике), выбор можно поменять.
          </Typography.Paragraph>
          <Form.Item
            name="lead_days"
            label="Срок операции, рабочих дней"
            extra="Планирование: на столько рабочих дней раньше ставится предыдущая операция заказа при расчёте сроков назад от отгрузки."
          >
            <InputNumber min={0} max={30} style={{ width: 160 }} />
          </Form.Item>
          <Space size={12} wrap>
            <Form.Item name="capacity_per_shift" label="Мощность, шт в смену">
              <InputNumber min={0} style={{ width: 160 }} placeholder="не задана" />
            </Form.Item>
            <Form.Item name="shifts_per_day" label="Смен в день">
              <InputNumber min={1} max={4} style={{ width: 120 }} />
            </Form.Item>
          </Space>
          <Typography.Paragraph type="secondary" style={{ marginTop: -8, fontSize: 12.5 }}>
            Пока для планировщика: загрузка дня против мощности, перегруз подсвечивается. Сроки заказов мощность пока не
            учитывают.
          </Typography.Paragraph>
          <Card size="small" title="🖥️ Экран мастера (планшет у станка)" style={{ marginBottom: 16 }}>
            <Form.Item
              name="master_profile"
              label="Профиль экрана участка"
              extra="Определяет состав колонок и внешний вид экрана (рулоны, ЧПУ, кромка, сборка, упаковка)."
            >
              <Select options={MASTER_PROFILE_OPTIONS} />
            </Form.Item>
            <Form.Item
              name="group_by_attribute"
              label="Основная группировка на экране"
              extra="По какому признаку собирать плитки деталей на экране мастера."
            >
              <Select options={GROUP_BY_OPTIONS} />
            </Form.Item>
            <Space direction="vertical" style={{ width: "100%" }}>
              <Form.Item name="show_dimensions" valuePropName="checked" noStyle>
                <Checkbox>Показывать габариты деталей (Д × Ш × Т мм) на плитках и в строках</Checkbox>
              </Form.Item>
              <Form.Item name="show_cnc_program" valuePropName="checked" noStyle>
                <Checkbox>Выделять программы ЧПУ и указания по обработке</Checkbox>
              </Form.Item>
              <Form.Item name="show_edge_specs" valuePropName="checked" noStyle>
                <Checkbox>Выделять параметры кромкооблицовки (тип, цвет, 2x/4x стороны)</Checkbox>
              </Form.Item>
              <Form.Item name="has_pusk_pieces" valuePropName="checked" noStyle>
                <Checkbox>Учитывать пусковые детали на наладку станка</Checkbox>
              </Form.Item>
            </Space>
          </Card>

          <Button type="primary" htmlType="submit" block loading={editMutation.isPending}>
            Сохранить
          </Button>
        </Form>
      </Modal>

      <Modal title="Новая площадка" open={siteCreateOpen} onCancel={() => setSiteCreateOpen(false)} footer={null} destroyOnHidden>
        <Form form={siteCreateForm} layout="vertical" onFinish={(v) => createSiteMutation.mutate(v)}>
          <Form.Item name="name" label="Название" rules={[{ required: true }]}>
            <Input autoFocus placeholder="Северный" />
          </Form.Item>
          <Form.Item name="warehouse_id" label="Домашний склад" rules={[{ required: true }]}>
            <Select
              loading={warehousesQuery.isLoading}
              options={(warehousesQuery.data ?? []).map((w) => ({ value: w.id, label: w.name }))}
            />
          </Form.Item>
          <Button type="primary" htmlType="submit" block loading={createSiteMutation.isPending}>
            Создать
          </Button>
        </Form>
      </Modal>

      <Modal
        title={`Изменить «${editingSite?.name ?? ""}»`}
        open={!!editingSite}
        onCancel={() => setEditingSite(null)}
        footer={null}
        destroyOnHidden
      >
        <Form form={siteEditForm} layout="vertical" onFinish={(v) => editSiteMutation.mutate(v)}>
          <Form.Item name="name" label="Название" rules={[{ required: true }]}>
            <Input autoFocus />
          </Form.Item>
          <Form.Item name="warehouse_id" label="Домашний склад" rules={[{ required: true }]}>
            <Select
              loading={warehousesQuery.isLoading}
              options={(warehousesQuery.data ?? []).map((w) => ({ value: w.id, label: w.name }))}
            />
          </Form.Item>
          <Form.Item name="is_fg_main" valuePropName="checked" extra="Сюда в итоге везут готовые двери; с других площадок их перемещают («Остатки → Изделия»). Основной склад — один.">
            <Checkbox>Основной склад готовой продукции</Checkbox>
          </Form.Item>
          <Button type="primary" htmlType="submit" block loading={editSiteMutation.isPending}>
            Сохранить
          </Button>
        </Form>
      </Modal>
    </Space>
  );
}
