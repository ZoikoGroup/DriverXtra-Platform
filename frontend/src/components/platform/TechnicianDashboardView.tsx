"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Wrench,
  Clock,
  CheckCircle2,
  AlertCircle,
  Package,
  Search,
  RefreshCw,
  ClipboardList,
  Car,
  Phone,
  Calendar,
  Play,
  PauseCircle,
  ShieldCheck,
  History,
  Plus,
  Pencil,
  Trash2,
  X,
  Check,
  AlertTriangle,
  MessageSquare,
} from "lucide-react";
import { useAuth } from "@/lib/prototype-auth/auth-context";
import {
  api,
  ApiError,
  TechnicianDashboardSummary,
  TechnicianInventoryPartItem,
  TechnicianWorkOrderDetail,
  TechnicianWorkOrderLabourEntry,
  TechnicianWorkOrderSummary,
  TechnicianWorkOrderTask,
  WorkshopConversation,
} from "@/lib/api/client";
import {
  canAccessTechnicianDashboard,
  computeTechnicianSummaryFallback,
  createPartUsageIdempotencyKey,
  filterTechnicianWorkOrders,
  getPermittedTechnicianTransitions,
  resolveTechnicianWorkOrderDeepLink,
} from "@/lib/technician-dashboard-helpers";
import { formatOdometer } from "@/lib/regional-formatting";
import { WorkshopChatModal, WorkshopBookingChatSummary } from "./WorkshopChatModal";

const STATUS_BADGE_MAP: Record<string, string> = {
  ASSIGNED: "bg-indigo-100 text-indigo-800 border-indigo-200",
  IN_PROGRESS: "bg-blue-100 text-blue-800 border-blue-200",
  AWAITING_PARTS: "bg-amber-100 text-amber-900 border-amber-200",
  QUALITY_CHECK: "bg-purple-100 text-purple-800 border-purple-200",
  COMPLETED: "bg-emerald-100 text-emerald-800 border-emerald-200",
  CANCELLED: "bg-rose-100 text-rose-800 border-rose-200",
};

const TASK_STATUS_BADGE: Record<string, string> = {
  PENDING: "bg-slate-100 text-slate-700 border-slate-200",
  IN_PROGRESS: "bg-blue-100 text-blue-800 border-blue-200",
  BLOCKED: "bg-amber-100 text-amber-900 border-amber-200",
  COMPLETED: "bg-emerald-100 text-emerald-800 border-emerald-200",
};

const URGENCY_BADGE_MAP: Record<string, { label: string; classes: string }> = {
  OVERDUE: { label: "Overdue", classes: "bg-rose-100 text-rose-800 border-rose-200" },
  DUE_TODAY: { label: "Due Today", classes: "bg-amber-100 text-amber-900 border-amber-200" },
  DUE_SOON: { label: "Due Soon", classes: "bg-sky-100 text-sky-800 border-sky-200" },
};

function getErrorMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError) return err.message || fallback;
  if (err instanceof Error) return err.message || fallback;
  return fallback;
}

function formatMinutes(totalMins: number | null | undefined): string {
  const mins = Math.max(0, Number(totalMins || 0));
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  if (h === 0) return `${m}m`;
  if (m === 0) return `${h}h`;
  return `${h}h ${m}m`;
}

function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function toLocalDateTimeInputValue(date = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export interface TechnicianDashboardViewProps {
  initialWorkOrderId?: string;
  initialTaskId?: string;
  initialBookingId?: string;
  initialOpenChat?: boolean;
}

export default function TechnicianDashboardView({
  initialWorkOrderId,
  initialTaskId,
  initialBookingId,
  initialOpenChat,
}: TechnicianDashboardViewProps = {}) {
  const { user } = useAuth();
  const isAuthorizedTech = canAccessTechnicianDashboard(user);

  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [bannerSuccess, setBannerSuccess] = useState<string | null>(null);
  const [bannerError, setBannerError] = useState<string | null>(null);
  const [highlightedTaskId, setHighlightedTaskId] = useState<string | null>(initialTaskId || null);
  const [deepLinkNotice, setDeepLinkNotice] = useState<string | null>(null);
  const [chatModalOpen, setChatModalOpen] = useState(false);
  const [chatBookingId, setChatBookingId] = useState<string | null>(null);
  const [chatBookingSummary, setChatBookingSummary] = useState<WorkshopBookingChatSummary | undefined>(undefined);
  const [chatConversation, setChatConversation] = useState<WorkshopConversation | null>(null);
  const [openingChat, setOpeningChat] = useState(false);
  const chatRequestIdRef = useRef(0);

  const [workshopInfo, setWorkshopInfo] = useState<{ id: string; business_name: string; city: string } | null>(null);
  const [summary, setSummary] = useState<TechnicianDashboardSummary | null>(null);
  const [workOrders, setWorkOrders] = useState<TechnicianWorkOrderSummary[]>([]);
  const [statusFilter, setStatusFilter] = useState<string>("ALL");
  const [searchQuery, setSearchQuery] = useState<string>("");

  const [selectedWoId, setSelectedWoId] = useState<string | null>(null);
  const [selectedDetail, setSelectedDetail] = useState<TechnicianWorkOrderDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);

  // Status progress update state
  const [progressNoteInput, setProgressNoteInput] = useState<string>("");
  const [statusUpdating, setStatusUpdating] = useState(false);

  // Per-task inline edit state keyed by taskId
  const [taskDrafts, setTaskDrafts] = useState<
    Record<string, { status: TechnicianWorkOrderTask["status"]; notes: string }>
  >({});
  const [savingTaskId, setSavingTaskId] = useState<string | null>(null);

  // Labour logging form state
  const [labourTaskId, setLabourTaskId] = useState<string>("");
  const [labourDescription, setLabourDescription] = useState<string>("");
  const [labourMinutes, setLabourMinutes] = useState<string>("30");
  const [labourPerformedAt, setLabourPerformedAt] = useState<string>(() => toLocalDateTimeInputValue());
  const [labourNotes, setLabourNotes] = useState<string>("");
  const [labourSubmitting, setLabourSubmitting] = useState(false);

  // Edit own labour entry inline state
  const [editingLabourId, setEditingLabourId] = useState<string | null>(null);
  const [editLabourDesc, setEditLabourDesc] = useState<string>("");
  const [editLabourMinutes, setEditLabourMinutes] = useState<string>("");
  const [editLabourNotes, setEditLabourNotes] = useState<string>("");
  const [labourMutatingId, setLabourMutatingId] = useState<string | null>(null);

  // Spare parts inventory & usage form state
  const [inventoryItems, setInventoryItems] = useState<TechnicianInventoryPartItem[]>([]);
  const [inventorySearch, setInventorySearch] = useState<string>("");
  const [inventoryLoading, setInventoryLoading] = useState(false);
  const [selectedInventoryId, setSelectedInventoryId] = useState<string>("");
  const [partNameInput, setPartNameInput] = useState<string>("");
  const [partNumberInput, setPartNumberInput] = useState<string>("");
  const [partQuantityInput, setPartQuantityInput] = useState<string>("1");
  const [partDescriptionInput, setPartDescriptionInput] = useState<string>("");
  const [partIdempotencyKey, setPartIdempotencyKey] = useState<string>("");
  const [partSubmitting, setPartSubmitting] = useState(false);

  const syncTaskDrafts = useCallback((detail: TechnicianWorkOrderDetail) => {
    const next: Record<string, { status: TechnicianWorkOrderTask["status"]; notes: string }> = {};
    for (const task of detail.tasks || []) {
      next[task.id] = {
        status: task.status,
        notes: task.notes || "",
      };
    }
    setTaskDrafts(next);
  }, []);

  const openBookingChat = useCallback(
    async (bookingIdToOpen: string, summary?: WorkshopBookingChatSummary) => {
      const cleanBookingId = String(bookingIdToOpen || "").trim();
      if (!cleanBookingId) {
        setDeepLinkNotice("Booking identifier is missing for this conversation.");
        return;
      }
      const reqId = ++chatRequestIdRef.current;
      setOpeningChat(true);
      try {
        const conv = await api.workshops.messaging.getBookingConversation(cleanBookingId);
        if (reqId !== chatRequestIdRef.current) return;
        setChatConversation(conv);
        setChatBookingId(cleanBookingId);
        setChatBookingSummary(summary);
        setDeepLinkNotice(null);
        setChatModalOpen(true);
      } catch (err: unknown) {
        if (reqId !== chatRequestIdRef.current) return;
        setChatModalOpen(false);
        setChatConversation(null);
        setDeepLinkNotice(
          getErrorMessage(
            err,
            "You are not authorized to access this booking conversation, or the booking is unavailable."
          )
        );
      } finally {
        if (reqId === chatRequestIdRef.current) {
          setOpeningChat(false);
        }
      }
    },
    []
  );

  const loadWorkOrderDetail = useCallback(
    async (woId: string) => {
      setDetailLoading(true);
      setDetailError(null);
      try {
        const detail = await api.workshops.technician.getWorkOrder(woId);
        setSelectedDetail(detail);
        syncTaskDrafts(detail);
        setPartIdempotencyKey(createPartUsageIdempotencyKey(woId, detail.work_order_number));
      } catch (err: unknown) {
        setDetailError(getErrorMessage(err, "Unable to load work order details."));
      } finally {
        setDetailLoading(false);
      }
    },
    [syncTaskDrafts]
  );

  const loadInventory = useCallback(async (q?: string) => {
    setInventoryLoading(true);
    try {
      const res = await api.workshops.technician.listInventory({ q: q?.trim() || undefined });
      setInventoryItems(res.results || []);
    } catch {
      setInventoryItems([]);
    } finally {
      setInventoryLoading(false);
    }
  }, []);

  const loadDashboardData = useCallback(
    async (isManualRefresh = false, preserveSelectedId?: string | null) => {
      if (!isAuthorizedTech) {
        setLoading(false);
        return;
      }
      if (isManualRefresh) {
        setRefreshing(true);
      } else {
        setLoading(true);
      }
      setLoadError(null);

      try {
        const [dashRes, woRes] = await Promise.all([
          api.workshops.technician.getDashboard(),
          api.workshops.technician.listWorkOrders(),
        ]);
        setWorkshopInfo(dashRes.workshop || null);
        setSummary(dashRes.summary || null);
        const list = woRes.results || [];
        setWorkOrders(list);

        const targetId =
          preserveSelectedId && list.some((w) => w.id === preserveSelectedId)
            ? preserveSelectedId
            : selectedWoId && list.some((w) => w.id === selectedWoId)
              ? selectedWoId
              : list[0]?.id || null;

        setSelectedWoId(targetId);
        if (targetId) {
          await loadWorkOrderDetail(targetId);
        } else {
          setSelectedDetail(null);
        }
      } catch (err: unknown) {
        setLoadError(
          getErrorMessage(
            err,
            "Unable to load your Technician Dashboard. Verify your workshop technician membership is active."
          )
        );
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [isAuthorizedTech, loadWorkOrderDetail, selectedWoId]
  );

  useEffect(() => {
    let ignore = false;
    if (!isAuthorizedTech) {
      queueMicrotask(() => {
        if (!ignore) setLoading(false);
      });
      return () => {
        ignore = true;
      };
    }

    Promise.all([
      api.workshops.technician.getDashboard(),
      api.workshops.technician.listWorkOrders(),
      api.workshops.technician.listInventory().catch(() => ({ results: [], count: 0 })),
    ])
      .then(async ([dashRes, woRes, invRes]) => {
        if (ignore) return;
        setWorkshopInfo(dashRes.workshop || null);
        setSummary(dashRes.summary || null);
        const list = woRes.results || [];
        setWorkOrders(list);
        setInventoryItems(invRes.results || []);

        const resolution = resolveTechnicianWorkOrderDeepLink(list, {
          initialWorkOrderId,
          initialBookingId,
          initialTaskId,
        });
        const targetId = resolution.targetWorkOrderId;

        setSelectedWoId(targetId);
        if (targetId) {
          await loadWorkOrderDetail(targetId);
        } else {
          setSelectedDetail(null);
        }
        if (ignore) return;

        if (initialOpenChat) {
          const bookingTarget = resolution.matchedWorkOrder?.booking || initialBookingId;
          if (bookingTarget) {
            const matchedSummary = resolution.matchedWorkOrder
              ? {
                  bookingId: resolution.matchedWorkOrder.booking,
                  bookingNumber: resolution.matchedWorkOrder.booking_number,
                  workshopName: resolution.matchedWorkOrder.workshop_name,
                  vehicleYear: resolution.matchedWorkOrder.vehicle_year,
                  vehicleMake: resolution.matchedWorkOrder.vehicle_make,
                  vehicleModel: resolution.matchedWorkOrder.vehicle_model,
                  vehicleRegistrationPlate: resolution.matchedWorkOrder.vehicle_registration_plate,
                }
              : undefined;
            await openBookingChat(bookingTarget, matchedSummary);
            return;
          }
        }

        setDeepLinkNotice(resolution.notice);
      })
      .catch((err: unknown) => {
        if (!ignore) {
          setLoadError(
            getErrorMessage(
              err,
              "Unable to load your Technician Dashboard. Verify your workshop technician membership is active."
            )
          );
        }
      })
      .finally(() => {
        if (!ignore) setLoading(false);
      });

    return () => {
      ignore = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isAuthorizedTech]);

  // Respond to notification deep-link changes while already mounted
  useEffect(() => {
    if (!isAuthorizedTech || loading || loadError) return;
    if (!initialWorkOrderId && !initialTaskId && !initialBookingId && !initialOpenChat) return;

    queueMicrotask(() => {
      if (initialTaskId) {
        setHighlightedTaskId(initialTaskId);
      }
      if (!initialWorkOrderId && !initialBookingId) return;

      const resolution = resolveTechnicianWorkOrderDeepLink(workOrders, {
        initialWorkOrderId,
        initialBookingId,
        initialTaskId,
      });

      if (resolution.matchedWorkOrder) {
        setStatusFilter("ALL");
        setDeepLinkNotice(null);
        if (resolution.matchedWorkOrder.id !== selectedWoId) {
          setSelectedWoId(resolution.matchedWorkOrder.id);
          void loadWorkOrderDetail(resolution.matchedWorkOrder.id);
        }
      } else if (!initialOpenChat) {
        setDeepLinkNotice(resolution.notice);
      }

      if (initialOpenChat) {
        const bookingTarget = resolution.matchedWorkOrder?.booking || initialBookingId;
        if (bookingTarget) {
          const matchedSummary = resolution.matchedWorkOrder
            ? {
                bookingId: resolution.matchedWorkOrder.booking,
                bookingNumber: resolution.matchedWorkOrder.booking_number,
                workshopName: resolution.matchedWorkOrder.workshop_name,
                vehicleYear: resolution.matchedWorkOrder.vehicle_year,
                vehicleMake: resolution.matchedWorkOrder.vehicle_make,
                vehicleModel: resolution.matchedWorkOrder.vehicle_model,
                vehicleRegistrationPlate: resolution.matchedWorkOrder.vehicle_registration_plate,
              }
            : undefined;
          void openBookingChat(bookingTarget, matchedSummary);
        }
      }
    });
  }, [
    initialWorkOrderId,
    initialBookingId,
    initialTaskId,
    initialOpenChat,
    isAuthorizedTech,
    loading,
    loadError,
    workOrders,
    selectedWoId,
    loadWorkOrderDetail,
    openBookingChat,
  ]);

  const handleSelectWorkOrder = async (woId: string) => {
    setSelectedWoId(woId);
    setBannerError(null);
    setBannerSuccess(null);
    setProgressNoteInput("");
    setLabourTaskId("");
    setSelectedInventoryId("");
    setPartNameInput("");
    setPartNumberInput("");
    setPartDescriptionInput("");
    setPartQuantityInput("1");
    await loadWorkOrderDetail(woId);
  };

  const filteredWorkOrders = useMemo(
    () =>
      filterTechnicianWorkOrders(workOrders, {
        statusFilter,
        search: searchQuery,
      }),
    [workOrders, statusFilter, searchQuery]
  );

  const displaySummary = useMemo(() => {
    const fallback = computeTechnicianSummaryFallback(workOrders);
    return {
      total_assigned_work_orders: summary?.total_assigned_work_orders ?? fallback.total_assigned_work_orders,
      in_progress_count: summary?.in_progress_count ?? fallback.in_progress_count,
      awaiting_parts_count: summary?.awaiting_parts_count ?? fallback.awaiting_parts_count,
      pending_tasks_count: summary?.pending_tasks_count ?? 0,
      completed_tasks_count: summary?.completed_tasks_count ?? 0,
      total_labour_minutes_logged: summary?.total_labour_minutes_logged ?? 0,
    };
  }, [summary, workOrders]);

  const handleTransitionStatus = async (targetStatus: "IN_PROGRESS" | "AWAITING_PARTS" | "QUALITY_CHECK") => {
    if (!selectedDetail) return;
    setStatusUpdating(true);
    setBannerError(null);
    setBannerSuccess(null);

    try {
      const payload: {
        status: "IN_PROGRESS" | "AWAITING_PARTS" | "QUALITY_CHECK";
        progress_notes?: string;
        quality_notes?: string;
      } = { status: targetStatus };

      const note = progressNoteInput.trim();
      if (targetStatus === "QUALITY_CHECK") {
        payload.quality_notes = note;
        payload.progress_notes = note;
      } else if (note) {
        payload.progress_notes = note;
      }

      const res = await api.workshops.technician.updateStatus(selectedDetail.id, payload);
      setBannerSuccess(res.message || `Work order updated to ${targetStatus}.`);
      setProgressNoteInput("");
      await loadDashboardData(true, selectedDetail.id);
    } catch (err: unknown) {
      setBannerError(getErrorMessage(err, "Failed to update work order status."));
    } finally {
      setStatusUpdating(false);
    }
  };

  const handleSaveTaskProgress = async (task: TechnicianWorkOrderTask) => {
    if (!selectedDetail) return;
    const draft = taskDrafts[task.id];
    if (!draft) return;

    setSavingTaskId(task.id);
    setBannerError(null);
    setBannerSuccess(null);
    try {
      await api.workshops.technician.updateTask(selectedDetail.id, task.id, {
        status: draft.status,
        notes: draft.notes,
      });
      setBannerSuccess(`Task "${task.description}" updated.`);
      await loadDashboardData(true, selectedDetail.id);
    } catch (err: unknown) {
      setBannerError(getErrorMessage(err, "Failed to update task progress."));
    } finally {
      setSavingTaskId(null);
    }
  };

  const handleLogLabourSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedDetail) return;

    const mins = parseInt(labourMinutes, 10);
    if (!labourDescription.trim()) {
      setBannerError("Labour description is required.");
      return;
    }
    if (!Number.isFinite(mins) || mins <= 0) {
      setBannerError("Time spent must be a positive number of minutes.");
      return;
    }

    setLabourSubmitting(true);
    setBannerError(null);
    setBannerSuccess(null);
    try {
      const performedIso = labourPerformedAt ? new Date(labourPerformedAt).toISOString() : null;
      await api.workshops.technician.logLabour(selectedDetail.id, {
        description: labourDescription.trim(),
        minutes_spent: mins,
        task_id: labourTaskId || null,
        performed_at: performedIso,
        notes: labourNotes.trim(),
      });
      setBannerSuccess(`Logged ${mins} minutes of labour on ${selectedDetail.work_order_number}.`);
      setLabourDescription("");
      setLabourMinutes("30");
      setLabourNotes("");
      setLabourTaskId("");
      setLabourPerformedAt(toLocalDateTimeInputValue());
      await loadDashboardData(true, selectedDetail.id);
    } catch (err: unknown) {
      setBannerError(getErrorMessage(err, "Failed to record labour entry."));
    } finally {
      setLabourSubmitting(false);
    }
  };

  const handleStartEditLabour = (entry: TechnicianWorkOrderLabourEntry) => {
    setEditingLabourId(entry.id);
    setEditLabourDesc(entry.description);
    setEditLabourMinutes(String(entry.minutes_spent));
    setEditLabourNotes(entry.notes || "");
  };

  const handleSaveEditLabour = async (entryId: string) => {
    if (!selectedDetail) return;
    const mins = parseInt(editLabourMinutes, 10);
    if (!editLabourDesc.trim() || !Number.isFinite(mins) || mins <= 0) {
      setBannerError("Labour description and positive minutes are required.");
      return;
    }

    setLabourMutatingId(entryId);
    setBannerError(null);
    setBannerSuccess(null);
    try {
      await api.workshops.technician.updateLabour(selectedDetail.id, entryId, {
        description: editLabourDesc.trim(),
        minutes_spent: mins,
        notes: editLabourNotes.trim(),
      });
      setEditingLabourId(null);
      setBannerSuccess("Labour entry updated.");
      await loadDashboardData(true, selectedDetail.id);
    } catch (err: unknown) {
      setBannerError(getErrorMessage(err, "Failed to update labour entry."));
    } finally {
      setLabourMutatingId(null);
    }
  };

  const handleDeleteLabour = async (entryId: string) => {
    if (!selectedDetail) return;
    setLabourMutatingId(entryId);
    setBannerError(null);
    setBannerSuccess(null);
    try {
      await api.workshops.technician.deleteLabour(selectedDetail.id, entryId);
      setBannerSuccess("Labour entry removed.");
      await loadDashboardData(true, selectedDetail.id);
    } catch (err: unknown) {
      setBannerError(getErrorMessage(err, "Failed to delete labour entry."));
    } finally {
      setLabourMutatingId(null);
    }
  };

  const handleSelectInventoryItem = (itemId: string) => {
    setSelectedInventoryId(itemId);
    const chosen = inventoryItems.find((i) => i.id === itemId);
    if (chosen) {
      setPartNameInput(chosen.name);
      setPartNumberInput(chosen.mpn || "");
      setPartIdempotencyKey(createPartUsageIdempotencyKey(selectedDetail?.id || "wo", chosen.mpn || chosen.id));
    } else {
      setPartIdempotencyKey(createPartUsageIdempotencyKey(selectedDetail?.id || "wo", "manual"));
    }
  };

  const handleRecordPartSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedDetail) return;

    const qty = parseFloat(partQuantityInput);
    if (!partNameInput.trim()) {
      setBannerError("Part name is required to record parts usage.");
      return;
    }
    if (!Number.isFinite(qty) || qty <= 0) {
      setBannerError("Quantity used must be greater than zero.");
      return;
    }

    setPartSubmitting(true);
    setBannerError(null);
    setBannerSuccess(null);
    const activeKey = partIdempotencyKey || createPartUsageIdempotencyKey(selectedDetail.id, partNumberInput);
    if (!partIdempotencyKey) {
      setPartIdempotencyKey(activeKey);
    }

    try {
      const created = await api.workshops.technician.recordPartUsage(selectedDetail.id, {
        part_name: partNameInput.trim(),
        part_number: partNumberInput.trim(),
        quantity: qty,
        description: partDescriptionInput.trim(),
        inventory_item_id: selectedInventoryId || null,
        idempotency_key: activeKey,
      });
      setBannerSuccess(
        `Recorded ${created.part_name} (Qty: ${created.quantity})${created.is_stock_deducted ? " and updated workshop stock" : ""}.`
      );
      setSelectedInventoryId("");
      setPartNameInput("");
      setPartNumberInput("");
      setPartQuantityInput("1");
      setPartDescriptionInput("");
      setPartIdempotencyKey(createPartUsageIdempotencyKey(selectedDetail.id, selectedDetail.work_order_number));
      await Promise.all([loadDashboardData(true, selectedDetail.id), loadInventory(inventorySearch)]);
    } catch (err: unknown) {
      setBannerError(getErrorMessage(err, "Failed to record spare part usage."));
    } finally {
      setPartSubmitting(false);
    }
  };

  if (!isAuthorizedTech) {
    return (
      <div className="p-6 max-w-4xl mx-auto">
        <div className="bg-amber-50 border border-amber-200 text-amber-900 rounded-2xl p-6 flex items-start gap-3">
          <AlertCircle className="w-5 h-5 text-amber-600 shrink-0 mt-0.5" />
          <div>
            <h2 className="text-base font-black">Technician Access Required</h2>
            <p className="text-xs mt-1 text-amber-800">
              You must hold an active TECHNICIAN or Workshop operational membership in an active WORKSHOP context to view the Technician Dashboard.
            </p>
          </div>
        </div>
      </div>
    );
  }

  if (loading) {
    return (
      <div className="min-h-[460px] flex items-center justify-center p-8">
        <div className="flex flex-col items-center gap-3 text-slate-500">
          <RefreshCw className="w-8 h-8 animate-spin text-indigo-600" />
          <span className="text-sm font-bold">Loading Technician Dashboard...</span>
        </div>
      </div>
    );
  }

  const permittedTransitions = selectedDetail
    ? getPermittedTechnicianTransitions(selectedDetail.status, selectedDetail.available_transitions)
    : [];
  const isJobLocked = selectedDetail?.status === "COMPLETED" || selectedDetail?.status === "CANCELLED";
  const editableTasks = (selectedDetail?.tasks || []).filter((t) => t.can_current_user_edit);

  return (
    <div className="p-6 max-w-7xl mx-auto space-y-6">
      {/* Header Banner */}
      <div className="bg-slate-950 text-white rounded-3xl p-6 shadow-sm border border-slate-800 flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div className="space-y-1">
          <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full bg-indigo-500/15 text-indigo-300 text-xs font-bold border border-indigo-500/30">
            <Wrench className="w-3.5 h-3.5" />
            <span>Technician Execution Workspace</span>
          </div>
          <h1 className="text-2xl font-black tracking-tight text-white">
            {workshopInfo?.business_name || user?.organizationName || "Workshop Technician Dashboard"}
          </h1>
          <p className="text-xs text-slate-400 max-w-2xl">
            View assigned work orders, update repair tasks and job status, log technician labour entries, and record spare parts consumed from workshop inventory.
          </p>
        </div>

        <button
          type="button"
          onClick={() => void loadDashboardData(true, selectedWoId)}
          disabled={refreshing}
          className="self-start md:self-auto px-4 py-2.5 rounded-2xl bg-slate-800 hover:bg-slate-700 text-white text-xs font-bold border border-slate-700 flex items-center gap-2 transition"
        >
          <RefreshCw className={`w-4 h-4 ${refreshing ? "animate-spin text-indigo-400" : ""}`} />
          <span>Refresh Jobs</span>
        </button>
      </div>

      {/* Feedback Banners */}
      {loadError && (
        <div className="bg-rose-50 border border-rose-200 text-rose-900 rounded-2xl p-4 text-xs flex items-center gap-2.5">
          <AlertCircle className="w-4 h-4 text-rose-600 shrink-0" />
          <span className="font-semibold">{loadError}</span>
        </div>
      )}

      {deepLinkNotice && (
        <div className="bg-amber-50 border border-amber-200 text-amber-900 rounded-2xl p-4 text-xs flex items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 text-amber-600 shrink-0" />
            <span className="font-semibold">{deepLinkNotice}</span>
          </div>
          <button type="button" onClick={() => setDeepLinkNotice(null)} className="text-amber-700 hover:text-amber-900">
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      {bannerError && (
        <div className="bg-rose-50 border border-rose-200 text-rose-900 rounded-2xl p-4 text-xs flex items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <AlertCircle className="w-4 h-4 text-rose-600 shrink-0" />
            <span className="font-semibold">{bannerError}</span>
          </div>
          <button type="button" onClick={() => setBannerError(null)} className="text-rose-500 hover:text-rose-700">
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      {bannerSuccess && (
        <div className="bg-emerald-50 border border-emerald-200 text-emerald-900 rounded-2xl p-4 text-xs flex items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0" />
            <span className="font-semibold">{bannerSuccess}</span>
          </div>
          <button type="button" onClick={() => setBannerSuccess(null)} className="text-emerald-600 hover:text-emerald-800">
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      {/* KPI Summary Cards */}
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
        <div className="bg-white rounded-2xl border border-slate-200 p-4 shadow-sm">
          <span className="text-[11px] font-bold text-slate-500 uppercase tracking-wider">Assigned Jobs</span>
          <div className="text-2xl font-black text-slate-900 mt-1">{displaySummary.total_assigned_work_orders}</div>
        </div>
        <div className="bg-white rounded-2xl border border-blue-200 p-4 shadow-sm">
          <span className="text-[11px] font-bold text-blue-600 uppercase tracking-wider">In Progress</span>
          <div className="text-2xl font-black text-blue-900 mt-1">{displaySummary.in_progress_count}</div>
        </div>
        <div className="bg-white rounded-2xl border border-amber-200 p-4 shadow-sm">
          <span className="text-[11px] font-bold text-amber-700 uppercase tracking-wider">Awaiting Parts</span>
          <div className="text-2xl font-black text-amber-900 mt-1">{displaySummary.awaiting_parts_count}</div>
        </div>
        <div className="bg-white rounded-2xl border border-slate-200 p-4 shadow-sm">
          <span className="text-[11px] font-bold text-slate-500 uppercase tracking-wider">Pending Tasks</span>
          <div className="text-2xl font-black text-slate-900 mt-1">{displaySummary.pending_tasks_count}</div>
        </div>
        <div className="bg-white rounded-2xl border border-emerald-200 p-4 shadow-sm">
          <span className="text-[11px] font-bold text-emerald-700 uppercase tracking-wider">Completed Tasks</span>
          <div className="text-2xl font-black text-emerald-900 mt-1">{displaySummary.completed_tasks_count}</div>
        </div>
        <div className="bg-white rounded-2xl border border-indigo-200 p-4 shadow-sm">
          <span className="text-[11px] font-bold text-indigo-700 uppercase tracking-wider">My Logged Time</span>
          <div className="text-2xl font-black text-indigo-900 mt-1">
            {formatMinutes(displaySummary.total_labour_minutes_logged)}
          </div>
        </div>
      </div>

      {/* Filter & Search Toolbar */}
      <div className="bg-white rounded-2xl border border-slate-200 p-4 shadow-sm flex flex-col lg:flex-row lg:items-center justify-between gap-4">
        <div className="flex flex-wrap items-center gap-1.5">
          {[
            { label: "All Assigned", value: "ALL" },
            { label: "Assigned", value: "ASSIGNED" },
            { label: "In Progress", value: "IN_PROGRESS" },
            { label: "Awaiting Parts", value: "AWAITING_PARTS" },
            { label: "Quality Check", value: "QUALITY_CHECK" },
            { label: "Completed", value: "COMPLETED" },
          ].map((tab) => {
            const count =
              tab.value === "ALL"
                ? workOrders.length
                : workOrders.filter((w) => w.status === tab.value).length;
            return (
              <button
                key={tab.value}
                type="button"
                onClick={() => setStatusFilter(tab.value)}
                className={`px-3 py-1.5 rounded-xl text-xs font-bold transition ${
                  statusFilter === tab.value
                    ? "bg-indigo-600 text-white shadow-sm"
                    : "bg-slate-50 text-slate-600 hover:bg-slate-100 border border-slate-200"
                }`}
              >
                {tab.label} ({count})
              </button>
            );
          })}
        </div>

        <div className="relative w-full lg:w-80">
          <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Search job #, reg plate, VIN, customer..."
            className="w-full pl-9 pr-3 py-2 rounded-xl border border-slate-200 text-xs focus:outline-none focus:ring-2 focus:ring-indigo-500"
          />
        </div>
      </div>

      {/* Main Master-Detail Workspace */}
      {filteredWorkOrders.length === 0 ? (
        <div className="bg-white rounded-2xl border border-slate-200 p-12 text-center shadow-sm space-y-2">
          <ClipboardList className="w-10 h-10 text-slate-300 mx-auto" />
          <h3 className="text-sm font-black text-slate-800">No Assigned Work Orders Found</h3>
          <p className="text-xs text-slate-500 max-w-md mx-auto">
            {workOrders.length === 0
              ? "You currently have no work orders assigned as lead technician or task technician."
              : "No assigned jobs match the current status or search filter."}
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
          {/* Left Column: My Assigned Jobs */}
          <div className="lg:col-span-5 space-y-3">
            {filteredWorkOrders.map((wo) => {
              const isSelected = wo.id === selectedWoId;
              const urgencyMeta = wo.schedule_urgency ? URGENCY_BADGE_MAP[wo.schedule_urgency] : undefined;
              const progressPct =
                wo.task_count > 0 ? Math.round((wo.completed_task_count / wo.task_count) * 100) : 0;

              return (
                <button
                  key={wo.id}
                  type="button"
                  onClick={() => void handleSelectWorkOrder(wo.id)}
                  className={`w-full text-left bg-white rounded-2xl border p-4 transition shadow-sm space-y-2.5 ${
                    isSelected
                      ? "border-indigo-600 ring-2 ring-indigo-500/20"
                      : "border-slate-200 hover:border-slate-300"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-xs font-black text-slate-900 bg-slate-100 px-2 py-0.5 rounded-lg">
                        {wo.work_order_number}
                      </span>
                      <span
                        className={`text-[10px] font-black uppercase px-2 py-0.5 rounded-full border ${
                          STATUS_BADGE_MAP[wo.status] || "bg-slate-100 text-slate-700 border-slate-200"
                        }`}
                      >
                        {wo.status_display}
                      </span>
                    </div>
                    {urgencyMeta && (
                      <span
                        className={`text-[10px] font-bold px-2 py-0.5 rounded-full border ${urgencyMeta.classes}`}
                      >
                        {urgencyMeta.label}
                      </span>
                    )}
                  </div>

                  <div>
                    <div className="text-sm font-black text-slate-900">
                      {wo.vehicle_year ? `${wo.vehicle_year} ` : ""}
                      {wo.vehicle_make} {wo.vehicle_model}
                      {wo.vehicle_registration_plate && (
                        <span className="ml-2 font-mono text-xs text-slate-600 bg-slate-100 px-1.5 py-0.5 rounded">
                          {wo.vehicle_registration_plate}
                        </span>
                      )}
                    </div>
                    {wo.service_summary && (
                      <p className="text-xs text-slate-600 font-medium mt-0.5 line-clamp-1">
                        {wo.service_summary}
                      </p>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center gap-3 text-[11px] text-slate-500">
                    <span>Customer: <strong className="text-slate-700">{wo.buyer_name}</strong></span>
                    <span>&bull;</span>
                    <span>
                      {wo.is_lead_technician ? "Lead Technician" : `${wo.my_assigned_tasks_count} Assigned Task(s)`}
                    </span>
                  </div>

                  {(wo.scheduled_appointment_start || wo.preferred_date) && (
                    <div className="flex items-center gap-1.5 text-[11px] text-slate-500">
                      <Calendar className="w-3.5 h-3.5 text-slate-400" />
                      <span>
                        {wo.scheduled_appointment_start
                          ? `Scheduled: ${formatDateTime(wo.scheduled_appointment_start)}`
                          : `Preferred: ${wo.preferred_date}${wo.preferred_time_slot ? ` (${wo.preferred_time_slot})` : ""}`}
                      </span>
                    </div>
                  )}

                  <div className="pt-1 space-y-1">
                    <div className="flex items-center justify-between text-[11px] font-semibold text-slate-600">
                      <span>Tasks: {wo.completed_task_count}/{wo.task_count} completed</span>
                      <span>{formatMinutes(wo.total_actual_labour_minutes)} / {formatMinutes(wo.total_estimated_labour_minutes)}</span>
                    </div>
                    <div className="w-full h-1.5 bg-slate-100 rounded-full overflow-hidden">
                      <div
                        className="h-full bg-indigo-600 transition-all"
                        style={{ width: `${progressPct}%` }}
                      />
                    </div>
                  </div>
                </button>
              );
            })}
          </div>

          {/* Right Column: Work Order Detail Execution Panel */}
          <div className="lg:col-span-7">
            {detailLoading && !selectedDetail ? (
              <div className="bg-white rounded-2xl border border-slate-200 p-10 flex items-center justify-center">
                <RefreshCw className="w-6 h-6 animate-spin text-indigo-600" />
              </div>
            ) : detailError ? (
              <div className="bg-rose-50 border border-rose-200 rounded-2xl p-6 text-xs text-rose-900">
                {detailError}
              </div>
            ) : selectedDetail ? (
              <div className="bg-white rounded-3xl border border-slate-200 shadow-sm p-6 space-y-6">
                {/* Detail Header */}
                <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-4 pb-4 border-b border-slate-100">
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-sm font-black bg-slate-950 text-white px-2.5 py-1 rounded-xl">
                        {selectedDetail.work_order_number}
                      </span>
                      <span
                        className={`text-xs font-black px-2.5 py-0.5 rounded-full border ${
                          STATUS_BADGE_MAP[selectedDetail.status] || "bg-slate-100 text-slate-700"
                        }`}
                      >
                        {selectedDetail.status_display}
                      </span>
                      {selectedDetail.is_lead_technician && (
                        <span className="text-[11px] font-bold bg-indigo-50 text-indigo-700 border border-indigo-200 px-2.5 py-0.5 rounded-full">
                          Lead Technician
                        </span>
                      )}
                    </div>
                    <h2 className="text-lg font-black text-slate-900 mt-2 flex items-center gap-2">
                      <Car className="w-5 h-5 text-indigo-600 shrink-0" />
                      <span>
                        {selectedDetail.vehicle_year ? `${selectedDetail.vehicle_year} ` : ""}
                        {selectedDetail.vehicle_make} {selectedDetail.vehicle_model}
                      </span>
                    </h2>
                    <div className="text-xs text-slate-500 mt-1 flex flex-wrap gap-3">
                      {selectedDetail.vehicle_registration_plate && (
                        <span>Reg: <strong className="font-mono text-slate-800">{selectedDetail.vehicle_registration_plate}</strong></span>
                      )}
                      {selectedDetail.vehicle_vin && (
                        <span>VIN: <strong className="font-mono text-slate-800">{selectedDetail.vehicle_vin}</strong></span>
                      )}
                      {selectedDetail.current_odometer !== null && selectedDetail.current_odometer !== undefined && (
                        <span>
                          Odometer: <strong className="text-slate-800">
                            {formatOdometer(
                              selectedDetail.current_odometer,
                              selectedDetail.odometer_unit,
                              selectedDetail.workshop_country
                            )}
                          </strong>
                        </span>
                      )}
                    </div>
                  </div>

                  <div className="text-xs text-slate-600 bg-slate-50 border border-slate-200 rounded-2xl p-3 space-y-1 shrink-0">
                    <div className="font-bold text-slate-900">{selectedDetail.buyer_name}</div>
                    {selectedDetail.buyer_phone && (
                      <div className="flex items-center gap-1.5 text-slate-600">
                        <Phone className="w-3.5 h-3.5 text-slate-400" />
                        <span>{selectedDetail.buyer_phone}</span>
                      </div>
                    )}
                    <div className="text-[11px] text-slate-500">
                      Workshop: <strong className="text-slate-700">{selectedDetail.workshop_name}</strong>
                    </div>
                    {selectedDetail.booking && (
                      <button
                        type="button"
                        disabled={openingChat}
                        onClick={() =>
                          void openBookingChat(selectedDetail.booking, {
                            bookingId: selectedDetail.booking,
                            bookingNumber: selectedDetail.booking_number,
                            workshopName: selectedDetail.workshop_name,
                            vehicleYear: selectedDetail.vehicle_year,
                            vehicleMake: selectedDetail.vehicle_make,
                            vehicleModel: selectedDetail.vehicle_model,
                            vehicleRegistrationPlate: selectedDetail.vehicle_registration_plate,
                          })
                        }
                        className="mt-1.5 inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 text-white text-[11px] font-bold transition"
                      >
                        <MessageSquare className="w-3.5 h-3.5" />
                        {openingChat ? "Opening..." : "Booking Chat"}
                      </button>
                    )}
                  </div>
                </div>

                {/* Faults & Customer Notes */}
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
                  <div className="bg-amber-50/70 border border-amber-200 rounded-2xl p-3.5 space-y-1">
                    <span className="text-[10px] font-black uppercase tracking-wider text-amber-800 block">
                      Reported Problem / Faults
                    </span>
                    <p className="text-slate-800 whitespace-pre-wrap">
                      {selectedDetail.reported_faults || "No specific faults recorded on booking."}
                    </p>
                  </div>
                  <div className="bg-slate-50 border border-slate-200 rounded-2xl p-3.5 space-y-1">
                    <span className="text-[10px] font-black uppercase tracking-wider text-slate-600 block">
                      Customer Notes & Schedule
                    </span>
                    <p className="text-slate-800 whitespace-pre-wrap">
                      {selectedDetail.customer_notes || "No additional customer notes."}
                    </p>
                    {selectedDetail.scheduled_appointment_start && (
                      <div className="pt-1 text-[11px] font-semibold text-indigo-700">
                        Slot: {formatDateTime(selectedDetail.scheduled_appointment_start)}
                      </div>
                    )}
                  </div>
                </div>

                {/* Repair Progress Workflow Controls */}
                <div className="bg-slate-50 border border-slate-200 rounded-2xl p-4 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs font-black text-slate-900 uppercase tracking-wider flex items-center gap-1.5">
                      <Play className="w-3.5 h-3.5 text-indigo-600" />
                      Repair Progress & Status Updates
                    </span>
                    <div className="text-[11px] text-slate-500">
                      Started: {formatDateTime(selectedDetail.started_at)}
                    </div>
                  </div>

                  {permittedTransitions.length > 0 ? (
                    <div className="space-y-3">
                      <textarea
                        rows={2}
                        value={progressNoteInput}
                        onChange={(e) => setProgressNoteInput(e.target.value)}
                        placeholder="Add repair progress note or quality check summary before changing status..."
                        className="w-full px-3 py-2 rounded-xl border border-slate-200 text-xs bg-white focus:outline-none focus:ring-2 focus:ring-indigo-500"
                      />
                      <div className="flex flex-wrap gap-2">
                        {permittedTransitions.includes("IN_PROGRESS") && (
                          <button
                            type="button"
                            disabled={statusUpdating}
                            onClick={() => void handleTransitionStatus("IN_PROGRESS")}
                            className="px-4 py-2 rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-xs font-bold flex items-center gap-1.5 disabled:opacity-50"
                          >
                            <Play className="w-3.5 h-3.5" />
                            <span>{selectedDetail.status === "AWAITING_PARTS" ? "Resume Repair" : "Start Repair"}</span>
                          </button>
                        )}
                        {permittedTransitions.includes("AWAITING_PARTS") && (
                          <button
                            type="button"
                            disabled={statusUpdating}
                            onClick={() => void handleTransitionStatus("AWAITING_PARTS")}
                            className="px-4 py-2 rounded-xl bg-amber-500 hover:bg-amber-600 text-white text-xs font-bold flex items-center gap-1.5 disabled:opacity-50"
                          >
                            <PauseCircle className="w-3.5 h-3.5" />
                            <span>Mark Awaiting Parts</span>
                          </button>
                        )}
                        {permittedTransitions.includes("QUALITY_CHECK") && (
                          <button
                            type="button"
                            disabled={statusUpdating}
                            onClick={() => void handleTransitionStatus("QUALITY_CHECK")}
                            className="px-4 py-2 rounded-xl bg-purple-600 hover:bg-purple-700 text-white text-xs font-bold flex items-center gap-1.5 disabled:opacity-50"
                          >
                            <ShieldCheck className="w-3.5 h-3.5" />
                            <span>Submit for Quality Check</span>
                          </button>
                        )}
                      </div>
                    </div>
                  ) : (
                    <div className="text-xs text-slate-600 bg-white border border-slate-200 rounded-xl p-3 flex items-center gap-2">
                      <AlertTriangle className="w-4 h-4 text-amber-500 shrink-0" />
                      <span>
                        {selectedDetail.status === "QUALITY_CHECK"
                          ? "Awaiting Workshop Owner/Admin quality inspection approval. Technicians cannot complete, reopen, or cancel work orders."
                          : `Work order is ${selectedDetail.status_display}. No technician transitions available.`}
                      </span>
                    </div>
                  )}
                </div>

                {/* Approved Scope & Required Parts (Non-Financial) */}
                {(selectedDetail.approved_scope_items?.length || selectedDetail.approved_additional_work?.length) ? (
                  <div className="space-y-2">
                    <h3 className="text-xs font-black text-slate-900 uppercase tracking-wider">
                      Approved Repair Scope & Parts Required
                    </h3>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                      {(selectedDetail.approved_scope_items || []).map((item) => (
                        <div
                          key={item.id}
                          className="p-2.5 rounded-xl bg-slate-50 border border-slate-200 text-xs flex items-center justify-between gap-2"
                        >
                          <div>
                            <span className="text-[10px] font-black uppercase text-indigo-700 mr-1.5">
                              {item.item_type}
                            </span>
                            <span className="font-semibold text-slate-900">{item.description}</span>
                            {item.part_number && (
                              <span className="block font-mono text-[10px] text-slate-500">
                                Part #: {item.part_number}
                              </span>
                            )}
                          </div>
                          <span className="font-bold text-slate-700 shrink-0">Qty {item.quantity}</span>
                        </div>
                      ))}
                    </div>
                    {(selectedDetail.approved_additional_work || []).map((co) => (
                      <div key={co.id} className="p-3 rounded-xl bg-emerald-50/70 border border-emerald-200 text-xs space-y-1">
                        <div className="font-bold text-emerald-900">
                          Approved Change Order {co.change_order_number}: {co.reason}
                        </div>
                        <ul className="list-disc pl-4 text-emerald-800 space-y-0.5">
                          {co.items.map((ci) => (
                            <li key={ci.id}>
                              [{ci.item_type}] {ci.description} (Qty {ci.quantity})
                            </li>
                          ))}
                        </ul>
                      </div>
                    ))}
                  </div>
                ) : null}

                {/* Assigned Tasks Section */}
                <div className="space-y-3">
                  <div className="flex items-center justify-between">
                    <h3 className="text-xs font-black text-slate-900 uppercase tracking-wider">
                      Work Order Tasks ({selectedDetail.tasks.length})
                    </h3>
                    <span className="text-[11px] text-slate-500">
                      Actual vs Est. Labour: <strong>{formatMinutes(selectedDetail.total_actual_labour_minutes)}</strong> / {formatMinutes(selectedDetail.total_estimated_labour_minutes)}
                    </span>
                  </div>

                  {selectedDetail.tasks.length === 0 ? (
                    <div className="text-xs text-slate-500 bg-slate-50 rounded-xl p-4 border border-slate-200">
                      No discrete tasks have been broken out on this work order yet. You can still log work-order labour below.
                    </div>
                  ) : (
                    <div className="space-y-2.5">
                      {selectedDetail.tasks.map((task) => {
                        const draft = taskDrafts[task.id] || { status: task.status, notes: task.notes || "" };
                        const isHighlightedTask = highlightedTaskId === task.id;
                        return (
                          <div
                            key={task.id}
                            data-task-id={task.id}
                            className={`p-3.5 rounded-2xl border space-y-2.5 text-xs ${
                              isHighlightedTask
                                ? "border-indigo-500 bg-indigo-50/70 ring-2 ring-indigo-500/20"
                                : "border-slate-200 bg-slate-50/60"
                            }`}
                          >
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div>
                                <div className="font-bold text-slate-900">{task.description}</div>
                                <div className="text-[11px] text-slate-500 mt-0.5 flex flex-wrap gap-2">
                                  <span>Assigned: <strong>{task.assigned_technician_name || "Lead Tech"}</strong></span>
                                  <span>&bull;</span>
                                  <span>Est: {formatMinutes(task.estimated_labour_minutes)}</span>
                                  <span>&bull;</span>
                                  <span>Logged: {formatMinutes(task.actual_labour_minutes)}</span>
                                  {task.completed_at && (
                                    <>
                                      <span>&bull;</span>
                                      <span>Completed: {formatDateTime(task.completed_at)}</span>
                                    </>
                                  )}
                                </div>
                              </div>
                              <span
                                className={`text-[10px] font-black uppercase px-2 py-0.5 rounded-full border ${
                                  TASK_STATUS_BADGE[task.status] || "bg-slate-100 text-slate-700"
                                }`}
                              >
                                {task.status_display || task.status}
                              </span>
                            </div>

                            {task.can_current_user_edit && !isJobLocked ? (
                              <div className="grid grid-cols-1 sm:grid-cols-12 gap-2 pt-1">
                                <div className="sm:col-span-4">
                                  <select
                                    value={draft.status}
                                    onChange={(e) =>
                                      setTaskDrafts((prev) => ({
                                        ...prev,
                                        [task.id]: {
                                          ...draft,
                                          status: e.target.value as TechnicianWorkOrderTask["status"],
                                        },
                                      }))
                                    }
                                    className="w-full px-2.5 py-1.5 rounded-xl border border-slate-200 bg-white text-xs font-bold"
                                  >
                                    <option value="PENDING">Pending</option>
                                    <option value="IN_PROGRESS">In Progress</option>
                                    <option value="BLOCKED">Blocked</option>
                                    <option value="COMPLETED">Completed</option>
                                  </select>
                                </div>
                                <div className="sm:col-span-6">
                                  <input
                                    type="text"
                                    value={draft.notes}
                                    onChange={(e) =>
                                      setTaskDrafts((prev) => ({
                                        ...prev,
                                        [task.id]: { ...draft, notes: e.target.value },
                                      }))
                                    }
                                    placeholder="Work performed / inspection note..."
                                    className="w-full px-2.5 py-1.5 rounded-xl border border-slate-200 bg-white text-xs"
                                  />
                                </div>
                                <div className="sm:col-span-2">
                                  <button
                                    type="button"
                                    disabled={savingTaskId === task.id}
                                    onClick={() => void handleSaveTaskProgress(task)}
                                    className="w-full px-3 py-1.5 rounded-xl bg-slate-900 hover:bg-slate-800 text-white font-bold flex items-center justify-center gap-1 disabled:opacity-50"
                                  >
                                    {savingTaskId === task.id ? (
                                      <RefreshCw className="w-3.5 h-3.5 animate-spin" />
                                    ) : (
                                      <Check className="w-3.5 h-3.5" />
                                    )}
                                    <span>Save</span>
                                  </button>
                                </div>
                              </div>
                            ) : (
                              task.notes && <p className="text-[11px] text-slate-600 italic">Notes: {task.notes}</p>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>

                {/* Labour Time Logging & History */}
                <div className="space-y-3 pt-2 border-t border-slate-100">
                  <div className="flex items-center justify-between">
                    <h3 className="text-xs font-black text-slate-900 uppercase tracking-wider flex items-center gap-1.5">
                      <Clock className="w-3.5 h-3.5 text-indigo-600" />
                      Labour Entries ({selectedDetail.labour_entries.length})
                    </h3>
                    <span className="text-[11px] text-slate-500">
                      Total Recorded: <strong>{formatMinutes(selectedDetail.total_actual_labour_minutes)}</strong>
                    </span>
                  </div>

                  {!isJobLocked && (
                    <form onSubmit={handleLogLabourSubmit} className="bg-indigo-50/50 border border-indigo-100 rounded-2xl p-3.5 space-y-2.5 text-xs">
                      <div className="grid grid-cols-1 sm:grid-cols-12 gap-2">
                        <div className="sm:col-span-5">
                          <label className="block text-[10px] font-bold text-slate-600 uppercase mb-1">
                            Labour Description
                          </label>
                          <input
                            type="text"
                            required
                            value={labourDescription}
                            onChange={(e) => setLabourDescription(e.target.value)}
                            placeholder="e.g. Calliper slide service & bleed"
                            className="w-full px-2.5 py-1.5 rounded-xl border border-slate-200 bg-white"
                          />
                        </div>
                        <div className="sm:col-span-4">
                          <label className="block text-[10px] font-bold text-slate-600 uppercase mb-1">
                            Task (Optional)
                          </label>
                          <select
                            value={labourTaskId}
                            onChange={(e) => setLabourTaskId(e.target.value)}
                            className="w-full px-2.5 py-1.5 rounded-xl border border-slate-200 bg-white"
                          >
                            <option value="">General Work Order Labour</option>
                            {editableTasks.map((t) => (
                              <option key={t.id} value={t.id}>
                                {t.description}
                              </option>
                            ))}
                          </select>
                        </div>
                        <div className="sm:col-span-3">
                          <label className="block text-[10px] font-bold text-slate-600 uppercase mb-1">
                            Minutes Spent
                          </label>
                          <input
                            type="number"
                            min={1}
                            max={1440}
                            required
                            value={labourMinutes}
                            onChange={(e) => setLabourMinutes(e.target.value)}
                            className="w-full px-2.5 py-1.5 rounded-xl border border-slate-200 bg-white font-mono"
                          />
                        </div>
                      </div>

                      <div className="grid grid-cols-1 sm:grid-cols-12 gap-2 items-end">
                        <div className="sm:col-span-4">
                          <label className="block text-[10px] font-bold text-slate-600 uppercase mb-1">
                            Date & Time
                          </label>
                          <input
                            type="datetime-local"
                            value={labourPerformedAt}
                            onChange={(e) => setLabourPerformedAt(e.target.value)}
                            className="w-full px-2.5 py-1.5 rounded-xl border border-slate-200 bg-white text-xs"
                          />
                        </div>
                        <div className="sm:col-span-5">
                          <label className="block text-[10px] font-bold text-slate-600 uppercase mb-1">
                            Progress Notes
                          </label>
                          <input
                            type="text"
                            value={labourNotes}
                            onChange={(e) => setLabourNotes(e.target.value)}
                            placeholder="Torque spec, observations..."
                            className="w-full px-2.5 py-1.5 rounded-xl border border-slate-200 bg-white"
                          />
                        </div>
                        <div className="sm:col-span-3">
                          <button
                            type="submit"
                            disabled={labourSubmitting}
                            className="w-full px-3 py-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white font-bold flex items-center justify-center gap-1 disabled:opacity-50"
                          >
                            {labourSubmitting ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Plus className="w-3.5 h-3.5" />}
                            <span>Log Labour</span>
                          </button>
                        </div>
                      </div>
                    </form>
                  )}

                  {selectedDetail.labour_entries.length > 0 && (
                    <div className="divide-y divide-slate-100 border border-slate-200 rounded-2xl overflow-hidden text-xs">
                      {selectedDetail.labour_entries.map((entry) => (
                        <div key={entry.id} className="p-3 bg-white flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                          {editingLabourId === entry.id ? (
                            <div className="w-full grid grid-cols-1 sm:grid-cols-12 gap-2">
                              <input
                                type="text"
                                value={editLabourDesc}
                                onChange={(e) => setEditLabourDesc(e.target.value)}
                                className="sm:col-span-5 px-2.5 py-1 rounded-lg border border-slate-200"
                              />
                              <input
                                type="number"
                                min={1}
                                value={editLabourMinutes}
                                onChange={(e) => setEditLabourMinutes(e.target.value)}
                                className="sm:col-span-2 px-2.5 py-1 rounded-lg border border-slate-200 font-mono"
                              />
                              <input
                                type="text"
                                value={editLabourNotes}
                                onChange={(e) => setEditLabourNotes(e.target.value)}
                                className="sm:col-span-3 px-2.5 py-1 rounded-lg border border-slate-200"
                              />
                              <div className="sm:col-span-2 flex gap-1">
                                <button
                                  type="button"
                                  disabled={labourMutatingId === entry.id}
                                  onClick={() => void handleSaveEditLabour(entry.id)}
                                  className="px-2 py-1 rounded-lg bg-emerald-600 text-white font-bold"
                                >
                                  Save
                                </button>
                                <button
                                  type="button"
                                  onClick={() => setEditingLabourId(null)}
                                  className="px-2 py-1 rounded-lg bg-slate-100 text-slate-700 font-bold"
                                >
                                  Cancel
                                </button>
                              </div>
                            </div>
                          ) : (
                            <>
                              <div>
                                <div className="font-bold text-slate-900">
                                  {entry.description}
                                  <span className="ml-2 font-mono text-indigo-700 bg-indigo-50 px-1.5 py-0.5 rounded">
                                    {entry.minutes_spent}m
                                  </span>
                                </div>
                                <div className="text-[11px] text-slate-500 mt-0.5">
                                  {entry.technician_name || "Technician"} &bull; {formatDateTime(entry.performed_at)}
                                  {entry.task_description ? ` &bull; Task: ${entry.task_description}` : ""}
                                </div>
                                {entry.notes && <div className="text-[11px] text-slate-600 mt-0.5">{entry.notes}</div>}
                              </div>
                              {entry.can_edit && (
                                <div className="flex items-center gap-1.5 shrink-0">
                                  <button
                                    type="button"
                                    onClick={() => handleStartEditLabour(entry)}
                                    className="p-1.5 rounded-lg border border-slate-200 text-slate-600 hover:bg-slate-100"
                                    title="Edit your labour entry"
                                  >
                                    <Pencil className="w-3.5 h-3.5" />
                                  </button>
                                  <button
                                    type="button"
                                    disabled={labourMutatingId === entry.id}
                                    onClick={() => void handleDeleteLabour(entry.id)}
                                    className="p-1.5 rounded-lg border border-rose-200 text-rose-600 hover:bg-rose-50 disabled:opacity-50"
                                    title="Delete your labour entry"
                                  >
                                    <Trash2 className="w-3.5 h-3.5" />
                                  </button>
                                </div>
                              )}
                            </>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                {/* Spare-Parts Usage & Inventory Integration */}
                <div className="space-y-3 pt-2 border-t border-slate-100">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h3 className="text-xs font-black text-slate-900 uppercase tracking-wider flex items-center gap-1.5">
                      <Package className="w-3.5 h-3.5 text-indigo-600" />
                      Spare Parts Used ({selectedDetail.parts_used.length})
                    </h3>
                    <div className="flex items-center gap-2 text-xs">
                      <input
                        type="text"
                        value={inventorySearch}
                        onChange={(e) => setInventorySearch(e.target.value)}
                        placeholder="Filter workshop stock..."
                        className="px-2.5 py-1 rounded-xl border border-slate-200 text-xs"
                      />
                      <button
                        type="button"
                        onClick={() => void loadInventory(inventorySearch)}
                        className="px-2.5 py-1 rounded-xl border border-slate-200 text-xs font-bold text-slate-700 hover:bg-slate-50"
                      >
                        {inventoryLoading ? "..." : "Find Parts"}
                      </button>
                    </div>
                  </div>

                  {!isJobLocked && (
                    <form onSubmit={handleRecordPartSubmit} className="bg-slate-50 border border-slate-200 rounded-2xl p-3.5 space-y-2.5 text-xs">
                      <div>
                        <label className="block text-[10px] font-bold text-slate-600 uppercase mb-1">
                          Select From Workshop Parts Inventory (Auto-Deducts Stock)
                        </label>
                        <select
                          value={selectedInventoryId}
                          onChange={(e) => handleSelectInventoryItem(e.target.value)}
                          className="w-full px-2.5 py-1.5 rounded-xl border border-slate-200 bg-white"
                        >
                          <option value="">— Manual / Non-Stock Part Entry —</option>
                          {inventoryItems.map((item) => (
                            <option key={item.id} value={item.id} disabled={!item.is_in_stock}>
                              {item.name} {item.mpn ? `[${item.mpn}]` : ""} — Stock: {item.stock_quantity}
                            </option>
                          ))}
                        </select>
                      </div>

                      <div className="grid grid-cols-1 sm:grid-cols-12 gap-2 items-end">
                        <div className="sm:col-span-5">
                          <label className="block text-[10px] font-bold text-slate-600 uppercase mb-1">Part Name</label>
                          <input
                            type="text"
                            required
                            value={partNameInput}
                            onChange={(e) => setPartNameInput(e.target.value)}
                            placeholder="e.g. Front Brake Pad Set"
                            className="w-full px-2.5 py-1.5 rounded-xl border border-slate-200 bg-white"
                          />
                        </div>
                        <div className="sm:col-span-3">
                          <label className="block text-[10px] font-bold text-slate-600 uppercase mb-1">Part / MPN #</label>
                          <input
                            type="text"
                            value={partNumberInput}
                            onChange={(e) => setPartNumberInput(e.target.value)}
                            placeholder="Optional SKU"
                            className="w-full px-2.5 py-1.5 rounded-xl border border-slate-200 bg-white font-mono"
                          />
                        </div>
                        <div className="sm:col-span-2">
                          <label className="block text-[10px] font-bold text-slate-600 uppercase mb-1">Quantity</label>
                          <input
                            type="number"
                            step="0.01"
                            min="0.01"
                            required
                            value={partQuantityInput}
                            onChange={(e) => setPartQuantityInput(e.target.value)}
                            className="w-full px-2.5 py-1.5 rounded-xl border border-slate-200 bg-white font-mono"
                          />
                        </div>
                        <div className="sm:col-span-2">
                          <button
                            type="submit"
                            disabled={partSubmitting}
                            className="w-full px-3 py-1.5 rounded-xl bg-slate-900 hover:bg-slate-800 text-white font-bold flex items-center justify-center gap-1 disabled:opacity-50"
                          >
                            {partSubmitting ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Plus className="w-3.5 h-3.5" />}
                            <span>Record</span>
                          </button>
                        </div>
                      </div>
                      <input
                        type="text"
                        value={partDescriptionInput}
                        onChange={(e) => setPartDescriptionInput(e.target.value)}
                        placeholder="Fitting location or usage note (optional)..."
                        className="w-full px-2.5 py-1.5 rounded-xl border border-slate-200 bg-white"
                      />
                    </form>
                  )}

                  {selectedDetail.parts_used.length > 0 && (
                    <div className="divide-y divide-slate-100 border border-slate-200 rounded-2xl overflow-hidden text-xs">
                      {selectedDetail.parts_used.map((pu) => (
                        <div key={pu.id} className="p-3 bg-white flex flex-wrap items-center justify-between gap-2">
                          <div>
                            <div className="font-bold text-slate-900">
                              {pu.part_name}
                              {pu.part_number && (
                                <span className="ml-2 font-mono text-[11px] text-slate-500">[{pu.part_number}]</span>
                              )}
                            </div>
                            <div className="text-[11px] text-slate-500">
                              Qty: <strong>{pu.quantity}</strong> &bull; Date: {pu.usage_date}
                              {pu.added_by_name ? ` &bull; Recorded by ${pu.added_by_name}` : ""}
                            </div>
                          </div>
                          {pu.is_stock_deducted && (
                            <span className="text-[10px] font-bold bg-emerald-50 text-emerald-700 border border-emerald-200 px-2 py-0.5 rounded-full">
                              Stock Deducted
                            </span>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                {/* Activity & Authorized Service History */}
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4 pt-2 border-t border-slate-100 text-xs">
                  <div className="space-y-2">
                    <h4 className="font-black text-slate-900 uppercase tracking-wider flex items-center gap-1.5">
                      <History className="w-3.5 h-3.5 text-slate-500" />
                      Repair Activity Timeline
                    </h4>
                    {(selectedDetail.repair_activity || []).length === 0 ? (
                      <p className="text-slate-500">No status activity logged yet.</p>
                    ) : (
                      <div className="space-y-1.5 max-h-48 overflow-y-auto pr-1">
                        {(selectedDetail.repair_activity || []).map((ev) => (
                          <div key={ev.id} className="p-2.5 rounded-xl bg-slate-50 border border-slate-200">
                            <div className="font-bold text-slate-800">{ev.event_type}</div>
                            <div className="text-[11px] text-slate-500">{formatDateTime(ev.created_at)}</div>
                            {typeof ev.metadata?.progress_notes === "string" && ev.metadata.progress_notes && (
                              <div className="text-[11px] text-slate-700 mt-0.5">
                                {ev.metadata.progress_notes}
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>

                  <div className="space-y-2">
                    <h4 className="font-black text-slate-900 uppercase tracking-wider flex items-center gap-1.5">
                      <Car className="w-3.5 h-3.5 text-slate-500" />
                      Prior Vehicle Service History
                    </h4>
                    {(selectedDetail.vehicle_service_history || []).length === 0 ? (
                      <p className="text-slate-500">No prior service history recorded on this vehicle.</p>
                    ) : (
                      <div className="space-y-1.5 max-h-48 overflow-y-auto pr-1">
                        {(selectedDetail.vehicle_service_history || []).map((rec) => (
                          <div key={rec.id} className="p-2.5 rounded-xl bg-slate-50 border border-slate-200">
                            <div className="font-bold text-slate-900">{rec.service_title}</div>
                            <div className="text-[11px] text-slate-500">
                              {rec.service_date || "—"} &bull; {rec.service_centre_name || "Workshop"}
                              {rec.odometer_reading
                                ? ` • ${formatOdometer(rec.odometer_reading, rec.odometer_unit, selectedDetail.workshop_country)}`
                                : ""}
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              </div>
            ) : null}
          </div>
        </div>
      )}
      {chatModalOpen && chatBookingId && (
        <WorkshopChatModal
          bookingId={chatBookingId}
          bookingSummary={chatBookingSummary}
          initialConversation={chatConversation}
          onClose={() => {
            setChatModalOpen(false);
            setChatConversation(null);
          }}
          currentUserId={user?.id}
        />
      )}
    </div>
  );
}
