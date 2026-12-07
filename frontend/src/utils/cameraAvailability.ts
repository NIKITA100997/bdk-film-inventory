export function cameraAvailabilityError(): string | null {
  if (!window.isSecureContext) return "Камера доступна при подключении по HTTPS. Введите номер вручную.";
  if (!navigator.mediaDevices?.getUserMedia) return "Браузер не предоставляет доступ к камере. Введите номер вручную.";
  return null;
}
