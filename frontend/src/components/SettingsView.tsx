import React, { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api/client";
import type {
  NotificationLogEntry,
  NotificationStatus,
  SettingVariable,
  SettingsPayload,
} from "../types/meridian";
import {
  CREDENTIAL_GROUPS,
  ENV_GROUPS,
  cleanNumberStr,
  fromDisplayNumber,
  resolveSettingMeta,
  toDisplayNumber,
  type SettingUiMeta,
  type SettingsGroupMeta,
  type SettingsWorkspace,
} from "../utils/settingsCatalog";

interface SettingsViewProps {
  onRefresh: () => Promise<void>;
  onNotify: (msg: string, isError?: boolean) => void;
}

type CredFilter = "all" | "brokers" | "ai" | "alerts";

function formatDefaultHint(v: SettingVariable, meta: SettingUiMeta): string {
  if (!v.default) return "";
  if (v.input_type === "boolean") return v.default === "1" ? "On" : "Off";
  if (meta.displayScale && meta.displayScale !== 1 && meta.unit) {
    return `${toDisplayNumber(v.default, meta.displayScale)}${meta.unit}`;
  }
  if (meta.unit) {
    return meta.unitPrefix ? `${meta.unit}${v.default}` : `${v.default} ${meta.unit}`;
  }
  return v.default;
}

export const SettingsView: React.FC<SettingsViewProps> = ({ onRefresh, onNotify }) => {
  const [payload, setPayload] = useState<SettingsPayload | null>(null);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [exactEdits, setExactEdits] = useState<Record<string, string>>({});
  const [workspace, setWorkspace] = useState<SettingsWorkspace>("environment");
  const [envSection, setEnvSection] = useState<string>("all");
  const [credFilter, setCredFilter] = useState<CredFilter>("all");
  const [search, setSearch] = useState("");
  const [saving, setSaving] = useState(false);
  const [generatedSecret, setGeneratedSecret] = useState<string | null>(null);
  const [revealedSecrets, setRevealedSecrets] = useState<Record<string, boolean>>({});
  const [openTipKey, setOpenTipKey] = useState<string | null>(null);
  const [probeResults, setProbeResults] = useState<Record<string, { text: string; ok?: boolean }>>({});
  const [notifStatus, setNotifStatus] = useState<NotificationStatus | null>(null);
  const [notifHistory, setNotifHistory] = useState<NotificationLogEntry[]>([]);
  const [testingNotif, setTestingNotif] = useState(false);
  const [showNotifLog, setShowNotifLog] = useState(false);

  // Custom variable creator state
  const [customKey, setCustomKey] = useState("");
  const [customValue, setCustomValue] = useState("");
  const [customSecret, setCustomSecret] = useState(true);
  const [customDesc, setCustomDesc] = useState("");

  const rootRef = useRef<HTMLDivElement | null>(null);

  const syncFromPayload = (data: SettingsPayload) => {
    setPayload(data);
    const nextDrafts: Record<string, string> = {};
    for (const v of data.variables) {
      nextDrafts[v.key] = v.value;
    }
    setDrafts(nextDrafts);
    setExactEdits({});
  };

  const loadNotifications = async () => {
    try {
      const [nst, nhist] = await Promise.all([api.getNotificationStatus(), api.getNotificationHistory(30)]);
      setNotifStatus(nst);
      setNotifHistory(nhist);
    } catch {
      // ignore if notifications inactive
    }
  };

  const loadSettings = async () => {
    try {
      const data = await api.getSettings();
      syncFromPayload(data);
      await loadNotifications();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load Settings Vault", true);
    }
  };

  useEffect(() => {
    void loadSettings();
  }, []);

  // Dismiss open mobile/desktop tap tooltip on outside click or Escape
  useEffect(() => {
    if (!openTipKey) return;
    const onDocDown = (ev: MouseEvent | TouchEvent) => {
      const target = ev.target as HTMLElement | null;
      if (target && target.closest(".info-tip-wrap")) return;
      setOpenTipKey(null);
    };
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setOpenTipKey(null);
    };
    document.addEventListener("mousedown", onDocDown);
    document.addEventListener("touchstart", onDocDown);
    window.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDocDown);
      document.removeEventListener("touchstart", onDocDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [openTipKey]);

  const variables = payload?.variables ?? [];
  const enriched = useMemo(
    () =>
      variables.map((v) => ({
        variable: v,
        meta: resolveSettingMeta(v),
      })),
    [variables]
  );

  const pendingChanges = useMemo(() => {
    const out: Array<{ key: string; value: string; is_secret: boolean; category: string }> = [];
    for (const v of variables) {
      const draft = drafts[v.key] ?? "";
      if (draft === v.value) continue;
      if (v.is_secret && draft.startsWith("••••")) continue;
      out.push({
        key: v.key,
        value: draft,
        is_secret: v.is_secret,
        category: v.category,
      });
    }
    return out;
  }, [variables, drafts]);

  const envItems = useMemo(() => enriched.filter((e) => e.meta.workspace === "environment"), [enriched]);
  const credItems = useMemo(() => enriched.filter((e) => e.meta.workspace === "credentials"), [enriched]);
  const customItems = useMemo(() => enriched.filter((e) => e.meta.workspace === "custom"), [enriched]);

  const isDirtyKey = (v: SettingVariable) => {
    const d = drafts[v.key] ?? "";
    if (d === v.value) return false;
    if (v.is_secret && d.startsWith("••••")) return false;
    return true;
  };

  const updateDraft = (key: string, nextVal: string) => {
    setDrafts((prev) => ({ ...prev, [key]: nextVal }));
  };

  const revertField = (v: SettingVariable) => {
    setDrafts((prev) => ({ ...prev, [v.key]: v.value }));
    setExactEdits((prev) => {
      const copy = { ...prev };
      delete copy[v.key];
      return copy;
    });
  };

  const handleSaveAll = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    if (pendingChanges.length === 0) {
      onNotify("No modified settings to save.");
      return;
    }
    setSaving(true);
    try {
      const res = await api.updateSettings(pendingChanges);
      syncFromPayload(res);
      await loadNotifications();
      await onRefresh();
      onNotify(`Saved ${res.updated_count ?? pendingChanges.length} setting(s) & hot-reloaded engine.`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to save settings", true);
    } finally {
      setSaving(false);
    }
  };

  const handleDiscardAll = () => {
    if (!payload) return;
    syncFromPayload(payload);
    onNotify("Reverted unsaved changes.");
  };

  const handleClearVar = async (v: SettingVariable) => {
    try {
      const res = await api.deleteSetting(v.key);
      syncFromPayload(res);
      await loadNotifications();
      await onRefresh();
      onNotify(`Reverted ${resolveSettingMeta(v).label} (${v.key}) to default.`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : `Failed to clear ${v.key}`, true);
    }
  };

  const handleGenerateWebhookSecret = async () => {
    try {
      const res = await api.generateWebhookSecret();
      syncFromPayload(res);
      setGeneratedSecret(res.generated_secret ?? null);
      await onRefresh();
      onNotify("Generated new encrypted TradingView webhook secret & reloaded handler.");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to generate webhook secret", true);
    }
  };

  const handleAddCustom = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!customKey.trim()) return;
    try {
      const res = await api.updateSettings([
        {
          key: customKey.trim(),
          value: customValue,
          is_secret: customSecret,
          category: "custom",
          description: customDesc.trim() || "Custom runtime variable",
        },
      ]);
      syncFromPayload(res);
      setCustomKey("");
      setCustomValue("");
      setCustomDesc("");
      await onRefresh();
      onNotify("Added custom variable to encrypted vault.");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to add custom variable", true);
    }
  };

  const handleProbeBroker = async (adapterId: string) => {
    try {
      const res = await api.checkAdapterHealth(adapterId);
      const ok = res.ok !== undefined ? Boolean(res.ok) : String(res.status ?? "").toLowerCase() === "connected";
      setProbeResults((prev) => ({
        ...prev,
        [adapterId]: {
          text: `${String(res.status ?? "checked")}${res.detail ? ` — ${String(res.detail)}` : ""}`,
          ok,
        },
      }));
    } catch (err) {
      setProbeResults((prev) => ({
        ...prev,
        [adapterId]: { text: err instanceof Error ? err.message : "probe failed", ok: false },
      }));
    }
  };

  const handleTestNotification = async () => {
    setTestingNotif(true);
    try {
      const res = await api.sendTestNotification();
      await loadNotifications();
      await onRefresh();
      onNotify(
        res.delivered
          ? `Test alert sent to: ${res.channels.join(", ")}`
          : "Logged local test alert (add channel credentials below for push delivery)"
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Test notification failed", true);
    } finally {
      setTestingNotif(false);
    }
  };

  const renderControl = (v: SettingVariable, meta: SettingUiMeta, stacked: boolean) => {
    const draft = drafts[v.key] ?? "";

    if (meta.control === "toggle") {
      const isOn = draft === "1" || draft.toLowerCase() === "true";
      return (
        <div className="oled-switch-row" style={{ justifyContent: stacked ? "space-between" : undefined }}>
          <span className="mono" style={{ fontSize: 11.5, color: isOn ? "var(--accent-emerald)" : "var(--text-muted)" }}>
            {isOn ? "Enabled" : "Disabled"}
          </span>
          <button
            id={`setting-input-${v.key}`}
            type="button"
            role="switch"
            aria-checked={isOn}
            aria-label={meta.label}
            className={`oled-switch ${isOn ? "on" : ""}`}
            onClick={() => updateDraft(v.key, isOn ? "0" : "1")}
          >
            <span className="oled-switch-thumb" />
          </button>
        </div>
      );
    }

    if (meta.control === "segmented") {
      const choices = meta.presets ?? v.options.map((o) => ({ label: o, value: o }));
      return (
        <div
          id={`setting-input-${v.key}`}
          className="seg-control"
          role="group"
          aria-label={meta.label}
          style={{ justifyContent: stacked ? "flex-start" : undefined }}
        >
          {choices.map((opt) => (
            <button
              key={opt.value}
              type="button"
              className={`seg-option ${draft === opt.value ? "active" : ""}`}
              onClick={() => updateDraft(v.key, opt.value)}
            >
              {opt.label}
            </button>
          ))}
        </div>
      );
    }

    if (meta.control === "select") {
      const choices = meta.presets ?? v.options.map((o) => ({ label: o, value: o }));
      return (
        <select
          id={`setting-input-${v.key}`}
          value={draft}
          onChange={(e) => updateDraft(v.key, e.target.value)}
        >
          {choices.map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
      );
    }

    if (meta.control === "slider") {
      const scale = meta.displayScale ?? 1;
      const minV = meta.min ?? 0;
      const maxV = meta.max ?? 100;
      const stepV = meta.step ?? 1;
      const numDisplay = toDisplayNumber(draft || v.default || "0", scale);
      const clampedForSlider = Math.max(minV, Math.min(maxV, numDisplay));
      const pct = maxV > minV ? ((clampedForSlider - minV) / (maxV - minV)) * 100 : 0;
      const exactStr = exactEdits[v.key] ?? cleanNumberStr(numDisplay);

      return (
        <div className="setting-control-col">
          <div className="slider-control">
            <input
              type="range"
              aria-label={`${meta.label} slider`}
              className="oled-range"
              min={minV}
              max={maxV}
              step={stepV}
              value={clampedForSlider}
              style={{ "--pct": `${Math.max(0, Math.min(100, pct)).toFixed(1)}%` } as React.CSSProperties}
              onChange={(e) => {
                const valNum = Number(e.target.value);
                setExactEdits((prev) => {
                  const copy = { ...prev };
                  delete copy[v.key];
                  return copy;
                });
                updateDraft(v.key, fromDisplayNumber(valNum, scale));
              }}
            />
            <div className="exact-input-wrap">
              {meta.unit && meta.unitPrefix && <span className="exact-unit">{meta.unit}</span>}
              <input
                id={`setting-input-${v.key}`}
                type="number"
                step="any"
                aria-label={`${meta.label} exact value`}
                value={exactStr}
                onChange={(e) => {
                  const rawText = e.target.value;
                  setExactEdits((prev) => ({ ...prev, [v.key]: rawText }));
                  if (rawText === "" || rawText === "-" || rawText.endsWith(".")) return;
                  const parsed = Number(rawText);
                  if (Number.isFinite(parsed)) {
                    updateDraft(v.key, fromDisplayNumber(parsed, scale));
                  }
                }}
                onBlur={() => {
                  setExactEdits((prev) => {
                    const copy = { ...prev };
                    delete copy[v.key];
                    return copy;
                  });
                }}
              />
              {meta.unit && !meta.unitPrefix && <span className="exact-unit">{meta.unit}</span>}
            </div>
          </div>
          {meta.presets && meta.presets.length > 0 && (
            <div className="preset-row">
              {meta.presets.map((p) => (
                <button
                  key={p.value}
                  type="button"
                  className={`preset-btn ${Number(draft) === Number(p.value) ? "active" : ""}`}
                  onClick={() => {
                    setExactEdits((prev) => {
                      const copy = { ...prev };
                      delete copy[v.key];
                      return copy;
                    });
                    updateDraft(v.key, p.value);
                  }}
                >
                  {p.label}
                </button>
              ))}
            </div>
          )}
        </div>
      );
    }

    if (meta.control === "preset_text") {
      return (
        <div className="setting-control-col">
          <input
            id={`setting-input-${v.key}`}
            type="text"
            value={draft}
            placeholder={meta.placeholder || v.default || "Unset"}
            onChange={(e) => updateDraft(v.key, e.target.value)}
          />
          {meta.presets && meta.presets.length > 0 && (
            <div className="preset-row">
              {meta.presets.map((p) => (
                <button
                  key={p.value}
                  type="button"
                  className={`preset-btn ${draft === p.value ? "active" : ""}`}
                  onClick={() => updateDraft(v.key, p.value)}
                >
                  {p.label}
                </button>
              ))}
            </div>
          )}
        </div>
      );
    }

    if (meta.control === "secret" || v.is_secret) {
      const revealed = Boolean(revealedSecrets[v.key]);
      const isMasked = draft.startsWith("••••");
      return (
        <div className="setting-control-col">
          <div className="secret-input-wrap">
            <input
              id={`setting-input-${v.key}`}
              type={revealed ? "text" : "password"}
              value={draft}
              autoComplete="off"
              placeholder={v.configured ? "Stored encrypted (type to replace)" : meta.placeholder || "Enter secret..."}
              onFocus={() => {
                if (isMasked) updateDraft(v.key, "");
              }}
              onChange={(e) => updateDraft(v.key, e.target.value)}
            />
            {!isMasked && (
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setRevealedSecrets((prev) => ({ ...prev, [v.key]: !prev[v.key] }))}
                title={revealed ? "Hide secret" : "Reveal typed secret"}
              >
                {revealed ? "Hide" : "Show"}
              </button>
            )}
            {v.key === "MERIDIAN_WEBHOOK_SECRET" && (
              <button
                id="btn-generate-webhook-secret"
                type="button"
                className="btn btn-sm btn-primary"
                onClick={handleGenerateWebhookSecret}
                title="Generate random 32-char HMAC secret"
              >
                Generate
              </button>
            )}
          </div>
        </div>
      );
    }

    return (
      <input
        id={`setting-input-${v.key}`}
        type="text"
        value={draft}
        placeholder={meta.placeholder || v.default || "Unset"}
        onChange={(e) => updateDraft(v.key, e.target.value)}
      />
    );
  };

  const renderSettingRow = (v: SettingVariable, meta: SettingUiMeta, stacked = false) => {
    const dirty = isDirtyKey(v);
    const tipOpen = openTipKey === v.key;
    const defHint = formatDefaultHint(v, meta);
    const sourceBadge =
      v.source === "vault"
        ? { text: "SAVED", cls: "tag-sky" }
        : v.source === "env"
          ? { text: "ENV", cls: "tag-emerald" }
          : v.source === "unset"
            ? { text: "UNSET", cls: "tag-muted" }
            : null;

    return (
      <div
        key={v.key}
        className={`setting-row ${stacked ? "setting-row-stacked" : ""} ${dirty ? "modified" : ""}`}
      >
        <div className="setting-label-col">
          <div className="setting-label-main">
            {dirty && <span className="setting-dirty-dot" title="Unsaved modification" />}
            <span className="setting-title">{meta.label}</span>

            <span className={`info-tip-wrap ${tipOpen ? "open" : ""}`}>
              <button
                type="button"
                id={`tip-btn-${v.key}`}
                className={`info-tip-btn ${tipOpen ? "active" : ""}`}
                aria-label={`About ${meta.label}`}
                aria-expanded={tipOpen}
                onClick={(e) => {
                  e.stopPropagation();
                  setOpenTipKey((prev) => (prev === v.key ? null : v.key));
                }}
              >
                ?
              </button>
              <div className="info-tip-popover" role="tooltip">
                <div>{v.description || "Runtime configuration variable."}</div>
                <div className="info-tip-meta">
                  <span>{v.key}</span>
                  {defHint && <span>Default: {defHint}</span>}
                  <span>Source: {v.source.toUpperCase()}</span>
                </div>
              </div>
            </span>
          </div>

          <div className="setting-badges">
            {v.is_secret && v.configured && <span className="tag tag-emerald">LOCKED</span>}
            {sourceBadge && (!v.is_secret || v.source === "vault" || v.source === "env") && (
              <span className={`tag ${sourceBadge.cls}`}>{sourceBadge.text}</span>
            )}
            {dirty && (
              <button type="button" className="btn btn-sm" onClick={() => revertField(v)} title="Undo edit">
                Undo
              </button>
            )}
            {v.source === "vault" && !dirty && (
              <button
                type="button"
                id={`clear-setting-${v.key}`}
                className="btn btn-sm btn-crimson"
                onClick={() => handleClearVar(v)}
                title={`Clear saved override for ${v.key}`}
              >
                Clear
              </button>
            )}
          </div>
        </div>

        <div className="setting-control-col">{renderControl(v, meta, stacked)}</div>
      </div>
    );
  };

  const renderGroupCard = (grp: SettingsGroupMeta, items: Array<{ variable: SettingVariable; meta: SettingUiMeta }>, stacked: boolean) => {
    const probe = grp.adapterId ? probeResults[grp.adapterId] : undefined;
    const anyConfigured = items.some((it) => it.variable.configured);

    return (
      <section key={grp.id} className="settings-section-card" style={{ marginBottom: stacked ? 0 : 12 }}>
        <div className="settings-section-head">
          <div>
            <div className="panel-title">{grp.title}</div>
            <div className="settings-section-sub">{grp.subtitle}</div>
          </div>
          {grp.adapterId && (
            <div className="row" style={{ gap: 6 }}>
              <span className={`tag mono ${anyConfigured ? "tag-emerald" : "tag-muted"}`}>
                {anyConfigured ? "CONFIGURED" : "SETUP NEEDED"}
              </span>
              <button
                type="button"
                id={`btn-probe-${grp.adapterId}`}
                className="btn btn-sm"
                onClick={() => handleProbeBroker(grp.adapterId!)}
              >
                Test Connection
              </button>
            </div>
          )}
        </div>
        {probe && (
          <div
            className="mono"
            style={{
              padding: "6px 12px",
              fontSize: 11,
              borderBottom: "1px solid var(--border-subtle)",
              color: probe.ok ? "var(--accent-emerald)" : "var(--accent-amber)",
              background: "var(--bg-inset)",
            }}
          >
            {probe.text}
          </div>
        )}
        <div>{items.map((it) => renderSettingRow(it.variable, it.meta, stacked))}</div>
      </section>
    );
  };

  const normalizedQuery = search.trim().toLowerCase();
  const searchMatches = useMemo(() => {
    if (!normalizedQuery) return [];
    return enriched.filter(({ variable: v, meta }) => {
      return (
        meta.label.toLowerCase().includes(normalizedQuery) ||
        v.key.toLowerCase().includes(normalizedQuery) ||
        v.label.toLowerCase().includes(normalizedQuery) ||
        v.description.toLowerCase().includes(normalizedQuery)
      );
    });
  }, [enriched, normalizedQuery]);

  const activeCredChannelsCount = notifStatus?.channels_count ?? 0;
  const configuredCredCount = credItems.filter((c) => c.variable.configured).length;
  const modifiedEnvCount = envItems.filter((e) => e.variable.source === "vault").length;

  return (
    <div ref={rootRef}>
      {/* Compact Security & Summary Strip */}
      <div className="kpi-strip">
        <div className="kpi-box">
          <div className="label">Vault Encryption</div>
          <div className="val pos">{payload?.vault_encrypted ? "FERNET AES-128" : "—"}</div>
        </div>
        <div className="kpi-box">
          <div className="label">Engine Tunings</div>
          <div className="val sky">{modifiedEnvCount} customized</div>
        </div>
        <div className="kpi-box">
          <div className="label">Configured Secrets</div>
          <div className="val">{configuredCredCount}/{credItems.length}</div>
        </div>
        <div className="kpi-box">
          <div className="label">Alert Channels</div>
          <div className={`val ${activeCredChannelsCount > 0 ? "pos" : ""}`}>{activeCredChannelsCount} live</div>
        </div>
        <div className="kpi-box">
          <div className="label">Custom Keys</div>
          <div className="val">{payload?.custom_count ?? 0}</div>
        </div>
      </div>

      {/* Top Workspace Separation Bar: Environment vs Credentials vs Custom */}
      <div className="settings-workspace-header">
        <div className="settings-workspace-tabs" role="tablist" aria-label="Settings Workspace">
          <button
            id="settings-tab-environment"
            type="button"
            role="tab"
            aria-selected={workspace === "environment"}
            className={`settings-ws-tab ${workspace === "environment" ? "active" : ""}`}
            onClick={() => setWorkspace("environment")}
          >
            Engine &amp; Trading Environment <span className="nav-badge">{envItems.length}</span>
          </button>
          <button
            id="settings-tab-credentials"
            type="button"
            role="tab"
            aria-selected={workspace === "credentials"}
            className={`settings-ws-tab ${workspace === "credentials" ? "active" : ""}`}
            onClick={() => setWorkspace("credentials")}
          >
            Encrypted Credentials Vault <span className="nav-badge">{configuredCredCount}/{credItems.length}</span>
          </button>
          <button
            id="settings-tab-custom"
            type="button"
            role="tab"
            aria-selected={workspace === "custom"}
            className={`settings-ws-tab ${workspace === "custom" ? "active" : ""}`}
            onClick={() => setWorkspace("custom")}
          >
            Custom Variables <span className="nav-badge">{customItems.length}</span>
          </button>
        </div>
      </div>

      {/* Sticky Unified Search + Save Bar */}
      <form
        className={`settings-sticky-bar ${pendingChanges.length > 0 ? "has-changes" : ""}`}
        onSubmit={handleSaveAll}
      >
        <div className="filter-controls" style={{ flex: "1 1 240px" }}>
          <input
            id="settings-search-input"
            className="filter-input-search"
            style={{ flex: "1 1 200px" }}
            placeholder="Search any setting, broker key, or description..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          {search && (
            <button type="button" className="btn btn-sm" onClick={() => setSearch("")}>
              Clear
            </button>
          )}
        </div>
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          {pendingChanges.length > 0 ? (
            <>
              <span className="tag tag-sky mono">{pendingChanges.length} pending change(s)</span>
              <button type="button" className="btn btn-sm" onClick={handleDiscardAll} disabled={saving}>
                Discard
              </button>
            </>
          ) : (
            <span className="muted hide-mobile" style={{ fontSize: 11.5 }}>
              Hover or tap <strong className="mono">?</strong> on any setting for details
            </span>
          )}
          <button
            id="btn-save-settings"
            type="submit"
            disabled={saving || pendingChanges.length === 0}
            className="btn btn-emerald"
          >
            {saving ? "Saving & Reloading..." : "Save & Hot-Reload"}
          </button>
        </div>
      </form>

      {generatedSecret && (
        <div className="notice-banner success" style={{ marginBottom: 12 }}>
          <span>
            <strong>New TradingView Webhook Secret (copy now — masked after reload):</strong>{" "}
            <code className="mono">{generatedSecret}</code>
          </span>
          <button type="button" className="btn btn-sm" onClick={() => setGeneratedSecret(null)}>
            Hide
          </button>
        </div>
      )}

      {/* Search Override Mode: Unified results across all workspaces */}
      {normalizedQuery ? (
        <section className="settings-section-card">
          <div className="settings-section-head">
            <div>
              <div className="panel-title">Search Results ({searchMatches.length})</div>
              <div className="settings-section-sub">Matching fields across Environment, Credentials, and Custom Variables</div>
            </div>
          </div>
          {searchMatches.length === 0 ? (
            <div className="panel-body muted" style={{ textAlign: "center", padding: 24 }}>
              No settings match &ldquo;{search}&rdquo;.
            </div>
          ) : (
            <div>{searchMatches.map(({ variable, meta }) => renderSettingRow(variable, meta, false))}</div>
          )}
        </section>
      ) : workspace === "environment" ? (
        <div>
          {/* Section Filter Pills */}
          <div className="pill-tabs pill-tabs-scroll" style={{ marginBottom: 12 }}>
            <button
              id="settings-env-all"
              type="button"
              className={`pill-tab ${envSection === "all" ? "active" : ""}`}
              onClick={() => setEnvSection("all")}
            >
              All Sections ({envItems.length})
            </button>
            {ENV_GROUPS.map((g) => {
              const cnt = envItems.filter((it) => it.meta.group === g.id).length;
              return (
                <button
                  key={g.id}
                  id={`settings-env-${g.id}`}
                  type="button"
                  className={`pill-tab ${envSection === g.id ? "active" : ""}`}
                  onClick={() => setEnvSection(g.id)}
                >
                  {g.title} ({cnt})
                </button>
              );
            })}
          </div>

          {ENV_GROUPS.filter((g) => envSection === "all" || envSection === g.id).map((grp) => {
            const grpItems = envItems.filter((it) => it.meta.group === grp.id);
            if (grpItems.length === 0) return null;
            return renderGroupCard(grp, grpItems, false);
          })}
        </div>
      ) : workspace === "credentials" ? (
        <div>
          <div className="notice-banner" style={{ marginBottom: 12 }}>
            <span>
              <strong>Encrypted Zero-.env Vault:</strong> Secrets are encrypted with AES-128 Fernet using{" "}
              <span className="mono">{payload?.key_file ?? "/data/.meridian.key"}</span> and persist across rebuilds.
            </span>
          </div>

          {/* Credentials Subsection Filter Pills */}
          <div className="pill-tabs pill-tabs-scroll" style={{ marginBottom: 12 }}>
            {(
              [
                { id: "all", label: "All Credentials" },
                { id: "brokers", label: "Brokers (6)" },
                { id: "ai", label: "AI & CLIs (4)" },
                { id: "alerts", label: "Alert Channels & Webhooks" },
              ] as const
            ).map((sub) => (
              <button
                key={sub.id}
                id={`settings-cred-${sub.id}`}
                type="button"
                className={`pill-tab ${credFilter === sub.id ? "active" : ""}`}
                onClick={() => setCredFilter(sub.id)}
              >
                {sub.label}
              </button>
            ))}
          </div>

          {/* Brokers Subsection */}
          {(credFilter === "all" || credFilter === "brokers") && (
            <>
              <div className="panel-title" style={{ marginBottom: 8 }}>Broker Execution Credentials</div>
              <div className="provider-grid">
                {CREDENTIAL_GROUPS.filter((g) => g.subsection === "brokers").map((grp) => {
                  const grpItems = credItems.filter((it) => it.meta.group === grp.id);
                  return renderGroupCard(grp, grpItems, true);
                })}
              </div>
            </>
          )}

          {/* AI & CLI Harnesses Subsection */}
          {(credFilter === "all" || credFilter === "ai") && (
            <>
              <div className="panel-title" style={{ marginBottom: 8 }}>AI Models &amp; CLI Harnesses</div>
              <div className="provider-grid">
                {CREDENTIAL_GROUPS.filter((g) => g.subsection === "ai").map((grp) => {
                  const grpItems = credItems.filter((it) => it.meta.group === grp.id);
                  return renderGroupCard(grp, grpItems, true);
                })}
              </div>
            </>
          )}

          {/* Alerts & Webhooks Subsection + Channel Diagnostics */}
          {(credFilter === "all" || credFilter === "alerts") && (
            <>
              <section className="panel" style={{ marginBottom: 12 }}>
                <div className="panel-header" style={{ flexWrap: "wrap", gap: 8 }}>
                  <h2 className="panel-title">Notification Delivery Status</h2>
                  <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                    {(["telegram", "discord", "slack", "ntfy", "webhook"] as const).map((ch) => {
                      const active = notifStatus?.channel_states[ch] ?? false;
                      return (
                        <span key={ch} className={`tag mono ${active ? "tag-emerald" : "tag-muted"}`}>
                          {ch.toUpperCase()} {active ? "ON" : "OFF"}
                        </span>
                      );
                    })}
                    <button
                      id="btn-test-notification"
                      type="button"
                      className="btn btn-sm btn-primary"
                      disabled={testingNotif}
                      onClick={handleTestNotification}
                    >
                      {testingNotif ? "Sending..." : "Send Test Alert"}
                    </button>
                    {notifHistory.length > 0 && (
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => setShowNotifLog((v) => !v)}
                      >
                        {showNotifLog ? "Hide Log" : `History (${notifHistory.length})`}
                      </button>
                    )}
                  </div>
                </div>
                {showNotifLog && notifHistory.length > 0 && (
                  <div className="panel-body">
                    <div className="table-wrap scroll-list" style={{ maxHeight: 180 }}>
                      <table>
                        <thead>
                          <tr>
                            <th>Time</th>
                            <th>Event</th>
                            <th>Severity</th>
                            <th>Title</th>
                            <th>Channels</th>
                            <th>Status</th>
                          </tr>
                        </thead>
                        <tbody>
                          {notifHistory.slice(0, 12).map((n) => (
                            <tr key={n.notification_id}>
                              <td className="mono muted">{new Date(n.created_at).toLocaleTimeString()}</td>
                              <td className="mono">{n.event_type}</td>
                              <td>
                                <span className={`tag ${n.severity === "critical" ? "tag-crimson" : n.severity === "warning" ? "tag-amber" : "tag-sky"}`}>
                                  {n.severity.toUpperCase()}
                                </span>
                              </td>
                              <td>{n.title}</td>
                              <td className="mono muted">{n.channels.length > 0 ? n.channels.join(", ") : "local"}</td>
                              <td>
                                <span className={`tag ${n.delivered ? "tag-emerald" : "tag-muted"}`}>
                                  {n.delivered ? "DELIVERED" : n.error ? "ERROR" : "LOGGED"}
                                </span>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}
              </section>

              <div className="panel-title" style={{ marginBottom: 8 }}>Alert Channels &amp; Webhook Secrets</div>
              <div className="provider-grid">
                {CREDENTIAL_GROUPS.filter((g) => g.subsection === "alerts").map((grp) => {
                  const grpItems = credItems.filter((it) => it.meta.group === grp.id);
                  return renderGroupCard(grp, grpItems, true);
                })}
              </div>
            </>
          )}
        </div>
      ) : (
        /* Custom User Variables Workspace */
        <div className="two-col-grid">
          <section className="panel">
            <div className="panel-header">
              <h2 className="panel-title">Add Custom Vault Variable</h2>
            </div>
            <form className="panel-body" onSubmit={handleAddCustom}>
              <div className="field-group">
                <label htmlFor="custom-var-key">Variable Key</label>
                <input
                  id="custom-var-key"
                  value={customKey}
                  onChange={(e) => setCustomKey(e.target.value)}
                  placeholder="e.g. POLYGON_API_KEY"
                  required
                />
              </div>
              <div className="field-group">
                <label htmlFor="custom-var-value">Value</label>
                <input
                  id="custom-var-value"
                  type={customSecret ? "password" : "text"}
                  value={customValue}
                  onChange={(e) => setCustomValue(e.target.value)}
                  placeholder="Enter value..."
                  required
                />
              </div>
              <div className="field-group">
                <label htmlFor="custom-var-desc">Description (Optional)</label>
                <input
                  id="custom-var-desc"
                  value={customDesc}
                  onChange={(e) => setCustomDesc(e.target.value)}
                  placeholder="Used by market data / CLI tool"
                />
              </div>
              <label style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer", marginBottom: 10 }}>
                <input
                  id="custom-var-secret"
                  type="checkbox"
                  checked={customSecret}
                  onChange={(e) => setCustomSecret(e.target.checked)}
                />
                Encrypt value with Fernet (secret)
              </label>
              <button id="btn-add-custom-var" type="submit" className="btn btn-primary" style={{ width: "100%" }}>
                Add to Encrypted Vault
              </button>
            </form>
          </section>

          <section className="panel">
            <div className="panel-header">
              <h2 className="panel-title">Saved Custom Variables ({customItems.length})</h2>
            </div>
            {customItems.length === 0 ? (
              <div className="panel-body muted" style={{ textAlign: "center", padding: 24 }}>
                No custom variables saved yet. Custom keys added on the left are encrypted and exposed automatically to CLI tools.
              </div>
            ) : (
              <div>{customItems.map(({ variable, meta }) => renderSettingRow(variable, meta, true))}</div>
            )}
          </section>
        </div>
      )}
    </div>
  );
};
