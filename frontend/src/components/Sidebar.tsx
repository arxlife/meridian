import React from "react";

export type NavTab =
  | "terminal"
  | "desks"
  | "signals"
  | "strategies"
  | "backtest"
  | "autonomy"
  | "options"
  | "news"
  | "adapters"
  | "ai"
  | "settings";

interface SidebarProps {
  activeTab: NavTab;
  onSelect: (tab: NavTab) => void;
  openPositionsCount: number;
  enabledStrategiesCount: number;
  buildSha?: string;
}

const NAV_ITEMS: Array<{ id: NavTab; label: string; badgeKey?: "pos" | "strat" | "const"; badgeText?: string }> = [
  { id: "terminal", label: "Execution Terminal", badgeKey: "pos" },
  { id: "desks", label: "Trade Desks", badgeKey: "const", badgeText: "4+" },
  { id: "signals", label: "Signals & Timeline", badgeKey: "const", badgeText: "LIVE" },
  { id: "strategies", label: "Strategies & Lab", badgeKey: "strat" },
  { id: "backtest", label: "Backtest & Data", badgeKey: "const", badgeText: "SIM" },
  { id: "autonomy", label: "Autonomy Journal", badgeKey: "const", badgeText: "LOG" },
  { id: "options", label: "Options & Greeks", badgeKey: "const", badgeText: "BSM" },
  { id: "news", label: "News & Sentiment", badgeKey: "const", badgeText: "NLP" },
  { id: "adapters", label: "Adapters & Webhooks", badgeKey: "const", badgeText: "7" },
  { id: "ai", label: "AI / CLI Harnesses", badgeKey: "const", badgeText: "7" },
  { id: "settings", label: "Settings & Vault", badgeKey: "const", badgeText: "ENV" },
];

export const Sidebar: React.FC<SidebarProps> = ({
  activeTab,
  onSelect,
  openPositionsCount,
  enabledStrategiesCount,
  buildSha,
}) => {
  return (
    <aside className="sidebar">
      <nav className="nav-list" aria-label="Workspace sections">
        {NAV_ITEMS.map((item) => {
          let badge = item.badgeText ?? "";
          if (item.badgeKey === "pos") badge = String(openPositionsCount);
          if (item.badgeKey === "strat") badge = String(enabledStrategiesCount);
          return (
            <button
              key={item.id}
              id={`nav-tab-${item.id}`}
              className={`nav-btn ${activeTab === item.id ? "active" : ""}`}
              onClick={() => onSelect(item.id)}
            >
              <span>{item.label}</span>
              <span className="nav-badge">{badge}</span>
            </button>
          );
        })}
      </nav>

      <div className="sidebar-footer">
        <span className="mono">
          Meridian v0.1.0{buildSha && buildSha !== "dev" ? ` · ${buildSha}` : ""}
        </span>
        <span>Multi-Asset Quant Engine</span>
      </div>
    </aside>
  );
};
