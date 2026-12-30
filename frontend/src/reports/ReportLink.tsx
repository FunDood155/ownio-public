import { Link } from "react-router-dom";
import type { ReactNode } from "react";
import { z } from "zod";
import { useSession } from "../app/session";
import { type Filters, initial, normalize } from "./contracts";
// Only a random lookup handle enters navigation state. Full filters stay in memory.
type Jump = { owner: string; filters: Filters; request?: string; admitted?:string; cut?: string };
const jumps = new Map<string, Jump>();
export function take(owner: string, handle: unknown) {
  if (typeof handle !== "string") return;
  const j = jumps.get(handle);
  jumps.delete(handle);
  return j?.owner === owner ? j : undefined;
}
export function ReportLink({
  children,
  analytics = false,
  filters = initial,
  request,
  admitted,
  cut,
}: {
  children: ReactNode;
  analytics?: boolean;
  filters?: Filters;
  request?: string;
  admitted?: string;
  cut?: string;
}) {
  const { user } = useSession();
  const handle = crypto.randomUUID();
  return (
    <Link
      className="text-link"
      to={analytics ? "/console/analytics" : "/console/history"}
      state={handle}
      onClick={(e) => {
        if (e.ctrlKey || e.shiftKey || e.metaKey || e.altKey) return;
        const id = request?.replace(
          /^(.{8})(.{4})(.{4})(.{4})(.{12})$/,
          "$1-$2-$3-$4-$5",
        );
        jumps.clear();
        jumps.set(handle, {
          owner: user.id,
          filters: normalize(filters, undefined, analytics ? 367 : 90),
          request: z.uuid().safeParse(id).data,
          admitted,
          cut,
        });
        setTimeout(() => jumps.delete(handle), 5000);
      }}
    >
      {children}
    </Link>
  );
}
