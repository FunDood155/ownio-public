import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ArrowUpRight, Box, RefreshCw, Search } from "lucide-react";
import { catalog, send, Problem } from "../api/client";
import { useSession } from "../app/session";
import { CopyID, Status, time, refreshDelay, useExpired } from "./Website";
import { Button } from "../components/ui/Button";
import { status, verify, type Inventory, type Model } from "../play/contracts";
export function useInventory(
  owner?: string,
  expire?: () => void,
  server?: string,
) {
  const query = useQuery({
    queryKey: owner
      ? ["personal", owner, "inventory", server ?? "shared"]
      : ["public"],
    staleTime: 0,
    refetchOnWindowFocus: !owner,
    queryFn: async ({ signal }) => {
      const result = await send(
        owner ? "catalog" : "public",
        catalog,
        {},
        signal,
        server,
      );
      if (owner) await verify(owner, signal);
      return result;
    },
    refetchInterval: (q) =>
      refreshDelay(q.state.error ? q.state.errorUpdateCount : 0),
  });
  useEffect(() => {
    if (query.error instanceof Problem && query.error.status === 401)
      expire?.();
  }, [query.error, expire]);
  const expired = useExpired(
    Math.min(
      query.dataUpdatedAt,
      query.data ? Date.parse(query.data.as_of) : Infinity,
    ),
  );
  return { ...query, expired };
}
function Card({
  model: m,
  data,
  expired,
}: {
  model: Model;
  data: Inventory;
  expired: boolean;
}) {
  const s = data.settings,
    state = status(data, m, expired),
    think = m.think?.map((t) => (t ? "On" : "Off")).join(" / ") || "Unknown";
  return (
    <section className="modelcard panel">
      <div className="row">
        <Box />
        <Status state={state} />
      </div>
      <div className="row">
        <h2>
          <code title={m.id}>{m.id}</code>
        </h2>
        <CopyID id={m.id} />
      </div>
      <p>
        {/^qwen3\.5-(0\.8|2|4|9)b$/.test(m.id) ? "Qwen3.5 · " : ""}Chat
        completions
      </p>
      <details>
        <summary>Model details</summary>
        <small>
          Gateway limits · inventory age {m.inventory_age_s} s at check
        </small>
        <dl>
          {Object.entries({
            Observed: time(m.observed_at),
            Thinking: think,
            Streaming:
              s?.stream === undefined
                ? "Unknown"
                : s.stream
                  ? "Supported"
                  : "Unavailable",
            Temperature: s?.temperature?.join(" – "),
            "Context budget": m.context_limit ?? s?.context,
            "Output tokens":
              m.output_limit == null
                ? s?.max_tokens?.join(" – ")
                : `1 – ${m.output_limit}`,
            Messages: s?.max_messages,
            "Bytes per message": s?.message_bytes,
            "Total content bytes": s?.total_bytes,
            Roles: s?.roles?.join(", "),
          }).map(([label, value]) => (
            <div key={label} className="row">
              <dt>{label}</dt>
              <dd>{value ?? "Unknown"}</dd>
            </div>
          ))}
        </dl>
        <p>
          Lower temperature reduces variation. Output and message overhead share
          the context budget. Thinking can add processing time.
        </p>
      </details>
      {state !== "available" && (
        <small>
          {state === "busy"
            ? "May queue if capacity allows."
            : "Refresh or choose another model before sending."}
        </small>
      )}
      <Button asChild variant="outline">
        <Link to={"/console/playground?model=" + encodeURIComponent(m.id)}>
          Open in Playground <ArrowUpRight />
        </Link>
      </Button>
    </section>
  );
}
function Catalog({ owner, expire }: { owner?: string; expire?: () => void }) {
  const q = useInventory(owner, expire),
    [search, set] = useState(""),
    data = q.data;
  const results = data?.models.filter((m) =>
    m.id.toLowerCase().includes(search.trim().toLowerCase()),
  );
  return (
    <div className={owner ? "directory developer-directory" : "directory"}>
      <div className="row">
        <h1>Models</h1>
        <Button
          variant="outline"
          disabled={q.isFetching}
          onClick={() => q.refetch()}
        >
          <RefreshCw />
          Refresh
        </Button>
      </div>
      <p>
        Explore published models and their gateway limits.{" "}
        <Link to="/#api">API overview ↗</Link>
      </p>
      <div className="finder">
        <Search size={18} />
        <input
          aria-label="Search models"
          placeholder="Search by model ID"
          value={search}
          onChange={(e) => set(e.target.value)}
        />
        {search && <button onClick={() => set("")}>Clear</button>}
      </div>
      {q.isError ? (
        <p role="alert">Catalog availability unknown. Refresh to retry.</p>
      ) : !data ? (
        <p role="status">Checking inventory…</p>
      ) : (
        <>
          <div className="row">
            <Status state={q.expired ? "stale" : data.state} />
            <small>Checked {time(data.as_of)}</small>
          </div>
          {!data.models.length ? (
            <p>No published models yet. Check again when a host connects.</p>
          ) : !results?.length ? (
            <p>No matches. Try another ID.</p>
          ) : (
            <div className="modelgrid">
              {results.map((m) => (
                <Card key={m.id} model={m} data={data} expired={q.expired} />
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}
function Personal() {
  const { user, expire } = useSession();
  return <Catalog owner={user.id} expire={expire} />;
}
export default function Models({
  privateView = false,
}: {
  privateView?: boolean;
}) {
  return privateView ? <Personal /> : <Catalog />;
}
