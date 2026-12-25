import { formatLabel } from "../format";

const TONES: Record<string, string> = {
  active: "success",
  resolved: "success",
  accept: "success",
  historical: "neutral",
  pending: "warning",
  disputed: "warning",
  open: "warning",
  defer: "warning",
  supersedes: "warning",
  rejected: "danger",
  reject: "danger",
  contradicts: "danger",
  replace: "info",
  modify: "info",
  merge: "info",
  depends_on: "info",
  coexist: "violet",
  derived_from: "violet",
};

interface StatusChipProps {
  value: string;
  label?: string;
  title?: string;
}

export function StatusChip({ value, label, title }: StatusChipProps) {
  const tone = TONES[value] ?? "neutral";
  return (
    <span className={`chip chip-${tone}`} title={title}>
      {label ?? formatLabel(value)}
    </span>
  );
}
