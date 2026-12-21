import { type ReactNode, useEffect, useRef, useState } from "react";
import { Modal, Alert, Button, Input } from "antd";
import { Html5Qrcode } from "html5-qrcode";
import { cameraAvailabilityError } from "../utils/cameraAvailability";
import { triggerScanFeedback } from "../utils/feedback";

interface QrScanModalProps {
  open: boolean;
  onClose: () => void;
  onScan: (decodedText: string) => void | boolean;
  title?: string;
  continuous?: boolean;
  children?: ReactNode;
}

export default function QrScanModal({
  open,
  onClose,
  onScan,
  title = "Сканирование QR-кода камерой",
  continuous = false,
  children,
}: QrScanModalProps) {
  const [manualCode, setManualCode] = useState("");
  const qrRegionId = "html5qr-code-full-region";
  const scannerRef = useRef<Html5Qrcode | null>(null);
  const lastCode = useRef("");
  const latestHandler = useRef(onScan);
  useEffect(() => { latestHandler.current = onScan; }, [onScan]);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  // Запускаем камеру не по факту open=true, а по afterOpenChange(true) —
  // AntD Modal монтирует содержимое (div#qrRegionId) через свою анимацию
  // открытия/портал, готовое сразу после commit React-рендера не
  // гарантировано; Html5Qrcode ищет элемент по id синхронно в конструкторе
  // и падал с "HTML Element with id=... not found", если запускался
  // слишком рано — то самое "сканирование не работает" у операторов на
  // планшетах. afterOpenChange вызывается уже после
  // завершения анимации открытия, элемент к этому моменту точно в DOM.
  const startScanner = () => {
    const unavailable = cameraAvailabilityError();
    setErrorMessage(unavailable);
    if (unavailable) return;
    const el = document.getElementById(qrRegionId);
    if (!el) return;

    const html5Qrcode = new Html5Qrcode(qrRegionId);
    scannerRef.current = html5Qrcode;

    const config = { fps: 10, qrbox: { width: 250, height: 250 } };

    lastCode.current = "";
    const handleDecoded = (decodedText: string) => {
      if (decodedText === lastCode.current || latestHandler.current(decodedText) === false) return;
      lastCode.current = decodedText;
      if (continuous) return;
      triggerScanFeedback(true);
      if (scannerRef.current && scannerRef.current.isScanning) {
        scannerRef.current.stop().catch(() => {});
      }
      onClose();
    };

    html5Qrcode.start({ facingMode: "environment" }, config, handleDecoded, () => {}).catch((err) => {
      console.warn("Camera start environment failed, trying default camera...", err);
      html5Qrcode
        .start({ facingMode: "user" }, config, handleDecoded, () => {})
        .catch(() => {
          setErrorMessage("Не удалось получить доступ к камере. Проверьте разрешения в браузере.");
        });
    });
  };

  const stopScanner = () => {
    if (scannerRef.current && scannerRef.current.isScanning) {
      scannerRef.current.stop().catch(() => {});
    }
    scannerRef.current = null;
  };

  useEffect(() => stopScanner, []);

  const handleClose = () => {
    stopScanner();
    onClose();
  };

  const submitManual = () => {
    const code = manualCode.trim();
    if (!code) return;
    if (onScan(code) === false) return;
    if (continuous) {
      setManualCode("");
      return;
    }
    stopScanner();
    onClose();
  };

  return (
    <Modal
      open={open}
      onCancel={handleClose}
      afterOpenChange={(visible) => {
        if (visible) startScanner();
        else {
          stopScanner();
          setManualCode("");
        }
      }}
      footer={[
        <Input key="manual" value={manualCode} onChange={(event) => setManualCode(event.target.value)}
          onPressEnter={submitManual} placeholder="Номер или содержимое QR" aria-label="Номер или содержимое QR"
          style={{ marginBottom: 8 }} />,
        <Button key="submit" type="primary" disabled={!manualCode.trim()} onClick={submitManual}>Найти</Button>,
        <Button key="close" onClick={handleClose}>
          Отмена
        </Button>,
      ]}
      title={title}
      destroyOnHidden
    >
      {errorMessage ? (
        <Alert message={errorMessage} type="error" showIcon style={{ marginBottom: 16 }} />
      ) : (
        <Alert
          message="Наведите камеру планшета/устройства на QR-код"
          type="info"
          showIcon
          style={{ marginBottom: 16 }}
        />
      )}
      <div id={qrRegionId} style={{ width: "100%", borderRadius: 8, overflow: "hidden", minHeight: errorMessage ? 0 : 280 }} />
      {children}
    </Modal>
  );
}
