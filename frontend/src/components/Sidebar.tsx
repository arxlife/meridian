import React, { useRef } from "react";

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

export interface NavItemConfig {
  id: NavTab;
  label: string;
  shortLabel: string;
  group: "Trading" | "Quant & Research" | "System & Ops";
  badgeKey?: "pos" | "strat" | "const";
  badgeText?: string;
}

export const NAV_ITEMS: NavItemConfig[] = [
  { id: "terminal", label: "Execution Terminal", shortLabel: "Terminal", group: "Trading", badgeKey: "pos" },
  { id: "desks", label: "Trade Desks", shortLabel: "Desks", group: "Trading", badgeKey: "const", badgeText: "4+" },
  { id: "signals", label: "Signals & Timeline", shortLabel: "Signals", group: "Trading", badgeKey: "const", badgeText: "LIVE" },
  { id: "strategies", label: "Strategies & Lab", shortLabel: "Strategies", group: "Quant & Research", badgeKey: "strat" },
  { id: "backtest", label: "Backtest & Data", shortLabel: "Backtest", group: "Quant & Research", badgeKey: "const", badgeText: "SIM" },
  { id: "options", label: "Options & Greeks", shortLabel: "Options", group: "Quant & Research", badgeKey: "const", badgeText: "BSM" },
  { id: "news", label: "News & Sentiment", shortLabel: "Sentiment", group: "Quant & Research", badgeKey: "const", badgeText: "NLP" },
  { id: "autonomy", label: "Autonomy Journal", shortLabel: "Autonomy", group: "System & Ops", badgeKey: "const", badgeText: "LOG" },
  { id: "adapters", label: "Adapters & Webhooks", shortLabel: "Adapters", group: "System & Ops", badgeKey: "const", badgeText: "7" },
  { id: "ai", label: "AI / CLI Harnesses", shortLabel: "AI / CLI", group: "System & Ops", badgeKey: "const", badgeText: "7" },
  { id: "settings", label: "Settings & Vault", shortLabel: "Settings", group: "System & Ops", badgeKey: "const", badgeText: "ENV" },
];

const NAV_GROUPS: Array<NavItemConfig["group"]> = ["Trading", "Quant & Research", "System & Ops"];

const NavIcon: React.FC<{ id: NavTab }> = ({ id }) => {
  switch (id) {
    case "terminal":
      return (
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <path d="M3 17l6-6 4 4 8-8" />
          <path d="M17 7h4v4" />
        </svg>
      );
    case "desks":
      return (
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <rect x="3" y="3" width="7" height="7" rx="1" />
          <rect x="14" y="3" width="7" height="7" rx="1" />
          <rect x="3" y="14" width="7" height="7" rx="1" />
          <rect x="14" y="14" width="7" height="7" rx="1" />
        </svg>
      );
    case "signals":
      return (
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <polyline points="22 12 18 12 15 21 9 3 6 12 2 12" />
        </svg>
      );
    case "strategies":
      return (
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <path d="M4 20h16" />
          <path d="M7 16V9" />
          <path d="M12 16V5" />
          <path d="M17 16v-4" />
        </svg>
      );
    case "backtest":
      return (
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <ellipse cx="12" cy="5" rx="8" ry="3" />
          <path d="M4 5v14c0 1.66 3.58 3 8 3s8-1.34 8-3V5" />
          <path d="M4 12c0 1.66 3.58 3 8 3s8-1.34 8-3" />
        </svg>
      );
    case "options":
      return (
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <path d="M3 19c4-12 14-12 18 0" />
          <line x1="12" y1="3" x2="12" y2="21" strokeDasharray="2 2" />
        </svg>
      );
    case "news":
      return (
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <path d="M4 5h16v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5z" />
          <line x1="8" y1="9" x2="16" y2="9" />
          <line x1="8" y1="13" x2="16" y2="13" />
          <line x1="8" y1="17" x2="12" y2="17" />
        </svg>
      );
    case "autonomy":
      return (
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <path d="M12 2l8 4v6c0 5.25-3.4 9.74-8 11-4.6-1.26-8-5.75-8-11V6l8-4z" />
          <path d="M9 12l2 2 4-4" />
        </svg>
      );
    case "adapters":
      return (
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <path d="M7 7h10v4H7z" />
          <path d="M9 7V3m6 4V3" />
          <path d="M12 11v6m0 0a3 3 0 1 0 0 4" />
        </svg>
      );
    case "ai":
      return (
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <rect x="4" y="4" width="16" height="16" rx="2" />
          <path d="M8 9l3 3-3 3" />
          <line x1="13" y1="15" x2="16" y2="15" />
        </svg>
      );
    case "settings":
      return (
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <circle cx="12" cy="12" r="3" />
          <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.6.79 1 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
        </svg>
      );
  }
};

interface SidebarProps {
  activeTab: NavTab;
  onSelect: (tab: NavTab) => void;
  openPositionsCount: number;
  enabledStrategiesCount: number;
  buildSha?: string;
  isOpen: boolean;
  onClose: () => void;
}

export const Sidebar: React.FC<SidebarProps> = ({
  activeTab,
  onSelect,
  openPositionsCount,
  enabledStrategiesCount,
  buildSha,
  isOpen,
  onClose,
}) => {
  const swipeRef = useRef<{ x: number; y: number } | null>(null);

  const handleTouchStart = (e: React.TouchEvent<HTMLElement>) => {
    if (e.touches.length !== 1) return;
    swipeRef.current = { x: e.touches[0].clientX, y: e.touches[0].clientY };
  };

  const handleTouchEnd = (e: React.TouchEvent<HTMLElement>) => {
    if (!swipeRef.current || e.changedTouches.length !== 1) return;
    const dx = e.changedTouches[0].clientX - swipeRef.current.x;
    const dy = e.changedTouches[0].clientY - swipeRef.current.y;
    swipeRef.current = null;
    if (dx < -55 && Math.abs(dx) > Math.abs(dy) * 1.2) {
      onClose();
    }
  };

  return (
    <>
      {isOpen && (
        <div
          className="drawer-backdrop"
          onClick={onClose}
          aria-hidden="true"
        />
      )}

      <aside
        id="workspace-sidebar"
        className={`sidebar ${isOpen ? "drawer-open" : ""}`}
        aria-label="Workspace navigation"
        onTouchStart={handleTouchStart}
        onTouchEnd={handleTouchEnd}
      >
        <div>
          <div className="drawer-header">
            <div className="brand">
              <div className="brand-mark" aria-hidden="true">
                M
              </div>
              <h1>Meridian</h1>
            </div>
            <button
              id="btn-close-nav"
              type="button"
              className="btn btn-sm"
              onClick={onClose}
              aria-label="Close navigation menu"
            >
              × Close
            </button>
          </div>

          <nav className="nav-list" aria-label="Workspace sections">
            {NAV_GROUPS.map((grp) => (
              <React.Fragment key={grp}>
                <div className="nav-group-label">{grp}</div>
                {NAV_ITEMS.filter((item) => item.group === grp).map((item) => {
                  let badge = item.badgeText ?? "";
                  if (item.badgeKey === "pos") badge = String(openPositionsCount);
                  if (item.badgeKey === "strat") badge = String(enabledStrategiesCount);
                  return (
                    <button
                      key={item.id}
                      id={`nav-tab-${item.id}`}
                      type="button"
                      className={`nav-btn ${activeTab === item.id ? "active" : ""}`}
                      onClick={() => {
                        onSelect(item.id);
                        onClose();
                      }}
                    >
                      <span className="nav-btn-left">
                        <span className="nav-btn-icon" aria-hidden="true">
                          <NavIcon id={item.id} />
                        </span>
                        <span>{item.label}</span>
                      </span>
                      <span className="nav-badge">{badge}</span>
                    </button>
                  );
                })}
              </React.Fragment>
            ))}
          </nav>
        </div>

        <div className="sidebar-footer">
          <span className="mono">
            Meridian v0.1.0{buildSha && buildSha !== "dev" ? ` · ${buildSha}` : ""}
          </span>
          <span>Multi-Asset Quant Engine</span>
        </div>
      </aside>
    </>
  );
};
