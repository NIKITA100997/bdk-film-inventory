/** Единое форматирование денег (07.12): раньше `rub()` был скопирован
 * в пяти местах с разным поведением на пустом значении. */
export const rub = (n: number | null | undefined): string =>
  n == null ? "—" : `${Math.round(n).toLocaleString("ru-RU")} ₽`;
