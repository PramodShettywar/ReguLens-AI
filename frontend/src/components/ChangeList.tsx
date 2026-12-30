import type { Change } from "../lib/types";
import { Tag, type Tone } from "./ui";

const TONE: Record<Change["type"], Tone> = { added: "good", deleted: "bad", modified: "warn" };

function Side({ label, change, side }: { label: string; change: Change; side: "old" | "new" }) {
  const clause = change[side];
  const hide = side === "old" ? "insert" : "delete";
  return (
    <div className="min-w-0 p-4">
      <p className="mb-1.5 text-xs text-muted">
        {label}
        {clause?.page ? ` · p. ${clause.page}` : ""}
        {clause?.section ? ` · ${clause.section}` : ""}
      </p>
      {clause ? (
        <p className="font-official text-[15px] leading-relaxed break-words whitespace-pre-line">
          {change.diff.length
            ? change.diff
                .filter((d) => d.op !== hide)
                .map((d, i) =>
                  d.op === "insert" ? (
                    <ins key={i} className="rounded-sm bg-good-soft text-good decoration-1">{d.text}</ins>
                  ) : d.op === "delete" ? (
                    <del key={i} className="rounded-sm bg-bad-soft text-bad decoration-1">{d.text}</del>
                  ) : (
                    <span key={i}>{d.text}</span>
                  ),
                )
            : clause.text}
        </p>
      ) : (
        <p className="text-sm text-muted italic">{side === "old" ? "No matching clause" : "Clause no longer present"}</p>
      )}
    </div>
  );
}

export function ChangeList({ changes }: { changes: Change[] }) {
  return (
    <ul className="space-y-4">
      {changes.map((c) => (
        <li key={c.id} className="rounded-lg border border-line bg-white">
          <div className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-2.5">
            <span className="text-xs font-semibold text-muted">{c.id}</span>
            <Tag tone={TONE[c.type]}>{c.type[0].toUpperCase() + c.type.slice(1)}</Tag>
            {c.signals.map((s) => (
              <span key={s} className="text-xs font-medium text-ink">
                {s}
              </span>
            ))}
            {c.functions.length > 0 && <span className="text-xs text-muted">May affect: {c.functions.join(", ")}</span>}
          </div>
          <div className="grid divide-y divide-line md:grid-cols-2 md:divide-x md:divide-y-0">
            <Side label="Previous" change={c} side="old" />
            <Side label="Updated" change={c} side="new" />
          </div>
        </li>
      ))}
    </ul>
  );
}
