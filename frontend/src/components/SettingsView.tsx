import React, { useEffect, useState } from "react";
import { api } from "../api/client";
import type { SettingCategory, SettingVariable, SettingsPayload } from "../types/meridian";

interface SettingsViewProps {
  onRefresh: () => Promise<void>;
  onNotify: (msg: string, isError?: boolean) => void;
}

const CATEGORY_LABELS: Record<"all" | SettingCategory, string> = {
  all: "All Variables",
  core: "Core & Webhooks",
  risk: "Risk Guardrails",
  brokers: "Broker Credentials",
  ai: "AI & CLI Harnesses",
  custom: "Custom Variables",
};

export const SettingsView: React.FC<SettingsViewProps> = ({ onRefresh, onNotify }) => {
  const [payload, setPayload] = useState<SettingsPayload | null>(null);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [filterCat, setFilterCat] = useState<"all" | SettingCategory>("all");
  const [search, setSearch] = useState("");
  const [saving, setSaving] = useState(false);
  const [generatedSecret, setGeneratedSecret] = useState<string | null>(null);
  const [probeResults, setProbeResults] = useState<Record<string, string>>({});

  // Custom variable creator state
  const [customKey, setCustomKey] = useState("");
  const [customValue, setCustomValue] = useState("");
  const [customSecret, setCustomSecret] = useState(true);
  const [customDesc, setCustomDesc] = useState("");

  const syncFromPayload = (data: SettingsPayload) => {
    setPayload(data);
    const nextDrafts: Record<string, string> = {};
    for (const v of data.variables) {
      nextDrafts[v.key] = v.value;
    }
    setDrafts(nextDrafts);
  };

  const loadSettings = async () => {
    try {
      const data = await api.getSettings();
      syncFromPayload(data);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load Settings Vault", true);
    }
  };

  useEffect(() => {
    void loadSettings();
  }, []);

  const variables = payload?.variables ?? [];
  const filteredVars = variables.filter((v) => {
    if (filterCat !== "all" && v.category !== filterCat) return false;
    if (search.trim()) {
      const q = search.trim().toLowerCase();
      return (
        v.key.toLowerCase().includes(q) ||
        v.label.toLowerCase().includes(q) ||
        v.description.toLowerCase().includes(q)
      );
    }
    return true;
  });

  const handleSaveAll = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    try {
      const updates: Array<{ key: string; value: string; is_secret: boolean; category: string }> = [];
      for (const v of variables) {
        const draft = drafts[v.key] ?? "";
        // Skip unchanged values and unchanged masked secrets
        if (draft === v.value) continue;
        if (v.is_secret && draft.startsWith("••••")) continue;
        updates.push({
          key: v.key,
          value: draft,
          is_secret: v.is_secret,
          category: v.category,
        });
      }
      if (updates.length === 0) {
        onNotify("No modified variables to save.");
        setSaving(false);
        return;
      }
      const res = await api.updateSettings(updates);
      syncFromPayload(res);
      await onRefresh();
      onNotify(`Saved ${res.updated_count ?? updates.length} variable(s) & hot-reloaded engine adapters/harnesses.`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to save settings", true);
    } finally {
      setSaving(false);
    }
  };

  const handleClearVar = async (v: SettingVariable) => {
    try {
      const res = await api.deleteSetting(v.key);
      syncFromPayload(res);
      await onRefresh();
      onNotify(`Cleared vault override for ${v.key}`);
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
      setProbeResults((prev) => ({
        ...prev,
        [adapterId]: `${String(res.status ?? "checked")}${res.detail ? ` — ${String(res.detail)}` : ""}`,
      }));
    } catch (err) {
      setProbeResults((prev) => ({
        ...prev,
        [adapterId]: err instanceof Error ? err.message : "probe failed",
      }));
    }
  };

  return (
    <div>
      <div className="kpi-strip">
        <div className="kpi-box">
          <div className="label">Vault Encryption</div>
          <div className="val pos">{payload?.vault_encrypted ? "FERNET AES-128" : "—"}</div>
        </div>
        <div className="kpi-box">
          <div className="label">Total Variables</div>
          <div className="val">{variables.length}</div>
        </div>
        <div className="kpi-box">
          <div className="label">Configured / Active</div>
          <div className="val sky">{variables.filter((v) => v.configured).length}</div>
        </div>
        <div className="kpi-box">
          <div className="label">Vault Overrides</div>
          <div className="val warn">{variables.filter((v) => v.source === "vault").length}</div>
        </div>
        <div className="kpi-box">
          <div className="label">Custom Variables</div>
          <div className="val">{payload?.custom_count ?? 0}</div>
        </div>
      </div>

      <div className="notice-banner" style={{ marginBottom: 12 }}>
        <span>
          <strong>Zero-.env Persistence:</strong> Secrets entered here are encrypted with Fernet using{" "}
          <span className="mono">{payload?.key_file ?? "/data/.meridian.key"}</span> and stored in SQLite{" "}
          <span className="mono">app_settings</span> — surviving container rebuilds and GitHub auto-updates.
        </span>
        <button id="btn-generate-webhook-secret" type="button" className="btn btn-sm btn-primary" onClick={handleGenerateWebhookSecret}>
          Generate Webhook Secret
        </button>
      </div>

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

      <div className="two-col-grid" style={{ gridTemplateColumns: "2fr 1fr" }}>
        {/* Main Variable Editor */}
        <section className="panel">
          <div className="panel-header" style={{ flexWrap: "wrap", gap: 8 }}>
            <h2 className="panel-title">Environment & Credential Vault</h2>
            <div className="pill-tabs">
              {(Object.keys(CATEGORY_LABELS) as Array<"all" | SettingCategory>).map((cat) => (
                <button
                  key={cat}
                  id={`settings-cat-${cat}`}
                  type="button"
                  className={`pill-tab ${filterCat === cat ? "active" : ""}`}
                  onClick={() => setFilterCat(cat)}
                >
                  {CATEGORY_LABELS[cat]}
                </button>
              ))}
            </div>
          </div>

          <form className="panel-body" onSubmit={handleSaveAll}>
            <div style={{ display: "flex", gap: 8, marginBottom: 12 }}>
              <input
                id="settings-search-input"
                placeholder="Filter by key, label, or description..."
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
              <button id="btn-save-settings" type="submit" disabled={saving} className="btn btn-emerald" style={{ whiteSpace: "nowrap" }}>
                {saving ? "Saving & Reloading..." : "Save & Hot-Reload"}
              </button>
            </div>

            <div className="scroll-list" style={{ maxHeight: 540 }}>
              {filteredVars.map((v) => {
                const draft = drafts[v.key] ?? "";
                const sourceTag =
                  v.source === "vault"
                    ? "tag-sky"
                    : v.source === "env"
                    ? "tag-emerald"
                    : v.source === "default"
                    ? ""
                    : "tag-amber";

                return (
                  <div
                    key={v.key}
                    style={{
                      border: "1px solid var(--border-subtle)",
                      borderRadius: "var(--radius-sm)",
                      padding: 10,
                      marginBottom: 8,
                      background: "var(--bg-inset)",
                    }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, marginBottom: 6 }}>
                      <div>
                        <strong style={{ fontSize: 12 }}>{v.label}</strong>{" "}
                        <span className="mono muted" style={{ fontSize: 11 }}>
                          ({v.key})
                        </span>
                      </div>
                      <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                        {v.is_secret && <span className="tag tag-amber">ENCRYPTED</span>}
                        <span className={`tag ${sourceTag}`}>{v.source.toUpperCase()}</span>
                        {v.source === "vault" && (
                          <button
                            type="button"
                            id={`clear-setting-${v.key}`}
                            className="btn btn-sm btn-crimson"
                            onClick={() => handleClearVar(v)}
                          >
                            Clear
                          </button>
                        )}
                      </div>
                    </div>

                    {v.description && (
                      <div style={{ fontSize: 11, color: "var(--text-muted)", marginBottom: 6 }}>{v.description}</div>
                    )}

                    {v.input_type === "select" || v.input_type === "boolean" ? (
                      <select
                        id={`setting-input-${v.key}`}
                        value={draft}
                        onChange={(e) => setDrafts((prev) => ({ ...prev, [v.key]: e.target.value }))}
                      >
                        {v.options.map((opt) => (
                          <option key={opt} value={opt}>
                            {v.input_type === "boolean" ? (opt === "1" ? "1 (Enabled)" : "0 (Disabled)") : opt}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <input
                        id={`setting-input-${v.key}`}
                        type={v.is_secret ? "password" : v.input_type === "number" ? "text" : "text"}
                        value={draft}
                        placeholder={v.is_secret ? (v.configured ? "Stored encrypted (enter new value to replace)" : "Enter secret...") : v.default || "Unset"}
                        onFocus={() => {
                          if (v.is_secret && draft.startsWith("••••")) {
                            setDrafts((prev) => ({ ...prev, [v.key]: "" }));
                          }
                        }}
                        onChange={(e) => setDrafts((prev) => ({ ...prev, [v.key]: e.target.value }))}
                      />
                    )}
                  </div>
                );
              })}
            </div>
          </form>
        </section>

        {/* Right Column: Custom Variable + Quick Broker Connection Tester */}
        <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <section className="panel">
            <div className="panel-header">
              <h2 className="panel-title">Add Custom Variable</h2>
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
                  style={{ width: "auto" }}
                  checked={customSecret}
                  onChange={(e) => setCustomSecret(e.target.checked)}
                />
                Encrypt value as secret (Fernet)
              </label>
              <button id="btn-add-custom-var" type="submit" className="btn btn-primary" style={{ width: "100%" }}>
                Add to Encrypted Vault
              </button>
            </form>
          </section>

          <section className="panel">
            <div className="panel-header">
              <h2 className="panel-title">Verify Broker Credentials</h2>
            </div>
            <div className="panel-body" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {(["alpaca", "kraken", "ibkr", "tradovate", "ninjatrader", "tastytrade"] as const).map((bid) => (
                <div
                  key={bid}
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    gap: 8,
                    padding: "6px 8px",
                    border: "1px solid var(--border-subtle)",
                    borderRadius: "var(--radius-sm)",
                    background: "var(--bg-inset)",
                  }}
                >
                  <div>
                    <div className="mono" style={{ fontWeight: 600 }}>
                      {bid.toUpperCase()}
                    </div>
                    {probeResults[bid] && (
                      <div className="mono muted" style={{ fontSize: 10.5 }}>
                        {probeResults[bid]}
                      </div>
                    )}
                  </div>
                  <button type="button" className="btn btn-sm" onClick={() => handleProbeBroker(bid)}>
                    Test
                  </button>
                </div>
              ))}
            </div>
          </section>
        </div>
      </div>
    </div>
  );
};
