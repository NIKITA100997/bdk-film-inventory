import { type ReactNode } from "react";
import { Link, Navigate } from "react-router-dom";
import { Result, Spin } from "antd";
import { useAuth } from "./AuthContext";
import { permissionLabels } from "./permissions";

export function RequireAuth({ children }: { children: ReactNode }) {
  const { user, loading } = useAuth();
  if (loading) return <Spin fullscreen />;
  if (!user) return <Navigate to="/login" replace />;
  return <>{children}</>;
}

// permissions не задан (или пуст) — экран виден любому аутентифицированному
// пользователю (раньше это была роль-константа ALL_ROLES); иначе видимость —
// по любому совпадению права из списка (8.3 раздел бэклога доработок,
// замена RequireRole/roles: UserRole[]).
export function RequirePermission({ permissions, children }: { permissions?: string[]; children: ReactNode }) {
  const { user, loading } = useAuth();
  const denied =
    !loading &&
    !!user &&
    !user.is_superuser &&
    !!permissions?.length &&
    !permissions.some((p) => user.permissions.includes(p));

  if (loading) return <Spin fullscreen />;
  if (!user) return <Navigate to="/login" replace />;
  if (denied) return <Result status="403" title="Нет доступа к разделу"
    subTitle={`Попросите администратора дать одно из прав: ${permissionLabels(permissions).join(", ")}`}
    extra={<Link to="/">На главную</Link>} />;
  return <>{children}</>;
}
