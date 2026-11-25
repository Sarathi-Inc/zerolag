// Files in a run's input (ADR 0019, #244): the contract's `format: file` properties, each
// filled by uploading a file and waiting for its scan. The run's input names the file by
// its reference; the gateway checks it's the caller's own, clean, of a type it takes.

type Schema = {
  type?: string | string[];
  format?: string;
  items?: Schema;
  properties?: Record<string, Schema>;
  "x-media-types"?: string[];
  contentMediaType?: string;
};

export interface FileProperty {
  name: string;
  many: boolean;
  /** For the picker's `accept`: the types it takes, or none named. */
  accept: string | undefined;
}

export interface FileView {
  file_id: string;
  name: string;
  media_type: string;
  size: number;
  state: "scanning" | "clean" | "refused";
  reason?: string | null;
}

export function isFile(schema: Schema | undefined): boolean {
  return schema?.format === "file";
}

export function fileProperties(schema: Schema | undefined): FileProperty[] {
  const out: FileProperty[] = [];
  for (const [name, prop] of Object.entries(schema?.properties ?? {})) {
    const many = prop.type === "array" && isFile(prop.items);
    const file = many ? prop.items : isFile(prop) ? prop : undefined;
    if (!file) continue;
    const types = file["x-media-types"] ?? (file.contentMediaType ? [file.contentMediaType] : []);
    out.push({ name, many, accept: types.length ? types.join(",") : undefined });
  }
  return out;
}

/** The input with this property set to these files' references. */
export function withFiles(
  input: Record<string, unknown>,
  prop: FileProperty,
  files: FileView[],
): Record<string, unknown> {
  const out = { ...input };
  const refs = files.map((f) => ({ file_id: f.file_id }));
  if (prop.many) out[prop.name] = refs;
  else if (refs.length) out[prop.name] = refs[0];
  else delete out[prop.name];
  return out;
}

/** A file a run made or used, as its result names it (#271). */
export interface FileRef {
  file_id: string;
  name: string;
  media_type?: string;
  size?: number;
}

/** The file references anywhere in a run's result, each once, in the order found. */
export function filesIn(value: unknown): FileRef[] {
  const found = new Map<string, FileRef>();
  const walk = (v: unknown) => {
    if (Array.isArray(v)) return v.forEach(walk);
    if (v === null || typeof v !== "object") return;
    const o = v as Record<string, unknown>;
    if (typeof o.file_id === "string") {
      if (!found.has(o.file_id)) {
        found.set(o.file_id, {
          file_id: o.file_id,
          name: typeof o.name === "string" && o.name ? o.name : o.file_id,
          ...(typeof o.media_type === "string" ? { media_type: o.media_type } : {}),
          ...(typeof o.size === "number" ? { size: o.size } : {}),
        });
      }
      return;
    }
    Object.values(o).forEach(walk);
  };
  walk(value);
  return [...found.values()];
}

export function sizeText(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

interface Api {
  get: <T>(path: string) => Promise<T>;
  upload: <T>(path: string, data: Blob, type: string) => Promise<T>;
}

/** Upload it, then wait for its scan: the file, clean or refused. */
export async function uploadAndScan(
  api: Api,
  file: File,
  { every = 1000, tries = 120, wait = (ms: number) => new Promise((r) => setTimeout(r, ms)) } = {},
): Promise<FileView> {
  let view = await api.upload<FileView>(
    `/v1/files?filename=${encodeURIComponent(file.name)}`,
    file,
    file.type || "application/octet-stream",
  );
  for (let i = 0; view.state === "scanning" && i < tries; i++) {
    await wait(every);
    view = await api.get<FileView>(`/v1/files/${encodeURIComponent(view.file_id)}`);
  }
  return view;
}
