import { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Code,
  Drawer,
  MantineProvider,
  Stack,
  Text,
  UnstyledButton,
} from "@mantine/core";
import "@mantine/core/styles.css";
import {
  createAdapter,
  normalizeError,
  type ApiError,
  type Health,
  type Status,
} from "./api/client";
import { StatusController } from "./api/status-controller";

import { AppLayout } from "./workspace/AppLayout";
import { Library } from "./workspace/Library";
import { createMockWorkspace, desktopWorkspace } from "./api/workspace";
import { desktopRecovery } from "./workspace/recovery";
import { isTauri } from "@tauri-apps/api/core";
import { theme } from "./theme";
import "./workspace/layout.css";

const phaseNames = {
  starting: "正在启动",
  ready: "后端就绪",
  recovering: "正在恢复",
  failed: "后端不可用",
  stopping: "正在停止",
};
const adapter = createAdapter();
const mockMode = import.meta.env.DEV && !("__TAURI_INTERNALS__" in window);
const fixture =
  import.meta.env.DEV &&
  new URLSearchParams(window.location.search).has("editor-fixture");
const workspace =
  mockMode && !fixture ? createMockWorkspace() : desktopWorkspace;
const recovery =
  isTauri() &&
  (!import.meta.env.DEV ||
    ("__TAURI_INTERNALS__" in window &&
      typeof window.__TAURI_INTERNALS__ === "object" &&
      window.__TAURI_INTERNALS__ !== null &&
      "metadata" in window.__TAURI_INTERNALS__))
    ? desktopRecovery
    : undefined;
export default function App() {
  const [status, setStatus] = useState<Status | null>(null);
  const [result, setResult] = useState<Health | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const [diagnosticsOpen, setDiagnosticsOpen] = useState(false);
  const controllerRef = useRef<StatusController | null>(null);
  useEffect(() => {
    const controller = new StatusController(adapter, (next) => {
      setStatus(next);
      setResult(null);
    });
    controllerRef.current = controller;
    controller.start();
    const onPageHide = () => controller.stop();
    window.addEventListener("pagehide", onPageHide);
    return () => {
      window.removeEventListener("pagehide", onPageHide);
      controller.stop();
      if (controllerRef.current === controller) controllerRef.current = null;
    };
  }, []);
  async function check() {
    const controller = controllerRef.current;
    if (!controller) return;
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const value = await controller.check();
      if (controllerRef.current === controller) setResult(value);
    } catch (value) {
      if (controllerRef.current === controller) setError(normalizeError(value));
    } finally {
      if (controllerRef.current === controller) setBusy(false);
    }
  }
  const phase = status?.phase ?? "starting";
  const statusBar = (
    <footer className="status-bar">
      <div
        className="status-indicator"
        data-phase={phase}
        role="status"
        title={status?.message}
      >
        <span className="status-dot" aria-hidden="true" />
        <span className="ellipsis">
          {mockMode ? "浏览器开发模式 · Mock" : phaseNames[phase]}
        </span>
      </div>
      <UnstyledButton
        className="status-action"
        aria-haspopup="dialog"
        aria-expanded={diagnosticsOpen}
        onClick={() => setDiagnosticsOpen(true)}
      >
        系统诊断
      </UnstyledButton>
    </footer>
  );
  return (
    <MantineProvider theme={theme} forceColorScheme="light">
      {fixture ? (
        <AppLayout editable={phase === "ready"} statusBar={statusBar} />
      ) : (
        <Library
          api={workspace}
          recoveryStore={recovery}
          status={status}
          statusBar={statusBar}
        />
      )}
      <Drawer
        opened={diagnosticsOpen}
        onClose={() => setDiagnosticsOpen(false)}
        title="系统诊断"
        position="right"
        size={380}
        closeButtonProps={{ "aria-label": "关闭系统诊断" }}
        transitionProps={{ duration: 0 }}
      >
        <Stack gap="md">
          <Text size="sm">{mockMode ? "浏览器模拟环境" : "桌面运行环境"}</Text>
          <Text size="sm">{status?.message ?? "正在同步状态"}</Text>
          <Button onClick={() => void check()} loading={busy} data-autofocus>
            检查连接
          </Button>
          {result && (
            <Alert color="green">
              连接成功，后端请求 ID：<Code>{result.request_id}</Code>
            </Alert>
          )}
          {error && (
            <Alert color="red" title="连接检查失败">
              错误：{error.code}{" "}
              {error.http_status ? `(HTTP ${error.http_status})` : ""}
            </Alert>
          )}
        </Stack>
      </Drawer>
    </MantineProvider>
  );
}
