import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { api, ApiError, setCsrfToken } from "./api";
import type { AuthMe } from "./types";

interface AuthContextValue {
  user: AuthMe | null;
  loading: boolean;
  refresh: () => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AuthMe | null>(null);
  const [loading, setLoading] = useState(true);
  // Monotonic counter prevents an older in-flight refresh from restoring state after logout.
  const authEpoch = useRef(0);

  const refresh = useCallback(async () => {
    const epoch = authEpoch.current;
    try {
      const me = await api.getMe();
      if (epoch !== authEpoch.current) return;
      setUser(me);
    } catch (err) {
      if (epoch !== authEpoch.current) return;
      if (err instanceof ApiError && err.status === 401) {
        setUser(null);
        setCsrfToken(null);
      }
      // Preserve existing user state on transient network / 5xx failures.
    } finally {
      if (epoch === authEpoch.current) {
        setLoading(false);
      }
    }
  }, []);

  const logout = useCallback(async () => {
    try {
      await api.logout();
    } catch (err) {
      // Only treat 401 as already signed out; keep local state if server session may still be active.
      if (!(err instanceof ApiError && err.status === 401)) {
        throw err;
      }
    }
    authEpoch.current += 1;
    setUser(null);
    setCsrfToken(null);
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  return (
    <AuthContext.Provider value={{ user, loading, refresh, logout }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}
