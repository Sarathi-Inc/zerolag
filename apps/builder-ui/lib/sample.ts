// A starting input for running an agent (#170): each property of its contract's input
// schema, with an empty value of its type, so the form shows what the agent takes.

type Schema = {
  type?: string | string[];
  format?: string;
  items?: Schema;
  properties?: Record<string, Schema>;
  enum?: unknown[];
};

// Files aren't typed in: they're picked, uploaded, and set by reference (lib/files.ts).
function isFileProperty(prop: Schema): boolean {
  return prop.format === "file" || (prop.type === "array" && prop.items?.format === "file");
}

export function sampleInput(schema: Schema | undefined): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [name, prop] of Object.entries(schema?.properties ?? {})) {
    if (!isFileProperty(prop)) out[name] = sample(prop);
  }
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
