import { Tag, Typography } from "antd";

export type InputPreview = {
  remaining: number;
  available: number;
  previous: { operation: string; site: string | null; good: number }[];
  stage_shortages: { line_id: number; operation: string; site: string | null; position: string | null; missing: number }[];
  input_shortage: string | null;
  input_shortages?: string[];
};

const r2 = (v: number) => Math.round(v * 100) / 100;

export default function ReportInputDetails({ preview }: { preview: InputPreview }) {
  const inputShortages = preview.input_shortages?.length ? preview.input_shortages : [preview.input_shortage].filter(Boolean);
  return (
    <div>
      {preview.previous.map((dep, index) => (
        <div key={index}>{dep.operation}{dep.site ? ` · ${dep.site}` : ""} · сдано {dep.good} шт</div>
      ))}
      {preview.stage_shortages?.map((dep) => (
        <div key={dep.line_id}>
          <Tag color="warning">Не хватает {r2(dep.missing)} шт</Tag>
          {dep.operation}{dep.site ? ` · ${dep.site}` : ""}
          {dep.position && dep.position !== dep.operation ? ` · ${dep.position}` : ""}
        </div>
      ))}
      {inputShortages.map((shortage, index) => (
        <div key={index}><Typography.Text type="warning">{shortage}</Typography.Text></div>
      ))}
    </div>
  );
}
