import type { ReactNode } from "react";
import Link from "next/link";
import styles from "./training.module.css";

const number = new Intl.NumberFormat("en-US");

export type Query = Record<string, string | string[] | undefined>;

export function options(query: Query, field: string, choices: [string, string][], selected: string) {
  const params = new URLSearchParams();
  for (const key of ["cohort", "target", "split", "model"]) {
    if (typeof query[key] === "string") params.set(key, query[key]);
  }
  return choices.map(([key, name]) => {
    params.set(field, key);
    return { key, name, href: `/training?${params.toString()}`, active: key === selected };
  });
}

export function count(value: number) {
  return number.format(value);
}

export function decimal(value?: number | null, digits = 5) {
  return typeof value === "number" && Number.isFinite(value) ? value.toFixed(digits) : "—";
}

export function percent(value?: number | null, digits = 1) {
  return typeof value === "number" && Number.isFinite(value) ? `${(100 * value).toFixed(digits)}%` : "—";
}

export function label(value: string) {
  return value.replaceAll("_", " ");
}

export function Stats({ items }: { items: { label: string; value: ReactNode; note?: string }[] }) {
  return (
    <dl className={styles.stats}>
      {items.map((item) => <div key={item.label}><dt>{item.label}</dt><dd>{item.value}</dd>{item.note ? <small>{item.note}</small> : null}</div>)}
    </dl>
  );
}

export function Switches({ title, options }: {
  title: string;
  options: { key: string; name: string; href: string; active: boolean }[];
}) {
  return (
    <nav className={styles.switches} aria-label={title}>
      {options.map(({ key, name, href, active }) => (
        <Link key={key} href={href} scroll={false} prefetch={false} aria-current={active ? "true" : undefined}>{name}</Link>
      ))}
    </nav>
  );
}

export function DataTable({ title, headers, rows }: {
  title: string;
  headers: string[];
  rows: { name: string; cells: ReactNode[]; highlighted?: boolean }[];
}) {
  return (
    <div className={styles.tableWrap} tabIndex={0} role="region" aria-label={title}>
      <table className={styles.table}>
        <caption className={styles.visuallyHidden}>{title}</caption>
        <thead><tr>{headers.map((header) => <th scope="col" key={header}>{header}</th>)}</tr></thead>
        <tbody>{rows.map(({ name, cells, highlighted }) => (
          <tr key={name} className={highlighted ? styles.highlight : undefined}>
            <th scope="row">{name}</th>
            {cells.map((cell, index) => <td key={index}>{cell}</td>)}
          </tr>
        ))}</tbody>
      </table>
    </div>
  );
}

export function Bars({ title, rows, format, ceiling }: {
  title: string;
  rows: { name: string; value: number; highlighted?: boolean }[];
  format: (value: number) => string;
  ceiling?: number;
}) {
  const max = ceiling ?? Math.max(0, ...rows.map(({ value }) => value));
  return (
    <ul className={styles.bars} aria-label={title}>
      {rows.map(({ name, value, highlighted }) => (
        <li key={name}>
          <span>{name}</span><strong>{format(value)}</strong>
          <span className={styles.track} aria-hidden="true">
            <span className={highlighted ? styles.barSelected : styles.bar} style={{ width: `${max > 0 ? (value / max) * 100 : 0}%` }} />
          </span>
        </li>
      ))}
    </ul>
  );
}
