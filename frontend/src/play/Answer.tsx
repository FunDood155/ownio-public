import { ReportLink } from "../reports/ReportLink";
import { memo, useEffect, useState } from "react";
import Markdown from "react-markdown";
import { Check, Copy } from "lucide-react";
import { type Detail, readDetail, type Reply } from "./contracts";
import { useSession } from "../app/session";
import { Problem } from "../api/client";
export function CopyText({
  text,
  label = "Copy message",
}: {
  text: string;
  label?: string;
}) {
  const [message, set] = useState("");
  return (
    <button
      className="tool"
      aria-label={label}
      title={label}
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          set("Copied");
        } catch {
          set("Select text to copy");
        }
        setTimeout(() => set(""), 2000);
      }}
    >
      {message === "Copied" ? <Check /> : <Copy />}
      <span role="status">{message}</span>
    </button>
  );
}
function Code({ className, source }: { className?: string; source: string }) {
  return (
    <div className="snippet">
      <div className="row">
        <small>{className?.replace("language-", "") || "Code"}</small>
        <CopyText text={source} label="Copy code" />
      </div>
      <pre>
        <code>{source}</code>
      </pre>
    </div>
  );
}
export const Rich = memo(function Rich({ text }: { text: string }) {
  return (
    <div className="rich">
      <Markdown
        skipHtml
        disallowedElements={[
          "img",
          "iframe",
          "object",
          "embed",
          "script",
          "style",
          "audio",
          "video",
          "source",
          "input",
        ]}
        components={{
          a: ({ href, children }) =>
            href && /^https?:\/\//i.test(href) ? (
              <a href={href} target="_blank" rel="noopener noreferrer nofollow">
                {children} ↗
              </a>
            ) : (
              <span>{children}</span>
            ),
          pre: ({ node }) => {
            const code = node?.children[0];
            if (code?.type !== "element") return null;
            const child = code.children[0];
            return (
              <Code
                className={String(code.properties?.className || "")}
                source={
                  child?.type === "text" ? child.value.replace(/\n$/, "") : ""
                }
              />
            );
          },
        }}
      >
        {text}
      </Markdown>
    </div>
  );
});
export function Statistics({ answer }: { answer: Reply }) {
  const { user, expire } = useSession();
  const [open, toggle] = useState(false),
    [detail, set] = useState<Detail | null>();
  useEffect(() => {
    if (!open || !answer.request) return;
    const c = new AbortController();
    readDetail(answer.request, user.id, c.signal).then(
      (d) => {
        if (!c.signal.aborted) set(d.model === answer.model ? d : null);
      },
      (e) => {
        if (c.signal.aborted) return;
        if (e instanceof Problem && e.status === 401) expire();
        set(null);
      },
    );
    return () => c.abort();
  }, [answer.request, answer.model, open, user.id, expire]);
  const times = detail?.timings;
  const unit = (n: number | null | undefined, s: string) =>
    n == null
      ? "—"
      : n.toLocaleString("en-US", { maximumFractionDigits: 4 }) + " " + s;
  return (
    <details onToggle={(e) => toggle(e.currentTarget.open)}>
      <summary>Details</summary>
      <div className="stats">
        {answer.request && (
          <ReportLink request={answer.request}>
            <code>{answer.request}</code>
          </ReportLink>
        )}
        {!answer.request || detail === null ? (
          <p>Server details unavailable.</p>
        ) : !detail ? (
          <p>Checking request…</p>
        ) : null}
        <dl>
          {Object.entries({
            Model: answer.model,
            Source: detail?.source,
            Outcome: detail?.outcome,
            Finish: answer.finish,
            "Measured input":
              answer.usage?.prompt_tokens ?? detail?.prompt_tokens,
            "Measured output":
              answer.usage?.completion_tokens ?? detail?.completion_tokens,
            "Measured total":
              answer.usage?.total_tokens ?? detail?.total_tokens,
            "Charged tokens": detail?.charged,
            Accounting: detail?.provenance,
            Queue: unit(times?.queue_s, "s"),
            Preparation: unit(times?.prepare_s, "s"),
            Load: unit(times?.load_ns, "ns"),
            Inference: unit(times?.inference_s, "s"),
            "Gateway wall": unit(times?.wall_s, "s"),
            "Server first content": unit(times?.first_content_s, "s"),
            "Browser first content": unit(answer.first, "ms"),
            "Output speed": unit(times?.output_tps, "tokens/s"),
          }).map(([k, v]) => (
            <div className="row" key={k}>
              <dt>{k}</dt>
              <dd>{v ?? "—"}</dd>
            </div>
          ))}
        </dl>
      </div>
    </details>
  );
}
