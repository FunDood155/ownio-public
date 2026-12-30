import { useState, useRef } from "react";
import { Link } from "react-router-dom";
import { ArrowLeft, Copy } from "lucide-react";
import { Button } from "../components/ui/Button";
import { ThemeButton } from "../layouts/Shell";
import { cloudMode } from "../cloud-mode";
import { base, example, languages, setup, tasks } from "./examples";
import { useFlag } from "./preferences";
function Code({ text, title }: { text: string; title: string }) {
  const [feedback, set] = useState("");
  const block = useRef<HTMLPreElement>(null);
  return (
    <div className="snippet">
      <div className="row">
        <strong>{title}</strong>
        <Button
          variant="ghost"
          onClick={async () => {
            try {
              await navigator.clipboard.writeText(text);
              set("Copied");
            } catch {
              set("Select manually");
              block.current?.focus();
            }
          }}
        >
          <Copy />
          <span role="status">{feedback || "Copy"}</span>
        </Button>
      </div>
      <pre tabIndex={0} ref={block}>
        <code>{text}</code>
      </pre>
    </div>
  );
}
export default function Guide() {
  const [lang, select] = useState<(typeof languages)[number]>("cURL");
  const [reviewed, review] = useFlag("review");
  return (
    <div className="guide">
      <div className="row">
        <Link to="/console/keys" className="tools">
          <ArrowLeft />
          API keys
        </Link>
        <div className="desktop">
          <ThemeButton />
        </div>
      </div>
      <h1>Integration guide</h1>
      <p>
        Use the OpenAI-compatible models and text chat subset from a server-side
        client. The base URL{" "}
        <code>{base}</code> {cloudMode ? "is the public HTTPS gateway." : "is loopback only."}
      </p>
      <div className="guide-links">
        {["Setup", ...tasks, "Usage", "Troubleshooting"].map((name, i) => (
          <a
            href={"#step" + i}
            key={name}
            onClick={(e) => {
              e.preventDefault();
              const node = document.getElementById("step" + i);
              node?.focus();
              node?.scrollIntoView();
            }}
          >
            {name}
          </a>
        ))}
      </div>
      <h2 id="step0" tabIndex={-1}>
        01 · Setup
      </h2>
      <p>
        Choose cURL 7.76+ with awk in Git Bash or Bash, Python 3.11+ (standard
        library), or Node 22+ with a .mjs file. Use a private terminal. Create a
        personal key and store it in your password manager. Run this setup in
        Bash, then your chosen client in the same shell.
      </p>
      <Code title="Git Bash / Bash" text={setup} />
      <p>
        Use Bearer authentication. Never substitute website cookies, passwords,
        legacy central.admin keys or Connector enrollment tokens. Keep keys out
        of browsers, source control, logs and shell history. Child processes
        inherit exported variables. Use trusted tools only.
      </p>
      <div className="languages" role="group" aria-label="Example language">
        {languages.map((l) => (
          <Button
            key={l}
            variant={lang === l ? "solid" : "ghost"}
            aria-pressed={lang === l}
            onClick={() => select(l)}
          >
            {l}
          </Button>
        ))}
      </div>
      {tasks.map((name, i) => (
        <section key={name}>
          <h2 tabIndex={-1} id={"step" + (i + 1)}>
            0{i + 2} · {name}
          </h2>
          <strong>{i ? "POST /v1/chat/completions" : "GET /v1/models"}</strong>
          {i === 0 ? (
            <p>
              Read the list’s data array for model IDs. This checks
              authentication only. The{" "}
              <Link className="text-link" to="/models">
                public catalog
              </Link>{" "}
              shows observed availability and capabilities. Refresh before
              sending. Replace qwen3.5-2b with an available ID.
            </p>
          ) : i === 1 ? (
            <>
              <p>
                Each submission can consume quota. Send JSON with model (1–128
                characters) and 1–20 nonblank text messages. Optional system
                first, then user or assistant, ending with user. Read
                choices[0].message.content, finish_reason (stop or length) and
                nullable usage.
              </p>
              <details>
                <summary>Request limits and defaults</summary>
                <p>
                  32,768 bytes per body. Content up to 4,096 UTF-8 bytes each
                  and 8,192 combined. Combined bytes + 256 + 32 × (message count
                  + 1) + max_tokens must fit 4,096. Optional integer max_tokens
                  1–1,024 defaults to 512. Temperature 0–2 defaults to 0.7.
                  Boolean think and stream default to false. Check model support
                  before enabling thinking. Avoid extra fields.
                </p>
              </details>
            </>
          ) : (
            <p>
              Optional second request. SSE delivers blank-line-separated events.
              Decode UTF-8 incrementally and collect Central’s data lines across
              network reads. Expect role, content or reasoning_content deltas, a
              finish reason and [DONE]. With stream_options.include_usage a
              usage-only event can have empty choices. An error after HTTP 200
              or missing finish or [DONE] means incomplete delivery.
            </p>
          )}
          <Code key={lang} title={lang} text={example(lang, i)} />
        </section>
      ))}
      <h2 tabIndex={-1} id="step4">
        05 · Usage
      </h2>
      <p>
        Unset the variable when finished. Check Usage beside the key and account
        totals in{" "}
        <Link className="text-link" to="/console/">
          Overview
        </Link>
        . Only completed API requests count toward the integration milestone.
        Playground shares account limits. Admission reserves 5,120 tokens and
        consumes a request. Measured tokens cover input and output. Interrupted
        dispatched work can retain the full charge.
      </p>
      <Code title="Clean up" text="unset OWNIO_API_KEY" />
      <h2 tabIndex={-1} id="step5">
        Troubleshooting
      </h2>
      <p>
        Check error.code and X-Request-ID. 400 or 413 means check the payload.
        For 401 check the key, expiry and revocation. For 403 check permissions.
        For 404 refresh the model list and verify the path. For 409 check
        outstanding work. With 429 or a full queue, respect Retry-After and
        check quota. For 503 check service and model capacity. A timeout,
        disconnect or 504 leaves delivery uncertain. Check usage before a
        deliberate retry. Never replay automatically.
      </p>
      <p>
        Lost or exposed key? Revoke it promptly. For planned rotation create a
        replacement, update the service, verify it and retire the original.
      </p>
      <Button aria-pressed={reviewed} onClick={() => review(!reviewed)}>
        {reviewed ? "Reviewed · Undo" : "Mark guide reviewed"}
      </Button>
      <Link className="text-link" to="/console/keys">
        Back to API keys
      </Link>
    </div>
  );
}
