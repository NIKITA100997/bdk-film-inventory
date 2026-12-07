import { QueryClient } from "@tanstack/react-query";
import { PersistQueryClientProvider } from "@tanstack/react-query-persist-client";
import { createSyncStoragePersister } from "@tanstack/query-sync-storage-persister";
import { App as AntdApp, ConfigProvider } from "antd";
import ruRU from "antd/locale/ru_RU";
import dayjs from "dayjs";
import "dayjs/locale/ru";
import { BrowserRouter } from "react-router-dom";
import { AuthProvider } from "./auth/AuthContext";
import AppRoutes from "./routes";
import { theme } from "./theme";

// Даты и дни недели по-русски во всём приложении (DatePicker, «пн», «понедельник»).
dayjs.locale("ru");

// Отказ сервера 4xx (не найдено, нет прав, неверные данные) повтором не
// исправится — показываем сразу, а не после трёх повторов (14.10: страница
// несуществующего заказа ждала 7–10 с). Обрыв сети и 5xx — повторяем.
// staleTime: 30 с и refetchOnWindowFocus: false предотвращают каскадный шквал
// десятков запросов к бэкенду при каждом переключении окон/вкладок.
const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30_000,
      refetchOnWindowFocus: false,
      retry: (count, error) => {
        const st = (error as { response?: { status?: number } })?.response?.status;
        if (st && st >= 400 && st < 500) return false;
        // На планшетах при плохом Wi-Fi повторы до 3 раз вызывают минутные зависания
        // из-за исчерпания пула HTTP-соединений — повторяем максимум 1 раз.
        return count < 1;
      },
    },
  },
});

// Производственные вкладки: повторное открытие сразу показывает недавно
// загруженные данные. Все производственные мутации инвалидируют эти префиксы
// и по-прежнему обновляют активные экраны немедленно.
queryClient.setQueryDefaults(["production-tasks"], { staleTime: 30_000 });
queryClient.setQueryDefaults(["pf-demand"], { staleTime: 30_000 });

// Offline-устойчивость (раздел про ускорение работы): TanStack Query уже
// по умолчанию ставит мутации на паузу при обрыве связи и продолжает их
// при восстановлении в рамках одной сессии страницы — это бесплатное
// поведение из коробки. Персист в localStorage добавляет к этому только
// одно: переживает ещё и перезагрузку/закрытие вкладки с ещё не
// отправленными действиями (например, обрыв Wi-Fi посреди сессии приёмки
// на складе) — персистим только незавершённые/приостановленные мутации,
// не обычный кэш запросов (он и так легко перезапрашивается заново).
const persister = createSyncStoragePersister({ storage: window.localStorage, key: "bdk-query-cache" });

export default function App() {
  return (
    <ConfigProvider locale={ruRU} theme={theme}>
      <PersistQueryClientProvider
        client={queryClient}
        persistOptions={{
          persister,
          maxAge: 24 * 60 * 60 * 1000,
          dehydrateOptions: {
            shouldDehydrateMutation: (mutation) => mutation.state.isPaused,
            shouldDehydrateQuery: () => false,
          },
        }}
      >
        <BrowserRouter>
          <AuthProvider>
            <AntdApp><AppRoutes /></AntdApp>
          </AuthProvider>
        </BrowserRouter>
      </PersistQueryClientProvider>
    </ConfigProvider>
  );
}
