import { Select, Typography } from "antd";
import type { PfDemandRow } from "../api/pfDemand";

/** Где ламинировать панель в этом задании: прессы (по маршруту) или окутка
 * на Фабрике (крупная партия — от factory_min_pieces панелей). */
export default function LaminationAreaSelect({
  row,
  value,
  onChange,
  areaName,
  disabled,
  placeholder,
}: {
  row: PfDemandRow;
  value: string | undefined;
  onChange: (v: string) => void;
  areaName: (code: string | null) => string | null;
  disabled?: boolean;
  placeholder?: string;
}) {
  if (!row.lamination_area || !row.factory_area) return <Typography.Text type="secondary">—</Typography.Text>;
  return (
    <Select
      size="small"
      // Ширина по ячейке: длинные названия участков в узком селекте
      // обрезались многоточием (09.12).
      style={{ width: "100%", minWidth: 200 }}
      disabled={disabled}
      value={value}
      placeholder={placeholder}
      onChange={onChange}
      options={[
        { value: row.lamination_area, label: areaName(row.lamination_area) ?? row.lamination_area },
        { value: row.factory_area, label: `${areaName(row.factory_area) ?? row.factory_area} (от ${row.factory_min_pieces} шт)` },
      ]}
    />
  );
}
