import { useEffect, useRef, useState, type ReactNode } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import {
  ArrowDown,
  ArrowUp,
  ChevronDown,
  History,
  Plus,
  SlidersHorizontal,
  X,
  RotateCcw,
  Square,
  Pencil,
  RefreshCw,
  Trash2,
  MessageSquare,
} from "lucide-react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useLive } from "../management/live";
import { contributor } from "../management/contracts";
import { useSession, destination } from "../app/session";
import { Button } from "../components/ui/Button";
import { Logo } from "../components/Brand";
import { time, Status } from "../features/Website";
import { blank, fresh, useBook, type Chat } from "./history";
import { useGeneration } from "./useGeneration";
import {
  makeBody,
  defaults,
  status,
  bytes,
  effectiveSettings,
  outputLimit,
  type Settings,
} from "./contracts";
import { Rich, CopyText, Statistics } from "./Answer";

function Sheet({
  title,
  children,
  close,
}: {
  title: string;
  children: ReactNode;
  close: () => void;
}) {
  const { masked } = useSession();
  return (
    <Dialog.Root
      open={!masked}
      onOpenChange={(open) => {
        if (!open) close();
      }}
    >
      <Dialog.Portal>
        <Dialog.Overlay className="veil" />
        <Dialog.Content className="sheet" aria-describedby={undefined}>
          <div className="row">
            <Dialog.Title>{title}</Dialog.Title>
            <Dialog.Close asChild>
              <Button aria-label="Close panel" variant="icon">
                <X />
              </Button>
            </Dialog.Close>
          </div>
          {children}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
function Workspace({
  store,
  chat,
}: {
  store: ReturnType<typeof useBook>;
  chat: Chat;
}) {
  const { change, patch, data, warning, saving } = store;
  const { user, masked } = useSession(),
    feed = useLive();
  const [server, setServer] = useState("");
  const own =
    feed.data?.fleet.filter(
      (s) =>
        s.own &&
        s.approval_state === "approved" &&
        s.provisioning_state === "ready" &&
        s.state === "enabled",
    ) ?? [];
  const routeAvailable = !server || own.some((s) => s.id === server);
  const {
    inventory,
    capacity,
    quota,
    active,
    attempt,
    validation,
    blocked,
    cooling,
    execute,
    stop,
    reset,
  } = useGeneration(chat, patch, server || undefined, routeAvailable);
  const [panel, show] = useState(""),
    [away, setAway] = useState(false);
  const scroller = useRef<HTMLDivElement>(null),
    input = useRef<HTMLTextAreaElement>(null),
    follow = useRef(true),
    trigger = useRef<HTMLElement | null>(null);
  const model = chat.model,
    models = inventory.data?.models ?? [],
    selected = models.find((m) => m.id === model);
  const state = inventory.isError
    ? "unknown"
    : status(inventory.data, selected, inventory.expired);
  const o = effectiveSettings(chat.options, inventory.data, model);
  const maxOutput = outputLimit(inventory.data, model);
  const example = JSON.stringify(
    makeBody(model || "<published-model>", [], "Hello", {
      ...o,
      system: o.system ? "Example system instruction" : "",
    }),
    null,
    2,
  );
  const canSend =
    !!selected &&
    !masked &&
    !active &&
    !blocked &&
    !validation &&
    !cooling &&
    !chat.pending &&
    !!quota &&
    !!chat.draft.trim();
  function open(title: string) {
    trigger.current = document.activeElement as HTMLElement;
    show(title);
  }
  function close() {
    show("");
    requestAnimationFrame(() => trigger.current?.focus());
  }
  function update(fields: Partial<Chat>) {
    patch(chat.id, (c) => ({ ...c, ...fields }));
  }
  function settings(fields: Partial<Settings>) {
    update({ options: { ...o, ...fields } });
  }
  function latest() {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
    follow.current = true;
    setAway(false);
  }
  useEffect(() => {
    if (follow.current) latest();
  }, [attempt, chat.turns, chat.id, validation, blocked]);
  function choose(id: string) {
    reset();
    change((b) => ({ ...b, active: id }));
    close();
    latest();
  }
  function create() {
    const next = blank(model);
    change((b) => ({ active: next.id, chats: [next, ...b.chats] }));
    reset();
    close();
    latest();
  }
  function remove(id: string) {
    if (!confirm("Delete this conversation, including its local draft?"))
      return;
    change((b) => {
      const chats = b.chats.filter((c) => c.id !== id);
      return chats.length
        ? { active: b.active === id ? chats[0].id : b.active, chats }
        : fresh();
    });
    reset();
  }
  function replace(i: number, regenerate = false) {
    if (chat.draft && !confirm("Replace your current draft?")) return;
    if (
      !confirm(
        "A successful response will replace this reply and later turns. Each submission uses account quota.",
      )
    )
      return;
    const prompt = chat.turns[i].prompt;
    update({ editing: i, draft: prompt });
    reset();
    input.current?.focus();
    if (regenerate) void execute(false, { prompt, index: i });
  }
  const pending = chat.pending && !active;
  const disabled = active || !!pending;
  return (
    <div className="lab">
      <div className="labhead row">
        <h1>Playground</h1>
        <div className="tools">
          <Button
            variant="icon"
            aria-label="New conversation"
            title="New conversation"
            onClick={create}
            disabled={active || data!.chats.length >= 40}
          >
            <Plus />
          </Button>
          <Button
            variant="outline"
            aria-label="History"
            onClick={() => open("History")}
          >
            <History />
            <span>History</span>
          </Button>
          <Button
            variant="outline"
            aria-label="Generation controls"
            onClick={() => open("Generation controls")}
          >
            <SlidersHorizontal />
            <span>Controls</span>
          </Button>
        </div>
      </div>
      <div className="modelbar">
        <div className="pick">
          <select
            aria-label="Model"
            disabled={disabled}
            value={model}
            onChange={(e) => {
              update({ model: e.target.value });
              reset();
              void inventory.refetch({ cancelRefetch: false });
            }}
          >
            <option value="">Choose a model</option>
            {model && !selected && (
              <option value={model}>Selection unavailable</option>
            )}
            {models.map((m) => (
              <option key={m.id} value={m.id}>
                {m.id}
                {m.id === model
                  ? ""
                  : " · " + status(inventory.data, m, inventory.expired)}
              </option>
            ))}
          </select>
          <ChevronDown size={16} />
        </div>
        <Status state={!model ? "Not selected" : state} />
        <Button
          variant="icon"
          aria-label="Refresh models and quota"
          disabled={inventory.isFetching || capacity.isFetching}
          onClick={() => {
            void inventory.refetch();
            void capacity.refetch();
          }}
        >
          <RefreshCw />
        </Button>
        {contributor(user) && (
          <label className="route-picker">
            Route{" "}
            <select
              aria-label="Inference route"
              disabled={active}
              value={server}
              onChange={(e) => setServer(e.target.value)}
            >
              <option value="">Shared</option>
              {own.map((s) => (
                <option key={s.id} value={s.id}>
                  Personal · {s.label}
                </option>
              ))}
              {server && !own.some((s) => s.id === server) && (
                <option value={server}>
                  Selected personal destination unavailable
                </option>
              )}
            </select>
          </label>
        )}
        <button
          aria-label="Account capacity"
          className="capacity"
          onClick={() => open("Account capacity")}
        >
          {quota
            ? quota.remaining.daily === null
              ? "Daily exempt"
              : quota.remaining.daily + " requests left"
            : "Capacity"}{" "}
          <ChevronDown size={14} />
        </button>
      </div>
      <div
        className="thread"
        ref={scroller}
        onScroll={(e) => {
          const el = e.currentTarget;
          follow.current =
            el.scrollHeight - el.clientHeight - el.scrollTop < 60;
          setAway(!follow.current);
        }}
      >
        <div className="measure">
          {!chat.turns.length && !active && !attempt?.partial && (
            <div className="welcome">
              <div>
                <Logo compact />
              </div>
              <h2>Start a conversation</h2>
              <p>
                {model
                  ? "Send a prompt to the selected model."
                  : "Choose a model above or explore the catalog."}
              </p>
              <Link to="/console/models">Browse models ↗</Link>
            </div>
          )}
          {chat.turns.map(({ prompt, answer }, i) => (
            <div
              key={i + "-" + (answer.request ?? answer.content.length)}
              className="pair"
            >
              <div className="question">{prompt}</div>
              <div className="actions right">
                <CopyText text={prompt} />
                <button disabled={disabled} onClick={() => replace(i)}>
                  <Pencil />
                  Edit
                </button>
              </div>
              <Rich text={answer.content || "No visible answer returned."} />
              <div className="actions">
                <code>{answer.model}</code>
                <small>
                  {answer.usage
                    ? answer.usage.total_tokens + " tokens"
                    : "Tokens unknown"}
                  {answer.finish === "length" ? " · Output limit reached" : ""}
                </small>
                <CopyText text={answer.content} />
                <button
                  disabled={disabled || cooling > 0 || !!blocked || !model}
                  onClick={() => replace(i, true)}
                >
                  <RotateCcw />
                  Regenerate
                </button>
              </div>
              <Statistics answer={answer} />
            </div>
          ))}
          {((active && attempt?.phase !== "Settling") || attempt?.partial) && (
            <div>
              <div className="question">{chat.draft}</div>
              {attempt?.thinking && (
                <details>
                  <summary>Reasoning · temporary</summary>
                  <div className="plain">{attempt.thinking}</div>
                </details>
              )}
              <div className="plain">{attempt?.partial}</div>
              {!active && <strong>Incomplete response</strong>}
            </div>
          )}
        </div>
      </div>
      <div className="bottom measure">
        {away && (
          <button className="latest" onClick={latest}>
            <ArrowDown size={16} />
            Latest
          </button>
        )}
        <div role="status" className="notices">
          {warning || (!saving ? "Memory only · history off" : "")}
          {active ? (
            <p>
              {attempt?.phase}…{" "}
              {attempt?.phase !== "Settling" && "Stopping may still use quota."}
            </p>
          ) : (
            <>
              {attempt?.message && (
                <p>
                  {attempt.message}{" "}
                  {attempt.retry && attempt.reference && (
                    <code>{attempt.reference}</code>
                  )}
                </p>
              )}
              {pending && (
                <p>
                  Previous delivery unconfirmed.{" "}
                  <button onClick={() => execute(true)}>
                    Check settlement
                  </button>{" "}
                  {quota && !quota.outstanding && (
                    <button
                      onClick={() => {
                        if (
                          confirm(
                            "Charges may still apply. Dismiss the unresolved notice without retrying?",
                          )
                        ) {
                          update({ pending: undefined });
                          reset();
                        }
                      }}
                    >
                      Dismiss
                    </button>
                  )}
                </p>
              )}
              {inventory.isError || capacity.isError ? (
                <p>Could not check models or usage. Refresh to try again.</p>
              ) : blocked || (validation && model) ? (
                <p>{blocked || validation}</p>
              ) : state === "busy" ? (
                <p>Busy · this request may queue.</p>
              ) : null}
              {cooling > 0 && <p>Retry after {cooling}s.</p>}
            </>
          )}
        </div>
        {chat.editing !== null && (
          <div className="row">
            <small>Replacing turn {chat.editing + 1} on success</small>
            <button
              disabled={active}
              onClick={() => {
                update({ editing: null, draft: "" });
                reset();
              }}
            >
              Cancel edit
            </button>
          </div>
        )}
        <form
          className="composer"
          onSubmit={(e) => {
            e.preventDefault();
            if (canSend) {
              latest();
              void execute();
            }
          }}
        >
          <textarea
            ref={input}
            value={chat.draft}
            aria-label="Message"
            placeholder="Write a message…"
            maxLength={16384}
            rows={2}
            readOnly={active}
            onChange={(e) => {
              if (attempt?.retry) reset();
              update({ draft: e.target.value });
            }}
            onKeyDown={(e) => {
              if (
                e.key === "Enter" &&
                !e.shiftKey &&
                !e.nativeEvent.isComposing &&
                e.keyCode !== 229
              ) {
                e.preventDefault();
                if (!active) e.currentTarget.form?.requestSubmit();
              }
            }}
          />
          <div className="row">
            <button
              type="button"
              className="effective"
              onClick={() => open("Generation controls")}
            >
              {o.stream ? "Stream" : "JSON"} · {o.temperature} · {o.max} max
              {o.think ? " · Think" : ""}
            </button>
            {active ? (
              <Button
                key="stop"
                type="button"
                onClick={stop}
                disabled={attempt?.phase === "Settling"}
              >
                <Square />
                Stop
              </Button>
            ) : (
              <Button key="send" disabled={!canSend}>
                {attempt?.retry
                  ? "Retry"
                  : chat.editing !== null
                    ? "Resubmit"
                    : "Send"}
                <ArrowUp />
              </Button>
            )}
          </div>
        </form>
        <div className="row foot">
          <button onClick={() => open("History")}>
            {saving ? "History on · this browser" : "Memory only"}
          </button>
          <span>{bytes(chat.draft)} bytes · Each send uses quota</span>
        </div>
      </div>
      {panel && (
        <Sheet title={panel} close={close}>
          {panel === "History" ? (
            <>
              <Button
                disabled={active || data!.chats.length >= 40}
                onClick={create}
              >
                <Plus />
                New conversation
              </Button>
              <small>
                {data!.chats.length} of 40 chats · 4 MiB per account
              </small>
              <div className="history">
                {data!.chats.map((c) => (
                  <div key={c.id} className={c.id === chat.id ? "current" : ""}>
                    <button disabled={active} onClick={() => choose(c.id)}>
                      <MessageSquare size={16} />
                      <span>{c.title}</span>
                    </button>
                    <Button
                      variant="icon"
                      disabled={active}
                      aria-label="Rename conversation"
                      onClick={() => {
                        const name = prompt(
                          "Conversation name",
                          c.title,
                        )?.trim();
                        if (name)
                          patch(c.id, (v) => ({
                            ...v,
                            title: name.slice(0, 100),
                          }));
                      }}
                    >
                      <Pencil />
                    </Button>
                    <Button
                      variant="icon"
                      disabled={active}
                      aria-label="Delete conversation"
                      onClick={() => remove(c.id)}
                    >
                      <Trash2 />
                    </Button>
                  </div>
                ))}
              </div>
              <Button
                variant="outline"
                disabled={active}
                onClick={() => {
                  if (confirm("Clear this conversation and draft?")) {
                    update({ ...blank(model), id: chat.id });
                    reset();
                    close();
                  }
                }}
              >
                Clear current chat
              </Button>
              <h3>Local privacy</h3>
              <p>
                Saved chats and drafts can be read by anyone with access to this
                browser profile. Clearing site data removes them. Private chats
                end when you leave the Playground.
              </p>
              <label className="row">
                Save chat history
                <input
                  type="checkbox"
                  checked={saving}
                  disabled={active || !!warning}
                  onChange={() => {
                    if (saving) {
                      const erase = confirm(
                        "Delete all saved chats too? Choose Cancel to keep them on this device while turning saving off.",
                      );
                      change(() => fresh(model), erase ? "erase" : "keep");
                      reset();
                    } else if (
                      confirm(
                        "Resume saving? This replaces previously saved chats with the current collection.",
                      )
                    )
                      change((b) => b, "resume");
                  }}
                />
              </label>
              <Button
                variant="outline"
                disabled={active}
                onClick={() => {
                  if (
                    confirm(
                      "Delete all your conversations in this browser, including saved copies?",
                    )
                  ) {
                    change(() => fresh(model), saving ? undefined : "erase");
                    reset();
                  }
                }}
              >
                Clear all conversations
              </Button>
            </>
          ) : panel === "Generation controls" ? (
            <>
              <fieldset disabled={active} className="options">
                <label>
                  System instruction
                  <textarea
                    value={o.system}
                    maxLength={8192}
                    placeholder="Optional guidance for every turn"
                    onChange={(e) => settings({ system: e.target.value })}
                  />
                </label>
                <label>
                  Temperature
                  <input
                    type="number"
                    min="0"
                    max="2"
                    step="0.1"
                    value={o.temperature}
                    onChange={(e) => settings({ temperature: e.target.value })}
                  />
                  <small>0–2 · Lower values reduce variation.</small>
                </label>
                <label>
                  Maximum output
                  <input
                    type="number"
                    min="1"
                    max={maxOutput}
                    value={o.max}
                    onChange={(e) => settings({ max: e.target.value })}
                  />
                  <small>
                    1–{maxOutput} tokens · shares the context budget.
                  </small>
                </label>
                <label className="row">
                  Stream response
                  <input
                    type="checkbox"
                    checked={o.stream}
                    onChange={() => settings({ stream: !o.stream })}
                  />
                </label>
                {selected?.think?.length ? (
                  <label className="row">
                    Thinking
                    <select
                      value={String(o.think)}
                      onChange={(e) =>
                        settings({ think: e.target.value === "true" })
                      }
                    >
                      {[false, true].map((t) => (
                        <option
                          key={String(t)}
                          value={String(t)}
                          disabled={!selected.think?.includes(t)}
                        >
                          {t ? "On" : "Off"}
                        </option>
                      ))}
                    </select>
                  </label>
                ) : (
                  <small>
                    Thinking choices unknown. Off is the gateway default.
                  </small>
                )}
                <Button variant="outline" onClick={() => settings(defaults)}>
                  Reset controls
                </Button>
              </fieldset>
              <details>
                <summary>Sample request body</summary>
                <div className="snippet">
                  <CopyText text={example} label="Copy example" />
                  <pre>{example}</pre>
                </div>
              </details>
            </>
          ) : quota ? (
            <>
              <p>
                {server
                  ? "Personal destination; standard daily limits do not apply. RPM and outstanding-request limits still apply."
                  : "Shared with your API keys."}{" "}
                {quota.quota_eligible
                  ? "Within quota."
                  : "Currently ineligible."}
              </p>
              {(["rpm", "daily", "tokens"] as const).map((k, i) => (
                <div key={k}>
                  <div className="row">
                    <strong>
                      {
                        ["Rolling minute", "Daily requests", "Charged tokens"][
                          i
                        ]
                      }
                    </strong>
                    {quota.used[k]} / {quota.limits[k] ?? "exempt"}
                  </div>
                  {quota.remaining[k] !== null && (
                    <small>{quota.remaining[k]} remaining</small>
                  )}
                </div>
              ))}
              <p>
                Daily reset {time(quota.used.reset_utc)}
                {quota.rpm_retry_utc &&
                  " · RPM retry " + time(quota.rpm_retry_utc)}
              </p>
              <p>
                {quota.reservation} tokens reserved per admission. Stopping
                locally does not guarantee cancellation or a refund.
              </p>
              {quota.outstanding && (
                <div>
                  Outstanding · {quota.outstanding.source ?? "Account"}{" "}
                  {quota.outstanding.model} · {quota.outstanding.outcome} ·{" "}
                  {quota.outstanding.charged} charged ·{" "}
                  {quota.outstanding.provenance}
                  <code>{quota.outstanding.id}</code>
                </div>
              )}
              <Button onClick={() => capacity.refetch()}>Refresh usage</Button>
            </>
          ) : (
            <p>Capacity unknown. Refresh to try again.</p>
          )}
        </Sheet>
      )}
    </div>
  );
}
export default function Playground() {
  const { user } = useSession(),
    [params] = useSearchParams();
  const navigate = useNavigate();
  const [selection] = useState(() =>
    destination("/console/playground?" + params.toString()).includes("?")
      ? params.get("model")!
      : "",
  );
  useEffect(() => {
    if (params.size) navigate("/console/playground", { replace: true });
  }, [params, navigate]);
  const store = useBook(user.id, selection),
    chat = store.data?.chats.find((c) => c.id === store.data?.active);
  return chat ? (
    <Workspace store={store} chat={chat} />
  ) : (
    <p role="status">Opening conversations…</p>
  );
}
