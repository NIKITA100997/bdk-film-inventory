/** Проверка прав на экранах (13.10) — одна функция вместо ручного
 * «is_superuser || permissions.includes(…)» в каждом экране: суперпользователь
 * может всё, остальные — если есть хоть одно из прав. */
export function hasPerm(user: { is_superuser?: boolean; permissions: string[] } | null | undefined, ...codes: string[]): boolean {
  if (!user) return false;
  return !!user.is_superuser || codes.some((c) => user.permissions.includes(c));
}

/** Человеческие названия прав (07.12): в отказе «Нет доступа» пользователь
 * должен видеть, чего именно ему не хватает, а не код вроде
 * «production_tasks.manage». Коды — служебные, названия — для человека. */
const PERMISSION_LABELS: Record<string, string> = {
  "calc_settings.manage": "Настройки расчёта (калькулятор)",
  "fg.invoices": "Счета на готовую продукцию",
  "fg.ship": "Отгрузка готовой продукции",
  "film_reserve.override": "Изменение резерва плёнки",
  "inventory.manage": "Инвентаризация",
  "labels.manage": "Шаблоны этикеток",
  "materials.manage": "Справочник материалов",
  "orders.close": "Закрытие заказов",
  "orders.manage": "Управление заказами клиентов",
  "orders.plan": "Планирование производства",
  "orders.request": "Заявки на производство",
  "part_storage.manage": "Места хранения п/ф",
  "part_units.correct": "Корректировка партий п/ф",
  "part_units.count": "Пересчёт партий п/ф",
  "part_units.manage": "Управление партиями п/ф",
  "part_units.view": "Просмотр партий п/ф",
  "period.manage": "Закрытие периодов",
  "plan.approve": "Утверждение плана",
  "prices.manage": "Настройка цен",
  "prices.view": "Просмотр цен",
  "production_tasks.all_areas": "Задания всех участков цеха",
  "production_tasks.manage": "Управление заданиями цеха",
  "production_tasks.report": "Отчёты по заданиям цеха",
  "production_tasks.view": "Просмотр заданий цеха",
  "purchasing.manage": "Закупки и поставщики",
  "purchasing.request": "Заявки на закупку",
  "reports.view": "Аналитические отчёты",
  "requests.approve": "Согласование заявок",
  "sales_calculator.view": "Калькулятор продаж",
  "storage.manage": "Склады и места хранения",
  "units.correct": "Корректировка единиц плёнки",
  "units.cut": "Раскрой плёнки",
  "units.issue": "Выдача плёнки",
  "units.place": "Размещение плёнки на складе",
  "units.receive": "Приёмка плёнки",
  "units.return": "Возврат плёнки",
  "units.split": "Разделение рулонов плёнки",
  "units.transfer_override": "Перемещение плёнки на другой склад",
  "units.writeoff": "Списание плёнки",
  "users.manage": "Пользователи и роли",
  "warehouse_transfers.manage": "Перемещения между складами",
};

/** Название права по коду; неизвестный код показываем как есть, чтобы не
 * потерять информацию (на стенде могут быть права из более новой версии). */
export function permissionLabel(code: string): string {
  return PERMISSION_LABELS[code] ?? code;
}

/** Список названий прав для подсказки «что попросить у администратора». */
export function permissionLabels(codes: readonly string[] | undefined): string[] {
  return (codes ?? []).map(permissionLabel);
}
