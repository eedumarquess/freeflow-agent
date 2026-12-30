// The project of a screen travels in the URL (?projeto=<id>), so it survives a reload.

export function projectName(id: string): string {
  return id.slice(id.lastIndexOf("/") + 1);
}

export function projectQuery(id: string | null): string {
  return id ? `?projeto=${encodeURIComponent(id)}` : "";
}

/** Trailing arguments of a lib/api call: none without a project, so it uses the server's repository. */
export function projectArgs(id: string | null): [project?: string] {
  return id ? [id] : [];
}
