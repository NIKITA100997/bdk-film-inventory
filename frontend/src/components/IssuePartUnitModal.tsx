import { useState } from "react";
import { Form, InputNumber, Modal, Typography, message } from "antd";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { issuePartUnit, type PartUnit } from "../api/partUnits";
import { apiErrorMessage } from "../utils/apiError";
import { useDoubleSubmitGuard } from "../utils/useDoubleSubmitGuard";
import { useOpKeys } from "../utils/opKey";
import { pfNo } from "../utils/lotNo";

/** «Передать на участок» — партию «На хранении» (например, возвращённую на
 * склад) на участок её этапа. Можно часть — она отделится своей партией. */
export default function IssuePartUnitModal({
  unit,
  onClose,
  onDone,
  size,
}: {
  unit: PartUnit;
  onClose: () => void;
  onDone?: (issued: PartUnit) => void;
  size?: "large";
}) {
  const qc = useQueryClient();
  const [qty, setQty] = useState<number | null>(unit.quantity_pieces);
  const keys = useOpKeys();
  const mutation = useMutation({
    mutationFn: () => issuePartUnit(unit.id, qty === unit.quantity_pieces ? null : qty, keys.get(String(qty))),
    onSuccess: (issued) => {
      qc.invalidateQueries({ queryKey: ["part-units"] });
      qc.invalidateQueries({ queryKey: ["part-unit-events"] });
      qc.invalidateQueries({ queryKey: ["unified-lots"] });
      message.success(`Передано на участок: партия ${pfNo(issued.id)}, ${issued.quantity_pieces} шт`);
      onDone?.(issued);
      onClose();
    },
    onError: (e) => message.error(apiErrorMessage(e, "Не удалось передать на участок")),
  });
  const { isSubmitting, guardedAction } = useDoubleSubmitGuard(async () => {
    if (!qty || qty <= 0 || qty > unit.quantity_pieces) return;
    await mutation.mutateAsync().catch(() => { /* onError displays the failure */ });
  });
  return (
    <Modal
      open
      title={`Передать на участок — партия ${pfNo(unit.id)}`}
      okText="Передать"
      cancelText="Отмена"
      okButtonProps={{ disabled: !qty || qty <= 0 || qty > unit.quantity_pieces, size }}
      cancelButtonProps={{ size }}
      confirmLoading={isSubmitting}
      onOk={() => void guardedAction()}
      onCancel={onClose}
      destroyOnHidden
    >
      <Typography.Paragraph type="secondary">
        «{unit.part_name}» на этапе «{unit.stage_name}» — {unit.quantity_pieces} шт на хранении. Переданные уйдут на
        участок этапа и станут доступны его отчётам.
      </Typography.Paragraph>
      <Form layout="vertical">
        <Form.Item label="Сколько передать, шт" extra="Меньше, чем в партии, — остаток останется на хранении.">
          <InputNumber size={size} min={0} max={unit.quantity_pieces} style={{ width: "100%" }} value={qty} onChange={setQty} />
        </Form.Item>
      </Form>
    </Modal>
  );
}
