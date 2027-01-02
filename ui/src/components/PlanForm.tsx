import type { ChangeRequestFields } from "../types";

const LABELS: Array<[keyof ChangeRequestFields, string]> = [
  ["objective", "Objetivo"],
  ["scope", "Escopo"],
  ["out_of_scope", "Fora do escopo"],
  ["definition_of_done", "Critérios de pronto"],
  ["risks", "Riscos"],
];

interface PlanFormProps {
  fields: ChangeRequestFields;
  dirty: boolean;
  disabled: boolean;
  onChange: (fields: ChangeRequestFields) => void;
  onSave: () => void;
}

export function PlanForm({ fields, dirty, disabled, onChange, onSave }: PlanFormProps): JSX.Element {
  return (
    <section className="card form">
      <h3>Plano</h3>
      {LABELS.map(([name, label]) => (
        <div key={name}>
          <label htmlFor={`plan-${name}`}>{label}</label>
          <textarea
            id={`plan-${name}`}
            rows={4}
            value={fields[name]}
            disabled={disabled}
            onChange={(event) => onChange({ ...fields, [name]: event.target.value })}
          />
        </div>
      ))}
      {dirty && <p className="muted">Há mudanças não salvas.</p>}
      <div>
        <button type="button" disabled={disabled} onClick={onSave}>
          Salvar plano
        </button>
      </div>
    </section>
  );
}
