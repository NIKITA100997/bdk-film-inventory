import { useRef, useState, type CSSProperties, type FormEvent } from "react";
import { Button, Card, Form, Input, Typography, Alert, Space, theme } from "antd";
import { useNavigate } from "react-router-dom";
import { isAxiosError } from "axios";
import { useAuth } from "../auth/AuthContext";
import { apiClient, POST_LOGIN_REDIRECT_KEY } from "../api/client";

export default function Login() {
  const { login } = useAuth();
  const navigate = useNavigate();
  const { token } = theme.useToken();
  const usernameInput = useRef<HTMLInputElement>(null);
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  // «Забыли пароль?» — заявка администратору (писем система не шлёт).
  const [forgot, setForgot] = useState(false);
  const [forgotSent, setForgotSent] = useState(false);
  const [forgotLogin, setForgotLogin] = useState("");
  const redirectPath = sessionStorage.getItem(POST_LOGIN_REDIRECT_KEY);

  const detail = (e: unknown) => (isAxiosError(e) ? (e.response?.data as { detail?: string } | undefined)?.detail : undefined);

  const loginInputStyle: CSSProperties = {
    width: "100%", height: token.controlHeight, boxSizing: "border-box", padding: "4px 11px",
    font: "inherit", color: token.colorText, background: token.colorBgContainer,
    border: `1px solid ${token.colorBorder}`, borderRadius: token.borderRadius,
  };

  const onSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (loading) return;
    // Менеджер паролей может заполнить DOM без события React.
    const fields = new FormData(event.currentTarget);
    const username = fields.get("username");
    const password = fields.get("password");
    if (typeof username !== "string" || !username || typeof password !== "string" || !password) {
      setError("Введите логин и пароль");
      return;
    }
    setError(null);
    setLoading(true);
    try {
      await login(username, password);
      sessionStorage.removeItem(POST_LOGIN_REDIRECT_KEY);
      navigate(redirectPath || "/", { replace: true });
    } catch (e) {
      if (isAxiosError(e) && !e.response) {
        setError("Нет связи с сервером — проверьте, что backend запущен");
      } else if (isAxiosError(e) && e.response?.status === 401) {
        setError("Неверный логин или пароль");
      } else if (isAxiosError(e) && (e.response?.status === 429 || e.response?.status === 403)) {
        setError(detail(e) ?? "Вход временно недоступен");
      } else {
        setError("Ошибка входа, попробуйте ещё раз");
      }
    } finally {
      setLoading(false);
    }
  };

  const onForgot = async (values: { username: string }) => {
    setError(null);
    setLoading(true);
    try {
      await apiClient.post("/auth/forgot-password", { username: values.username });
      setForgotSent(true);
    } catch (e) {
      setError(detail(e) ?? "Не удалось отправить заявку, попробуйте ещё раз");
    } finally {
      setLoading(false);
    }
  };

  const backToLogin = () => {
    setForgot(false);
    setForgotSent(false);
    setError(null);
  };

  return (
    <div style={{ display: "flex", justifyContent: "center", alignItems: "center", minHeight: "100vh" }}>
      <Card style={{ width: 360 }}>
        <Typography.Title level={3} style={{ textAlign: "center" }}>
          Учёт плёнки БДК
        </Typography.Title>
        {!error && !forgot && redirectPath && (
          <Alert
            type="info"
            showIcon
            title="Сессия истекла — войдите снова, вы вернётесь туда же"
            style={{ marginBottom: 16 }}
          />
        )}
        {error && <Alert type="error" title={error} style={{ marginBottom: 16 }} />}
        {!forgot ? (
          <form id="login" name="login" method="post" autoComplete="on" onSubmit={onSubmit}>
            <Form.Item htmlFor="login_username" label="Логин" layout="vertical" required>
              <input
                ref={usernameInput}
                id="login_username"
                name="username"
                autoComplete="username"
                autoCapitalize="none"
                spellCheck={false}
                required
                style={loginInputStyle}
              />
            </Form.Item>
            <Form.Item htmlFor="login_password" label="Пароль" layout="vertical" required>
              <Space.Compact block>
                <input
                  id="login_password"
                  name="password"
                  type={showPassword ? "text" : "password"}
                  autoComplete="current-password"
                  spellCheck={false}
                  required
                  style={{ ...loginInputStyle, minWidth: 0 }}
                />
                <Button htmlType="button" aria-controls="login_password" aria-pressed={showPassword}
                  onClick={() => setShowPassword(value => !value)}>
                  {showPassword ? "Скрыть" : "Показать"}
                </Button>
              </Space.Compact>
            </Form.Item>
            <Button type="primary" htmlType="submit" block loading={loading}>
              Войти
            </Button>
            <Button
              type="link"
              block
              style={{ marginTop: 8 }}
              onClick={() => {
                setForgotLogin(usernameInput.current?.value ?? "");
                setShowPassword(false);
                setError(null);
                setForgot(true);
              }}
            >
              Забыли пароль?
            </Button>
          </form>
        ) : forgotSent ? (
          <>
            <Alert
              type="success"
              showIcon
              title="Заявка отправлена администратору"
              description="Он сбросит пароль и передаст вам временный. При входе с ним система попросит задать свой."
              style={{ marginBottom: 16 }}
            />
            <Button block onClick={backToLogin}>
              Ко входу
            </Button>
          </>
        ) : (
          <Form layout="vertical" autoComplete="off" onFinish={onForgot} initialValues={{ username: forgotLogin }}>
            <Typography.Paragraph type="secondary">
              Введите логин — администратор получит заявку на сброс пароля и выдаст вам временный.
            </Typography.Paragraph>
            <Form.Item name="username" label="Логин" rules={[{ required: true, message: "Введите логин" }]}>
              <Input autoComplete="off" autoCapitalize="none" spellCheck={false} autoFocus />
            </Form.Item>
            <Button type="primary" htmlType="submit" block loading={loading}>
              Отправить заявку
            </Button>
            <Button type="link" block style={{ marginTop: 8 }} onClick={backToLogin}>
              Ко входу
            </Button>
          </Form>
        )}
      </Card>
    </div>
  );
}
