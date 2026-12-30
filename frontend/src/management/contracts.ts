import { z } from "zod";
import type { User } from "../api/client";

export const permissions = {
  "accounts.view": "View accounts",
  "accounts.review": "Review registrations",
  "accounts.suspend": "Suspend and restore accounts",
  "accounts.reset": "Reset credentials",
  "contributors.view": "View contributor applications",
  "contributors.review": "Review contributor applications",
  "contributors.revoke": "Revoke contributor capability",
  "servers.view_shared": "View shared servers",
  "servers.monitor_shared": "Monitor shared servers",
  "servers.control_shared": "Control shared participation",
  "quotas.view": "View quota overrides",
  "quotas.modify": "Modify quota overrides",
  "analytics.view": "View shared analytics",
  "requests.view_global": "View global request metadata",
  "audit.view": "View audit records",
} as const;
export type Permission = keyof typeof permissions;
export const owner = (u: User) => u.role === "owner";
export const contributor = (u: User) => owner(u) || u.is_contributor === true;
export const administrator = (u: User) => owner(u) || u.is_admin === true;
export const can = (u: User, p: Permission) =>
  owner(u) || (u.is_admin === true && u.permissions?.includes(p) === true);
export const adminPages = [
  { path: "users", label: "Users", permission: "accounts.view" },
  {
    path: "contributors",
    label: "Contributors",
    permission: "contributors.view",
  },
  {
    path: "infrastructure",
    label: "Infrastructure",
    permission: "servers.view_shared",
  },
  { path: "quotas", label: "Quotas", permission: "quotas.view" },
  { path: "analytics", label: "Analytics", permission: "analytics.view" },
  { path: "requests", label: "Requests", permission: "requests.view_global" },
  { path: "audit", label: "Audit", permission: "audit.view" },
  { path: "administrators", label: "Administrators", permission: null },
  { path: "enrollments", label: "Hardware approvals", permission: null },
  { path: "catalog", label: "Model approvals", permission: null },
  { path: "private", label: "Private spectator", permission: null },
  { path: "platform", label: "Platform controls", permission: null },
] as const;
export const adminVisible = (u: User, p: (typeof adminPages)[number]) =>
  administrator(u) &&
  (p.permission
    ? can(u, p.permission) ||
      (p.path === "users" &&
        (
          ["accounts.review", "accounts.suspend", "accounts.reset"] as const
        ).some((x) => can(u, x))) ||
      (p.path === "contributors" &&
        (["contributors.review", "contributors.revoke"] as const).some((x) =>
          can(u, x),
        )) ||
      (p.path === "quotas" && can(u, "quotas.modify")) ||
      (p.path === "infrastructure" &&
        (["servers.monitor_shared", "servers.control_shared"] as const).some(
          (x) => can(u, x),
        ))
    : owner(u));
export const contributorPages = [
  { path: "servers", label: "My servers" },
  { path: "model-management", label: "Model management" },
  { path: "performance", label: "Performance" },
  { path: "server-settings", label: "Server settings" },
] as const;
const uuid = z.uuid();
const text = z.string();
const scalar = z.union([text, z.number(), z.boolean(), z.null()]);
const hardware = z.record(text, scalar).nullable();
// Unreconciled legacy hardware has no label until owner reconciliation.
const serverLabel = text.nullable().transform(v => v ?? "Unreconciled server");
const number = z.number().nullable();
export const row = z.record(text, z.unknown());
export const rows = z.array(row);
export const record = row;
export const notificationPage = z.object({
  items: z.array(z.object({
    id: uuid, event_type: text, created_at: text, read_at: text.nullable(), incident_id: uuid.nullable(),
  })).max(50),
  next: text.nullable(),
});
export type Row = z.infer<typeof row>;
export const accounts = z.array(
  z.object({
    id: uuid,
    username: text,
    display_name: text,
    role: text,
    status: text,
    is_admin: z.boolean(),
    is_contributor: z.boolean(),
    permissions: z.array(text),
  }),
);
export const applications = z.array(
  z.object({ account: uuid, username: text, status: text, updated: text }),
);
export const myApplication = z.object({
  status: z.enum(["none", "pending", "approved", "rejected"]),
  updated: text.nullable(),
});
export const quotaUsage = z.object({
  account: uuid,
  utc_day: text,
  rpm_used: z.number(),
  shared_rpm: z.number(),
  personal_rpm: z.number().nullable(),
  daily_used: z.number(),
  charged_tokens: z.number(),
  measured_tokens: z.number().nullable(),
  measured_samples: z.number(),
  daily_limit: z.number().nullable(),
  token_limit: z.number().nullable(),
  keys_used: z.number(),
  key_limit: z.number(),
  exempt_requests: z.number(),
  exempt_charged_tokens: z.number(),
  exempt_measured_tokens: z.number().nullable(),
  exempt_measured_samples: z.number(),
  owner_exempt: z.boolean(),
  personal_exempt: z.boolean(),
});
export const enrollments = z.array(
  z.object({
    id: uuid,
    account: uuid,
    server_id: uuid.nullable(),
    label: text,
    state: text,
    issued_at: text,
    expires_at: text,
    consumed_at: text.nullable(),
    reviewed_at: text.nullable(),
    hardware,
    intended_models: z.array(text).nullable(),
  }),
);
export const servers = z.array(
  z.object({
    id: uuid,
    account: uuid.optional(),
    label: serverLabel,
    hardware,
    state: text.optional(),
    sharing_mode: text,
    approval_state: text.optional(),
    provisioning_state: text.optional(),
    ready_until: text.nullable().optional(),
  }),
);
export const configuration = z.object({
  id: uuid,
  model_id: text,
  artifact_digest: text,
  runtime_tag: text,
  model_version: text.nullable(),
  quantization: text.nullable(),
  parameter_count: number,
  supports_thinking: z.boolean().nullable(),
  capabilities: z.array(text),
  context_limit: number,
  output_limit: number,
  license_identifier: text.nullable(),
  license_reference: text.nullable(),
  publication_eligible: z.boolean(),
  approval_state: text,
  private_owner: uuid.nullable(),
});
export const configurations = z.array(configuration);
export const inventory = z.array(
  z.object({
    configuration_id: uuid.nullable(),
    model_id: text.optional(),
    runtime_tag: text.optional(),
    personal_enabled: z.boolean(),
    share_preference: z.boolean(),
    connected: z.boolean(),
    reachable: z.boolean(),
    installed: z.boolean().nullable(),
    loaded: z.boolean().nullable(),
    ready: z.boolean(),
  }),
);
export const issued = z.object({
  id: uuid,
  token: text,
  expires_at: text.optional(),
});
export const accepted = z.object({
  accepted: z.literal(true),
  id: uuid.optional(),
  state: text.optional(),
});
export const recovery = z.object({ deadline: text });
export const liveServer = z.object({
  id: uuid,
  label: serverLabel,
  sharing_mode: text,
  own: z.boolean().optional(),
  hardware,
  state: text.optional(),
  approval_state: text.optional(),
  provisioning_state: text.optional(),
  connected: z.boolean().optional(),
  reachable: z.boolean().optional(),
  idle: z.boolean().optional(),
  assigned: z.boolean().optional(),
  runtime_status: text.optional(),
  resources: row.optional(),
  capacity: row.optional(),
  inventory: rows.optional(),
  serving_models: z.array(text).optional(),
});
export const live = z.object({
  account: uuid,
  fleet: z.array(liveServer),
  incidents: rows,
  notifications: rows,
  maintenance: z.object({
    operating_mode: text,
    registration: z.boolean(),
    paused: z.boolean(),
  }),
  requests: rows,
  operations: rows,
  restrictions: rows,
  audit: rows.nullable(),
  global_requests: rows.nullable(),
  analytics: rows.nullable(),
  queue: z.object({ waiting: z.number(), active: z.number() }),
});
export type Live = z.infer<typeof live>;
export type LiveServer = z.infer<typeof liveServer>;
export const display = (v: unknown): string =>
  v == null
    ? "Unavailable"
    : typeof v === "boolean"
      ? v
        ? "Yes"
        : "No"
      : typeof v === "object"
        ? JSON.stringify(v)
        : String(v);
