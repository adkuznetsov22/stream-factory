import { StrictMode, Suspense, lazy, useEffect, useState, createContext, useContext } from "react";
import { createRoot } from "react-dom/client";
import { HashRouter, Navigate, NavLink, Route, Routes } from "react-router-dom";
import { Activity, BarChart3, LineChart, Brain as BrainIcon, Clapperboard, Gauge, HeartPulse, KeyRound, Layers, LogOut, UserCog, Pause, Play, Radio, Send, Settings2, Share2, Users } from "lucide-react";
import "./index.css";
import { api, getProject, prefetch, useApi, onUnauthorized, scopeStatus, setProject, useStatus, type Status } from "./api";
import { Button, Card, Dot, Input, Select, ToastProvider, cx, useAction } from "./ui";
const Overview = lazyPage(() => import("./pages/Overview"));
const Live = lazyPage(() => import("./pages/Live"));
const Clips = lazyPage(() => import("./pages/Clips"));
const Publications = lazyPage(() => import("./pages/Publications"));
const Analytics = lazyPage(() => import("./pages/Analytics"));
const Targets = lazyPage(() => import("./pages/Targets"));
const Streamers = lazyPage(() => import("./pages/Streamers"));
const SettingsPage = lazyPage(() => import("./pages/Settings"));
const Health = lazyPage(() => import("./pages/Health"));
const Brain = lazyPage(() => import("./pages/Brain"));
const Projects = lazyPage(() => import("./pages/Projects"));
const Team = lazyPage(() => import("./pages/Team"));
const Stats = lazyPage(() => import("./pages/Stats"));
const Accounts = lazyPage(() => import("./pages/Accounts"));

const StatusCtx = createContext<Status | null>(null);
export const useLive = () => useContext(StatusCtx);

/** After a deploy the open tab still points at old chunk files: reload once to pick up the new build instead of a dead page. */
function lazyPage<T extends React.ComponentType<any>>(load: () => Promise<{ default: T }>) {
  return lazy(() => load().catch((e) => {
    if (!sessionStorage.getItem("lc_reloaded")) { sessionStorage.setItem("lc_reloaded", "1"); location.reload(); return new Promise<never>(() => {}); }
    throw e;
  }));
}
window.addEventListener("vite:preloadError", () => { if (!sessionStorage.getItem("lc_reloaded")) { sessionStorage.setItem("lc_reloaded", "1"); location.reload(); } });
setTimeout(() => sessionStorage.removeItem("lc_reloaded"), 15000);

const PREFETCH: Record<string, string[]> = {
  "/clips": ["/api/clips?view=review&login=&sort=new&min_score=0&limit=80&q=&clean=0", "/api/targets"], "/stats": ["/api/stats?days=7"],
  "/targets": ["/api/targets"], "/streamers": ["/api/streamers"], "/publications": ["/api/publications?target_id=0&status_="], "/brain": ["/api/brain"],
};
type Me = { id: number; login: string; name: string; role: string };
const NAV: { to: string; label: string; icon: any; owner?: boolean; badge?: (s: Status) => number }[] = [
  { to: "/", label: "Обзор", icon: Gauge },
  { to: "/live", label: "Эфир", icon: Radio },
  { to: "/brain", label: "Мозг", icon: BrainIcon, owner: true },
  { to: "/clips", label: "Клипы", icon: Clapperboard, badge: (s: Status) => s.pending_review },
  { to: "/publications", label: "Публикации", icon: Send },
  { to: "/analytics", label: "Аналитика", icon: LineChart },
  { to: "/stats", label: "Статистика", icon: BarChart3 },
  { to: "/accounts", label: "Аккаунты", icon: Users, owner: true },
  { to: "/targets", label: "Площадки", icon: Share2, owner: true, badge: (s: Status) => s.targets.filter((t) => t.enabled && t.check_ok === 0).length || 0 },
  { to: "/streamers", label: "Стримеры", icon: Users },
  { to: "/projects", label: "Проекты", icon: Layers, owner: true },
  { to: "/team", label: "Команда", icon: UserCog, owner: true },
  { to: "/settings", label: "Настройки", icon: Settings2, owner: true },
  { to: "/health", label: "Здоровье", icon: HeartPulse, owner: true },
];

function Login({ onDone }: { onDone: () => void }) {
  const [user, setUser] = useState("admin"); const [pw, setPw] = useState(""); const { busy, run } = useAction();
  return <div className="grid h-full place-items-center p-4">
    <Card className="w-full max-w-sm p-6">
      <div className="mb-1 flex items-center gap-2 text-lg font-semibold"><Activity className="size-5 text-accent" />Live Clipper</div>
      <p className="mb-5 text-sm text-muted">Вход в панель управления</p>
      <form onSubmit={(e) => { e.preventDefault(); run("login", () => api("/api/login", { body: { login: user, password: pw } })).then((r) => r && onDone()); }} className="space-y-3">
        <Input placeholder="Логин" autoComplete="username" value={user} onChange={(e) => setUser(e.target.value)} />
        <Input type="password" autoFocus placeholder="Пароль" autoComplete="current-password" value={pw} onChange={(e) => setPw(e.target.value)} />
        <Button variant="primary" className="w-full" loading={busy === "login"}>Войти</Button>
      </form>
    </Card>
  </div>;
}

function Shell() {
  const { data: me } = useApi<Me>("/api/me");
  if (me) localStorage.setItem("lc_role", me.role);
  const isOwner = (me?.role ?? localStorage.getItem("lc_role")) === "owner";
  const { status: raw, connected } = useStatus();
  const { run, busy } = useAction();
  const project = getProject();
  const projects = raw?.projects ?? [];
  const current = projects.find((p) => p.id === project) ?? null;
  const status = scopeStatus(raw, current ? project : 0);
  const paused = status?.publish_paused;
  return <StatusCtx.Provider value={status}>
    <div className="flex h-full">
      <aside className="flex w-56 shrink-0 flex-col border-r border-line bg-panel">
        <div className="flex items-center gap-2 px-4 py-4 font-semibold"><Activity className="size-5 text-accent" />Live Clipper</div>
        {projects.length > 0 && <div className="px-3 pb-3"><div className="mb-1 text-[11px] font-medium uppercase tracking-wide text-muted">Проект</div>
          <Select value={current ? project : 0} onChange={(e) => { setProject(+e.target.value); location.reload(); }}>
            <option value={0}>Все проекты</option>{projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</Select></div>}
        <nav className="flex-1 space-y-0.5 px-2">
          {NAV.filter((n) => !n.owner || isOwner).map((n) => <NavLink key={n.to} to={n.to} end={n.to === "/"} onMouseEnter={() => PREFETCH[n.to]?.forEach((u) => prefetch(u))} className={({ isActive }) => cx("flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm", isActive ? "bg-panel2 text-fg" : "text-muted hover:bg-panel2/60 hover:text-fg")}>
            <n.icon className="size-4" /><span className="flex-1">{n.label}</span>
            {status && n.badge && n.badge(status) > 0 && <span className="rounded-full bg-accent px-1.5 text-[11px] font-semibold text-white">{n.badge(status)}</span>}
          </NavLink>)}
        </nav>
        <div className="space-y-2 border-t border-line p-3">
          <div className="flex items-center gap-2 text-xs text-muted"><Dot tone={connected ? "ok" : "err"} />{connected ? `онлайн · ${status?.channels.length ?? 0} стримов` : "нет связи с сервером"}</div>
          {isOwner && <Button size="sm" className="w-full" variant={paused ? "primary" : "default"} loading={busy === "pause"} icon={paused ? <Play className="size-3.5" /> : <Pause className="size-3.5" />}
            onClick={() => run("pause", () => api("/api/settings", { method: "PUT", body: { publish_paused: !paused } }), paused ? "Публикация возобновлена" : "Публикация на паузе")}>
            {paused ? "Возобновить публикацию" : "Пауза публикации"}</Button>}
          {me && <div className="flex items-center gap-1.5 truncate text-xs text-muted"><span className="truncate">{me.name}</span><span>· {me.role === "owner" ? "владелец" : "модератор"}</span></div>}
          <Button size="sm" variant="ghost" className="w-full" icon={<KeyRound className="size-3.5" />} onClick={() => { const old = prompt("Текущий пароль"); const nw = old && prompt("Новый пароль (от 8 символов)"); if (nw) api("/api/me/password", { body: { old, new: nw } }).then(() => location.reload()).catch((e) => alert(e.message)); }}>Сменить пароль</Button>
          <Button size="sm" variant="ghost" className="w-full" icon={<LogOut className="size-3.5" />} onClick={() => api("/api/logout", { body: {} }).then(() => location.reload())}>Выйти</Button>
        </div>
      </aside>
      <main className="min-w-0 flex-1 overflow-y-auto">
        {paused && <div className="border-b border-warn/30 bg-warn/10 px-6 py-2 text-sm text-warn">Публикация на паузе: клипы режутся, но никуда не уходят.</div>}
        <div className="mx-auto max-w-[1500px] p-6">
          <Suspense fallback={<div className="py-20 text-center text-sm text-muted">Загружаю…</div>}><Routes>
            <Route path="/" element={<Overview />} />
            <Route path="/live" element={<Live />} />
            <Route path="/clips" element={<Clips />} />
            <Route path="/clips/:id" element={<Clips />} />
            <Route path="/publications" element={<Publications />} />
            <Route path="/targets" element={isOwner ? <Targets /> : <Navigate to="/" replace />} />
            <Route path="/streamers" element={<Streamers />} />
            <Route path="/projects" element={isOwner ? <Projects /> : <Navigate to="/" replace />} />
            <Route path="/team" element={isOwner ? <Team /> : <Navigate to="/" replace />} />
            <Route path="/analytics" element={<Analytics />} />
            <Route path="/stats" element={<Stats />} />
            <Route path="/accounts" element={isOwner ? <Accounts /> : <Navigate to="/" replace />} />
            <Route path="/settings" element={isOwner ? <SettingsPage /> : <Navigate to="/" replace />} />
            <Route path="/health" element={isOwner ? <Health /> : <Navigate to="/" replace />} />
            <Route path="/brain" element={isOwner ? <Brain /> : <Navigate to="/" replace />} />
          </Routes></Suspense>
        </div>
      </main>
    </div>
  </StatusCtx.Provider>;
}

function App() {
  const [auth, setAuth] = useState<boolean | null>(null);
  useEffect(() => { onUnauthorized(() => setAuth(false)); api("/api/status").then(() => setAuth(true)).catch(() => setAuth(false)); }, []);
  if (auth === null) return null;
  return auth ? <HashRouter><Shell /></HashRouter> : <Login onDone={() => setAuth(true)} />;
}

createRoot(document.getElementById("root")!).render(<StrictMode><ToastProvider><App /></ToastProvider></StrictMode>);
