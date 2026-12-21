type XlsxModule = typeof import("xlsx");

/** SheetJS весит около 400 КБ (07.12): раньше статический импорт тянул
 * библиотеку в чанк любого экрана, который умеет выгружать, — даже если
 * пользователь ни разу не нажал «Выгрузить». Теперь она подгружается
 * в момент выгрузки; вызовы стали асинхронными (их можно ждать через await). */
async function loadXlsx(): Promise<XlsxModule> {
  return import("xlsx");
}

/** Экспорт таблицы в настоящий .xlsx (раздел про "выгрузку в обычный Excel
 * формат" — раньше был CSV с BOM, открывался в Excel, но не был реальной
 * книгой/листом: без типов ячеек, без нескольких листов, некоторые версии
 * Excel просили подтвердить формат при открытии). SheetJS (`xlsx`) пишет
 * файл сам, включая скачивание в браузере — без ручного Blob/URL, как
 * было в CSV-варианте. */
export async function exportToExcel<T>(filename: string, rows: T[], columns: { key: keyof T; header: string }[], heading: string[] = []): Promise<void> {
  const XLSX = await loadXlsx();
  const header = columns.map((c) => c.header);
  const data = rows.map((r) => columns.map((c) => r[c.key] ?? ""));
  // шапка над таблицей (13.10): название (общий заказ), комментарий
  const top = heading.filter(Boolean).map((h) => [h]);
  const sheet = XLSX.utils.aoa_to_sheet([...top, ...(top.length ? [[]] : []), header, ...data]);
  const book = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(book, sheet, "Данные");
  const xlsxName = filename.replace(/\.(csv|xlsx)$/i, "") + ".xlsx";
  XLSX.writeFile(book, xlsxName);
}

/** Книга из нескольких листов (07.10, «Производительность участков»): каждый
 * лист — свои колонки. Имя листа Excel — до 31 символа. */
type BookSheet = { name: string; rows: Record<string, unknown>[]; columns: { key: string; header: string }[] };

function buildBook(XLSX: XlsxModule, sheets: BookSheet[]) {
  const book = XLSX.utils.book_new();
  for (const s of sheets) {
    const data = s.rows.map((r) => s.columns.map((c) => r[c.key] ?? ""));
    XLSX.utils.book_append_sheet(book, XLSX.utils.aoa_to_sheet([s.columns.map((c) => c.header), ...data]), s.name.slice(0, 31));
  }
  return book;
}

export async function exportBook(filename: string, sheets: BookSheet[]): Promise<void> {
  const XLSX = await loadXlsx();
  XLSX.writeFile(buildBook(XLSX, sheets), filename.replace(/\.xlsx$/i, "") + ".xlsx");
}

export async function createBookBlob(sheets: BookSheet[]): Promise<Blob> {
  const XLSX = await loadXlsx();
  const bytes: ArrayBuffer = XLSX.write(buildBook(XLSX, sheets), { bookType: "xlsx", type: "array" });
  return new Blob([bytes], { type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" });
}
