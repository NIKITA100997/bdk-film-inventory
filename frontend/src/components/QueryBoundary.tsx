import type { ReactNode } from "react";
import { Alert, Button, Result, Skeleton } from "antd";

export default function QueryBoundary({
  query, title, children,
}: {
  query: { isPending: boolean; isError: boolean; error: unknown; refetch: () => Promise<unknown> };
  title: string;
  children: ReactNode;
}) {
  if (query.isPending) return <Skeleton active paragraph={{ rows: 6 }} />;
  if (!query.isError) return children;
  const status = (query.error as { response?: { status?: number } } | null)?.response?.status;
  if (status === 403) {
    return <Result status="403" title="Нет доступа к данным"
      subTitle="Попросите администратора проверить доступ к этому разделу."
      extra={<Button onClick={() => void query.refetch()}>Повторить</Button>} />;
  }
  return <Alert type="error" showIcon title={title}
    action={<Button onClick={() => void query.refetch()}>Повторить</Button>} />;
}
