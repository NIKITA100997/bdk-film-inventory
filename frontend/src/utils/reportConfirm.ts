import { Modal } from "antd";
import { isAxiosError } from "axios";

/** Отчёт не отправлен — человек ответил «Нет» на вопрос сервера. */
export class ReportCancelled extends Error {
  constructor(question: string) {
    super(`Не сохранено: ${question}`);
    this.name = "ReportCancelled";
  }
}

/** Вопрос сервера (19.10): сверх плана больше чем на 10 % или повтор того же
 * отчёта за 2 минуты — 409 с { confirm, message }. */
type ConfirmationQuestion = { message: string; confirm: string };
export function confirmQuestion(e: unknown): ConfirmationQuestion | null {
  if (!isAxiosError(e) || e.response?.status !== 409) return null;
  const d = e.response.data?.detail;
  return d && typeof d === "object" && typeof d.message === "string"
    ? { message: d.message, confirm: typeof d.confirm === "string" ? d.confirm : "confirmed" }
    : null;
}

// Вопросы по одному: при сохранении нескольких строк сразу окна не
// наслаиваются друг на друга.
let queue: Promise<unknown> = Promise.resolve();
function ask(question: ConfirmationQuestion): Promise<boolean> {
  const next = queue.then(
    () =>
      new Promise<boolean>((resolve) =>
        Modal.confirm({
          title: question.confirm === "close_previous_stages" ? "Закрыть предыдущие этапы?" : "Проверьте отчёт",
          content: question.message,
          okText: question.confirm === "close_previous_stages" ? "Закрыть и сохранить" : "Да, сохранить",
          cancelText: "Нет",
          onOk: () => resolve(true),
          onCancel: () => resolve(false),
        }),
      ),
  );
  queue = next.catch(() => undefined);
  return next;
}

/** Отправить отчёт; если сервер переспросил — спросить человека и при «Да»
 * отправить ещё раз с подтверждением. */
export async function sendReportWithConfirm<T>(send: (confirmed: boolean, closePreviousStages: boolean) => Promise<T>): Promise<T> {
  let confirmed = false;
  let closePreviousStages = false;
  for (let attempt = 0; attempt < 4; attempt++) {
    try {
      return await send(confirmed, closePreviousStages);
    } catch (e) {
      const question = confirmQuestion(e);
      if (!question) throw e;
      if (!(await ask(question))) throw new ReportCancelled(question.message);
      if (question.confirm === "close_previous_stages") closePreviousStages = true;
      else confirmed = true;
    }
  }
  throw new Error("Не удалось подтвердить отчёт");
}
