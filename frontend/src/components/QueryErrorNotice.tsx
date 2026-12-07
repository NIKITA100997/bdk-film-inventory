import { Alert, Button } from "antd";

export interface QueryLike {
  isError: boolean;
  error: unknown;
  data?: unknown;
  refetch: () => Promise<unknown>;
}

/** Плашка ошибки запроса (07.12). Показывается, только если запрос упал и
 * данных нет вовсе: экран рисует пустую таблицу или пустой список, и без
 * плашки непонятно — нет прав, сервер упал или оборвалась связь. Если данные
 * уже есть (устарели, но показаны), плашки нет: человек продолжает работать. */
export default function QueryErrorNotice({
  query,
  title = "Не удалось загрузить данные",
}: {
  query: QueryLike | QueryLike[];
  title?: string;
}) {
  const failed = (Array.isArray(query) ? query : [query]).filter((q) => q.isError && q.data === undefined);
  if (failed.length === 0) return null;
  const retry = () => failed.forEach((q) => void q.refetch());
  const status = (failed[0].error as { response?: { status?: number } } | null)?.response?.status;
  if (status === 403) {
    return (
      <Alert
        type="warning"
        showIcon
        message="Нет доступа к данным"
        description="Попросите администратора проверить доступ к этому разделу."
        action={<Button size="small" onClick={retry}>Повторить</Button>}
      />
    );
  }
  return (
    <Alert
      type="error"
      showIcon
      message={title}
      description="Проверьте связь и попробуйте ещё раз."
      action={<Button size="small" onClick={retry}>Повторить</Button>}
    />
  );
}
