// A starting input for running an agent (#170): each property of its contract's input
// schema, with an empty value of its type, so the form shows what the agent takes.

type Schema = { type?: string | string[]; properties?: Record<string, Schema>; enum?: unknown[] };

export function sampleInput(schema: Schema | undefined): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [name, prop] of Object.entries(schema?.properties ?? {})) out[name] = sample(prop);
  return out;
}

function sample(schema: Schema): unknown {
  if (schema.enum?.length) return schema.enum[0];
  const type = Array.isArray(schema.type) ? schema.type[0] : schema.type;
  switch (type) {
    case "integer":
    case "number":
      return 0;
    case "boolean":
      return false;
    case "array":
      return [];
    case "object":
      return sampleInput(schema);
    default:
      return "";
  }
}
