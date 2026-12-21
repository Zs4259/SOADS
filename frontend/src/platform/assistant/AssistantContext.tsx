import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import type { ModuleDef } from "../module";

interface AssistantContextValue {
  isOpen: boolean;
  open: () => void;
  close: () => void;
  openWithBrief: () => void;
  briefTrigger: number;
  modules: ModuleDef[];
}

const AssistantContext = createContext<AssistantContextValue | null>(null);

export function AssistantProvider({
  modules,
  children,
}: {
  modules: ModuleDef[];
  children: ReactNode;
}) {
  const [isOpen, setIsOpen] = useState(false);
  const [briefTrigger, setBriefTrigger] = useState(0);
  const open = useCallback(() => setIsOpen(true), []);
  const close = useCallback(() => setIsOpen(false), []);
  const openWithBrief = useCallback(() => {
    setIsOpen(true);
    setBriefTrigger((n) => n + 1);
  }, []);
  const value = useMemo<AssistantContextValue>(
    () => ({ isOpen, open, close, openWithBrief, briefTrigger, modules }),
    [isOpen, open, close, openWithBrief, briefTrigger, modules],
  );
  return <AssistantContext.Provider value={value}>{children}</AssistantContext.Provider>;
}

export function useAssistant(): AssistantContextValue {
  const ctx = useContext(AssistantContext);
  if (!ctx) throw new Error("useAssistant 必须在 AssistantProvider 内使用");
  return ctx;
}
