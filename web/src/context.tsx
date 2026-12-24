import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { api, type Meta, type Permission, type Question, type SignInRequest } from "./api";
import { useLiveEvents, useOnReconnect } from "./live";

interface AppState {
  meta: Meta | null;
  metaError: string | null;
  reloadMeta: () => void;
  permissions: Permission[];
  questions: Question[];
  signins: SignInRequest[];
  refreshPending: () => void;
}

const AppContext = createContext<AppState | null>(null);

export function AppProvider({ children }: { children: ReactNode }) {
  const [meta, setMeta] = useState<Meta | null>(null);
  const [metaError, setMetaError] = useState<string | null>(null);
  const [permissions, setPermissions] = useState<Permission[]>([]);
  const [questions, setQuestions] = useState<Question[]>([]);
  const [signins, setSignins] = useState<SignInRequest[]>([]);

  const reloadMeta = useCallback(() => {
    api.meta().then(
      (m) => {
        setMeta(m);
        setMetaError(null);
      },
      (e: Error) => setMetaError(e.message),
    );
  }, []);

  const refreshPending = useCallback(() => {
    api.permissions("pending").then(setPermissions, () => undefined);
    api.questions("pending").then(setQuestions, () => undefined);
    api.signinRequests().then(setSignins, () => undefined);
  }, []);

  useEffect(() => {
    reloadMeta();
    refreshPending();
    const timer = window.setInterval(refreshPending, 30000);
    return () => window.clearInterval(timer);
  }, [reloadMeta, refreshPending]);

  useLiveEvents((event) => {
    if (event.type === "permission.request") {
      setPermissions((list) => (list.some((p) => p.id === event.permission.id) ? list : [event.permission, ...list]));
    } else if (event.type === "permission.answered") {
      setPermissions((list) => list.filter((p) => p.id !== event.permission_id));
    } else if (event.type === "question") {
      setQuestions((list) => (list.some((q) => q.id === event.question.id) ? list : [event.question, ...list]));
    } else if (event.type === "question.answered") {
      setQuestions((list) => list.filter((q) => q.id !== event.question_id));
    } else if (event.type === "signin.request") {
      setSignins((list) => (list.some((r) => r.id === event.request.id) ? list : [event.request, ...list]));
    } else if (event.type === "signin.answered") {
      setSignins((list) => list.filter((r) => r.id !== event.request_id));
    } else if (event.type === "run.status") {
      // Leaving a waiting state means a question or permission was settled (or expired).
      refreshPending();
    }
  });
  useOnReconnect(() => {
    refreshPending();
    reloadMeta();
  });

  const value = useMemo(
    () => ({ meta, metaError, reloadMeta, permissions, questions, signins, refreshPending }),
    [meta, metaError, reloadMeta, permissions, questions, signins, refreshPending],
  );
  return <AppContext.Provider value={value}>{children}</AppContext.Provider>;
}

export function useApp(): AppState {
  const value = useContext(AppContext);
  if (!value) throw new Error("useApp must be used inside AppProvider");
  return value;
}
