import { useEffect, useRef, useState } from "react";

export class ApiError extends Error {}
type Listener = () => void;
const unauthorized = new Set<Listener>();
export const onUnauthorized = (fn: Listener) => { unauthorized.add(fn); return () => unauthorized.delete(fn); };

let currentProject = Number(localStorage.getItem("lc_project") || 0);
export const getProject = () => currentProject;
export const setProject = (id: number) => { currentProject = id; localStorage.setItem("lc_project", String(id)); };
const SCOPED = /^\/api\/(clips|targets|streamers|publications|accounts|stats\/insights|projects\/report|scoring-audit)(\?|$)/;

export async function api<T = any>(path: string, opts: { method?: string; body?: unknown } = {}): Promise<T> {
  const method = opts.method ?? (opts.body !== undefined ? "POST" : "GET");
  if (currentProject && method === "GET" && SCOPED.test(path)) path += (path.includes("?") ? "&" : "?") + `project=${currentProject}`;
  if (currentProject && method === "POST" && path === "/api/targets" && opts.body && !("project_id" in (opts.body as object))) opts = { ...opts, body: { ...(opts.body as object), project_id: currentProject } };
  if (currentProject && method === "PUT" && path.startsWith("/api/streamers/") && opts.body && !("project_id" in (opts.body as object))) opts = { ...opts, body: { ...(opts.body as object), project_id: currentProject } };
  const r = await fetch(path, {
    method,
    headers: { "Content-Type": "application/json" },
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
  });
  if (r.status === 401 && path !== "/api/login") unauthorized.forEach((f) => f());
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new ApiError(typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail ?? data));
  return data as T;
}

const swr = new Map<string, unknown>();
export function prefetch(path: string) { if (!swr.has(path)) api(path).then((d) => swr.set(path, d)).catch(() => {}); }

/** Stale-while-revalidate: cached data shows instantly on page open and is refreshed in the background. */
export function useApi<T>(path: string | null, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(() => (path && (swr.get(path) as T)) || null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(() => !(path && swr.has(path)));
  const seq = useRef(0);
  const reload = async () => {
    if (!path) return;
    const n = ++seq.current;
    if (!swr.has(path)) setLoading(true);
    try { const d = await api<T>(path); swr.set(path, d); if (n === seq.current) { setData(d); setError(null); } }
    catch (e) { if (n === seq.current) setError((e as Error).message); }
    finally { if (n === seq.current) setLoading(false); }
  };
  useEffect(() => {
    if (path && swr.has(path)) { setData(swr.get(path) as T); setLoading(false); } else if (path) { setData(null); }
    reload();
  }, [path, ...deps]);
  return { data, setData: (d: T | null) => { if (path && d) swr.set(path, d); setData(d); }, error, loading, reload };
}

export type Plan = { state: string; reason: string; at: number | null; today: number; queued: number };
export type TargetStatus = Plan & { project_id?: number | null; id: number; name: string; kind: Kind; enabled: number; mode: string; daily_limit: number; check_ok: number | null };
export type Kind = "telegram" | "vk" | "youtube" | "tiktok_bridge";
export type LiveChannel = {
  login: string; name: string; title: string; game: string; avatar: string | null; viewers: number; list: string;
  since: number; buffered_s: number; recording: boolean; warming: boolean; score: number; chat_z: number; audio_z: number;
  threshold: number; chat_per_min: number; history: [number, number][]; moments: [number, number][]; preview_at: number;
};
export type Status = {
  ts: number; channels: LiveChannel[]; trigger_score: number; queue: number; rendering: number[]; publish_paused: boolean;
  day: { clips: number; published: number; errors: number; duplicates: number; posts: number }; pending_review: number;
  targets: TargetStatus[]; projects?: { id: number; name: string }[];
  by_project?: Record<number, { clips: number; published: number; errors: number; duplicates: number; posts: number; pending_review: number }>; disk: { free_gb: number; total_gb: number; data_gb: number; hours_left: number | null };
  alerts: boolean; auto_discover: boolean; whitelist: string[];
};
export type Publication = {
  id: number; clip_id: number; target_id: number; status: string; url: string | null; error: string | null;
  created_at: number; done_at: number | null; views: number | null; remote: unknown;
};
export type Clip = {
  id: number; login: string; score: number; title: string | null; status: string; created_at: number; manual: number;
  error: string | null; duplicate_of: number | null; version: number; updated_at: number | null;
  meta: { overlay?: string; title?: string; description?: string } | null;
  timings: Record<string, number> | null; reasons: Record<string, any> | null;
  edit: { trim_start: number; trim_end: number; overlay?: string; subtitles?: boolean; layout?: string; facecam?: number[] | null; broadcast?: string } | null;
  src_duration: number | null; has_file: boolean; has_source: boolean; has_source_preview: boolean; has_preview?: boolean;
  publications: Publication[]; streamer: { name: string; avatar: string | null };
  subs?: { start: number; end: number; text: string }[]; transcript?: string; stream_title?: string;
  posts?: Record<number, { title: string; caption: string }>;
  trace?: { t: number; stage: string; title: string; verdict: string | null; detail: Record<string, any> | null }[];
  has_review?: boolean; human?: string | null; human_note?: string | null; project_id?: number | null;
};

export function scopeStatus(s: Status | null, project: number): Status | null {
  if (!s || !project) return s;
  const d = s.by_project?.[project];
  return { ...s, channels: s.channels.filter((c: any) => (c.project_ids ?? [c.project_id]).includes(project)), targets: s.targets.filter((t) => t.project_id === project),
    ...(d ? { day: { clips: d.clips, published: d.published, errors: d.errors, duplicates: d.duplicates, posts: d.posts }, pending_review: d.pending_review } : {}) };
}

export function useStatus() {
  const [status, setStatus] = useState<Status | null>(null);
  const [connected, setConnected] = useState(false);
  useEffect(() => {
    let es: EventSource | null = null, stop = false, timer: number | undefined;
    const open = () => {
      es = new EventSource("/api/events");
      es.onmessage = (e) => { setStatus(JSON.parse(e.data)); setConnected(true); };
      es.onerror = () => {
        setConnected(false); es?.close();
        if (!stop) timer = window.setTimeout(() => api("/api/status").then(() => open()).catch(() => (timer = window.setTimeout(open, 5000))), 2000);
      };
    };
    open();
    return () => { stop = true; es?.close(); clearTimeout(timer); };
  }, []);
  return { status, connected };
}

export const KIND_LABEL: Record<Kind, string> = { telegram: "Telegram", vk: "VK", youtube: "YouTube", tiktok_bridge: "TikTok (мост)" };

export function ago(ts: number | null | undefined) {
  if (!ts) return "—";
  const s = Math.round(Date.now() / 1000 - ts);
  if (s < 0) return "через " + dur(-s);
  if (s < 45) return "только что";
  return dur(s) + " назад";
}
export function dur(s: number) {
  s = Math.round(s);
  if (s < 60) return `${s} с`;
  if (s < 3600) return `${Math.round(s / 60)} мин`;
  if (s < 86400) return `${Math.floor(s / 3600)} ч ${Math.round((s % 3600) / 60)} мин`;
  return `${Math.round(s / 86400)} д`;
}
export const clock = (ts: number) => new Date(ts * 1000).toLocaleTimeString("ru", { hour: "2-digit", minute: "2-digit" });
export const num = (n: number | null | undefined) => (n == null ? "—" : n.toLocaleString("ru"));
