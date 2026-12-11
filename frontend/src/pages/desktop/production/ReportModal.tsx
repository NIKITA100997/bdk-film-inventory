import { useState } from "react";
import OverProductionTag from "../../../components/OverProductionTag";
import { Alert, Modal, Form, Select, InputNumber, Input, Button, Table, Typography, message, Radio, Tag, Space } from "antd";
import dayjs from "dayjs";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { createTaskLineReportsBatch, type ProductionTaskLine, type ProductionTaskLineReportCreate } from "../../../api/production";
import { ReportCancelled, sendReportWithConfirm } from "../../../utils/reportConfirm";
import { useOpKeys } from "../../../utils/opKey";
import { listWriteOffReasons } from "../../../api/writeOffReasons";
import { listPartUnits } from "../../../api/partUnits";
import { listParts } from "../../../api/dictionaries";
import { listAreas } from "../../../api/areas";
import RollPicker, { type RollPickerOption } from "../../../components/RollPicker";
import { LineBasketInfo } from "../../../components/areaSupply/AreaBasketsPanel";
import { apiErrorMessage } from "../../../utils/apiError";

/** Отчёт о производстве/браке (раздел про брак по дням) — отчёт обычно
 * привязан к конкретной записи распределения (день/линия/сотрудники), не
 * к строке задания целиком, поэтому используется и из общего списка
 * заданий (мастер сам выбирает распределение из списка строки), и из
 * «Плана на день» (распределение уже известно — presetAssignmentId).
 * Раздел про отключение распределения по дням — участок с
 * Area.requires_daily_plan=false (requiresDailyPlan=false здесь) вообще
 * не создаёт распределений, так что выбор становится необязательным и
 * отчёт уходит с assignment_id=null (бэкенд это для таких участков
 * разрешает, см. create_task_line_report). */
export default function ReportModal({
  taskId,
  line,
  presetAssignmentId,
  requiresDailyPlan = true,
  requiresRoll = false,
  area,
  onClose,
}: {
  taskId: number;
  line: ProductionTaskLine;
  presetAssignmentId?: number;
  requiresDailyPlan?: boolean;
  requiresRoll?: boolean;
  // Раздел про недостающую видимость остатка п/ф прямо в отчёте —
  // участок нужен, чтобы узнать, сколько партий п/ф реально доступно
  // (см. availableForLine ниже); не все вызывающие его знают напрямую
  // (line не хранит area родительского задания), поэтому необязателен.
  area?: string;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const partsQuery = useQuery({ queryKey: ["dict-autocomplete", "parts"], queryFn: listParts });
  const hasPartStages = !!area && (partsQuery.data ?? []).some((p) => p.stages.some((s) => s.area === area));
  const areasQuery = useQuery({ queryKey: ["areas"], queryFn: listAreas });
  // Плёнку режут на участке (прессы): мастер вводит и метры (06.10).
  const filmByMeters = line.film_report_mode !== "separate_cut" && !!area && !!areasQuery.data?.find((a) => a.code === area)?.film_cut_on_site;
  const partUnitsQuery = useQuery({
    queryKey: ["part-units", "area", area],
    queryFn: () => listPartUnits({ area, status_: "Выдан_участку" }),
    enabled: hasPartStages,
  });
  const partForLine = line.part_name ? (partsQuery.data ?? []).find((p) => p.name === line.part_name) : undefined;
  const availableForLine = (() => {
    if (!hasPartStages || !partForLine) return null;
    return (partUnitsQuery.data ?? [])
      .filter((u) => u.part_id === partForLine.id)
      .reduce((sum, u) => sum + u.quantity_available, 0);
  })();
  // Раздел про учёт п/ф по FIFO — партия и для готовых деталей, и для
  // брака списывается автоматически от самой старой по дате изготовления
  // (см. app/services/part_units.py::consume_defect_fifo), выбор партии
  // вручную убран целиком.
  const [defectRows, setDefectRows] = useState<
    { reason: string; qty: number; note?: string; disposition?: "spisat" | "pererabotka" | "snyat" }[]
  >([]);
  // Раздел про второй рулон на ту же строку — двусторонние детали часто
  // расходуют НЕСКОЛЬКО разных рулонов ОДНОВРЕМЕННО на ОДИН и тот же
  // комплект деталей (по одному на сторону, это не разные штуки), поэтому
  // "сколько деталей именно из него" не считаем — remainingM — известный
  // остаток именно ЭТОГО рулона прямо сейчас, м (видно на самом рулоне).
  // При сохранении по нему подбирается такой good_pieces, чтобы расчётный
  // остаток рулона (_unit_consumed_length_m) совпал с этим числом; отчёт
  // уходит с counts_toward_line=false, чтобы не задвоить план строки (эти
  // же детали уже засчитаны основным отчётом). remainingM=0 — рулон
  // израсходован полностью.
  const [extraRolls, setExtraRolls] = useState<{ materialUnitId: number; remainingM: number }[]>([]);
  // Раздел про то, что «нулевой отчёт» больше нельзя занести молча —
  // когда 0 хороших и 0 брака, но рулон трогали, мастер вводит его
  // фактический остаток, м (пусто = не трогали, расход 0).
  const [primaryRemainingM, setPrimaryRemainingM] = useState<number | undefined>(undefined);
  const [reportForm] = Form.useForm<{
    assignment_id: number | null;
    material_unit_id: number | null;
    good_pieces: number;
  }>();
  const [defectRowForm] = Form.useForm<{ reason: string; qty: number; note?: string; disposition?: "spisat" | "pererabotka" | "snyat" }>();
  const writeOffReasonsQuery = useQuery({
    queryKey: ["write-off-reasons", "production"],
    queryFn: () => listWriteOffReasons("production"),
  });
  // Раздел про физический учёт деталей — причина брака этого отчёта та же,
  // что списывает и партию п/ф (одна проблема — один код), поэтому пикер
  // объединяет обычные причины брака производства с причинами деталей.
  const partsReasonsQuery = useQuery({
    queryKey: ["write-off-reasons", "parts"],
    queryFn: () => listWriteOffReasons("parts"),
    enabled: requiresRoll,
  });
  const reasonOptions = [...(writeOffReasonsQuery.data ?? []), ...(partsReasonsQuery.data ?? [])].filter(
    (r, i, arr) => arr.findIndex((x) => x.code === r.code) === i,
  );
  const reasonName = (code: string) => reasonOptions.find((r) => r.code === code)?.name ?? code;

  const addDefectRow = (v: { reason: string; qty: number; note?: string; disposition?: "spisat" | "pererabotka" | "snyat" }) => {
    setDefectRows((rows) => [...rows, v]);
    defectRowForm.resetFields();
  };
  const removeDefectRow = (index: number) => setDefectRows((rows) => rows.filter((_, i) => i !== index));

  // Раздел про сбой формы отчёта — несколько payload'ов одного клика
  // "Сохранить" (основной good_pieces + причины брака + доп. рулоны)
  // раньше слались независимыми запросами (Promise.all): если один
  // падал уже ПОСЛЕ того, как другие успели закоммититься по отдельности,
  // повторный клик пересылал всё заново, задваивая уже прошедшее
  // (реальный случай — брак списался 8 раз вместо одного). Теперь — один
  // batch-запрос на всю строку одной транзакцией на бэкенде
  // (create_task_line_reports_batch): либо коммитится всё разом, либо
  // ничего — повторный клик безопасен, а ошибка показывает настоящую
  // причину вместо общей фразы.
  const opKeys = useOpKeys();
  const reportMutation = useMutation({
    mutationFn: async (v: {
      assignment_id: number | null;
      material_unit_id: number | null;
      good_pieces: number;
      film_used_m?: number | null;
    }) => {
      const payloads: ProductionTaskLineReportCreate[] = [];
      if (v.good_pieces > 0) {
        payloads.push({
          assignment_id: v.assignment_id,
          material_unit_id: v.material_unit_id,
          good_pieces: v.good_pieces,
          defect_pieces: 0,
        });
      }
      for (const row of defectRows) {
        payloads.push({
          assignment_id: v.assignment_id,
          material_unit_id: v.material_unit_id,
          good_pieces: 0,
          defect_pieces: row.qty,
          defect_reason: row.reason,
          defect_disposition: row.disposition,
          note: row.note,
        });
      }
      // Раздел про расход плёнки без готовой детали (окутка в 2 захода) —
      // ни хороших, ни брака ещё нет (деталь физически не готова), но
      // рулон уже трогали. Раньше слался "нулевой" отчёт (good=0/defect=0)
      // — рулон навсегда выглядел нетронутым. Теперь мастер вводит
      // фактический остаток этого рулона: расход считается из (было −
      // остаток), отчёт с counts_toward_line=false (факт использования
      // всё так же фиксируется — рулон можно вернуть/списать). Пустой
      // остаток = не трогали → good_pieces 0, как раньше.
      if (requiresRoll && v.good_pieces <= 0 && defectRows.length === 0 && v.material_unit_id) {
        const pu =
          line.issued_units.find((u) => u.id === v.material_unit_id) ??
          (line.borrowable_units ?? []).find((u) => u.id === v.material_unit_id);
        const puRemaining = pu?.remaining_length_m ?? pu?.length_m ?? 0;
        const target = primaryRemainingM ?? puRemaining;
        const consumedNeeded = Math.max(0, puRemaining - target);
        const gp = line.length_m > 0 ? consumedNeeded / line.length_m : 0;
        payloads.push({
          assignment_id: v.assignment_id,
          material_unit_id: v.material_unit_id,
          good_pieces: gp,
          defect_pieces: 0,
          counts_toward_line: false,
          note:
            primaryRemainingM != null
              ? `Остаток указан вручную: ${primaryRemainingM} м`
              : "Рулон использован, деталь ещё не готова",
          kind: primaryRemainingM != null ? "remainder" : null,
        });
      }
      // Раздел про второй рулон на ту же строку (смена рулона / доп. рулон):
      let totalExtraConsumedM = 0;
      for (const extra of extraRolls) {
        const unit =
          line.issued_units.find((u) => u.id === extra.materialUnitId) ??
          (line.borrowable_units ?? []).find((u) => u.id === extra.materialUnitId);
        const currentRemaining = unit?.remaining_length_m ?? unit?.length_m ?? 0;
        const consumedNeeded = Math.max(0, currentRemaining - extra.remainingM);
        totalExtraConsumedM += consumedNeeded;
        const goodPiecesEquivalent = line.length_m > 0 ? consumedNeeded / line.length_m : 0;
        payloads.push({
          assignment_id: v.assignment_id,
          material_unit_id: extra.materialUnitId,
          good_pieces: goodPiecesEquivalent,
          defect_pieces: 0,
          counts_toward_line: false,
          note: `Остаток указан вручную: ${extra.remainingM} м`,
          kind: "remainder",
          used_up: extra.remainingM === 0,
        });
      }
      // Если часть плёнки взята из доп. рулона (смена рулона / остаток в ноль),
      // вычитаем этот метраж из расхода основного рулона, чтобы плёнка не списывалась дважды
      if (totalExtraConsumedM > 0 && line.length_m > 0 && v.material_unit_id && !filmByMeters) {
        const totalPieces = v.good_pieces + defectRows.reduce((s, r) => s + r.qty, 0);
        const totalNormM = totalPieces * line.length_m;
        const primaryRollM = Math.max(0, Math.round((totalNormM - totalExtraConsumedM) * 100) / 100);
        const primaryPayloads = payloads.filter(
          (pl) => pl.material_unit_id === v.material_unit_id && pl.kind !== "remainder"
        );
        primaryPayloads.forEach((pl, i) => {
          pl.film_used_m = i === 0 ? primaryRollM : 0;
        });
      }
      // Фактический расход основного рулона (прессы) — на первую запись,
      // на брак — 0, иначе брак посчитается ещё и по норме.
      if (filmByMeters && v.film_used_m != null && payloads.length > 0) {
        payloads.forEach((pl, i) => {
          if (pl.kind !== "remainder") pl.film_used_m = i === 0 ? v.film_used_m : 0;
        });
      }
      if (payloads.length > 0)
        await sendReportWithConfirm((confirmed, closePreviousStages) =>
          createTaskLineReportsBatch(taskId, line.id, payloads.map((p) => ({ ...p, confirmed, close_previous_stages: closePreviousStages || p.close_previous_stages })), opKeys.get()),
        );
    },
    onSuccess: () => {
      opKeys.done();
      qc.invalidateQueries({ queryKey: ["production-tasks"] });
      message.success("Отчёт сохранён");
      onClose();
    },
    onError: (e) => (e instanceof ReportCancelled ? message.info("Отчёт не сохранён") : message.error(apiErrorMessage(e, "Не удалось сохранить отчёт"))),
  });

  const primaryRollId = Form.useWatch("material_unit_id", reportForm) as number | null | undefined;
  // Раздел про общий штрипс на детали одного задания — к своим выданным
  // рулонам добавляем рулоны соседних строк того же задания с такой же
  // шириной штрипса (borrowable_units), помечая, с какой детали. Один
  // список для RollPicker вместо раздельных "Рулон"/"+ ещё рулон".
  const rollPickerOptions: RollPickerOption[] = [
    ...line.issued_units.map((u) => ({ value: u.id, widthMm: u.width_mm, remainingM: u.remaining_length_m ?? u.length_m, own: true })),
    ...(line.borrowable_units ?? []).map((u) => ({
      value: u.id,
      widthMm: u.width_mm,
      remainingM: u.remaining_length_m ?? u.length_m,
      own: false,
      fromPartName: u.from_part_name,
      fromLineId: u.from_line_id,
    })),
  ];

  // Раздел про общий штрипс на детали одного задания — мягкое
  // предупреждение, если на введённые хорошие детали не хватает метража
  // выбранного рулона (своего или заимствованного). Сабмит не блокируем.
  const goodPiecesWatch = (Form.useWatch("good_pieces", reportForm) as number | undefined) ?? 0;
  const selectedRoll =
    primaryRollId == null
      ? undefined
      : line.issued_units.find((u) => u.id === primaryRollId) ??
        (line.borrowable_units ?? []).find((u) => u.id === primaryRollId);
  const selectedRemain = selectedRoll?.remaining_length_m ?? selectedRoll?.length_m;
  const meterageNeed = goodPiecesWatch * line.length_m;
  const meterageShort =
    selectedRemain != null && meterageNeed > selectedRemain
      ? { remain: selectedRemain, need: meterageNeed, good: goodPiecesWatch }
      : null;

  return (
    <Modal title={`Отчёт по линии «${line.part_name ?? line.line_name}»`} open onCancel={onClose} footer={null} destroyOnHidden>
      {(line.film_warnings ?? []).map((w) => (
        <Alert key={w} type="warning" showIcon message={w} style={{ marginBottom: 8 }} />
      ))}
      {area && <LineBasketInfo area={area} lineId={line.id} />}
      {!requiresRoll && line.material && (
        <Alert
          type={line.film_deficit_m && line.film_deficit_m > 0 ? "error" : "info"}
          showIcon
          style={{ marginBottom: 12 }}
          message={
            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <div>
                <strong>Плёнка:</strong> {line.material} {line.color ?? ""} · штрипс{" "}
                {line.strip_width_mm ?? line.width_mm} мм (длина {line.length_m} м/шт)
              </div>
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                <span><strong>На участке:</strong></span>
                {line.area_strip_stock_m != null && line.area_strip_stock_m > 0 ? (
                  <Tag color="success">
                    {line.area_strip_stock_m} м ({line.area_strip_count ?? 1} шт.) — списание по FIFO
                  </Tag>
                ) : (
                  <Tag color="warning">0 м (штрипсов на участке нет)</Tag>
                )}
                {line.film_deficit_m != null && line.film_deficit_m > 0 && (
                  <Tag color="error">Дефицит: -{line.film_deficit_m} м</Tag>
                )}
              </div>
            </div>
          }
        />
      )}
      <Typography.Paragraph type="secondary">
        Нужно: {line.quantity_pieces} шт, уже произведено: {line.produced_good_pieces} шт, остаток: {line.remaining_pieces} шт.{" "}
        <OverProductionTag line={line} produced={line.produced_good_pieces} />
        {requiresRoll && (
          <>
            {" "}Партия п/ф не выбирается вручную ни для готовых деталей, ни для брака — списывается автоматически от
            самой старой по дате изготовления (не по заданию). Если деталь окутывается в несколько заходов и сегодня не
            готова целиком — можно сохранить отчёт с 0 хороших и 0 брака, просто
            выбрав рулон: это зафиксирует расход плёнки и позволит вернуть/списать рулон, не дожидаясь готовой детали.
            Если деталь двусторонняя и на неё одновременно расходуется ещё один рулон (по одному на сторону — это те
            же самые детали, не дополнительные) — под полем «Рулон» появится «+ ещё рулон использован»: укажите для
            него фактический остаток в метрах прямо сейчас (0 — израсходован полностью).
          </>
        )}
      </Typography.Paragraph>
      <Form
        layout="vertical"
        form={reportForm}
        initialValues={{
          assignment_id: presetAssignmentId ?? null,
          material_unit_id: line.film_report_mode !== "separate_cut" && line.film_report_mode !== "tech_stage" && line.issued_units.length === 1 ? line.issued_units[0].id : null,
          good_pieces: 0,
        }}
      >
        <Form.Item
          name="assignment_id"
          label={requiresDailyPlan && requiresRoll ? "Распределение (день/линия)" : "Распределение (день/линия) — необязательно"}
          rules={requiresDailyPlan && requiresRoll ? [{ required: true, message: "Выберите день/линию" }] : []}
        >
          <Select
            allowClear={!(requiresDailyPlan && requiresRoll)}
            disabled={!!presetAssignmentId}
            placeholder={requiresDailyPlan && requiresRoll ? "Выберите день/линию распределения" : "Без привязки (необязательно)"}
            options={line.assignments.map((a) => ({
              value: a.id,
              label: `${dayjs(a.date).format("DD.MM.YYYY")} — ${a.line_name} (${a.employee_names}), план ${a.quantity_pieces} шт`,
            }))}
            notFoundContent={
              <Typography.Text type="secondary">
                {requiresDailyPlan && requiresRoll
                  ? "Сначала распределите строку по дням — кнопка «Распределить по дням»"
                  : "Можно сохранить отчёт без распределения (списание по нормативу)"}
              </Typography.Text>
            }
          />
        </Form.Item>
        {requiresRoll && (
          <Form.Item
            name="material_unit_id"
            label="Рулон(ы), из которых резали"
            rules={[{ required: true, message: "Выберите хотя бы один рулон" }]}
          >
            <RollPicker options={rollPickerOptions} extraRolls={extraRolls} onExtraRollsChange={setExtraRolls} />
          </Form.Item>
        )}
        {extraRolls.length > 0 && (() => {
          const totalExtraM = extraRolls.reduce((sum, extra) => {
            const u = line.issued_units.find((x) => x.id === extra.materialUnitId) ?? (line.borrowable_units ?? []).find((x) => x.id === extra.materialUnitId);
            const cur = u?.remaining_length_m ?? u?.length_m ?? 0;
            return sum + Math.max(0, cur - extra.remainingM);
          }, 0);
          if (totalExtraM <= 0) return null;
          const totalPieces = goodPiecesWatch + defectRows.reduce((s, r) => s + r.qty, 0);
          const totalNeedM = Math.round(totalPieces * line.length_m * 10) / 10;
          const primaryNeedM = Math.max(0, Math.round((totalNeedM - totalExtraM) * 10) / 10);
          return (
            <Alert
              type="info"
              showIcon
              style={{ marginBottom: 16 }}
              message={
                <span>
                  С доп. рулона спишется <strong>{Math.round(totalExtraM * 10) / 10} м</strong>.
                  {totalNeedM > 0 && (
                    <> С основного рулона спишется остаток потребности: <strong>{primaryNeedM} м</strong> (из {totalNeedM} м).</>
                  )}
                </span>
              }
            />
          );
        })()}
        {requiresRoll && primaryRollId != null && goodPiecesWatch <= 0 && defectRows.length === 0 && (
          <Form.Item
            label="Остаток на этом рулоне сейчас, м (деталь ещё не готова)"
            extra="Оставьте пустым, если рулон ещё не трогали. 0 — израсходован полностью. Из этого числа считается расход рулона."
          >
            <InputNumber
              min={0}
              style={{ width: "100%" }}
              value={primaryRemainingM}
              placeholder="не трогали"
              onChange={(v) => setPrimaryRemainingM(v ?? undefined)}
            />
          </Form.Item>
        )}
        <Form.Item
          name="good_pieces"
          label={
            <div style={{ display: "flex", justifyContent: "space-between", width: "100%", alignItems: "center" }}>
              <span>Хороших деталей, шт</span>
              {line.remaining_pieces > 0 && (
                <Button
                  size="small"
                  type="primary"
                  ghost
                  style={{ height: 26, padding: "0 8px", fontSize: 12, fontWeight: 500 }}
                  onClick={() => reportForm.setFieldValue("good_pieces", line.remaining_pieces)}
                >
                  Весь остаток ({line.remaining_pieces} шт)
                </Button>
              )}
            </div>
          }
          rules={[{ required: true }]}
        >
          <InputNumber min={0} style={{ width: "100%" }} />
        </Form.Item>
        {filmByMeters && line.material !== null && (
          <Form.Item
            name="film_used_m"
            label="Израсходовано плёнки, м"
            extra="Плёнку режут на участке: расход рулона — по этим метрам, средний расход на панель программа считает сама"
          >
            <InputNumber min={0} style={{ width: "100%" }} placeholder="по норме, если пусто" />
          </Form.Item>
        )}
        {availableForLine != null && (
          <Space size={4} style={{ marginTop: -8, marginBottom: 16 }}>
            {availableForLine > 0 ? (
              <Tag color="default" style={{ margin: 0, fontSize: 11 }}>
                доступно партий п/ф: {Math.round(availableForLine * 100) / 100} шт
              </Tag>
            ) : (
              // отчёт без партии сохраняется, но п/ф не списывается — молча (05.10)
              <Tag color="red" style={{ margin: 0, fontSize: 11 }}>
                на участке нет партий п/ф — отчёт их не спишет, сначала зарегистрируйте партию
              </Tag>
            )}
            <a style={{ fontSize: 11 }} onClick={() => partForLine && navigate("/part-card", { state: { partId: partForLine.id } })}>
              Остатки п/ф →
            </a>
          </Space>
        )}
        {meterageShort != null && (
          <Typography.Paragraph type="warning" style={{ marginTop: -8 }}>
            На выбранном рулоне остаток {meterageShort.remain} м, а на {meterageShort.good} деталей нужно ~
            {meterageShort.need.toFixed(1)} м. Проверьте, хватает ли метража (сохранить всё равно можно).
          </Typography.Paragraph>
        )}
      </Form>

      {defectRows.length > 0 && (
        <Table
          rowKey={(_, i) => String(i)}
          size="small"
          pagination={false}
          dataSource={defectRows}
          style={{ marginBottom: 16 }}
          scroll={{ x: "max-content" }}
          columns={[
            { title: "Причина брака", dataIndex: "reason", render: (v: string) => reasonName(v) },
            { title: "Кол-во, шт", dataIndex: "qty" },
            {
              title: "Судьба",
              render: (_, r) =>
                r.disposition === "pererabotka" ? (
                  <Tag color="blue">♻️ в переработку</Tag>
                ) : r.disposition === "snyat" ? (
                  <Tag color="magenta">🔁 снять плёнку</Tag>
                ) : (
                  "списан"
                ),
            },
            { title: "Заметка", render: (_, r) => r.note ?? "—" },
            {
              title: "",
              render: (_, __, index) => (
                <Button size="small" danger onClick={() => removeDefectRow(index)}>
                  Убрать
                </Button>
              ),
            },
          ]}
        />
      )}

      <Typography.Title level={5}>Добавить причину брака</Typography.Title>
      <Typography.Paragraph type="secondary" style={{ marginTop: -8 }}>
        Брак может быть по нескольким причинам сразу — например, 1 деталь мусор под плёнкой, 2 деталь царапины:
        добавьте отдельную строку на каждую причину.
      </Typography.Paragraph>
      <Form form={defectRowForm} layout="vertical" initialValues={{ disposition: "spisat" }} onFinish={addDefectRow}>
        <Form.Item name="reason" label="Причина" rules={[{ required: true }]}>
          <Select
            loading={writeOffReasonsQuery.isLoading || partsReasonsQuery.isLoading}
            options={reasonOptions.map((r) => ({ value: r.code, label: r.name }))}
          />
        </Form.Item>
        <Form.Item name="qty" label="Количество, шт" rules={[{ required: true }]}>
          <InputNumber min={1} style={{ width: "100%" }} />
        </Form.Item>
        {requiresRoll && (
          <Form.Item
            name="disposition"
            label="Что с браком"
            extra="«В переработку» резервирует материал — из него потом можно сделать партию другой детали («Остатки → П/ф → Партии» → «Переработать в деталь»). «Снять плёнку» — деталь цела, плёнку содрали: она остаётся на окутке с пометкой «Ламис» и переклеивается только плёнкой «Ламис» — любой, кроме ПЭТ и полипропилена."
          >
            <Radio.Group
              options={[
                { label: "Списать насовсем", value: "spisat" },
                { label: "♻️ В переработку", value: "pererabotka" },
                { label: "🔁 Снять плёнку (под «Ламис»)", value: "snyat" },
              ]}
              optionType="button"
            />
          </Form.Item>
        )}
        <Form.Item name="note" label="Заметка (опционально)">
          <Input placeholder="Например: мусор под плёнкой" />
        </Form.Item>
        <Button htmlType="submit" block>
          Добавить причину
        </Button>
      </Form>

      <Button
        type="primary"
        block
        style={{ marginTop: 16 }}
        loading={reportMutation.isPending}
        onClick={() => {
          reportForm
            .validateFields()
            .then((v) => {
              // Раздел про расход плёнки без готовой детали — 0/0
              // допустимо ТОЛЬКО когда выбран рулон (участок с
              // requiresRoll) — тогда это осознанный отчёт "рулон
              // использован, деталь не готова", а не пустая строка.
              const isMaterialOnlyReport = requiresRoll && (v.good_pieces ?? 0) <= 0 && defectRows.length === 0 && !!v.material_unit_id;
              if ((v.good_pieces ?? 0) <= 0 && defectRows.length === 0 && !isMaterialOnlyReport) {
                message.warning("Укажите хотя бы хорошие детали или причину брака");
                return;
              }
              reportMutation.mutate(v);
            })
            .catch(() => {});
        }}
      >
        Сохранить отчёт
      </Button>
    </Modal>
  );
}
