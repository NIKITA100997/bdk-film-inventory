import { useMemo, useState } from "react";
import dayjs, { type Dayjs } from "dayjs";
import type { FormInstance } from "antd";
import { Checkbox, DatePicker, Modal, Form, Select, InputNumber, Input, Button, Upload, Table, Typography, Space, Tabs, Tag, message, Alert, Popconfirm } from "antd";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  listProductModels,
  createProductionTaskManual,
  parseNaryadFile,
  type NaryadParsedLine,
  parseBlankPlan,
  type BlankPlanBlock,
  type ProductionTask,
  type ProductionTaskLineManualCreate,
  type SkuCandidate,
} from "../../../api/production";
import { previewPfDemand, type PfDemandRow } from "../../../api/pfDemand";
import { listMaterialSkus } from "../../../api/dictionaries";
import { skuLabel, type AreaValue, type MaterialSku } from "../../../api/units";
import { listAreas } from "../../../api/areas";
import PartSelect from "../../../components/PartSelect";
import NaryadResolveCell from "./NaryadResolveCell";
import { addItemAlias } from "../../../api/items";
import { apiErrorMessage } from "../../../utils/apiError";

const REMEMBERED_THICKNESS_KEY = "bdk_film_thickness_prefs";

export function getRememberedThickness(color?: string): number | undefined {
  if (!color) return undefined;
  try {
    const raw = localStorage.getItem(REMEMBERED_THICKNESS_KEY);
    if (!raw) return undefined;
    const map = JSON.parse(raw);
    const key = color.trim().toLowerCase();
    return typeof map[key] === "number" ? map[key] : undefined;
  } catch {
    return undefined;
  }
}

export function saveRememberedThickness(color?: string, thickness?: number) {
  if (!color || !thickness || thickness <= 0) return;
  try {
    const raw = localStorage.getItem(REMEMBERED_THICKNESS_KEY);
    const map = raw ? JSON.parse(raw) : {};
    map[color.trim().toLowerCase()] = thickness;
    localStorage.setItem(REMEMBERED_THICKNESS_KEY, JSON.stringify(map));
  } catch {}
}

type ManualRowFormValues = ProductionTaskLineManualCreate & { sku_id?: number };
// Раздел про импорт плана заготовок — sku_candidates существует только
// пока строка не сохранена в задание (подсказка для правки на
// фронтенде), в схему ProductionTaskLineManualCreate не входит и на
// бэкенд не уходит (см. manualCreateMutation.mutate ниже — обрезается).
type ManualLine = ProductionTaskLineManualCreate & {
  _skuCandidates?: SkuCandidate[];
  // Раздел про закрепление плёнки за деталью — материал пришёл от
  // Part.default_material_sku_id, не от подбора по тексту файла; чисто
  // для подсказки на экране (не отправляется на сервер).
  _materialLocked?: boolean;
  // ПЭТ 2Д/3Д выбран по признаку детали — текст цвета был неоднозначен.
  _petAuto?: boolean;
  // Раздел про проверку остатка при загрузке задания — суммарный остаток
  // (м², любой производитель) по материалу+цвету+толщине на момент
  // загрузки файла; null/undefined — материал не подобрался, 0 — подобрался,
  // но на складе пусто. Чисто для подсказки на экране, не отправляется
  // на сервер и не обновляется при ручной правке строки.
  _stockAreaM2?: number | null;
  // 15.10: строка наряда не распознана — сопоставить с позицией прямо в таблице
  _unrecognized?: boolean;
};

/** Поля одной строки задания — общие для "Добавить вручную" (вкладка) и
 * "Изменить строку" (модалка поверх таблицы, см. editingIndex ниже):
 * раньше правка строки уводила её в форму на другой вкладке, было не
 * видно, куда она делась, и при отмене строка терялась насовсем — теперь
 * оба места используют один и тот же набор полей, отличается только
 * onFinish/подпись кнопки. */
function ManualLineFields({
  form,
  area,
  skuOptions,
  skus,
  onFinish,
  submitLabel,
}: {
  form: FormInstance<ManualRowFormValues>;
  area?: AreaValue;
  skuOptions: { value: number; label: string }[];
  skus: MaterialSku[] | undefined;
  onFinish: (v: ManualRowFormValues) => void;
  submitLabel: string;
}) {
  const material = Form.useWatch("material", form);
  const color = Form.useWatch("color", form);
  const thickness = Form.useWatch("thickness", form);

  const matchingSkus = useMemo(() => {
    if (!material || !color || !skus) return [];
    return skus.filter(
      (s) =>
        s.is_active &&
        s.material.name.toLowerCase() === material.toLowerCase() &&
        s.color.name.toLowerCase() === color.toLowerCase(),
    );
  }, [material, color, skus]);

  const distinctThicknesses = useMemo(() => {
    const set = new Set<number>();
    for (const s of matchingSkus) {
      set.add(s.thickness.value_mm);
    }
    return Array.from(set).sort((a, b) => a - b);
  }, [matchingSkus]);

  const onSelectSku = (skuId: number) => {
    const sku = skus?.find((s) => s.id === skuId);
    if (!sku) return;
    const filmSkus = (skus ?? []).filter(
      (s) =>
        s.is_active &&
        s.material.name.toLowerCase() === sku.material.name.toLowerCase() &&
        s.color.name.toLowerCase() === sku.color.name.toLowerCase(),
    );
    const ths = Array.from(new Set(filmSkus.map((s) => s.thickness.value_mm))).sort((a, b) => a - b);
    let chosenTh: number | undefined;
    if (ths.length === 1) {
      // 1 толщина на плёнке — строгая автоподстановка
      chosenTh = ths[0];
    } else if (ths.length > 1) {
      // Несколько толщин — проверяем память, иначе требуем явного выбора
      const remembered = getRememberedThickness(sku.color.name);
      if (remembered !== undefined && ths.some((t) => Math.abs(t - remembered) < 0.001)) {
        chosenTh = remembered;
      } else {
        chosenTh = undefined;
      }
    } else {
      chosenTh = sku.thickness.value_mm;
    }

    form.setFieldsValue({
      material: sku.material.name,
      color: sku.color.name,
      thickness: chosenTh,
      sku_id: skuId,
    });
  };

  return (
    <Form form={form} layout="vertical" onFinish={onFinish}>
      <Form.Item label="Деталь из справочника (опционально)">
        <PartSelect
          area={area}
          onSelect={(part) => {
            form.setFieldsValue({
              part_name: part.name,
              width_mm: part.width_mm,
              length_m: part.length_m,
              strip_width_mm: part.strip_width_mm ?? undefined,
            });
            if (part.default_material_sku_id) {
              onSelectSku(part.default_material_sku_id);
            }
          }}
        />
      </Form.Item>
      <Form.Item name="part_name" label="Название детали (опционально)">
        <Input placeholder="Стоевая" />
      </Form.Item>
      <Form.Item name="sku_id" label="Материал и цвет (номенклатура)" rules={[{ required: true, message: "Выберите плёнку" }]}>
        <Select
          showSearch
          placeholder="Выберите плёнку из номенклатуры..."
          options={skuOptions}
          optionFilterProp="label"
          onChange={onSelectSku}
        />
      </Form.Item>
      <Form.Item name="material" hidden rules={[{ required: true }]}>
        <Input />
      </Form.Item>
      <Form.Item name="color" hidden rules={[{ required: true }]}>
        <Input />
      </Form.Item>
      <Form.Item
        name="thickness"
        label="Толщина плёнки, мм"
        rules={[{ required: true, message: "Обязательно укажите толщину плёнки" }]}
        extra={
          distinctThicknesses.length === 1 ? (
            <Tag color="green" style={{ marginTop: 4 }}>
              автоподстановка ({distinctThicknesses[0]} мм — единственная толщина для «{color}»)
            </Tag>
          ) : distinctThicknesses.length > 1 ? (
            <div style={{ marginTop: 4 }}>
              <Typography.Text type="secondary" style={{ fontSize: 12, display: "block" }}>
                У плёнки «{color}» несколько толщин. Выберите нужную:
              </Typography.Text>
              <Space wrap size={4} style={{ marginTop: 2 }}>
                {distinctThicknesses.map((th) => (
                  <Tag
                    key={th}
                    color={Math.abs((thickness ?? NaN) - th) < 0.001 ? "blue" : "default"}
                    style={{ cursor: "pointer", fontWeight: Math.abs((thickness ?? NaN) - th) < 0.001 ? "bold" : "normal" }}
                    onClick={() => form.setFieldValue("thickness", th)}
                  >
                    {th} мм
                  </Tag>
                ))}
              </Space>
            </div>
          ) : null
        }
      >
        <InputNumber
          min={0.01}
          step={0.01}
          style={{ width: "100%" }}
          placeholder={distinctThicknesses.length > 1 ? "Выберите из вариантов выше" : "0.18"}
        />
      </Form.Item>
      <Form.Item name="width_mm" label="Ширина детали (заготовки), мм" rules={[{ required: true }]}>
        <InputNumber min={1} style={{ width: "100%" }} />
      </Form.Item>
      <Form.Item name="length_m" label="Длина детали на списание, м" rules={[{ required: true }]}>
        <InputNumber min={0.01} step={0.1} style={{ width: "100%" }} />
      </Form.Item>
      <Form.Item
        name="strip_width_mm"
        label="Ширина плёнки на укутку (штрипс), мм"
        tooltip="Подставляется из справочника деталей при выборе выше — если пусто, посчитается по общей формуле от ширины детали"
      >
        <InputNumber min={1} style={{ width: "100%" }} placeholder="автоматически" />
      </Form.Item>
      <Form.Item name="quantity_pieces" label="Количество, шт" rules={[{ required: true }]}>
        <InputNumber min={1} style={{ width: "100%" }} />
      </Form.Item>
      <Button htmlType="submit" block>
        {submitLabel}
      </Button>
    </Form>
  );
}

/** Создание производственного задания — из состава модели (BOM), из
 * наряд-заказа (.xls) или вручную, в один и тот же редактируемый список
 * строк. Вынесено в свой компонент (раздел 16 бэклога доработок —
 * ProductionTasks.tsx разросся до 889 строк, это был самый большой кусок,
 * ~160 строк) — самодостаточен, сам тянет модели/участки/номенклатуру по
 * своим query-ключам (тот же кэш React Query, что и у остального
 * приложения, лишних запросов не добавляет). */
export default function CreateTaskModal({
  open,
  onClose,
  onCreated,
  orderId,
}: {
  open: boolean;
  onClose: () => void;
  /** Добавить задание в этот заказ; без него — новый заказ. */
  orderId?: number;
  /** needsPf — в задании есть детали п/ф, учитываемые партиями. */
  onCreated?: (task: ProductionTask, needsPf: boolean) => void;
}) {
  const qc = useQueryClient();
  const [manualLines, setManualLines] = useState<ManualLine[]>([]);
  const [manualForm] = Form.useForm<{ name: string; area: AreaValue; external_order_ref?: number; ship_date?: Dayjs }>();
  const [manualRowForm] = Form.useForm<ManualRowFormValues>();
  // Отдельная форма и стейт для правки уже добавленной строки (см.
  // editManualLine/editingIndex ниже) — правится прямо в ячейках таблицы
  // (см. columns у Table ниже), а не формой "Добавить вручную" на другой
  // вкладке (там было не видно, куда делась строка) и не отдельной
  // модалкой (тоже уводила взгляд от таблицы). Свой инстанс формы, чтобы
  // не путать с тем, что человек мог уже успеть ввести в форму добавления
  // новой строки.
  const [editRowForm] = Form.useForm<ManualRowFormValues>();
  const [editingIndex, setEditingIndex] = useState<number | null>(null);
  const [bomForm] = Form.useForm<{ product_model_id: number; quantity: number }>();
  // Общий выбор номенклатуры для обоих способов массовой загрузки строк
  // (из состава модели и из наряд-заказа) — оба означают один и тот же
  // выбор: какую плёнку подставить в загружаемые строки (ни BOM, ни файл
  // наряд-заказа плёнку не знают, только форму деталей). "Добавить строку
  // вручную" ниже — отдельный, самостоятельный выбор (там материал реально
  // может отличаться от строки к строке).
  const [selectedSkuId, setSelectedSkuId] = useState<number>();
  // Раздел про импорт плана заготовок (Excel) — в отличие от BOM/наряда,
  // цвет свой у каждой строки: материал подбирается построчно уже на
  // сервере (не через общий selectedSkuId), поэтому свой стейт вместо
  // переиспользования того же поля.
  const [blankPlanBlocks, setBlankPlanBlocks] = useState<BlankPlanBlock[]>([]);
  const [selectedBlockIndex, setSelectedBlockIndex] = useState<number>();
  // Сколько строк добавила последняя массовая загрузка (BOM/наряд-заказ/
  // план заготовок) — для кнопки "Убрать последнюю загрузку" ниже: без
  // этого при ошибочной загрузке не того файла приходилось убирать
  // строки по одной. Сбрасывается в 0 при ручном добавлении/удалении
  // строки — после точечной правки понятие "последняя загрузка" уже не
  // однозначно, лучше не удалить лишнее.
  const [lastImportCount, setLastImportCount] = useState(0);

  const modelsQuery = useQuery({ queryKey: ["product-models"], queryFn: listProductModels });
  const skusQuery = useQuery({ queryKey: ["material-skus"], queryFn: () => listMaterialSkus() });
  const areasQuery = useQuery({ queryKey: ["areas"], queryFn: listAreas });
  const areaLabel = (code: string) => areasQuery.data?.find((a) => a.code === code)?.name ?? code;
  const areaOptions = (areasQuery.data ?? []).filter((a) => a.is_active).map((a) => ({ value: a.code, label: a.name }));
  const skuOptions = (skusQuery.data ?? []).map((s) => ({ value: s.id, label: skuLabel(s) }));
  const activeModels = (modelsQuery.data ?? []).filter((m) => m.is_active && m.parts.length > 0);
  const bomProductModelId = Form.useWatch("product_model_id", bomForm);
  const taskArea = Form.useWatch("area", manualForm);

  const applySkuFields = (form: typeof manualRowForm, sku: MaterialSku | undefined) => {
    if (!sku) return;
    const filmSkus = (skusQuery.data ?? []).filter(
      (s) =>
        s.is_active &&
        s.material.name.toLowerCase() === sku.material.name.toLowerCase() &&
        s.color.name.toLowerCase() === sku.color.name.toLowerCase(),
    );
    const ths = Array.from(new Set(filmSkus.map((s) => s.thickness.value_mm))).sort((a, b) => a - b);
    let chosenTh: number | undefined;
    if (ths.length === 1) {
      chosenTh = ths[0];
    } else if (ths.length > 1) {
      const remembered = getRememberedThickness(sku.color.name);
      if (remembered !== undefined && ths.some((t) => Math.abs(t - remembered) < 0.001)) {
        chosenTh = remembered;
      } else {
        chosenTh = sku.thickness.value_mm;
      }
    } else {
      chosenTh = sku.thickness.value_mm;
    }
    form.setFieldsValue({ material: sku.material.name, color: sku.color.name, thickness: chosenTh });
  };

  const resetAndClose = () => {
    manualForm.resetFields();
    manualRowForm.resetFields();
    editRowForm.resetFields();
    setEditingIndex(null);
    bomForm.resetFields();
    setSelectedSkuId(undefined);
    setManualLines([]);
    setLastImportCount(0);
    setBlankPlanBlocks([]);
    setSelectedBlockIndex(undefined);
    onClose();
  };

  // Незаполненные обязательные поля (деталь не подобралась — нет
  // width_mm/length_m, или материал не подобрался — нет material/color/
  // thickness) — раздел про импорт плана заготовок: такие строки не
  // проходят через форму "Добавить строку" (там уже есть required-
  // валидация), а добавляются напрямую из разобранного файла, где
  // подсказка может не найтись. Строку нельзя отправить в задание, пока
  // её не поправят через "Изменить" ниже.
  const isLineComplete = (l: ProductionTaskLineManualCreate) =>
    !!l.material && !!l.color && l.thickness > 0 && l.width_mm > 0 && l.length_m > 0 && l.quantity_pieces > 0;
  const hasIncompleteLines = manualLines.some((l) => !isLineComplete(l));

  // Остатки и потребность п/ф по строкам составляемого задания (окутка):
  // свободный остаток — без резервов других заданий.
  const pfItems = useMemo(
    () =>
      manualLines
        .filter((l) => l.part_name && l.quantity_pieces > 0)
        .map((l) => ({ part_name: l.part_name!, width_mm: l.width_mm || undefined, length_m: l.length_m || undefined, quantity_pieces: l.quantity_pieces })),
    [manualLines],
  );
  const pfPreviewQuery = useQuery({
    queryKey: ["pf-demand-preview", pfItems],
    queryFn: () => previewPfDemand(pfItems),
    enabled: open && pfItems.length > 0,
  });
  const pfRows = pfItems.length > 0 ? (pfPreviewQuery.data ?? []) : [];

  const manualCreateMutation = useMutation({
    mutationFn: createProductionTaskManual,
    onSuccess: (task) => {
      qc.invalidateQueries({ queryKey: ["production-tasks"] });
      qc.invalidateQueries({ queryKey: ["pf-demand"] });
      qc.invalidateQueries({ queryKey: ["production-orders"] });
      const needsPf = pfRows.length > 0;
      resetAndClose();
      message.success(needsPf ? "Задание создано — проверьте обеспечение п/ф" : "Задание создано");
      onCreated?.(task, needsPf);
    },
    onError: () => message.error("Не удалось создать задание"),
  });

  const loadLinesFromBom = () => {
    if (!selectedSkuId) return;
    bomForm
      .validateFields()
      .then(({ product_model_id, quantity }) => {
        const model = activeModels.find((m) => m.id === product_model_id);
        const sku = skusQuery.data?.find((s) => s.id === selectedSkuId);
        if (!model || !sku) return;
        const loaded: ProductionTaskLineManualCreate[] = model.parts.map((p) => ({
          material: sku.material.name,
          color: sku.color.name,
          thickness: sku.thickness.value_mm,
          quantity_pieces: p.qty_per_unit * quantity,
          width_mm: p.width_mm,
          length_m: p.length_m,
          strip_width_mm: p.strip_width_mm ?? undefined,
          part_name: p.part_name ?? undefined,
        }));
        setManualLines((lines) => [...lines, ...loaded]);
        setLastImportCount(loaded.length);
        manualForm.setFieldsValue({
          name: manualForm.getFieldValue("name") || `${model.name} — ${quantity} шт`,
          area: model.area,
        });
        manualRowForm.setFieldsValue({ sku_id: selectedSkuId });
        applySkuFields(manualRowForm, sku);
      })
      .catch(() => {});
  };

  // Раздел про загрузку наряд-заказа — печатная форма («Перечень деталей
  // столярных изделий») бывает двух видов: РАСКЛАДКА (дверное полотно) —
  // плёнка одна на всё задание, общим полем выше; и доборный погонаж —
  // материал/цвет свои у каждой строки, зашиты в скобках названия
  // ("Добор ... (Полипропилен Аляска)") и уже подобраны на сервере
  // (services.naryad_import.enrich_naryad_lines, suggested_sku_id/
  // sku_candidates — тот же приём, что и у плана заготовок). Строка со
  // своим подобранным sku_id берёт материал/цвет/толщину из НЕГО (не из
  // сырого текста в скобках — там может быть "ПЭТ Белый", то есть
  // материал+цвет вместе, а не канонiчное имя цвета из справочника),
  // общее поле выше — только запасной вариант для строк без своего цвета
  // (РАСКЛАДКА) или там, где подбор не удался.
  const naryadToManual = (l: NaryadParsedLine): ManualLine => {
    const fallbackSku = skusQuery.data?.find((s) => s.id === selectedSkuId);
    const matchedSku = l.suggested_sku_id != null ? skusQuery.data?.find((s) => s.id === l.suggested_sku_id) : undefined;
    const sku = matchedSku ?? fallbackSku;
    return {
      material: sku?.material.name ?? "",
      color: sku?.color.name ?? l.color_raw ?? "",
      thickness: sku?.thickness.value_mm ?? 0,
      quantity_pieces: l.quantity_pieces,
      width_mm: l.width_mm,
      length_m: l.length_m,
      strip_width_mm: l.strip_width_mm ?? undefined,
      part_name: l.part_name,
      _skuCandidates: (l.sku_candidates ?? []).length > 0 ? l.sku_candidates : undefined,
      _materialLocked: l.material_locked,
      _petAuto: l.pet_auto,
      _stockAreaM2: l.stock_area_m2,
      _unrecognized: !!l.unrecognized,
    };
  };
  const parseNaryadMutation = useMutation({
    mutationFn: parseNaryadFile,
    onSuccess: (result) => {
      const loaded: ManualLine[] = result.lines.map(naryadToManual);
      setManualLines((lines) => [...lines, ...loaded]);
      setLastImportCount(loaded.length);
      const bad = loaded.filter((l) => l._unrecognized).length;
      if (bad > 0) message.warning(`Не распознано строк: ${bad} — они красные, сопоставьте их с позициями`);
      manualForm.setFieldsValue({
        name: manualForm.getFieldValue("name") || result.suggested_name,
        external_order_ref: manualForm.getFieldValue("external_order_ref") ?? result.order_number ?? undefined,
      });
      message.success(`Из наряд-заказа добавлено строк: ${loaded.length}`);
    },
    onError: (e) => message.error(apiErrorMessage(e, "Не удалось разобрать файл наряд-заказа")),
  });

  // Раздел про импорт плана заготовок (Excel) — лист планирования окутки/
  // раскроя на дату («Номенклатура/Цвет/.../Заказ»), с цветом отдельно у
  // каждой строки (в отличие от наряд-заказа/BOM — там плёнка одна на всё
  // задание). Подбор детали/материала — уже на сервере
  // (services.blank_plan_import.enrich_blank_plan_blocks); здесь только
  // раскладываем результат по строкам, что не подобралось — 0/пусто, и
  // такую строку не даст отправить isLineComplete выше.
  const parseBlankPlanMutation = useMutation({
    mutationFn: parseBlankPlan,
    onSuccess: (result) => {
      setBlankPlanBlocks(result.blocks);
      setSelectedBlockIndex(result.blocks.length > 0 ? 0 : undefined);
    },
    onError: (e) => message.error(apiErrorMessage(e, "Не удалось разобрать файл плана заготовок")),
  });

  const loadBlankPlanBlock = () => {
    if (selectedBlockIndex === undefined) return;
    const block = blankPlanBlocks[selectedBlockIndex];
    if (!block) return;
    const loaded: ManualLine[] = block.lines.map((l) => {
      // При успешном подборе (suggested_sku_id) берём цвет из НАЙДЕННОЙ
      // позиции номенклатуры, а не из сырого текста файла (l.color_raw) —
      // раньше цвет всегда брался из сырого текста, даже когда сервер уже
      // нашёл нужный sku: формулировка в файле ("TF-53 Бьянко") могла не
      // совпадать с канoническим именем цвета в справочнике ("Бьянко
      // TF53"), и при создании строки задания find_or_create по этому
      // сырому тексту заводил/подхватывал ДРУГОЙ (часто нежилой, с нулевым
      // остатком) цвет вместо подобранного. То же самое уже сделано для
      // наряд-заказа (parseNaryadMutation.onSuccess выше).
      const matchedSku = l.suggested_sku_id != null ? skusQuery.data?.find((s) => s.id === l.suggested_sku_id) : undefined;
      return {
        material: matchedSku?.material.name ?? l.material ?? "",
        color: matchedSku?.color.name ?? l.color_raw,
        thickness: l.thickness ?? 0,
        quantity_pieces: l.quantity_pieces,
        width_mm: l.width_mm ?? 0,
        length_m: l.length_m ?? 0,
        strip_width_mm: l.strip_width_mm ?? undefined,
        part_name: l.part_name,
        // ?? [] — на случай, если бэкенд ещё не перезапущен с этим полем
        // (uvicorn без --reload отдаёт старый код) или отвечает старая
        // прод-версия: не должно валить весь экран из-за одного нового поля.
        _skuCandidates: (l.sku_candidates ?? []).length > 0 ? l.sku_candidates : undefined,
        _materialLocked: l.material_locked,
        _petAuto: l.pet_auto,
        _stockAreaM2: l.stock_area_m2,
      };
    });
    setManualLines((lines) => [...lines, ...loaded]);
    setLastImportCount(loaded.length);
    manualForm.setFieldsValue({ name: manualForm.getFieldValue("name") || block.suggested_name });
    message.success(`Из блока «${block.suggested_name}» добавлено строк: ${loaded.length}`);
  };

  const addManualLine = (v: ManualRowFormValues) => {
    const { sku_id: _skuId, ...rest } = v;
    if (v.color && v.thickness > 0) {
      saveRememberedThickness(v.color, v.thickness);
    }
    setManualLines((lines) => [...lines, rest]);
    setLastImportCount(0);
    const defaultSkuId = selectedSkuId;
    manualRowForm.resetFields();
    if (defaultSkuId) {
      manualRowForm.setFieldsValue({ sku_id: defaultSkuId });
      applySkuFields(manualRowForm, skusQuery.data?.find((s) => s.id === defaultSkuId));
    }
  };
  const removeManualLine = (index: number) => {
    setManualLines((lines) => lines.filter((_, i) => i !== index));
    setLastImportCount(0);
  };
  const undoLastImport = () => {
    setManualLines((lines) => lines.slice(0, lines.length - lastImportCount));
    setLastImportCount(0);
  };

  // Правка строки — модалка поверх таблицы (не форма на другой вкладке,
  // как было раньше): строка остаётся на месте, пока правку не сохранят
  // — отмена ничего не теряет, в отличие от прежнего поведения, где
  // строка убиралась из списка сразу по клику "Изменить".
  const editManualLine = (index: number) => {
    // Раздел обратной связи — раньше setFieldsValue без предварительного
    // resetFields МЕРЖИЛА новые значения поверх старых: поля, которых нет
    // в manualLines[index] (в частности sku_id — он вообще не хранится в
    // строке, только material/color/thickness как обычные строки/числа),
    // оставались от прошлой правки другой строки. Выглядело так, будто
    // открылась строка с чужим, "старым" цветом.
    editRowForm.resetFields();
    const line = manualLines[index];
    // Best-effort — найти позицию номенклатуры, уже точно соответствующую
    // текущим material/color/thickness строки, чтобы Select не пустовал
    // зря для уже сопоставленных строк (для несопоставленных — останется
    // пустым, как и должно быть, ничего не найдётся).
    // Толщина приходит с бэкенда как float (Numeric в БД) — строгое ===
    // иногда не совпадает из-за представления чисел с плавающей точкой
    // (0.12 против 0.1200000000001), из-за чего Select оставался пустым
    // даже для уже верно сопоставленной строки. Допуск 0.001мм — заведомо
    // меньше разницы между любыми двумя реальными толщинами в справочнике.
    const matchingSku = skusQuery.data?.find(
      (s) =>
        s.material.name === line.material &&
        s.color.name === line.color &&
        Math.abs(s.thickness.value_mm - line.thickness) < 0.001,
    );
    editRowForm.setFieldsValue({ ...line, sku_id: matchingSku?.id });
    setEditingIndex(index);
  };
  // Выбрали деталь вручную у строки из файла (15.10): запомнить название из
  // файла синонимом позиции — следующая загрузка подберёт её сама.
  const [pickedPart, setPickedPart] = useState<{ itemId: number; name: string } | null>(null);
  const [rememberPart, setRememberPart] = useState(true);
  const saveEditedLine = (v: ManualRowFormValues) => {
    if (editingIndex === null) return;
    const raw = manualLines[editingIndex]?.part_name;
    if (pickedPart && rememberPart && raw && raw.trim().toLowerCase() !== pickedPart.name.trim().toLowerCase()) {
      addItemAlias(pickedPart.itemId, raw)
        .then(() => message.success(`Запомнено: «${raw}» → ${pickedPart.name}`))
        .catch((e) => message.error(apiErrorMessage(e, "Не удалось запомнить соответствие")));
    }
    setPickedPart(null);
    const { sku_id: _skuId, ...rest } = v;
    if (v.color && v.thickness > 0) {
      saveRememberedThickness(v.color, v.thickness);
    }
    setManualLines((lines) => lines.map((l, i) => (i === editingIndex ? rest : l)));
    setEditingIndex(null);
    setLastImportCount(0);
  };

  return (
    <Modal
      title={orderId ? `Задание с плёнкой в заказ №${orderId}` : "Новое задание участку: с плёнкой (окутка, ламинация…)"}
      open={open}
      onCancel={resetAndClose}
      footer={null}
      destroyOnHidden
      width="95vw"
      style={{ maxWidth: 1400, top: 16 }}
    >
      <Typography.Paragraph type="secondary">
        Строки задания — общий редактируемый список ниже, независимо от того, откуда они взялись: загрузите их из
        файла (вкладка «Загрузить из файла») или добавляйте по одной вручную (вкладка «Добавить вручную») — можно и
        то, и другое по очереди. Линия не выбирается здесь — задание ставится на участок, а по линиям/дням/сотрудникам
        его распределяет начальник участка отдельно (кнопка «Распределить» у уже созданного задания).
      </Typography.Paragraph>

      <Typography.Title level={5}>Название и участок задания</Typography.Title>
      <Form layout="vertical" form={manualForm}>
        <Form.Item name="name" label="Название задания" rules={[{ required: true }]}>
          <Input placeholder="Партия 500 дверей" />
        </Form.Item>
        <Form.Item name="external_order_ref" label="№ заказа">
          <InputNumber style={{ width: "100%" }} placeholder="Заполняется автоматически из наряда, можно поправить" />
        </Form.Item>
        {!orderId && (
          <Form.Item
            name="ship_date"
            label="Срок — к какому дню сделать"
            rules={[{ required: true, message: "Укажите срок — от него считаются сроки операций" }]}
          >
            <DatePicker format="DD.MM.YYYY" style={{ width: 200 }} disabledDate={(d) => d.isBefore(dayjs(), "day")} />
          </Form.Item>
        )}
        <Form.Item name="area" label="Участок" rules={[{ required: true }]}>
          <Select options={areaOptions} />
        </Form.Item>
      </Form>

      <Tabs
        items={[
          {
            key: "file",
            label: "Загрузить из файла",
            children: (
              <>
                <Typography.Title level={5}>Материал для загружаемых строк</Typography.Title>
                <Typography.Paragraph type="secondary">
                  Общий выбор для способов ниже — из состава модели и из наряд-заказа (план заготовок подбирает
                  материал сам, построчно, свой у каждой строки).
                </Typography.Paragraph>
                <Select
                  showSearch
                  placeholder="Выберите позицию материала"
                  options={skuOptions}
                  optionFilterProp="label"
                  value={selectedSkuId}
                  onChange={setSelectedSkuId}
                  style={{ width: "100%", marginBottom: 24 }}
                />

                <Typography.Title level={5}>Начать из модели (BOM)</Typography.Title>
                <Form form={bomForm} layout="vertical">
                  <Form.Item name="product_model_id" label="Модель продукции" rules={[{ required: true }]}>
                    <Select
                      placeholder="Выберите модель"
                      options={activeModels.map((m) => ({ value: m.id, label: `${m.name} (${areaLabel(m.area)})` }))}
                      notFoundContent={<Typography.Text type="secondary">Нет моделей с заполненным BOM — заведите на вкладке «Модели продукции»</Typography.Text>}
                    />
                  </Form.Item>
                  <Form.Item name="quantity" label="Количество, шт" rules={[{ required: true }]}>
                    <InputNumber min={1} style={{ width: "100%" }} />
                  </Form.Item>
                  <Button block disabled={!bomProductModelId || !selectedSkuId} onClick={loadLinesFromBom}>
                    Загрузить строки из состава
                  </Button>
                </Form>

                <Typography.Title level={5} style={{ marginTop: 24 }}>
                  Загрузить наряд-заказ
                </Typography.Title>
                <Typography.Paragraph type="secondary">
                  Раскладка дверного полотна — только форма деталей, материал выбирается общим полем выше. Доборный
                  погонаж — материал/цвет свои у каждой строки (из скобок в названии), подбираются автоматически;
                  общее поле выше используется только как запасной вариант для строк, где подбор не удался.
                </Typography.Paragraph>
                <Upload
                  accept=".xls"
                  showUploadList={false}
                  beforeUpload={(file) => {
                    parseNaryadMutation.mutate(file);
                    return false;
                  }}
                >
                  <Button block loading={parseNaryadMutation.isPending}>
                    Загрузить файл наряд-заказа (.xls)
                  </Button>
                </Upload>

                <Typography.Title level={5} style={{ marginTop: 24 }}>
                  Загрузить план заготовок
                </Typography.Title>
                <Typography.Paragraph type="secondary">
                  Лист планирования окутки/раскроя на дату (Номенклатура/Цвет/.../Заказ) — цвет свой у каждой строки,
                  материал подбирается автоматически там, где это однозначно; один файл может содержать несколько
                  блоков (бок о бок или на разных листах) — каждый блок становится отдельным заданием.
                </Typography.Paragraph>
                <Upload
                  accept=".xlsx"
                  showUploadList={false}
                  beforeUpload={(file) => {
                    parseBlankPlanMutation.mutate(file);
                    return false;
                  }}
                >
                  <Button block loading={parseBlankPlanMutation.isPending}>
                    Загрузить файл плана заготовок (.xlsx)
                  </Button>
                </Upload>
                {blankPlanBlocks.length > 0 && (
                  <div style={{ marginTop: 8, display: "flex", gap: 8 }}>
                    <Select
                      style={{ flex: 1 }}
                      value={selectedBlockIndex}
                      onChange={setSelectedBlockIndex}
                      options={blankPlanBlocks.map((b, i) => ({
                        value: i,
                        label: `${b.sheet_name} — ${b.suggested_name} (${b.lines.length} строк)`,
                      }))}
                    />
                    <Button onClick={loadBlankPlanBlock} disabled={selectedBlockIndex === undefined}>
                      Загрузить строки блока
                    </Button>
                  </div>
                )}
              </>
            ),
          },
          {
            key: "manual",
            label: "Добавить вручную",
            children: (
              <ManualLineFields
                form={manualRowForm}
                area={taskArea}
                skuOptions={skuOptions}
                skus={skusQuery.data}
                onFinish={addManualLine}
                submitLabel="Добавить строку в задание"
              />
            ),
          },
        ]}
      />

      {manualLines.length > 0 && (
        <>
          {lastImportCount > 0 && (
            <Space style={{ marginBottom: 8 }}>
              <Popconfirm
                title="Убрать последнюю загрузку?"
                description={`${lastImportCount} позиций, добавленных из файла, будут удалены — файл придётся загрузить заново.`}
                okText="Убрать загрузку"
                cancelText="Оставить"
                okButtonProps={{ danger: true }}
                onConfirm={undoLastImport}
              >
                <Button size="small" danger>
                  Убрать последнюю загрузку ({lastImportCount})
                </Button>
              </Popconfirm>
            </Space>
          )}
          {/* component={false} — Form здесь только даёт контекст полям
              редактируемой строки (editingIndex), сама не рендерит
              обёрточный <form>, который бы иначе оказался внутри <table>
              (невалидный HTML, антд рекомендует именно так для
              "редактируемых таблиц"). Правится всегда только ОДНА
              строка за раз — у остальных строк тех же имён полей просто
              нет в дереве, так что Form ими не путается. */}
          <Form form={editRowForm} component={false}>
            <Table
              rowKey={(_, i) => String(i)}
              size="small"
              pagination={false}
              dataSource={manualLines}
              style={{ marginBottom: hasIncompleteLines ? 8 : 16 }}
              scroll={{ x: "max-content" }}
              onRow={(l) => (isLineComplete(l) ? {} : { style: { background: "#fff1f0" } })}
              columns={[
                {
                  title: "Деталь",
                  width: 260,
                  render: (_, l, index) =>
                    index === editingIndex ? (
                      <Space orientation="vertical" size={4} style={{ width: "100%" }}>
                        {!(l.width_mm > 0 && l.length_m > 0) && l.part_name && (
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                            Из файла: «{l.part_name}»
                          </Typography.Text>
                        )}
                        <PartSelect
                          area={taskArea}
                          onSelect={(part) => {
                            editRowForm.setFieldsValue({
                              part_name: part.name,
                              width_mm: part.width_mm,
                              length_m: part.length_m,
                              strip_width_mm: part.strip_width_mm ?? undefined,
                            });
                            setPickedPart(part.item_id ? { itemId: part.item_id, name: part.name } : null);
                          }}
                        />
                        {pickedPart && l.part_name && l.part_name.trim().toLowerCase() !== pickedPart.name.trim().toLowerCase() && (
                          <Checkbox checked={rememberPart} onChange={(e) => setRememberPart(e.target.checked)}>
                            Запомнить: «{l.part_name}» → эта деталь
                          </Checkbox>
                        )}
                        <Form.Item name="part_name" noStyle>
                          <Input placeholder="Название детали" />
                        </Form.Item>
                      </Space>
                    ) : l._unrecognized ? (
                      <NaryadResolveCell
                        partName={l.part_name ?? ""}
                        quantity={l.quantity_pieces}
                        onResolved={(r) =>
                          setManualLines((lines) => lines.map((x, i) => (i === index ? { ...naryadToManual(r), quantity_pieces: x.quantity_pieces } : x)))
                        }
                      />
                    ) : l.width_mm > 0 && l.length_m > 0 ? (
                      l.part_name ?? "—"
                    ) : (
                      `${l.part_name ?? "—"} (не подобралась)`
                    ),
                },
                {
                  title: "Материал",
                  width: 280,
                  render: (_, l, index) =>
                    index === editingIndex ? (
                      <Space orientation="vertical" size={4} style={{ width: "100%" }}>
                        {!l.material && (
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                            Цвет из файла: «{l.color || "—"}»
                          </Typography.Text>
                        )}
                        <Form.Item name="sku_id" noStyle>
                          <Select
                            showSearch
                            style={{ width: "100%" }}
                            placeholder="Выберите позицию материала"
                            options={skuOptions}
                            optionFilterProp="label"
                            onChange={(skuId) => {
                              const sku = skusQuery.data?.find((s) => s.id === skuId);
                              if (sku) applySkuFields(editRowForm, sku);
                            }}
                          />
                        </Form.Item>
                        {(l._skuCandidates?.length ?? 0) > 0 && (
                          <Space wrap size={4}>
                            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                              Похоже на:
                            </Typography.Text>
                            {l._skuCandidates!.map((c) => (
                              <Tag
                                key={c.sku_id}
                                color="blue"
                                style={{ cursor: "pointer" }}
                                onClick={() => {
                                  const sku = skusQuery.data?.find((s) => s.id === c.sku_id);
                                  editRowForm.setFieldsValue({ sku_id: c.sku_id });
                                  if (sku) applySkuFields(editRowForm, sku);
                                }}
                              >
                                {c.label}
                              </Tag>
                            ))}
                          </Space>
                        )}
                        <Form.Item name="material" hidden>
                          <Input />
                        </Form.Item>
                        <Form.Item name="color" hidden>
                          <Input />
                        </Form.Item>
                        <Form.Item name="thickness" noStyle rules={[{ required: true, message: "Толщина обязательна" }]}>
                          <InputNumber min={0.01} step={0.01} size="small" style={{ width: "100%", marginTop: 4 }} placeholder="Толщина, мм" />
                        </Form.Item>
                      </Space>
                    ) : l.material && l.color ? (
                      <>
                        {`${l.material}, ${l.color}, ${l.thickness} мм`}
                        {l._materialLocked && (
                          <Tag color="purple" style={{ marginLeft: 6 }}>
                            🔒 закреплено за деталью
                          </Tag>
                        )}
                        {l._petAuto && (
                          <Tag color="cyan" style={{ marginLeft: 6 }} title="В файле не сказано 2Д или 3Д — взят ПЭТ, указанный у детали">
                            ПЭТ по детали
                          </Tag>
                        )}
                        {/* Раздел про проверку остатка при загрузке задания —
                            0 значит подобранная позиция физически пуста на
                            складе; null/undefined (материал не подобрался)
                            уже показано отдельно веткой ниже. */}
                        {l._stockAreaM2 === 0 && (
                          <Tag color="warning" style={{ marginLeft: 6 }}>
                            ⚠ нет остатка на складе
                          </Tag>
                        )}
                      </>
                    ) : (
                      `цвет: ${l.color || "—"} (не подобран)`
                    ),
                },
                {
                  title: "Ширина детали, мм",
                  width: 110,
                  render: (_, l, index) =>
                    index === editingIndex ? (
                      <Form.Item name="width_mm" noStyle>
                        <InputNumber min={1} style={{ width: "100%" }} />
                      </Form.Item>
                    ) : (
                      l.width_mm || "—"
                    ),
                },
                {
                  // Раздел обратной связи — раньше это поле было скрытым:
                  // подставлялось из справочника верно (штрипс детали
                  // "Стоевая 36х108х2035" — 290мм, а не её собственная
                  // ширина 108мм), но нигде не отображалось, из-за чего
                  // выглядело, будто ничего не подобралось.
                  title: "Штрипс (плёнка), мм",
                  width: 130,
                  render: (_, l, index) =>
                    index === editingIndex ? (
                      <Form.Item name="strip_width_mm" noStyle>
                        <InputNumber min={1} style={{ width: "100%" }} placeholder="авто" />
                      </Form.Item>
                    ) : (
                      l.strip_width_mm ?? <Typography.Text type="secondary">авто</Typography.Text>
                    ),
                },
                {
                  title: "Длина на списание, м",
                  width: 130,
                  render: (_, l, index) =>
                    index === editingIndex ? (
                      <Form.Item name="length_m" noStyle>
                        <InputNumber min={0.01} step={0.1} style={{ width: "100%" }} />
                      </Form.Item>
                    ) : (
                      l.length_m || "—"
                    ),
                },
                {
                  title: "Кол-во, шт",
                  width: 110,
                  render: (_, l, index) =>
                    index === editingIndex ? (
                      <Form.Item name="quantity_pieces" noStyle>
                        <InputNumber min={1} style={{ width: "100%" }} />
                      </Form.Item>
                    ) : (
                      l.quantity_pieces
                    ),
                },
                {
                  title: "",
                  width: 160,
                  render: (_, __, index) =>
                    index === editingIndex ? (
                      <Space size={4}>
                        <Button
                          size="small"
                          type="primary"
                          onClick={() => editRowForm.validateFields().then(saveEditedLine).catch(() => {})}
                        >
                          Сохранить
                        </Button>
                        <Button size="small" onClick={() => setEditingIndex(null)}>
                          Отмена
                        </Button>
                      </Space>
                    ) : (
                      <Space size={4}>
                        <Button size="small" onClick={() => editManualLine(index)} disabled={editingIndex !== null}>
                          Изменить
                        </Button>
                        <Button size="small" danger onClick={() => removeManualLine(index)} disabled={editingIndex !== null}>
                          Убрать
                        </Button>
                      </Space>
                    ),
                },
              ]}
            />
          </Form>
          {hasIncompleteLines && (
            <Typography.Text type="danger" style={{ display: "block", marginBottom: 16 }}>
              Есть незаполненные строки (подсвечены) — нажмите «Изменить» и подберите деталь/материал, либо уберите строку.
            </Typography.Text>
          )}
        </>
      )}

      {pfRows.length > 0 && <PfPreview rows={pfRows} loading={pfPreviewQuery.isFetching} />}

      <Button
        type="primary"
        block
        style={{ marginTop: 16 }}
        disabled={manualLines.length === 0 || hasIncompleteLines}
        loading={manualCreateMutation.isPending}
        onClick={() => {
          manualForm
            .validateFields()
            .then((v) =>
              manualCreateMutation.mutate({
                ...v,
                ship_date: v.ship_date ? v.ship_date.format("YYYY-MM-DD") : null,
                production_order_id: orderId,
                product_model_id: bomProductModelId || undefined,
                quantity: bomForm.getFieldValue("quantity") || undefined,
                // _skuCandidates/_materialLocked/_stockAreaM2 — только
                // подсказка для экрана (см. тип ManualLine выше), в
                // ProductionTaskLineManualCreate таких полей нет.
                lines: manualLines.map(({ _skuCandidates, _materialLocked, _petAuto, _stockAreaM2, _unrecognized, ...rest }) => rest),
              }),
            )
            .catch(() => {});
        }}
      >
        {orderId ? "Добавить задание в заказ" : "Создать заказ"} ({manualLines.length} строк(и))
      </Button>
    </Modal>
  );
}

const fmt = (n: number) => Math.round(n * 100) / 100;

/** Остатки и потребность п/ф по строкам составляемого задания. */
function PfPreview({ rows, loading }: { rows: PfDemandRow[]; loading: boolean }) {
  const short = rows.filter((r) => r.shortage > 0).length;
  return (
    <div style={{ marginTop: 16 }}>
      <Typography.Title level={5}>П/ф по заданию: остатки и потребность</Typography.Title>
      <Alert
        type={short > 0 ? "warning" : "success"}
        showIcon
        style={{ marginBottom: 8 }}
        message={
          short > 0
            ? `Не хватает п/ф по ${short} дет. — после создания задания откроется окно обеспечения: резерв остатка и задания на п/ф под это задание`
            : "Свободного остатка п/ф хватает — после создания задания откроется окно обеспечения, чтобы зарезервировать его"
        }
      />
      <Table<PfDemandRow>
        rowKey="part_id"
        size="small"
        pagination={false}
        loading={loading}
        dataSource={rows}
        scroll={{ x: "max-content" }}
        columns={[
          { title: "Деталь", dataIndex: "part_name" },
          { title: "Нужно по заданию", render: (_, r) => fmt(r.task_demand) },
          { title: "Остаток всего", render: (_, r) => fmt(r.free + r.reserved) },
          { title: "В резерве других заданий", render: (_, r) => fmt(r.reserved) },
          { title: "Свободно", render: (_, r) => fmt(r.free) },
          { title: "В работе (без привязки)", render: (_, r) => fmt(r.in_work) },
          {
            title: "Не хватает",
            render: (_, r) => (r.shortage > 0 ? <Tag color="red">{fmt(r.shortage)}</Tag> : <Tag color="green">хватает</Tag>),
          },
        ]}
      />
    </div>
  );
}
