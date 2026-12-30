import { useState, useEffect } from "react";
import { useSession } from "../app/session";
import { transaction } from "../play/history";
import { Button } from "../components/ui/Button";
export default function Privacy() {
  const { user } = useSession(),
    [enabled, set] = useState<boolean>(),
    [busy, lock] = useState(false),
    [note, tell] = useState("");
  useEffect(() => {
    let live = true;
    const channel =
      typeof BroadcastChannel !== "undefined"
        ? new BroadcastChannel("ownio.history")
        : null;
    function load() {
      transaction(user.id).then(
        (r) => {
          if (live) set(r.enabled);
        },
        () => {
          if (live)
            tell(
              "Storage unavailable. Saved copies may remain. Check browser permissions and reload.",
            );
        },
      );
    }
    load();
    if (channel)
      channel.onmessage = (e) => {
        if (e.data?.owner === user.id) load();
      };
    return () => {
      live = false;
      channel?.close();
    };
  }, [user.id]);
  async function change(clear: boolean) {
    if (busy || enabled === undefined) return;
    if (
      clear &&
      !confirm(
        "Delete your saved conversations and drafts and reset your integration checklist on this browser? This cannot be undone.",
      )
    )
      return;
    lock(true);
    try {
      const next = await transaction(user.id, (old) => ({
        ...old,
        rev: old.rev + 1,
        enabled: clear ? old.enabled : !enabled,
        book: clear ? null : old.book,
      }));
      set(next.enabled);
      if (typeof BroadcastChannel !== "undefined") {
        const c = new BroadcastChannel("ownio.history");
        c.postMessage({ owner: user.id, rev: next.rev });
        c.close();
      }
      if (clear)
        for (const key of ["expanded", "stored", "review", "verified"])
          localStorage.removeItem("ownio.integration." + user.id + "." + key);
      tell(
        clear
          ? "Saved chats, drafts and checklist cleared. Close any open Playground tabs to discard their in-memory copies."
          : next.enabled
            ? "Saving enabled. Saved conversations will load on next visit."
            : "Memory only. Previous saved conversations remain until cleared.",
      );
    } catch {
      tell(
        "Could not confirm the local change. Previous copies may remain. Check storage access and reload.",
      );
    } finally {
      lock(false);
    }
  }
  return (
    <>
      <h2>Local privacy</h2>
      <p>
        When enabled, chats and drafts are stored unencrypted in this browser.
        Turning saving off or signing out does not delete previous copies.
      </p>
      <label className="privacy-option">
        <input
          type="checkbox"
          role="switch"
          disabled={busy || enabled === undefined}
          checked={enabled ?? false}
          onChange={() => change(false)}
        />{" "}
        Save chat history
      </label>
      <p>
        Clear saved chats, drafts and the integration checklist for this
        account. Server metadata, credentials, theme and CSV downloads remain.
        Close other Playground tabs first to discard in-memory copies.
      </p>
      <Button
        variant="outline"
        disabled={busy || enabled === undefined}
        onClick={() => change(true)}
      >
        Clear local data
      </Button>
      <p aria-live="polite">{note}</p>
    </>
  );
}
