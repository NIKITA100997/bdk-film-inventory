import { Suspense, lazy } from "react";
import { Segmented, Space, Spin } from "antd";
import { useSearchParams } from "react-router-dom";
import { usePersistentState } from "../../hooks/usePersistentState";
import FilmIssueBoardSimple from "./FilmIssueBoardSimple";

/** Полный вид — прежняя доска со всеми вкладками, без изменений (09.12.2026).
 * Подгружается только по запросу: это и есть откат к старому экрану. */
const FilmIssueBoardLegacy = lazy(() => import("./FilmIssueBoardLegacy"));

type View = "simple" | "full";

/** Рабочий экран начальника склада плёнки: простой вид по умолчанию,
 * полный вид (все прежние вкладки) — переключателем или ?view=full. */
export default function FilmIssueBoard() {
  const [params, setParams] = useSearchParams();
  const [stored, setStored] = usePersistentState<View>("film-issue-board-view", "simple");
  const urlView = params.get("view");
  const view: View = urlView === "full" || urlView === "simple" ? urlView : stored;

  const pick = (v: View) => {
    setStored(v);
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.set("view", v);
        return next;
      },
      { replace: true },
    );
  };

  return (
    <Space orientation="vertical" size="small" style={{ width: "100%" }}>
      <Segmented
        value={view}
        onChange={(v) => pick(v as View)}
        options={[
          { value: "simple", label: "Простой вид" },
          { value: "full", label: "Полный вид (все вкладки)" },
        ]}
      />
      {view === "simple" ? (
        <FilmIssueBoardSimple />
      ) : (
        <Suspense fallback={<Spin style={{ margin: 32 }} />}>
          <FilmIssueBoardLegacy />
        </Suspense>
      )}
    </Space>
  );
}
