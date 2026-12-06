import React, { useState } from "react";

interface LoginOverlayProps {
  passwordConfigured: boolean;
  tokenConfigured: boolean;
  error: string | null;
  loading: boolean;
  onSubmit: (password: string) => Promise<void> | void;
  onClearError?: () => void;
}

export const LoginOverlay: React.FC<LoginOverlayProps> = ({
  passwordConfigured,
  tokenConfigured,
  error,
  loading,
  onSubmit,
  onClearError,
}) => {
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!password || loading) return;
    await onSubmit(password);
  };

  return (
    <div className="login-overlay" role="dialog" aria-modal="true" aria-labelledby="login-overlay-title">
      <div className="login-card">
        <div className="login-card-header">
          <div className="brand">
            <div className="brand-mark" aria-hidden="true">
              M
            </div>
            <h1>Meridian</h1>
          </div>
          <span className="login-lock-badge" id="login-lock-badge">
            <svg
              width="12"
              height="12"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <rect x="3" y="11" width="18" height="11" rx="2" ry="2" />
              <path d="M7 11V7a5 5 0 0 1 10 0v4" />
            </svg>
            OPERATOR LOCKED
          </span>
        </div>

        <div className="login-card-intro">
          <h2 id="login-overlay-title" className="login-title">
            Operator Authentication Required
          </h2>
          <p className="login-subtitle">
            Autonomous execution, portfolio telemetry, and broker controls are protected. Enter the operator password
            to unlock this terminal session.
          </p>
        </div>

        {!passwordConfigured && tokenConfigured && (
          <div className="login-token-hint">
            <span className="tag tag-amber">BEARER TOKEN MODE</span>
            <span>
              <code>MERIDIAN_AUTH_TOKEN</code> is active without <code>MERIDIAN_AUTH_PASSWORD</code>. Set an operator
              password in environment or vault to enable browser password login.
            </span>
          </div>
        )}

        {error && (
          <div id="login-error-banner" className="notice-banner error login-error" role="alert">
            <span>{error}</span>
            {onClearError && (
              <button type="button" className="btn btn-sm" onClick={onClearError} aria-label="Dismiss error">
                ×
              </button>
            )}
          </div>
        )}

        <form className="login-form" onSubmit={handleSubmit}>
          <div className="field-group">
            <label htmlFor="login-password-input">Operator Password</label>
            <div className="secret-input-wrap">
              <input
                id="login-password-input"
                type={showPassword ? "text" : "password"}
                value={password}
                onChange={(e) => {
                  setPassword(e.target.value);
                  if (error && onClearError) onClearError();
                }}
                autoComplete="current-password"
                autoFocus
                placeholder="Enter operator password..."
                disabled={loading}
                required
              />
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setShowPassword((v) => !v)}
                disabled={loading}
                aria-label={showPassword ? "Hide password" : "Show password"}
              >
                {showPassword ? "Hide" : "Show"}
              </button>
            </div>
          </div>

          <button
            id="btn-login-submit"
            type="submit"
            className="btn btn-primary login-submit-btn"
            disabled={loading || password.trim().length === 0}
          >
            {loading ? "Verifying Session..." : "Unlock Terminal"}
          </button>
        </form>

        <div className="login-footer">
          <span className="mono">HttpOnly signed cookie · WebSocket session guard</span>
        </div>
      </div>
    </div>
  );
};
