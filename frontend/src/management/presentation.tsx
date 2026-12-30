import { useState, type ReactNode } from "react";
import { Copy, Check } from "lucide-react";
import { Button } from "../components/ui/Button";
import { Status } from "../features/Website";
import { display } from "./contracts";

export function human(value: unknown) {
  const s = display(value).replaceAll("_", " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}
export function utcStamp(value: unknown) {
  if (typeof value !== "string" || !Number.isFinite(Date.parse(value)))
    return "Unavailable";
  return new Date(value).toISOString().slice(0, 19).replace("T", " ") + " UTC";
}
export function Exact({
  value,
  label = "Identifier",
}: {
  value: unknown;
  label?: string;
}) {
  const [copied, setCopied] = useState(false);
  if (value == null) return <span>Unavailable</span>;
  const exact = display(value);
  return (
    <div className="exact-value">
      <code>{exact}</code>
      <Button
        variant="icon"
        title={"Copy " + label}
        aria-label={"Copy " + label}
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(exact);
            setCopied(true);
          } catch {
            setCopied(false);
          }
        }}
      >
        {copied ? <Check /> : <Copy />}
      </Button>
    </div>
  );
}
export function Fact({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  return (
    <div className="management-fact">
      <small>{label}</small>
      <div>{children}</div>
    </div>
  );
}
export function ManagedState({ value }: { value: unknown }) {
  return <Status state={value == null ? "Unknown" : human(value)} />;
}
export function parameterCount(value: number | null) {
  if (value == null) return "Unknown";
  return value >= 1e9
    ? (value / 1e9).toLocaleString("en-US", { maximumFractionDigits: 2 }) + "B"
    : value >= 1e6
      ? (value / 1e6).toLocaleString("en-US", { maximumFractionDigits: 2 }) +
        "M"
      : value.toLocaleString("en-US");
}
export function bytes(value: unknown) {
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0)
    return "Unavailable";
  return (
    (value / 1073741824).toLocaleString("en-US", { maximumFractionDigits: 2 }) +
    " GiB"
  );
}
export function shortRef(value: string) {
  return value.length > 15 ? value.slice(0, 8) + "…" + value.slice(-4) : value;
}
