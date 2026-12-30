"use client";

import React, { useState, useEffect } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/lib/prototype-auth/auth-context";
import Sidebar from "@/components/platform/Sidebar";
import TopBar from "@/components/platform/TopBar";
import Phase1ProfileView from "@/components/platform/Phase1ProfileView";
import Phase1OrganisationsView from "@/components/platform/Phase1OrganisationsView";
import Phase2GarageView from "@/components/platform/Phase2GarageView";
import Phase2CatalogueView from "@/components/platform/Phase2CatalogueView";
import Phase2SellerOnboardingView from "@/components/platform/Phase2SellerOnboardingView";
import MarketplaceBrowseView from "@/components/platform/MarketplaceBrowseView";
import SellerInventoryView from "@/components/platform/SellerInventoryView";
import WorkshopLandingView from "@/components/platform/WorkshopLandingView";
import TechnicianDashboardView from "@/components/platform/TechnicianDashboardView";
import BuyerWorkshopsView from "@/components/platform/BuyerWorkshopsView";
import AdminMarketplaceReviewView from "@/components/platform/AdminMarketplaceReviewView";
import AdminOverviewView from "@/components/platform/AdminOverviewView";
import AdminSellerManagementView from "@/components/platform/AdminSellerManagementView";
import AdminWorkshopManagementView from "@/components/platform/AdminWorkshopManagementView";
import AdminBuyerManagementView from "@/components/platform/AdminBuyerManagementView";
import AdminOrdersMonitoringView from "@/components/platform/AdminOrdersMonitoringView";
import AdminStaffManagementView from "@/components/platform/AdminStaffManagementView";
import AdminWorkshopOversightView from "@/components/platform/AdminWorkshopOversightView";
import AdminDisputesRefundsView from "@/components/platform/AdminDisputesRefundsView";
import AdminApprovalsView from "@/components/platform/AdminApprovalsView";
import SupportAgentLandingView from "@/components/platform/SupportAgentLandingView";
import CustomerSupportTicketsView from "@/components/platform/CustomerSupportTicketsView";
import CommercialAdminView from "@/components/platform/CommercialAdminView";
import BuyerFavouritesView from "@/components/platform/BuyerFavouritesView";
import BuyerEnquiriesView from "@/components/platform/BuyerEnquiriesView";
import BuyerOrdersView from "@/components/platform/BuyerOrdersView";
import SellerOrdersView from "@/components/platform/SellerOrdersView";
import SellerAdvertisingView from "@/components/platform/SellerAdvertisingView";
import AdminAdvertisingView from "@/components/platform/AdminAdvertisingView";
import BuyerFinanceInsuranceView from "@/components/platform/BuyerFinanceInsuranceView";
import AdminFinanceInsuranceManagementView from "@/components/platform/AdminFinanceInsuranceManagementView";
import PartnerApplicationView from "@/components/platform/PartnerApplicationView";
import PartnerDashboardView from "@/components/platform/PartnerDashboardView";
import PartnerEnquiriesView from "@/components/platform/PartnerEnquiriesView";
import PartnerHistoryView from "@/components/platform/PartnerHistoryView";
import PartnerProfileView from "@/components/platform/PartnerProfileView";
import PartnerTeamView from "@/components/platform/PartnerTeamView";
import NotificationDrawer, { useNotificationUnreadCount } from "@/components/platform/NotificationDrawer";
import { getDefaultTabForRole, isTabAllowedForRole, getTabLabel, normalizeTabAlias, isPartnerOrgAdmin, isWorkshopTechnicianOnly } from "@/lib/navigation";
import { extractDeepLinkItemData, PlatformItemData } from "@/lib/notification-navigation";

export default function PlatformDashboardPage() {
  const router = useRouter();
  const { user, isAuthenticated, isInitialized, switchRole } = useAuth();

  const [collapsed, setCollapsed] = useState(false);
  const [mobileSidebarOpen, setMobileSidebarOpen] = useState(false);
  const [selectedTab, setSelectedTab] = useState<{
    role: string;
    tab: string;
    itemData?: PlatformItemData;
  } | null>(null);
  const [notificationDrawerOpen, setNotificationDrawerOpen] = useState(false);
  const [mfaReminderDismissed, setMfaReminderDismissed] = useState(false);
  const { unreadCount, refreshUnreadCount, latestNotification, liveStatus } = useNotificationUnreadCount(isAuthenticated);

  const activeRole = user?.activeRole || (user?.rawRoles && user?.rawRoles[0]) || "BUYER";

  // Sync tab with URL search parameter if present
  useEffect(() => {
    if (typeof window !== "undefined") {
      const params = new URLSearchParams(window.location.search);
      const tabParam = params.get("tab");
      if (tabParam) {
        queueMicrotask(() => {
          if (tabParam === "seller_disputes") {
            setSelectedTab({ role: activeRole, tab: "seller_orders", itemData: { type: "tab", id: "disputes", subtab: "disputes" } });
          } else {
            const normalizedTab = normalizeTabAlias(tabParam);
            const itemData = extractDeepLinkItemData(normalizedTab, params);
            setSelectedTab({ role: activeRole, tab: normalizedTab, itemData });
          }
        });
      }
    }
  }, [activeRole, router, user]);

  // Protected route check
  useEffect(() => {
    if (isInitialized && !isAuthenticated) {
      router.replace("/login");
    }
  }, [isInitialized, isAuthenticated, router]);

  const rawCandidate = (selectedTab && selectedTab.role === activeRole)
    ? selectedTab.tab
    : getDefaultTabForRole(activeRole, user);
  const candidateTab = normalizeTabAlias(rawCandidate);

  // Enforce role-based route protection: if currentTab is not allowed for activeRole, fall back to default
  const currentTab = isTabAllowedForRole(candidateTab, activeRole, user)
    ? candidateTab
    : getDefaultTabForRole(activeRole, user);

  if (!isAuthenticated || !user) {
    return (
      <div className="min-h-screen bg-slate-950 flex items-center justify-center text-white text-xs">
        <div className="flex items-center gap-2">
          <div className="w-4 h-4 border-2 border-amber-400 border-t-transparent rounded-full animate-spin"></div>
          <span>Validating Authorization...</span>
        </div>
      </div>
    );
  }

  const isPlatformAdmin = activeRole === "ADMIN";
  const isSellerOrWorkshop = activeRole === "SELLER" || activeRole === "WORKSHOP";

  const userPerms = Array.isArray(user?.permissions) ? user.permissions : [];
  const hasPerm = (code: string) => isPlatformAdmin || userPerms.includes(code);

  const canAccessDisputes = Boolean(
    isPlatformAdmin ||
    hasPerm("dispute.manage") ||
    hasPerm("order.refund")
  );

  const canAccessApprovals = Boolean(
    isPlatformAdmin ||
    hasPerm("finance.payout")
  );

  const canAccessFinanceInsurance = Boolean(
    isPlatformAdmin ||
    hasPerm("fi.finance_enquiry.manage") ||
    hasPerm("fi.insurance_enquiry.manage") ||
    hasPerm("fi.partner.manage")
  );

  const canAccessAdvertising = Boolean(
    isPlatformAdmin ||
    hasPerm("advertising.review") ||
    hasPerm("advertising.manage")
  );

  const canAccessListingReview = Boolean(
    isPlatformAdmin ||
    hasPerm("listing.review") ||
    hasPerm("review.moderate")
  );

  const canAccessSellerReview = Boolean(
    isPlatformAdmin ||
    hasPerm("seller.verify")
  );

  const canAccessSupport = Boolean(
    isPlatformAdmin ||
    hasPerm("support.ticket.manage")
  );

  const canAccessWorkshopOversight = Boolean(
    isPlatformAdmin ||
    hasPerm("workshop.oversight")
  );

  const canAccessCommercial = Boolean(
    isPlatformAdmin ||
    hasPerm("commercial.manage")
  );

  const isFiPartner = activeRole === "FI_PARTNER";

  const canAccessOrganisations = Boolean(
    !isFiPartner &&
    (activeRole !== "STAFF" ||
      isPlatformAdmin ||
      hasPerm("seller.verify"))
  );

  const activeItemData = selectedTab?.role === activeRole && selectedTab.tab === currentTab ? selectedTab.itemData : undefined;
  const isStaffOrAdminUser = Boolean(
    activeRole === "ADMIN" ||
    activeRole === "STAFF" ||
    user.is_staff ||
    user.is_superuser ||
    user.rawRoles?.includes("ADMIN") ||
    user.rawRoles?.includes("STAFF")
  );
  const showStaffMfaReminder = Boolean(
    isStaffOrAdminUser &&
    !user.has_mfa_enabled &&
    !user.mfa_mandatory_enforced &&
    !mfaReminderDismissed &&
    currentTab !== "profile"
  );

  return (
    <div className="min-h-screen bg-slate-100 flex flex-row w-full overflow-x-hidden">
      {/* Role-Governed Sidebar */}
      <Sidebar
        currentTab={currentTab}
        onTabChange={(tab) => setSelectedTab({ role: activeRole, tab })}
        collapsed={collapsed}
        onToggleCollapse={() => setCollapsed(!collapsed)}
        mobileOpen={mobileSidebarOpen}
        onCloseMobile={() => setMobileSidebarOpen(false)}
      />

      {/* Main Body */}
      <div className="flex-1 flex flex-col min-w-0 w-full overflow-x-hidden">
        <TopBar
          currentTabLabel={getTabLabel(currentTab)}
          onOpenNotifications={() => setNotificationDrawerOpen(true)}
          unreadNotificationCount={unreadCount}
          onNavigate={(targetTab, itemData) => {
            setSelectedTab({ role: activeRole, tab: targetTab, itemData });
          }}
          onToggleMobileSidebar={() => setMobileSidebarOpen(!mobileSidebarOpen)}
        />

        {showStaffMfaReminder && (
          <div className="bg-amber-50 border-b border-amber-200 px-4 sm:px-6 py-2.5 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs text-amber-950">
            <div>
              <span className="font-bold">Staff MFA Enrollment Recommended:</span>{" "}
              Two-factor authentication is not configured yet for this staff/admin account. Enroll early before mandatory enforcement is turned on.
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <button
                type="button"
                onClick={() => setSelectedTab({ role: activeRole, tab: "profile" })}
                className="px-3 py-1 rounded-lg bg-amber-500 hover:bg-amber-600 text-slate-950 font-bold transition-colors"
              >
                Enrol MFA Now
              </button>
              <button
                type="button"
                onClick={() => setMfaReminderDismissed(true)}
                className="px-2 py-1 rounded-lg text-amber-800 hover:bg-amber-100 font-semibold"
              >
                Dismiss
              </button>
            </div>
          </div>
        )}

        <main className="flex-1 min-w-0 w-full overflow-y-auto">
          {currentTab === "my_orders" || currentTab === "orders" || currentTab === "buyer_orders" || currentTab === "buyer_returns_refunds" ? (
            <BuyerOrdersView
              onNavigateToBrowse={() => setSelectedTab({ role: activeRole, tab: "marketplace_browse" })}
              initialOrderId={activeItemData?.type === "order" ? activeItemData.id : undefined}
              initialSection={currentTab === "buyer_returns_refunds" ? "returns" : undefined}
            />
          ) : currentTab === "seller_orders" || currentTab === "seller_disputes" ? (
            <SellerOrdersView
              initialOrderId={activeItemData?.type === "order" ? activeItemData.id : undefined}
              initialMainTab={
                currentTab === "seller_disputes" ||
                  (activeItemData?.type === "tab" && activeItemData.id === "disputes")
                  ? "disputes"
                  : "orders"
              }
            />
          ) : currentTab === "admin_overview" ? (
            isPlatformAdmin ? (
              <AdminOverviewView onNavigateTab={(tab) => setSelectedTab({ role: activeRole, tab })} />
            ) : (
              <MarketplaceBrowseView />
            )
          ) : currentTab === "admin_sellers" ? (
            isPlatformAdmin ? (
              <AdminSellerManagementView />
            ) : (
              <MarketplaceBrowseView />
            )
          ) : currentTab === "admin_workshops" ? (
            isPlatformAdmin ? (
              <AdminWorkshopManagementView />
            ) : (
              <MarketplaceBrowseView />
            )
          ) : currentTab === "admin_buyers" ? (
            isPlatformAdmin ? (
              <AdminBuyerManagementView />
            ) : (
              <MarketplaceBrowseView />
            )
          ) : currentTab === "admin_orders_monitoring" ? (
            isPlatformAdmin ? (
              <AdminOrdersMonitoringView
                initialOrderId={activeItemData?.type === "admin_order" ? activeItemData.orderId : undefined}
              />
            ) : (
              <MarketplaceBrowseView />
            )
          ) : currentTab === "admin_disputes_refunds" ? (
            canAccessDisputes ? (
              <AdminDisputesRefundsView />
            ) : (
              <MarketplaceBrowseView />
            )
          ) : currentTab === "admin_approvals" ? (
            canAccessApprovals ? (
              <AdminApprovalsView />
            ) : (
              <MarketplaceBrowseView />
            )
          ) : currentTab === "support_overview" ? (
            canAccessSupport ? (
              <SupportAgentLandingView
                onNavigateTab={(tab) => setSelectedTab({ role: activeRole, tab })}
                initialTicketId={activeItemData?.type === "support_ticket" ? activeItemData.ticketId : undefined}
              />
            ) : (
              <MarketplaceBrowseView />
            )
          ) : currentTab === "my_tickets" ? (
            <CustomerSupportTicketsView
              initialTicketId={activeItemData?.type === "support_ticket" ? activeItemData.ticketId : undefined}
            />
          ) : currentTab === "favourites" ? (
            <BuyerFavouritesView
              onNavigateToBrowse={() => setSelectedTab({ role: activeRole, tab: "marketplace_browse" })}
            />
          ) : currentTab === "my_enquiries" ? (
            <BuyerEnquiriesView
              onNavigateToBrowse={() => setSelectedTab({ role: activeRole, tab: "marketplace_browse" })}
            />
          ) : currentTab === "buyer_finance_insurance" ? (
            <BuyerFinanceInsuranceView
              onNavigateToBrowse={() => setSelectedTab({ role: activeRole, tab: "marketplace_browse" })}
            />
          ) : currentTab === "marketplace_browse" ? (
            <MarketplaceBrowseView
              initialVehicleId={activeItemData?.type === "marketplace_vehicle" ? activeItemData.id : undefined}
              initialPartId={activeItemData?.type === "marketplace_part" ? activeItemData.id : undefined}
            />
          ) : currentTab === "technician_dashboard" ? (
            <TechnicianDashboardView
              initialWorkOrderId={
                activeItemData?.type === "technician_work_order" ? activeItemData.workOrderId : undefined
              }
              initialTaskId={
                activeItemData?.type === "technician_work_order" ? activeItemData.taskId : undefined
              }
              initialBookingId={
                activeItemData?.type === "technician_work_order" ? activeItemData.bookingId : undefined
              }
              initialOpenChat={
                activeItemData?.type === "technician_work_order" ? activeItemData.openChat : undefined
              }
            />
          ) : currentTab === "workshop_landing" ? (
            isWorkshopTechnicianOnly(user) ? (
              <TechnicianDashboardView
                initialWorkOrderId={
                  activeItemData?.type === "technician_work_order" || activeItemData?.type === "workshop_record"
                    ? activeItemData.workOrderId
                    : undefined
                }
                initialTaskId={
                  activeItemData?.type === "technician_work_order" || activeItemData?.type === "workshop_record"
                    ? activeItemData.taskId
                    : undefined
                }
                initialBookingId={
                  activeItemData?.type === "technician_work_order" || activeItemData?.type === "workshop_record"
                    ? activeItemData.bookingId
                    : undefined
                }
                initialOpenChat={
                  activeItemData?.type === "technician_work_order" || activeItemData?.type === "workshop_record"
                    ? activeItemData.openChat
                    : undefined
                }
              />
            ) : (
              <WorkshopLandingView
                initialTab={
                  activeItemData?.type === "workshop_record" &&
                    (activeItemData.subtab === "bookings" ||
                      activeItemData.subtab === "work_orders" ||
                      activeItemData.subtab === "settlements")
                    ? activeItemData.subtab
                    : undefined
                }
                initialBookingId={
                  activeItemData?.type === "workshop_record" ? activeItemData.bookingId : undefined
                }
                initialWorkOrderId={
                  activeItemData?.type === "workshop_record" ? activeItemData.workOrderId : undefined
                }
                initialOpenChat={
                  activeItemData?.type === "workshop_record" ? activeItemData.openChat : undefined
                }
              />
            )
          ) : currentTab === "workshop_settlements" ? (
            isWorkshopTechnicianOnly(user) ? <TechnicianDashboardView /> : <WorkshopLandingView initialTab="settlements" />
          ) : currentTab === "workshops_browse" ? (
            <BuyerWorkshopsView
              onNavigateToGarage={() => setSelectedTab({ role: activeRole, tab: "garage" })}
              initialTab={
                activeItemData?.type === "buyer_workshop_record" && activeItemData.subtab === "my_bookings"
                  ? "my_bookings"
                  : undefined
              }
              initialBookingId={
                activeItemData?.type === "buyer_workshop_record" ? activeItemData.bookingId : undefined
              }
              initialWorkOrderId={
                activeItemData?.type === "buyer_workshop_record" ? activeItemData.workOrderId : undefined
              }
              initialQuotationId={
                activeItemData?.type === "buyer_workshop_record" ? activeItemData.quotationId : undefined
              }
              initialChangeOrderId={
                activeItemData?.type === "buyer_workshop_record" ? activeItemData.changeOrderId : undefined
              }
              initialOpenChat={
                activeItemData?.type === "buyer_workshop_record" ? activeItemData.openChat : undefined
              }
            />
          ) : currentTab === "seller_inventory" ? (
            isSellerOrWorkshop ? (
              <SellerInventoryView
                initialSubtab={activeItemData?.subtab}
                initialBulkUploadJobId={
                  activeItemData?.type === "bulk_upload_job" ? activeItemData.jobId : undefined
                }
              />
            ) : (
              <Phase2SellerOnboardingView initialTab="my_application" />
            )
          ) : currentTab === "admin_finance_insurance" ? (
            canAccessFinanceInsurance ? (
              <AdminFinanceInsuranceManagementView />
            ) : (
              <Phase1ProfileView />
            )
          ) : currentTab === "partner_dashboard" ? (
            isFiPartner ? (
              <PartnerDashboardView
                onNavigateTab={(tab) => setSelectedTab({ role: activeRole, tab })}
              />
            ) : (
              <Phase1ProfileView />
            )
          ) : currentTab === "partner_enquiries" ? (
            isFiPartner ? (
              <PartnerEnquiriesView />
            ) : (
              <Phase1ProfileView />
            )
          ) : currentTab === "partner_history" ? (
            isFiPartner ? (
              <PartnerHistoryView />
            ) : (
              <Phase1ProfileView />
            )
          ) : currentTab === "partner_profile" ? (
            isFiPartner ? (
              <PartnerProfileView />
            ) : (
              <Phase1ProfileView />
            )
          ) : currentTab === "partner_team" ? (
            isFiPartner && isPartnerOrgAdmin(user) ? (
              <PartnerTeamView />
            ) : (
              <Phase1ProfileView />
            )
          ) : currentTab === "partner_application" ? (
            <PartnerApplicationView />
          ) : currentTab === "seller_advertising" ? (
            isSellerOrWorkshop ? (
              <SellerAdvertisingView
                initialCampaignId={
                  activeItemData?.type === "advertising_campaign" ? activeItemData.campaignId : undefined
                }
              />
            ) : (
              <Phase2SellerOnboardingView initialTab="my_application" />
            )
          ) : currentTab === "admin_advertising" ? (
            canAccessAdvertising ? (
              <AdminAdvertisingView
                initialCampaignId={
                  activeItemData?.type === "advertising_campaign" ? activeItemData.campaignId : undefined
                }
              />
            ) : (
              <Phase1ProfileView />
            )
          ) : currentTab === "admin_marketplace_review" ? (
            canAccessListingReview ? (
              <AdminMarketplaceReviewView
                initialVehicleId={activeItemData?.type === "admin_vehicle" ? activeItemData.id : undefined}
                initialPartId={activeItemData?.type === "admin_part" ? activeItemData.id : undefined}
              />
            ) : (
              <Phase1ProfileView />
            )
          ) : currentTab === "admin_workshop_oversight" ? (
            canAccessWorkshopOversight ? (
              <AdminWorkshopOversightView
                initialBookingId={
                  activeItemData?.type === "admin_workshop_booking" ? activeItemData.bookingId : undefined
                }
              />
            ) : (
              <Phase1ProfileView />
            )
          ) : currentTab === "admin_staff_management" ? (
            isPlatformAdmin ? (
              <AdminStaffManagementView />
            ) : (
              <Phase1ProfileView />
            )
          ) : currentTab === "commercial_admin" ? (
            canAccessCommercial ? (
              <CommercialAdminView />
            ) : (
              <Phase1ProfileView />
            )
          ) : currentTab === "profile" ? (
            <Phase1ProfileView />
          ) : currentTab === "organisations" ? (
            canAccessOrganisations ? (
              <Phase1OrganisationsView />
            ) : (
              <Phase1ProfileView />
            )
          ) : currentTab === "garage" ? (
            <Phase2GarageView
              initialVehicleId={activeItemData?.type === "garage_vehicle" ? activeItemData.id : undefined}
            />
          ) : currentTab === "catalogue" || currentTab === "parts_fitment" ? (
            <Phase2CatalogueView
              initialPartId={activeItemData?.type === "catalogue_part" ? activeItemData.id : undefined}
            />
          ) : currentTab === "seller_onboarding" ? (
            <Phase2SellerOnboardingView
              initialTab="my_application"
              initialApplicationId={
                activeItemData?.type === "seller_application" ? activeItemData.applicationId : undefined
              }
            />
          ) : currentTab === "seller_reviews" ? (
            canAccessSellerReview ? (
              <Phase2SellerOnboardingView
                initialTab="admin_queue"
                initialApplicationId={
                  activeItemData?.type === "seller_application" ? activeItemData.applicationId : undefined
                }
              />
            ) : (
              <Phase2SellerOnboardingView initialTab="my_application" />
            )
          ) : (
            <MarketplaceBrowseView />
          )}
        </main>
      </div>

      {/* Notification Drawer: live data from /api/v1/notifications/ */}
      <NotificationDrawer
        open={notificationDrawerOpen}
        onClose={() => setNotificationDrawerOpen(false)}
        onUnreadCountChange={refreshUnreadCount}
        onNavigateTab={(tab, itemData) => setSelectedTab({ role: activeRole, tab, itemData })}
        onSwitchRoleAndNavigate={async (targetRole, tab, itemData) => {
          const ok = await switchRole(targetRole);
          if (ok) {
            setSelectedTab({ role: targetRole, tab, itemData });
          }
          return ok;
        }}
        latestNotification={latestNotification}
        liveStatus={liveStatus}
      />
    </div>
  );
}
