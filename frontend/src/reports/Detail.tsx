import { useLayoutEffect, useRef } from "react";
import { Button } from "../components/ui/Button";
import { useSession } from "../app/session";
import { useOwned } from "./transport";
import { record, utc, label, message } from "./contracts";
export default function Detail({
  id,
  admitted,
  close,
}: {
  id: string;
  admitted?: string;
  close: () => void;
}) {
  const { masked } = useSession();
  const node = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const d = node.current!,
      origin = document.activeElement;
    if (!masked) d.showModal();
    return () => {
      d.close();
      if (origin instanceof HTMLElement) origin.focus({ preventScroll: true });
    };
  }, [masked]);
  const q = useOwned(
    "request",
    record.refine((r) => r.id === id),
    { id, ...(admitted ? { admitted } : {}) },
  );
  const r = q.data;
  return (
    <dialog
      ref={node}
      className="key-dialog request-detail"
      aria-labelledby="request-title"
      onCancel={close}
    >
      <div className="row">
        <h2 id="request-title">Request details</h2>
        <Button variant="outline" onClick={close}>
          Close
        </Button>
      </div>
      {q.error ? (
        <p role="alert">{message(q.error)}</p>
      ) : !r ? (
        <p role="status">Checking metadata…</p>
      ) : (
        <>
          <code>{r.id}</code>
          <p>
            {r.ended
              ? "Recorded outcome"
              : "Work in progress · refresh to check settlement"}
            . Times are UTC. Missing measurements appear as —.
          </p>
          <dl>
            {Object.entries({
              Model: r.model,
              Source: label(r.source),
              Key: r.key_ref
                ? [r.label, r.key_ref].filter(Boolean).join(" · ")
                : "No key",
              Admitted: utc(r.admitted),
              Ended: r.ended ? utc(r.ended) : null,
              Outcome: label(r.outcome),
              "HTTP status": r.status,
              Code: r.code,
              Finish: r.finish_reason,
              "Input tokens": r.prompt_tokens,
              "Output tokens": r.completion_tokens,
              "Measured tokens": r.total_tokens,
              "Charged tokens": r.charged,
              Provenance: r.provenance,
              Route: r.route_scope,
              "Quota scope": r.quota_scope,
              ...Object.fromEntries(
                Object.entries({
                  queue_s: "Queue · s",
                  prepare_s: "Preparation · s",
                  load_ns: "Model load · ns",
                  inference_s: "Inference · s",
                  first_content_s: "First runtime content · s",
                  wall_s: "Gateway wall · s",
                  input_tps: "Input · tokens/s",
                  output_tps: "Output · tokens/s",
                }).map(([k, title]) => [
                  title,
                  r.timings[k as keyof typeof r.timings] == null
                    ? "—"
                    : String(r.timings[k as keyof typeof r.timings]),
                ]),
              ),
            }).map(([key, value]) => (
              <div className="row" key={key}>
                <dt>{key}</dt>
                <dd>{value ?? "—"}</dd>
              </div>
            ))}
          </dl>
        </>
      )}
      <Button onClick={() => q.refetch()} disabled={q.isFetching}>
        Refresh details
      </Button>
    </dialog>
  );
}
