import type { ReactNode } from "react";
import { Alert } from "antd";

export function InfoBanner({
  type = "info",
  children,
  message,
  showIcon = true,
}: {
  type?: "info" | "warning" | "error" | "success";
  children?: ReactNode;
  message?: ReactNode;
  showIcon?: boolean;
}) {
  return <Alert type={type} showIcon={showIcon} message={message ?? children} />;
}
