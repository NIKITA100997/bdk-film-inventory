import type { MonitorRow } from "../../../../api/productionMonitor";

export function reportRowDetails(row: MonitorRow): string {
  const isPart = row.part_id != null;
  const doorSizes = row.door_sizes?.length ? row.door_sizes : !isPart && row.size ? [row.size] : [];
  const sizes = doorSizes.map((size) => size.replace(/[хx]/gi, "×")).join(", ");
  const side = row.program?.match(/_([12])$/)?.[1];
  const prerequisites = [...new Set(row.route_dependencies?.map((dep) => dep.operation + " (" + dep.site + ")"))];
  const productLabel = row.direction === "shield" ? "Дверь" : "Изделие";
  return [
    row.invoice_no ? `Счёт ${row.invoice_no}` : null,
    row.series,
    side ? `Панель ${side}` : null,
    row.program ? `Программа ${row.program}` : null,
    isPart && row.part_size ? `Деталь ${row.part_size} мм` : null,
    sizes ? `${productLabel} ${sizes} мм` : null,
    row.color,
    row.site,
    prerequisites.length ? "После: " + prerequisites.join(", ") : null,
    row.lamination_area_name ? `На ламинацию: ${row.lamination_area_name}` : null,
  ].filter(Boolean).join(" · ");
}
