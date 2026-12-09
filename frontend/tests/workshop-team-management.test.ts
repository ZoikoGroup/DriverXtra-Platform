import assert from "node:assert/strict";
import test from "node:test";
import React from "react";
import { renderToString } from "react-dom/server";
import {
  api,
  ApiError,
  type WorkshopTeamMember,
  type WorkshopTechnicianMember,
} from "../src/lib/api/client";
import {
  canManageWorkshopTeam,
  filterAssignableTechnicians,
  filterWorkshopTeamMembers,
  isLeadTechnicianReassignmentRecommended,
} from "../src/lib/workshop-team-helpers";
import type { CanonicalRole, PrototypeUser } from "../src/lib/prototype-auth/types";

function makeWorkshopUser(overrides: Partial<PrototypeUser> = {}): PrototypeUser {
  return {
    id: "user-owner-1",
    email: "owner@alpha-workshop.test",
    fullName: "Alpha Owner",
    role: "WORKSHOP_MANAGER" as CanonicalRole,
    roleLabel: "Workshop",
    jurisdiction: "GB-ENG",
    tenantType: "WORKSHOP",
    activeRole: "WORKSHOP",
    rawRoles: ["WORKSHOP"],
    permissions: [],
    is_staff: false,
    is_superuser: false,
    organisations: [
      {
        organisation_id: "org-alpha",
        organisation_name: "Alpha Workshop",
        organisation_slug: "alpha-workshop",
        organisation_type: "WORKSHOP",
        role: "OWNER",
        joined_at: "2026-12-01T10:00:00Z",
      },
    ],
    ...overrides,
  };
}

test("filterAssignableTechnicians excludes inactive, member, and analyst accounts", () => {
  const candidates: WorkshopTechnicianMember[] = [
    { id: "u-1", email: "tech1@ws.test", full_name: "Active Tech", role: "TECHNICIAN", is_active: true },
    { id: "u-2", email: "owner@ws.test", full_name: "Owner Tech", role: "OWNER", is_active: true },
    { id: "u-3", email: "admin@ws.test", full_name: "Admin Tech", role: "ADMIN", is_active: true },
    { id: "u-4", email: "inactive@ws.test", full_name: "Inactive Tech", role: "TECHNICIAN", is_active: false },
    { id: "u-5", email: "analyst@ws.test", full_name: "Analyst User", role: "ANALYST", is_active: true },
    { id: "u-6", email: "member@ws.test", full_name: "Member User", role: "MEMBER", is_active: true },
  ];

  const eligible = filterAssignableTechnicians(candidates);
  assert.deepEqual(
    eligible.map((t) => t.id),
    ["u-1", "u-2", "u-3"]
  );
});

test("filterWorkshopTeamMembers supports search query, active/inactive status filter, and role filter", () => {
  const members: WorkshopTeamMember[] = [
    {
      id: "m-1",
      user_id: "u-1",
      email: "terry.tech@ws.test",
      full_name: "Terry Tech",
      role: "TECHNICIAN",
      role_display: "Technician",
      is_active: true,
      joined_at: "2026-12-01T10:00:00Z",
      active_work_orders_count: 2,
      completed_work_orders_count: 5,
      total_work_orders_count: 7,
    },
    {
      id: "m-2",
      user_id: "u-2",
      email: "ian.inactive@ws.test",
      full_name: "Ian Inactive",
      role: "TECHNICIAN",
      role_display: "Technician",
      is_active: false,
      joined_at: "2026-11-15T10:00:00Z",
      active_work_orders_count: 0,
      completed_work_orders_count: 3,
      total_work_orders_count: 3,
    },
    {
      id: "m-3",
      user_id: "u-3",
      email: "oliver.owner@ws.test",
      full_name: "Oliver Owner",
      role: "OWNER",
      role_display: "Owner",
      is_active: true,
      joined_at: "2026-11-01T10:00:00Z",
      active_work_orders_count: 0,
      completed_work_orders_count: 1,
      total_work_orders_count: 1,
    },
  ];

  assert.equal(filterWorkshopTeamMembers(members, { statusFilter: "ACTIVE" }).length, 2);
  assert.deepEqual(
    filterWorkshopTeamMembers(members, { statusFilter: "INACTIVE" }).map((m) => m.id),
    ["m-2"]
  );
  assert.deepEqual(
    filterWorkshopTeamMembers(members, { roleFilter: "TECHNICIAN", search: "terry" }).map((m) => m.id),
    ["m-1"]
  );
});

test("canManageWorkshopTeam enforces RBAC visibility for OWNER/ADMIN vs TECHNICIAN/ANALYST/MEMBER and dual-role context", () => {
  assert.equal(canManageWorkshopTeam(makeWorkshopUser(), "org-alpha"), true);
  assert.equal(
    canManageWorkshopTeam(
      makeWorkshopUser({
        organisations: [
          {
            organisation_id: "org-alpha",
            organisation_name: "Alpha Workshop",
            organisation_slug: "alpha-workshop",
            organisation_type: "WORKSHOP",
            role: "ADMIN",
            joined_at: "2026-12-01T10:00:00Z",
          },
        ],
      }),
      "org-alpha"
    ),
    true
  );

  for (const deniedRole of ["TECHNICIAN", "ANALYST", "MEMBER"]) {
    assert.equal(
      canManageWorkshopTeam(
        makeWorkshopUser({
          organisations: [
            {
              organisation_id: "org-alpha",
              organisation_name: "Alpha Workshop",
              organisation_slug: "alpha-workshop",
              organisation_type: "WORKSHOP",
              role: deniedRole,
              joined_at: "2026-12-01T10:00:00Z",
            },
          ],
        }),
        "org-alpha"
      ),
      false
    );
  }

  // Dual-role OWNER switched into BUYER context must lose team management UI access
  assert.equal(
    canManageWorkshopTeam(
      makeWorkshopUser({ activeRole: "BUYER", rawRoles: ["WORKSHOP", "BUYER"] }),
      "org-alpha"
    ),
    false
  );

  // Active platform oversight staff is permitted; non-oversight staff is denied
  assert.equal(
    canManageWorkshopTeam(
      makeWorkshopUser({
        activeRole: "STAFF",
        rawRoles: ["STAFF"],
        is_staff: true,
        permissions: ["workshop.oversight"],
        organisations: [],
      })
    ),
    true
  );
  assert.equal(
    canManageWorkshopTeam(
      makeWorkshopUser({
        activeRole: "STAFF",
        rawRoles: ["STAFF"],
        is_staff: true,
        permissions: ["support.ticket.manage"],
        organisations: [],
      })
    ),
    false
  );
});

test("isLeadTechnicianReassignmentRecommended flags active work orders assigned to deactivated technicians only", () => {
  assert.equal(
    isLeadTechnicianReassignmentRecommended({
      status: "IN_PROGRESS",
      lead_technician: "u-4",
      lead_technician_is_active: false,
    }),
    true
  );
  assert.equal(
    isLeadTechnicianReassignmentRecommended({
      status: "COMPLETED",
      lead_technician: "u-4",
      lead_technician_is_active: false,
    }),
    false
  );
  assert.equal(
    isLeadTechnicianReassignmentRecommended({
      status: "IN_PROGRESS",
      lead_technician: "u-1",
      lead_technician_is_active: true,
    }),
    false
  );
});

test("api.workshops.manageTeam client executes search, add, activate, deactivate and surfaces duplicate/unauthorized errors", async () => {
  const originalFetch = globalThis.fetch;
  const calls: Array<{ url: string; method: string; body?: string }> = [];

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method || "GET";
    const body = typeof init?.body === "string" ? init.body : undefined;
    calls.push({ url, method, body });

    if (url.includes("/workshops/manage/team/search-user/")) {
      return new Response(
        JSON.stringify({
          status: "success",
          user: {
            user_id: "u-new",
            email: "new.tech@ws.test",
            full_name: "New Tech",
            account_active: true,
            membership_id: null,
            current_workshop_role: null,
            current_workshop_status: "NONE",
            eligible_to_add: true,
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }

    if (url.endsWith("/workshops/manage/team/") && method === "POST") {
      if (body && body.includes("duplicate@ws.test")) {
        return new Response(
          JSON.stringify({ status: "error", message: "User duplicate@ws.test is already an active member of this workshop team." }),
          { status: 400, headers: { "Content-Type": "application/json" } }
        );
      }
      return new Response(
        JSON.stringify({
          status: "success",
          message: "Technician new.tech@ws.test added to workshop team.",
          member: { id: "m-new", user_id: "u-new", email: "new.tech@ws.test", full_name: "New Tech", role: "TECHNICIAN", role_display: "Technician", is_active: true },
        }),
        { status: 201, headers: { "Content-Type": "application/json" } }
      );
    }

    if (url.includes("/deactivate/")) {
      return new Response(
        JSON.stringify({
          status: "success",
          message: "Technician deactivated.",
          member: { id: "m-new", user_id: "u-new", email: "new.tech@ws.test", full_name: "New Tech", role: "TECHNICIAN", role_display: "Technician", is_active: false },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }

    if (url.includes("/workshops/manage/team/expired/")) {
      return new Response(JSON.stringify({ detail: "Authentication credentials were not provided." }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      });
    }

    if (url.includes("/activate/")) {
      return new Response(
        JSON.stringify({
          status: "success",
          message: "Technician activated.",
          member: { id: "m-new", user_id: "u-new", email: "new.tech@ws.test", full_name: "New Tech", role: "TECHNICIAN", role_display: "Technician", is_active: true },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }

    if (url.endsWith("/workshops/manage/team/") && method === "GET") {
      return new Response(
        JSON.stringify({
          status: "success",
          summary: { total_count: 1, active_technicians_count: 1, inactive_technicians_count: 0, managers_count: 0 },
          results: [],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }

    return new Response(JSON.stringify({ detail: "Forbidden" }), {
      status: 403,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;

  try {
    const searchRes = await api.workshops.manageTeam.searchEligibleUser(" NEW.TECH@WS.TEST ");
    assert.equal(searchRes.user.email, "new.tech@ws.test");
    assert.equal(searchRes.user.eligible_to_add, true);

    const addRes = await api.workshops.manageTeam.addTechnician({ email: "new.tech@ws.test" });
    assert.equal(addRes.member.is_active, true);

    const deactRes = await api.workshops.manageTeam.deactivate("m-new", "Left role");
    assert.equal(deactRes.member.is_active, false);

    const actRes = await api.workshops.manageTeam.activate("m-new");
    assert.equal(actRes.member.is_active, true);

    await assert.rejects(
      () => api.workshops.manageTeam.addTechnician({ email: "duplicate@ws.test" }),
      (err: unknown) => err instanceof ApiError && err.code === 400 && err.message.includes("already an active member")
    );

    await assert.rejects(
      () => api.workshops.manageTeam.get("m-forbidden"),
      (err: unknown) => err instanceof ApiError && err.code === 403
    );

    await assert.rejects(
      () => api.workshops.manageTeam.activate("expired"),
      (err: unknown) => err instanceof ApiError && err.code === 401
    );

    assert.equal(calls.length, 7);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("rendering filtered team rows and assignable technician dropdown options produces valid markup with unique keys", () => {
  const members: WorkshopTeamMember[] = [
    {
      id: "m-active",
      user_id: "u-active",
      email: "active@ws.test",
      full_name: "Active Tech",
      role: "TECHNICIAN",
      role_display: "Technician",
      is_active: true,
      joined_at: "2026-12-01T10:00:00Z",
      active_work_orders_count: 1,
      completed_work_orders_count: 2,
      total_work_orders_count: 3,
    },
    {
      id: "m-inactive",
      user_id: "u-inactive",
      email: "inactive@ws.test",
      full_name: "Inactive Tech",
      role: "TECHNICIAN",
      role_display: "Technician",
      is_active: false,
      joined_at: "2026-11-01T10:00:00Z",
      active_work_orders_count: 0,
      completed_work_orders_count: 1,
      total_work_orders_count: 1,
    },
  ];

  const assignable = filterAssignableTechnicians(
    members.map((m) => ({
      id: m.user_id,
      email: m.email,
      full_name: m.full_name,
      role: m.role,
      role_display: m.role_display,
      is_active: m.is_active,
    }))
  );

  const html = renderToString(
    React.createElement(
      "div",
      null,
      React.createElement(
        "table",
        null,
        React.createElement(
          "tbody",
          null,
          members.map((m) =>
            React.createElement(
              "tr",
              { key: m.id },
              React.createElement("td", null, `${m.full_name} (${m.is_active ? "Active" : "Inactive"})`)
            )
          )
        )
      ),
      React.createElement(
        "select",
        null,
        assignable.map((t) => React.createElement("option", { key: t.id, value: t.id }, t.full_name))
      )
    )
  );

  assert.match(html, /Active Tech \(Active\)/);
  assert.match(html, /Inactive Tech \(Inactive\)/);
  assert.doesNotMatch(html, /<option value="u-inactive">/);
});
