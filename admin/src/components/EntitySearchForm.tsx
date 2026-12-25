import { useEffect, useId, useState, type FormEvent } from "react";

interface EntitySearchFormProps {
  initialEntity: string;
  initialEntityType: string;
  loading: boolean;
  disabled?: boolean;
  submitLabel?: string;
  onSubmit: (entity: string, entityType: string) => void;
}

export function EntitySearchForm({
  initialEntity,
  initialEntityType,
  loading,
  disabled = false,
  submitLabel = "Load history",
  onSubmit,
}: EntitySearchFormProps) {
  const id = useId();
  const [entity, setEntity] = useState(initialEntity);
  const [entityType, setEntityType] = useState(initialEntityType);
  const [formError, setFormError] = useState<string | null>(null);

  useEffect(() => {
    setEntity(initialEntity);
    setEntityType(initialEntityType);
  }, [initialEntity, initialEntityType]);

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = entity.trim();
    if (!trimmed) {
      setFormError("Enter an entity name or UUID.");
      return;
    }
    setFormError(null);
    onSubmit(trimmed, entityType.trim());
  }

  return (
    <form className="entity-form card" onSubmit={handleSubmit} noValidate>
      <div className="entity-form-fields">
        <label className="field" htmlFor={`${id}-entity`}>
          <span>Entity</span>
          <input
            id={`${id}-entity`}
            name="entity"
            type="text"
            value={entity}
            onChange={(event) => {
              setEntity(event.target.value);
              setFormError(null);
            }}
            placeholder="Ada Lovelace or 6c0f…"
            autoComplete="off"
            spellCheck={false}
            aria-required="true"
            aria-invalid={formError ? true : undefined}
            aria-describedby={`${id}-hint`}
            disabled={disabled}
          />
        </label>
        <label className="field field-narrow" htmlFor={`${id}-type`}>
          <span>Entity type (optional)</span>
          <input
            id={`${id}-type`}
            name="entity_type"
            type="text"
            value={entityType}
            onChange={(event) => setEntityType(event.target.value)}
            placeholder="person"
            autoComplete="off"
            spellCheck={false}
            aria-describedby={`${id}-hint`}
            disabled={disabled}
          />
        </label>
        <button
          type="submit"
          className="btn btn-primary entity-form-submit"
          disabled={loading || disabled}
        >
          {loading ? "Loading…" : submitLabel}
        </button>
      </div>
      <p className="hint" id={`${id}-hint`}>
        Matches an entity name or UUID. If a name is ambiguous, the API returns
        a 409 with the conflicting identifiers.
      </p>
      {formError ? (
        <p className="field-error" role="alert">
          {formError}
        </p>
      ) : null}
    </form>
  );
}
