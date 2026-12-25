import { valueToText } from "../format";

interface ValueViewProps {
  value: unknown;
  className?: string;
}

export function ValueView({ value, className }: ValueViewProps) {
  const classes = ["value", className].filter(Boolean).join(" ");

  if (typeof value === "string") {
    return <p className={`${classes} value-text`}>{value}</p>;
  }
  if (value === null) {
    return <p className={`${classes} value-null`}>null</p>;
  }
  if (typeof value === "number" || typeof value === "boolean") {
    return <p className={`${classes} value-scalar`}>{String(value)}</p>;
  }
  return (
    <pre className={`json-block ${className ?? ""}`}>
      <code>{valueToText(value)}</code>
    </pre>
  );
}
