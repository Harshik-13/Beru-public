import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { Lock, LogOut, ShieldCheck, Unplug } from "lucide-react";
import { AppShell } from "../components/AppShell";
import { PortalStatusBadge } from "../components/StatusBadge";
import { api, ApiError } from "../lib/api";
import { useAuth } from "../lib/auth";
import { formatRelativeTime } from "../lib/format";
import type { PortalStatusResponse } from "../lib/types";

export function SettingsPage() {
  const { user, refresh, logout } = useAuth();
  const navigate = useNavigate();

  const [portal, setPortal] = useState<PortalStatusResponse | null>(null);
  const [portalStatusErr, setPortalStatusErr] = useState<string | null>(null);
  const [rollNumber, setRollNumber] = useState("");
  const [password, setPassword] = useState("");
  const [connecting, setConnecting] = useState(false);
  const [disconnecting, setDisconnecting] = useState(false);
  const [portalMsg, setPortalMsg] = useState<string | null>(null);
  const [portalErr, setPortalErr] = useState<string | null>(null);

  const [target, setTarget] = useState(user?.attendance_target ?? 75);
  const [targetMsg, setTargetMsg] = useState<string | null>(null);
  const [logoutErr, setLogoutErr] = useState<string | null>(null);
  const statusSeq = useRef(0);

  const loadPortalStatus = useCallback(async () => {
    const seq = ++statusSeq.current;
    try {
      const next = await api.getPortalStatus();
      if (seq !== statusSeq.current) return;
      setPortal(next);
      setPortalStatusErr(null);
    } catch {
      if (seq !== statusSeq.current) return;
      setPortalStatusErr("Could not load portal connection status.");
    }
  }, []);

  useEffect(() => {
    void loadPortalStatus();
  }, [loadPortalStatus]);

  useEffect(() => {
    if (user?.attendance_target) setTarget(user.attendance_target);
  }, [user?.attendance_target]);

  const handleConnect = async (e: FormEvent) => {
    e.preventDefault();
    if (disconnecting) return;
    setConnecting(true);
    setPortalMsg(null);
    setPortalErr(null);
    try {
      const res = await api.connectPortal(rollNumber.trim(), password);
      setPassword(""); // Clear password from memory immediately
      setRollNumber("");
      setPortalMsg(res.message);
      await loadPortalStatus();
    } catch (err) {
      setPassword(""); // Clear password on failure too
      setPortalErr(
        err instanceof ApiError
          ? err.errorCode === "IDENTITY_VERIFICATION_REQUIRED"
            ? "Pilot portal identity is not yet verified by admin."
            : err.errorCode === "IDENTITY_MISMATCH"
              ? "Roll number does not match the verified identity for this account."
              : err.errorCode === "INVALID_CREDENTIALS"
                ? "Doctus rejected those credentials. Existing valid connection was preserved."
                : err.message
          : "Could not connect to the college portal.",
      );
    } finally {
      setConnecting(false);
    }
  };

  const handleDisconnect = async () => {
    if (connecting) return;
    setDisconnecting(true);
    setPortalMsg(null);
    setPortalErr(null);
    try {
      await api.disconnectPortal();
      setPortalMsg("College portal disconnected. Your last synced attendance snapshot is preserved.");
      await loadPortalStatus();
    } catch (err) {
      setPortalErr(err instanceof ApiError ? err.message : "Could not disconnect portal.");
    } finally {
      setDisconnecting(false);
    }
  };

  const handleSaveTarget = async (e: FormEvent) => {
    e.preventDefault();
    setTargetMsg(null);
    try {
      await api.updateTarget(target);
      await refresh();
      setTargetMsg("Attendance target updated.");
    } catch {
      setTargetMsg("Could not update target.");
    }
  };

  const handleLogout = async () => {
    setLogoutErr(null);
    try {
      await logout();
      navigate("/login", { replace: true });
    } catch (err) {
      setLogoutErr(
        err instanceof ApiError
          ? `Could not log out (${err.errorCode}). Your session is still active — please retry.`
          : "Could not log out. Your session is still active — please retry.",
      );
    }
  };

  return (
    <AppShell title="Settings">
      <div className="space-y-4">
        {/* Google Account */}
        <section className="rounded-[8px] border border-outline-variant bg-surface-container-lowest p-4">
          <div className="flex items-start justify-between gap-2">
            <div>
              <p className="text-xs font-semibold uppercase tracking-wide text-on-surface-variant">
                Google account
              </p>
              <p className="mt-1 text-sm font-semibold text-on-surface">
                {user?.display_name ?? "Student"}
              </p>
              <p className="tabular-nums-mono text-xs text-on-surface-variant">
                {user?.email_masked ?? "—"}
              </p>
            </div>
            <span className="inline-flex items-center gap-1 rounded-full bg-success-container px-2.5 py-0.5 text-xs font-semibold text-on-success-container">
              <ShieldCheck className="h-3.5 w-3.5" />
              Verified
            </span>
          </div>
        </section>

        {/* Doctus Portal Connection */}
        <section className="rounded-[8px] border border-outline-variant bg-surface-container-lowest p-4">
          <div className="flex items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-on-surface">
                Doctus college portal
              </h2>
              <p className="mt-0.5 text-xs text-on-surface-variant">
                {portal?.last_successful_sync_at
                  ? formatRelativeTime(portal.last_successful_sync_at)
                  : "Not synced yet"}
              </p>
            </div>
            {portal ? (
              <PortalStatusBadge state={portal.state} />
            ) : portalStatusErr ? (
              <span className="rounded-full bg-error-container px-2.5 py-0.5 text-xs font-semibold text-on-error-container">
                Status unavailable
              </span>
            ) : (
              <span className="rounded-full bg-surface-container-high px-2.5 py-0.5 text-xs font-semibold text-on-surface-variant">
                Loading...
              </span>
            )}
          </div>
          {portalStatusErr && (
            <p className="mt-2 text-xs text-error">{portalStatusErr}</p>
          )}

          <form onSubmit={handleConnect} className="mt-4 space-y-3" autoComplete="off">
            <div>
              <label htmlFor="roll-number" className="block text-xs font-semibold text-on-surface-variant">
                Roll number
              </label>
              <input
                id="roll-number"
                type="text"
                value={rollNumber}
                onChange={(e) => setRollNumber(e.target.value)}
                placeholder="e.g. 25071A0001"
                required
                autoComplete="off"
                className="tabular-nums-mono mt-1 w-full rounded-[8px] border border-outline-variant bg-surface px-3 py-2 text-sm text-on-surface focus:border-primary focus:outline-none"
              />
            </div>

            <div>
              <label htmlFor="portal-password" className="block text-xs font-semibold text-on-surface-variant">
                Portal password
              </label>
              <input
                id="portal-password"
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
                autoComplete="new-password"
                className="mt-1 w-full rounded-[8px] border border-outline-variant bg-surface px-3 py-2 text-sm text-on-surface focus:border-primary focus:outline-none"
              />
            </div>

            <div className="flex items-start gap-2 text-xs text-on-surface-variant">
              <Lock className="mt-0.5 h-3.5 w-3.5 shrink-0 text-secondary" />
              <span>
                Submitted directly to Beru over HTTPS and encrypted at rest. Never stored in the browser or sent to AI.
              </span>
            </div>

            {portalMsg && (
              <div className="rounded-[8px] border border-success/30 bg-success-container px-3 py-2 text-xs text-on-success-container">
                {portalMsg}
              </div>
            )}
            {portalErr && (
              <div className="rounded-[8px] border border-error/30 bg-error-container px-3 py-2 text-xs text-on-error-container">
                {portalErr}
              </div>
            )}

            <div className="flex flex-wrap gap-2 pt-1">
              <button
                type="submit"
                disabled={connecting || disconnecting}
                className="flex-1 rounded-[8px] bg-primary px-4 py-2.5 text-sm font-semibold text-on-primary transition-colors duration-100 hover:bg-primary-container disabled:opacity-60"
              >
                {connecting
                  ? "Connecting..."
                  : portal?.state === "CONNECTED"
                    ? "Reconnect Portal"
                    : "Connect Portal"}
              </button>
              {portal && portal.state !== "NOT_CONNECTED" && (
                <button
                  type="button"
                  onClick={handleDisconnect}
                  disabled={connecting || disconnecting}
                  className="inline-flex items-center gap-1.5 rounded-[8px] border border-outline-variant bg-surface px-3.5 py-2.5 text-sm font-semibold text-on-surface transition-colors duration-100 hover:bg-error-container hover:text-on-error-container disabled:opacity-60"
                >
                  <Unplug className="h-4 w-4" />
                  <span>{disconnecting ? "Disconnecting..." : "Disconnect"}</span>
                </button>
              )}
            </div>
          </form>
        </section>

        {/* Attendance Target */}
        <section className="rounded-[8px] border border-outline-variant bg-surface-container-lowest p-4">
          <form onSubmit={handleSaveTarget} className="space-y-3">
            <div className="flex items-center justify-between gap-2">
              <label htmlFor="pref-target" className="text-sm font-semibold text-on-surface">
                Attendance target (%)
              </label>
              <input
                id="pref-target"
                type="number"
                min={1}
                max={100}
                value={target}
                onChange={(e) => setTarget(Number(e.target.value))}
                className="tabular-nums-mono w-20 rounded-[8px] border border-outline-variant bg-surface px-2.5 py-1.5 text-right text-sm text-on-surface focus:border-primary focus:outline-none"
              />
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs text-on-surface-variant">{targetMsg ?? "Default: 75%"}</span>
              <button
                type="submit"
                className="rounded-[8px] border border-outline-variant bg-surface-container-low px-3.5 py-1.5 text-xs font-semibold text-on-surface hover:bg-surface-container"
              >
                Save target
              </button>
            </div>
          </form>
        </section>

        {/* Log Out */}
        {logoutErr && (
          <div
            role="alert"
            className="rounded-[8px] border border-error/30 bg-error-container px-3 py-2 text-xs text-on-error-container"
          >
            {logoutErr}
          </div>
        )}
        <button
          type="button"
          onClick={handleLogout}
          className="flex w-full items-center justify-center gap-2 rounded-[8px] border border-outline-variant bg-surface-container-lowest px-4 py-3 text-sm font-semibold text-error transition-colors duration-100 hover:bg-error-container"
        >
          <LogOut className="h-4 w-4" />
          <span>{logoutErr ? "Retry Log Out" : "Log Out"}</span>
        </button>
      </div>
    </AppShell>
  );
}
