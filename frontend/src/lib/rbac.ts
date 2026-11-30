import { AuthSession, loadSession } from "@/lib/api";

export type MemberRole = "owner" | "admin" | "operator" | "approver" | "viewer";

export const ADMIN_ROLES: readonly MemberRole[] = ["owner", "admin"];
export const OPERATOR_ROLES: readonly MemberRole[] = ["owner", "admin", "operator"];
export const APPROVER_ROLES: readonly MemberRole[] = ["owner", "admin", "approver"];

export function getActiveRole(session: AuthSession | null = loadSession()): MemberRole | null {
  if (!session) return null;
  const activeOrg = session.organizations.find((o) => o.id === session.activeOrganizationId);
  const raw = (activeOrg?.role || "").toLowerCase();
  if (
    raw === "owner" ||
    raw === "admin" ||
    raw === "operator" ||
    raw === "approver" ||
    raw === "viewer"
  ) {
    return raw;
  }
  return null;
}

export function hasAnyRole(
  role: MemberRole | null,
  allowed: readonly MemberRole[]
): boolean {
  if (!role) return false;
  return allowed.includes(role);
}

export function isAdminRole(role: MemberRole | null): boolean {
  return hasAnyRole(role, ADMIN_ROLES);
}

export function isOperatorRole(role: MemberRole | null): boolean {
  return hasAnyRole(role, OPERATOR_ROLES);
}

export function isApproverRole(role: MemberRole | null): boolean {
  return hasAnyRole(role, APPROVER_ROLES);
}
