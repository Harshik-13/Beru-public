import { ShieldCheck, Calculator } from "lucide-react";
import { useSearchParams } from "react-router-dom";

const ERROR_MESSAGES: Record<string, string> = {
  oidc_cancelled: "Sign-in was cancelled. Please try again.",
  not_authorized: "This Google account is not enabled for the private alpha.",
  oidc_domain_rejected: "Please sign in with your institutional VNR VJIET Google Workspace account.",
  account_disabled: "This account is currently disabled.",
  account_conflict: "This email is already linked to a different Google identity.",
  oidc_unavailable: "Google sign-in is temporarily unavailable. Please try again shortly.",
};

export function LoginPage() {
  const [params] = useSearchParams();
  const errorCode = params.get("error");
  const errorMessage = errorCode
    ? Object.prototype.hasOwnProperty.call(ERROR_MESSAGES, errorCode)
      ? ERROR_MESSAGES[errorCode]
      : "Sign-in could not be completed. Please try again."
    : null;

  return (
    <div className="flex min-h-screen flex-col items-center justify-center bg-surface px-4 py-10">
      <div className="w-full max-w-sm rounded-[8px] border border-outline-variant bg-surface-container-lowest p-6">
        <div className="mb-6 flex items-center gap-2">
          <span className="font-display text-3xl tracking-tight text-on-surface">
            Beru
          </span>
          <span className="rounded-[4px] bg-surface-variant px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-primary">
            Alpha
          </span>
        </div>

        <h1 className="font-display text-2xl leading-tight text-on-surface">
          College attendance, calm and exact.
        </h1>
        <p className="mt-2 text-sm text-on-surface-variant">
          Sign in with your VNR VJIET Google Workspace account to view your attendance dashboard, safe bunks, and calculator.
        </p>

        {errorMessage && (
          <div
            role="alert"
            className="mt-4 rounded-[8px] border border-error/30 bg-error-container px-3 py-2.5 text-sm text-on-error-container"
          >
            {errorMessage}
          </div>
        )}

        <a
          href="/api/v1/auth/google/login"
          className="mt-6 flex w-full items-center justify-center gap-2.5 rounded-[8px] bg-primary px-4 py-3 text-sm font-semibold text-on-primary transition-colors duration-100 hover:bg-primary-container"
        >
          <span>Continue with Google</span>
        </a>

        <div className="mt-6 space-y-3 border-t border-outline-variant pt-5 text-xs text-on-surface-variant">
          <div className="flex items-start gap-2.5">
            <Calculator className="mt-0.5 h-4 w-4 shrink-0 text-secondary" />
            <span>
              All attendance percentages, safe bunks, and recovery counts are calculated deterministically on the backend.
            </span>
          </div>
          <div className="flex items-start gap-2.5">
            <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-secondary" />
            <span>
              Your college portal password is never sent to Google or any AI provider.
            </span>
          </div>
        </div>
      </div>

      <p className="mt-6 text-center text-xs text-on-surface-variant">
        Beru V1 · Private Alpha · VNR VJIET
      </p>
    </div>
  );
}
