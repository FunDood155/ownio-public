import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { display, type Row } from "./contracts";
import { Exact, human, shortRef, utcStamp } from "./presentation";

export function AdminTable<T>({
  rows,
  columns,
  rowKey,
  empty = "No records in this view.",
}: {
  rows: readonly T[];
  columns: readonly {
    label: string;
    render: (row: T) => ReactNode;
    numeric?: boolean;
  }[];
  rowKey: (row: T) => string;
  empty?: string;
}) {
  if (!rows.length) return <p className="admin-empty">{empty}</p>;
  return (
    <div
      className="admin-table management-table"
      tabIndex={0}
      aria-label="Scrollable data table"
    >
      <table>
        <thead>
          <tr>
            {columns.map((col) => (
              <th
                key={col.label}
                scope="col"
                className={col.numeric ? "numeric" : undefined}
              >
                {col.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={rowKey(r)}>
              {columns.map((c) => (
                <td key={c.label} className={c.numeric ? "numeric" : undefined}>
                  {c.render(r)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
export function Ref({ value }: { value: unknown }) {
  return (
    <span className="admin-ref" title={display(value)}>
      {value == null ? "Unavailable" : shortRef(String(value))}
    </span>
  );
}
export function Details({
  fields,
  children,
  label = "Details",
}: {
  fields: readonly [label: string, value: unknown, exact?: boolean][];
  children?: ReactNode;
  label?: string;
}) {
  return (
    <details className="admin-details">
      <summary>{label}</summary>
      <dl className="admin-detail-grid">
        {fields.map(([k, v, exact]) => (
          <div key={k}>
            <dt>{k}</dt>
            <dd>{exact ? <Exact value={v} label={k} /> : display(v)}</dd>
          </div>
        ))}
      </dl>
      {children}
    </details>
  );
}
export function PanelHead({
  title,
  link,
  children,
}: {
  title: string;
  link?: [string, string];
  children?: ReactNode;
}) {
  return (
    <div className="admin-panel-head">
      <h2>{title}</h2>
      {children}
      {link && <Link to={link[0]}>{link[1]}</Link>}
    </div>
  );
}
export function SummaryFact({
  label,
  children,
  note,
}: {
  label: string;
  children: ReactNode;
  note?: string;
}) {
  return (
    <div className="admin-summary-fact">
      <small>{label}</small>
      <div className="admin-summary-value">{children}</div>
      {note && <small>{note}</small>}
    </div>
  );
}
export function NumberValue({ value }: { value: unknown }) {
  return (
    <span className="numeric">
      {typeof value === "number"
        ? value.toLocaleString("en-US")
        : "Unavailable"}
    </span>
  );
}
export function TimeValue({ value }: { value: unknown }) {
  return (
    <time className="admin-time" title={display(value)}>
      {utcStamp(value)}
    </time>
  );
}
// Only explicitly understood event codes are relabelled; all other values remain literal.
const events: Record<string, string> = {
  "account.approve": "Registration approved",
  "account.reject": "Registration rejected",
  "account.suspend": "Account suspended",
  "account.restore": "Account restored",
  "credential.reset": "Credentials reset",
  "admin.change": "Admin permissions changed",
  "contributor.change": "Contributor capability changed",
  "quota.change": "Quota override changed",
  "model.approve": "Model approved",
  "model.reject": "Model rejected",
  "model.revoke": "Model revoked",
};
export const auditLabel = (value: unknown) =>
  typeof value === "string" ? (events[value] ?? value) : display(value);
export const rowFields = (row: Row, keys: readonly string[]) =>
  keys.map(
    (k) =>
      [
        human(k),
        row[k],
        [
          "id",
          "account",
          "server_id",
          "actor",
          "target_uuid",
          "configuration_id",
        ].includes(k),
      ] as [string, unknown, boolean],
  );
