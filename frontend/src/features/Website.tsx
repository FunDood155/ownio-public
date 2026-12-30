import { useState, useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import {
  ArrowLeft,
  ArrowRight,
  ArrowDown,
  Box,
  Check,
  Copy,
  RefreshCw,
  Radio,
} from "lucide-react";
import { catalog, send } from "../api/client";
import { symbol } from "../components/Brand";
import { Button } from "../components/ui/Button";

function Stack() {
  return (
    <svg className="stack" aria-hidden="true" viewBox="0 0 520 430" fill="none">
      <defs>
        <pattern id="dots" width="16" height="16" patternUnits="userSpaceOnUse">
          <circle cx="8" cy="8" r="1" fill="var(--border)" />
        </pattern>
        <path
          id="plate"
          d="M-147 -14L-22 -82Q0 -94 22 -82L147 -14Q171 0 147 14L22 82Q0 94 -22 82L-147 14Q-171 0 -147 -14Z"
        />
      </defs>
      <rect
        width="520"
        height="430"
        fill="url(#dots)"
        opacity=".54"
        className="grid-dots"
      />
      <g stroke="var(--line)" strokeDasharray="4 5">
        <path d="M20 169L500 430M20 430L500 169M20 262L500 1M20 1L500 262M260 12V418" />
      </g>
      {[302, 215, 128].map((y, i) => (
        <g key={y} transform={"translate(260 " + y + ")"}>
          <path
            d="M-159 0V16Q-159 24 -147 30L-22 98Q0 110 22 98L147 30Q159 24 159 16V0"
            stroke="var(--border)"
            fill="var(--sidebar)"
          />
          <path d="M0 88V104" stroke="var(--line)" />
          <use
            href="#plate"
            fill={i === 2 ? "var(--raised)" : "var(--panel)"}
            stroke="var(--border)"
            strokeWidth="1.3"
          />
          {i === 2 ? (
            <path
              d={symbol}
              fill="var(--text)"
              transform="matrix(.35 .19 -.35 .19 -3 -51)"
            />
          ) : (
            <g stroke="var(--border)" strokeWidth=".85">
              {Array.from({ length: 15 }, (_, n) => (
                <path key={n} d={`M${-135 + n * 9} ${5 + n * 4.9}l132 -72`} />
              ))}
            </g>
          )}
          <path
            d="M-133 29l22 12m6 3 5 2.7"
            stroke="var(--accent)"
            strokeWidth="3"
            strokeLinecap="round"
          />
        </g>
      ))}
      <path
        d="M101 151V296M419 151V296"
        stroke="var(--border)"
        strokeDasharray="3 5"
      />
    </svg>
  );
}

export function CopyID({ id }: { id: string }) {
  const [state, set] = useState("");
  return (
    <div className="tools">
      <small role="status">{state}</small>
      <Button
        variant="icon"
        aria-label={"Copy " + id}
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(id);
            set("Copied");
            setTimeout(() => set(""), 1800);
          } catch {
            set("Select ID to copy");
          }
        }}
      >
        {state === "Copied" ? <Check /> : <Copy />}
      </Button>
    </div>
  );
}
export function Status({ state }: { state: string }) {
  return (
    <span className="status" data-state={state.toLowerCase()}>
      <i aria-hidden="true" />
      {state}
    </span>
  );
}
export function time(iso: string) {
  return new Date(iso).toISOString().slice(11, 16) + " UTC";
}
export function refreshDelay(failures: number) {
  return failures > 2 ? false : 30000 * 2 ** failures;
}
export function useExpired(updated: number) {
  const [expired, set] = useState(0);
  useEffect(() => {
    if (!updated) return;
    const t = setTimeout(
      () => set(updated),
      Math.max(0, updated + 45000 - Date.now()),
    );
    return () => clearTimeout(t);
  }, [updated]);
  return !!updated && (expired === updated || Date.now() - updated >= 45000);
}
function Discovery() {
  const q = useQuery({
    queryKey: ["public"],
    staleTime: 0,
    refetchOnWindowFocus: true,
    queryFn: ({ signal }) => send("public", catalog, {}, signal),
    refetchInterval: (q) =>
      refreshDelay(q.state.fetchFailureCount ? q.state.errorUpdateCount : 0),
  });
  const data = q.data,
    expired = useExpired(
      Math.min(q.dataUpdatedAt, data ? Date.parse(data.as_of) : Infinity),
    );
  return (
    <section id="models" tabIndex={-1} className="discovery">
      <div className="row">
        <h2>Model availability</h2>
        <div className="tools">
          <small>
            {q.isError || expired
              ? "Status unknown"
              : data
                ? "Checked " + time(data.as_of)
                : "Checking…"}
          </small>
          <Button
            variant="icon"
            aria-label="Refresh availability"
            onClick={() => q.refetch()}
            disabled={q.isFetching}
          >
            <RefreshCw />
          </Button>
        </div>
      </div>
      <div className="catalog" aria-live="polite">
        {q.isError || expired ? (
          <p>
            Availability unknown — could not reach or verify the service.
            Refresh to retry.
          </p>
        ) : !data ? (
          <p>Checking published models…</p>
        ) : (
          <>
            <div className="row summary">
              <span className="tools">
                <Radio />
                Inference service
              </span>
              <Status state={data.state} />
            </div>
            {data.models.length ? (
              data.models.map((m) => (
                <div key={m.id} className="model">
                  <Box />
                  <code>{m.id}</code>
                  <Status
                    state={
                      data.state === "unavailable" ? "unavailable" : m.state
                    }
                  />
                  <CopyID id={m.id} />
                </div>
              ))
            ) : (
              <p>
                No published models to show yet. Check again when a host
                connects.
              </p>
            )}
          </>
        )}
      </div>
    </section>
  );
}
export function Home({ consoleOrigin }: { consoleOrigin?: string } = {}) {
  return (
    <>
      <section className="hero">
        <div>
          <span className="eyebrow">
            <i />
            Self-hosted inference API
          </span>
          <h1>
            Your models.
            <br />
            Your infrastructure.
          </h1>
          <p>
            Run language models on your own hardware and give approved
            developers access through one authenticated API.
          </p>
          <div className="tools">
            <Button asChild>
              {consoleOrigin ? (
                <a href={consoleOrigin + "/register"}>
                  Request access <ArrowRight />
                </a>
              ) : (
                <Link to="/register">
                  Request access <ArrowRight />
                </Link>
              )}
            </Button>
            <Button asChild variant="ghost">
              {consoleOrigin ? (
                <a href={consoleOrigin + "/models"}>
                  Explore models <ArrowDown />
                </a>
              ) : (
                <Link to="/#models">
                  Explore models <ArrowDown />
                </Link>
              )}
            </Button>
          </div>
        </div>
        <Stack />
      </section>
      {consoleOrigin ? (
        <section className="discovery">
          <h2>Connect to Ownio</h2>
          <p>
            Live model availability and account access require membership in the
            approved private Tailnet. The desktop and contributor hosts must be
            online.
          </p>
          <a className="open-play" href={consoleOrigin + "/console/"}>
            Open developer console <ArrowRight size={16} />
          </a>
        </section>
      ) : (
        <>
          <Discovery />
          <Link className="open-play" to="/models">
            Browse model catalog <ArrowRight size={16} />
          </Link>
        </>
      )}
      <section id="api" tabIndex={-1} className="api">
        <div>
          <h2>Working with the API</h2>
          <p>
            Request an account and wait for approval. Use a developer key on
            your server to list models and send messages. Each account shares
            its limits across keys.
          </p>
          <p>
            Availability depends on the host. Ownio supports these two
            OpenAI-style operations.
          </p>
        </div>
        <div className="endpoints">
          <code>
            <b>GET</b> /v1/models
          </code>
          <p>List eligible model IDs.</p>
          <code>
            <b>POST</b> /v1/chat/completions
          </code>
          <p>Send a conversation and receive a single or streamed response.</p>
        </div>
      </section>
    </>
  );
}

const articles = {
  about: [
    "About Ownio",
    [
      "An infrastructure project",
      "Ownio is an educational project exploring how to serve locally hosted language models through a developer API.",
    ],
    [
      "How it works",
      "A private connector links a model host to the gateway. The gateway checks credentials and account limits before it schedules work. A host can go offline or be busy.",
    ],
    [
      "Who can use it",
      "Anyone can browse the published inventory. Account access requires approval. Inference runs behind the gateway.",
    ],
  ],
  privacy: [
    "Privacy",
    [
      "Processing requests",
      "The gateway and the selected model host process messages to generate a reply. Only send content you are authorized to share with the host.",
    ],
    [
      "Stored information",
      "Ownio keeps account information and credential verifiers. Request history records metadata such as model, time, status and token charges. It excludes prompt and response bodies by default. Detailed request reporting covers up to 90 days. Eligible completed records are archived into aggregate statistics after 90 days; aggregate statistics can be retained longer. Eligible audit records can be cleaned up after 180 days and notifications after 30 days. Cleanup is bounded, and unresolved records may be retained longer.",
    ],
    [
      "This browser",
      "An HttpOnly cookie maintains your session for up to 12 hours. Playground conversations, instructions and drafts are saved locally in this browser profile by default. Anyone with profile access may be able to read them. Clearing site data removes them. Use History to opt out or delete saved chats. Your theme preference stays in this browser. Sign out on shared devices and keep developer keys private.",
    ],
  ],
  terms: [
    "Terms of use",
    [
      "Approved access",
      "Use your own approved account and keep your credentials confidential. Access and developer keys can be revoked.",
    ],
    [
      "Responsible use",
      "Only submit content you have permission to process. Do not attempt to bypass limits, interfere with hosts or access other accounts.",
    ],
    [
      "Service limits",
      "Account quotas and bounded queues apply. Availability is best effort. A model may become busy or unavailable, and an interrupted request may still use quota.",
    ],
  ],
} as const;
export function Article({
  page,
  publicSite = false,
}: {
  page: keyof typeof articles;
  publicSite?: boolean;
}) {
  const [title, ...sections] = articles[page];
  return (
    <article>
      <Link className="tools" to="/">
        <ArrowLeft />
        Back home
      </Link>
      <h1>{title}</h1>
      {sections.map(([h, p]) => (
        <section key={h}>
          <h2>{h}</h2>
          <p>
            {publicSite && page === "about" && h === "Who can use it"
              ? "Live inventory and account access require approved private network access. Inference runs behind the authenticated gateway."
              : publicSite && page === "privacy" && h === "This browser"
                ? "This informational site stores only a local theme preference. The separate private Ownio console uses an HttpOnly session cookie and can store Playground drafts and conversations locally; clear that origin’s site data or use History to opt out."
                : p}
          </p>
        </section>
      ))}
    </article>
  );
}
