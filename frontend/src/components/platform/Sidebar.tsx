"use client";

import React from "react";
import { useAuth } from "@/lib/prototype-auth/auth-context";
import { LogOut, ChevronRight, X } from "lucide-react";
import { getNavItemsForRole } from "@/lib/navigation";

interface SidebarProps {
  currentTab: string;
  onTabChange: (tabId: string) => void;
  collapsed: boolean;
  onToggleCollapse: () => void;
  mobileOpen?: boolean;
  onCloseMobile?: () => void;
}

export default function Sidebar({
  currentTab,
  onTabChange,
  collapsed,
  onToggleCollapse,
  mobileOpen = false,
  onCloseMobile,
}: SidebarProps) {
  const { user, logout } = useAuth();

  if (!user) return null;

  // Render navigation strictly according to active_role
  const activeRole = user.activeRole || (user.rawRoles && user.rawRoles[0]) || "BUYER";
  const orgs = user.organisations || [];
  const roleNavItems = getNavItemsForRole(activeRole, user);

  // Active Context Label: supports multiple organisations
  const contextName =
    activeRole === "BUYER"
      ? "Personal Garage"
      : user.organizationName ||
        (orgs.length > 0
          ? orgs.length > 1
            ? `${orgs[0].organisation_name} (+${orgs.length - 1} more)`
            : orgs[0].organisation_name
          : "DriverXtra Platform");

  return (
    <>
      {/* Desktop Collapsible Sidebar (large screens) */}
      <aside
        className={`hidden lg:flex bg-slate-950 text-slate-300 border-r border-slate-800 flex-col justify-between transition-all duration-300 z-30 shrink-0 ${
          collapsed ? "w-20" : "w-64"
        }`}
      >
      {/* Top: Logo & Tenant Switcher */}
      <div>
        {/* Brand */}
        <div className="h-16 flex items-center justify-between px-4 border-b border-slate-800">
          <div className="flex items-center gap-3">
            <div className="w-9 h-9 rounded-xl bg-amber-400 flex items-center justify-center font-black text-slate-950 text-lg shrink-0 shadow">
              DX
            </div>
            {!collapsed && (
              <div className="flex flex-col min-w-0">
                <span className="font-black text-base tracking-tight text-white flex items-center">
                  Driver<span className="text-amber-400">Xtra</span>
                </span>
                <span className="text-[10px] uppercase font-bold text-slate-400 tracking-wider">
                  Enterprise Platform
                </span>
              </div>
            )}
          </div>
          <button
            onClick={onToggleCollapse}
            className="p-1 rounded-lg hover:bg-slate-800 text-slate-400 hover:text-white transition-colors"
            title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          >
            <ChevronRight className={`w-4 h-4 transition-transform duration-200 ${collapsed ? "" : "rotate-180"}`} />
          </button>
        </div>

        {/* Tenant Organization Context Card */}
        {!collapsed && (
          <div className="p-3 mx-3 my-3 bg-slate-900 border border-slate-800 rounded-xl">
            <div className="text-[10px] uppercase font-bold text-slate-400 tracking-wider">
              Active Context
            </div>
            <div className="text-xs font-bold text-white truncate mt-0.5" title={contextName}>
              {contextName}
            </div>
            <div className="mt-1 flex items-center gap-1.5 text-[10px] text-amber-400 font-medium">
              <span className="w-1.5 h-1.5 rounded-full bg-amber-400"></span>
              <span>Active Role: <strong className="font-bold">{activeRole}</strong></span>
            </div>
          </div>
        )}

        {/* Role-Specific Navigation Links */}
        <div className="px-3 py-2 space-y-1">
          {!collapsed && (
            <div className="px-3 py-1.5 text-[10px] font-bold uppercase tracking-wider text-slate-400">
              Navigation
            </div>
          )}

          {roleNavItems.map((item) => {
            const Icon = item.icon;
            const isActive = currentTab === item.id;
            return (
              <button
                key={item.id}
                onClick={() => onTabChange(item.id)}
                className={`w-full flex items-center gap-3 px-3 py-2.5 rounded-xl text-xs font-bold transition-all ${
                  isActive
                    ? "bg-amber-400 text-slate-950 shadow-sm"
                    : "text-slate-300 hover:text-white hover:bg-slate-900"
                }`}
                title={collapsed ? item.label : undefined}
              >
                <Icon className={`w-4 h-4 shrink-0 ${isActive ? "text-slate-950" : "text-amber-400"}`} />
                {!collapsed && (
                  <div className="flex items-center justify-between w-full min-w-0">
                    <span className="truncate">{item.label}</span>
                    {item.badge && (
                      <span
                        className={`text-[9px] font-bold px-1.5 py-0.2 rounded ml-1 shrink-0 ${
                          isActive
                            ? "bg-slate-950 text-amber-300"
                            : "bg-slate-800 text-slate-400"
                        }`}
                      >
                        {item.badge}
                      </span>
                    )}
                  </div>
                )}
              </button>
            );
          })}
        </div>
      </div>

      {/* Bottom: User Card & Sign Out */}
      <div className="p-3 border-t border-slate-800">
        {!collapsed && (
          <div className="mb-2 p-2.5 rounded-xl bg-slate-900/60 border border-slate-800/80">
            <div className="text-xs font-bold text-white truncate">{user.fullName}</div>
            <div className="text-[10px] text-amber-400 font-semibold truncate mt-0.5">
              {activeRole} • {user.email}
            </div>
          </div>
        )}

        <button
          onClick={logout}
          className="w-full flex items-center justify-center gap-2 px-3 py-2 rounded-xl text-xs font-bold text-slate-400 hover:text-rose-400 hover:bg-slate-900 transition-colors"
          title="Sign Out"
        >
          <LogOut className="w-4 h-4 shrink-0" />
          {!collapsed && <span>Sign Out</span>}
        </button>
      </div>
    </aside>

      {/* Mobile Drawer (small screens & mobile) */}
      {mobileOpen && (
        <div className="fixed inset-0 z-50 lg:hidden">
          {/* Backdrop */}
          <div
            className="fixed inset-0 bg-slate-950/70 backdrop-blur-sm transition-opacity duration-200"
            onClick={onCloseMobile}
            aria-hidden="true"
          />

          {/* Drawer Panel */}
          <aside className="fixed inset-y-0 left-0 w-72 max-w-[85vw] bg-slate-950 text-slate-300 border-r border-slate-800 flex flex-col justify-between z-50 shadow-2xl animate-in slide-in-from-left duration-200 overflow-y-auto">
            {/* Top Brand & Close Button */}
            <div>
              <div className="h-16 flex items-center justify-between px-4 border-b border-slate-800">
                <div className="flex items-center gap-3">
                  <div className="w-9 h-9 rounded-xl bg-amber-400 flex items-center justify-center font-black text-slate-950 text-lg shrink-0 shadow">
                    DX
                  </div>
                  <div className="flex flex-col min-w-0">
                    <span className="font-black text-base tracking-tight text-white flex items-center">
                      Driver<span className="text-amber-400">Xtra</span>
                    </span>
                    <span className="text-[10px] uppercase font-bold text-slate-400 tracking-wider">
                      Enterprise Platform
                    </span>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={onCloseMobile}
                  className="p-1.5 rounded-lg hover:bg-slate-800 text-slate-400 hover:text-white transition-colors"
                  aria-label="Close navigation"
                >
                  <X className="w-5 h-5" />
                </button>
              </div>

              {/* Context Card */}
              <div className="p-3 mx-3 my-3 bg-slate-900 border border-slate-800 rounded-xl">
                <div className="text-[10px] uppercase font-bold text-slate-400 tracking-wider">
                  Active Context
                </div>
                <div className="text-xs font-bold text-white truncate mt-0.5" title={contextName}>
                  {contextName}
                </div>
                <div className="mt-1 flex items-center gap-1.5 text-[10px] text-amber-400 font-medium">
                  <span className="w-1.5 h-1.5 rounded-full bg-amber-400"></span>
                  <span>Active Role: <strong className="font-bold">{activeRole}</strong></span>
                </div>
              </div>

              {/* Navigation Items */}
              <div className="px-3 py-2 space-y-1">
                <div className="px-3 py-1.5 text-[10px] font-bold uppercase tracking-wider text-slate-400">
                  Navigation
                </div>
                {roleNavItems.map((item) => {
                  const Icon = item.icon;
                  const isActive = currentTab === item.id;
                  return (
                    <button
                      key={item.id}
                      onClick={() => {
                        onTabChange(item.id);
                        onCloseMobile?.();
                      }}
                      className={`w-full flex items-center gap-3 px-3 py-2.5 rounded-xl text-xs font-bold transition-all ${
                        isActive
                          ? "bg-amber-400 text-slate-950 shadow-sm"
                          : "text-slate-300 hover:text-white hover:bg-slate-900"
                      }`}
                    >
                      <Icon className={`w-4 h-4 shrink-0 ${isActive ? "text-slate-950" : "text-amber-400"}`} />
                      <div className="flex items-center justify-between w-full min-w-0">
                        <span className="truncate">{item.label}</span>
                        {item.badge && (
                          <span
                            className={`text-[9px] font-bold px-1.5 py-0.2 rounded ml-1 shrink-0 ${
                              isActive ? "bg-slate-950 text-amber-300" : "bg-slate-800 text-slate-400"
                            }`}
                          >
                            {item.badge}
                          </span>
                        )}
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Bottom User Card & Sign Out */}
            <div className="p-3 border-t border-slate-800">
              <div className="mb-2 p-2.5 rounded-xl bg-slate-900/60 border border-slate-800/80">
                <div className="text-xs font-bold text-white truncate">{user.fullName}</div>
                <div className="text-[10px] text-amber-400 font-semibold truncate mt-0.5">
                  {activeRole} • {user.email}
                </div>
              </div>
              <button
                onClick={() => {
                  onCloseMobile?.();
                  logout();
                }}
                className="w-full flex items-center justify-center gap-2 px-3 py-2 rounded-xl text-xs font-bold text-slate-400 hover:text-rose-400 hover:bg-slate-900 transition-colors"
              >
                <LogOut className="w-4 h-4 shrink-0" />
                <span>Sign Out</span>
              </button>
            </div>
          </aside>
        </div>
      )}
    </>
  );
}
