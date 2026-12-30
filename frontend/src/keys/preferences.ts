import { useState } from "react";
import { useSession } from "../app/session";
export function useFlag(name: "expanded" | "stored" | "review" | "verified") {
  const key = "ownio.integration." + useSession().user.id + "." + name;
  const [value, set] = useState(() => {
    try {
      return localStorage.getItem(key) === "1";
    } catch {
      return false;
    }
  });
  return [
    value,
    (next: boolean) => {
      set(next);
      try {
        localStorage.setItem(key, next ? "1" : "0");
      } catch {
        /* this view only */
      }
    },
  ] as const;
}
