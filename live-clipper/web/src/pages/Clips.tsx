import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { Check, Clapperboard, Copy, Download, RefreshCw, RotateCcw, Scissors, Search, Send, Sparkles, Trash2, X } from "lucide-react";
import { KIND_LABEL, ago, api, getProject, setProject, useApi, type Clip, type Kind } from "../api";
import { useLive } from "../main";
import { Badge, Button, Card, CardHeader, Empty, Field, Input, Modal, Segmented, Select, Textarea, Toggle, cx, useAction, useToast, type Tone } from "../ui";

const STATUS: Record<string, [string, Tone]> = { detected: ["в очереди", "muted"], rendering: ["собирается", "warn"], ready: ["готов", "info"],
  published: ["опубликован", "ok"], rejected: ["отклонён", "muted"], expired: ["отсеян", "muted"], error: ["ошибка", "err"] };
const VIEWS = [["review", "Ждут решения"], ["", "Все"], ["published", "Опубликованы"], ["processing", "Собираются"], ["duplicates", "Дубли"], ["rejected", "Отклонены"], ["expired", "Отсеяны"], ["errors", "Ошибки"]] as const;
const PUB: Record<string, [string, Tone]> = { queued: ["в очереди", "warn"], publishing: ["загружается", "info"], done: ["опубликован", "ok"], error: ["ошибка", "err"], deleted: ["удалён", "muted"] };
const fmt = (t: number) => { const a = Math.abs(t); return `${t < 0 ? "-" : ""}${Math.floor(a / 60)}:${(a % 60).toFixed(1).padStart(4, "0")}`; };


function GameFilter() {
  const projects = useApi<{ id: number; name: string }[]>("/api/projects").data ?? [];
  if (projects.length < 2) return null;
  const cur = getProject();
  return <div className="flex flex-wrap items-center gap-1"><span className="mr-1 text-xs text-muted">Игра:</span>
    {[{ id: 0, name: "Все" }, ...projects].map((p) => <button key={p.id} onClick={() => { setProject(p.id); location.reload(); }}
      className={cx("rounded-lg px-3 py-1.5 text-sm", cur === p.id ? "bg-accent text-white" : "bg-panel2 text-muted hover:text-fg")}>{p.name}</button>)}</div>;
}

function Thumb({ c }: { c: Clip }) {
  return c.has_file ? <img loading="lazy" decoding="async" src={`/media/${c.id}/thumb.jpg?v=${c.version}`} className="h-20 w-[45px] shrink-0 rounded object-cover bg-black" onError={(e) => (e.currentTarget.style.visibility = "hidden")} />
    : <div className="grid h-20 w-[45px] shrink-0 place-items-center rounded bg-panel2"><Clapperboard className="size-4 text-muted" /></div>;
}

function Row({ c, active, onClick, checked, onToggle }: { c: Clip; active: boolean; onClick: () => void; checked: boolean; onToggle: () => void }) {
  const st = STATUS[c.status] ?? [c.status, "muted"];
  return <div role="button" tabIndex={0} onClick={onClick} className={cx("flex w-full cursor-pointer gap-3 border-b border-line px-3 py-2.5 text-left hover:bg-panel2", active && "bg-panel2 ring-1 ring-inset ring-accent/40")}>
    <input type="checkbox" checked={checked} title="Выбрать" className="mt-1 size-4 shrink-0 accent-[#ff3d8b]" onClick={(e) => e.stopPropagation()} onChange={onToggle} />
    <Thumb c={c} />
    <div className="min-w-0 flex-1">
      <div className="flex items-center gap-1.5"><span className="font-medium">{c.streamer.name}</span><Badge tone={st[1]}>{st[0]}</Badge>
        {c.manual ? <Badge>вручную</Badge> : null}{c.duplicate_of ? <Badge tone="warn">дубль #{c.duplicate_of}</Badge> : null}</div>
      <div className="mt-1 line-clamp-2 text-xs text-muted">{c.meta?.title ?? c.title ?? "…"}</div>
      <div className="mt-1 flex gap-2 text-[11px] text-muted"><span className="font-semibold text-fg">★ {c.score.toFixed(1)}</span><span>#{c.id}</span><span>{ago(c.created_at)}</span>
        {c.publications.filter((p) => p.status === "done").length > 0 && <span className="text-ok">{c.publications.filter((p) => p.status === "done").length} пост.</span>}</div>
    </div>
  </div>;
}

function Trim({ c, value, onChange }: { c: Clip; value: [number, number]; onChange: (v: [number, number]) => void }) {
  const vid = useRef<HTMLVideoElement>(null);
  const dur = c.src_duration ?? 0;
  const hype: [number, number][] = c.reasons?.hype ?? [];
  const max = Math.max(1, ...hype.map((h) => h[1]));
  const pct = (t: number) => `${(t / dur) * 100}%`;
  const bar = useRef<HTMLDivElement>(null);
  const drag = (which: 0 | 1) => (e: React.PointerEvent) => {
    const el = bar.current!; (e.target as Element).setPointerCapture(e.pointerId);
    const move = (ev: PointerEvent) => {
      const r = el.getBoundingClientRect(); const t = Math.max(0, Math.min(dur, ((ev.clientX - r.left) / r.width) * dur));
      const v: [number, number] = which === 0 ? [Math.min(t, value[1] - 3), value[1]] : [value[0], Math.max(t, value[0] + 3)];
      onChange([+v[0].toFixed(1), +v[1].toFixed(1)]); if (vid.current) vid.current.currentTime = which === 0 ? v[0] : Math.max(v[1] - 2, 0);
    };
    const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); };
    window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
  };
  return <div>
    {c.has_source_preview ? <video ref={vid} src={`/media/${c.id}/source.mp4`} controls className="aspect-video w-full rounded-lg bg-black" />
      : <div className="grid aspect-video place-items-center rounded-lg bg-black text-xs text-muted">превью исходника готовится…</div>}
    <div ref={bar} className="relative mt-3 h-14 select-none rounded-lg bg-bg">
      <svg className="absolute inset-0 h-full w-full" preserveAspectRatio="none" viewBox={`0 0 ${dur || 1} 1`}>
        {hype.map(([t, v]) => <rect key={t} x={t} y={1 - Math.max(v, 0) / max} width={1} height={Math.max(v, 0) / max} fill="#ff3d8b" opacity=".35" />)}</svg>
      <div className="absolute inset-y-0 rounded-md border-2 border-accent bg-accent/10" style={{ left: pct(value[0]), width: `calc(${pct(value[1])} - ${pct(value[0])})` }} />
      {[0, 1].map((i) => <div key={i} onPointerDown={drag(i as 0 | 1)} className="absolute inset-y-0 w-3 -translate-x-1/2 cursor-ew-resize rounded bg-accent" style={{ left: pct(value[i]) }} />)}
    </div>
    <div className="mt-1 flex justify-between text-[11px] text-muted"><span>0:00</span><span className="text-fg">{fmt(value[0])} – {fmt(value[1])} · {(value[1] - value[0]).toFixed(1)} с</span><span>{fmt(dur)}</span></div>
  </div>;
}


const STAGE: Record<string, string> = { detect: "Детектор", queue: "Очередь", gate: "Фильтр детектора", cut: "Нарезка", black: "Чёрный экран", speech: "Речь", judge: "Судья", decision: "Решение",
  render: "Сборка", check: "Проверка", critic: "Критик", outcome: "Итог", moderation: "Модерация", publish: "Публикация", human: "Ваша оценка" };
const KEY: Record<string, string> = { source: "источник", score: "сигнал", project: "проект", signals: "сигналы", chat: "чат (z)", audio: "звук (z)", threshold: "порог всплеска", chat_msgs: "сообщений чата",
  emotes: "эмоуты", chat_messages: "сообщений в выборке", viewers: "зрителей", floor: "порог детектора", note: "пояснение", waited_s: "ждал, с", limit_s: "лимит, с", segments: "сегментов", seconds: "секунд",
  window: "окно, с", black_seconds: "чёрного, с", words: "слов", need_words: "нужно слов", model: "модель", excerpt: "речь", correction_cost: "правка субтитров, $", cost: "стоимость, $", rule: "правило",
  virality: "виральность", need_virality: "порог виральности", hook: "хук", need_hook: "порог хука", layout: "раскладка", cold_open: "заставка с пиком", muted_words: "заглушено слов",
  subtitle_lines: "строк субтитров", blurred_banners: "закрыто реклам", ready_after_s: "готов через, с", reason: "причина", attempt: "попытка", scheduled: "по времени", target: "площадка", url: "ссылка",
  error: "ошибка", job: "задача DeadSouls", ttl_min: "срок решения, мин", would_pass: "прошёл бы", score_: "оценка", issues: "замечания", overlay_fix: "плашка лучше", was: "было", now: "стало", need_clean_s: "нужно чистых, с" };
const VERDICT: Record<string, [string, Tone]> = { pass: ["прошёл", "ok"], ok: ["успех", "ok"], reject: ["отсев", "err"], error: ["ошибка", "err"], shadow: ["контроль", "warn"], adjust: ["поправлено", "warn"], skip: ["пропущено", "muted"], queue: ["в очереди", "info"], good: ["хороший", "ok"], bad: ["слабый", "err"] };
const fmtVal = (v: any): string => v == null ? "" : Array.isArray(v) ? v.map(fmtVal).join(", ") : typeof v === "object" ? Object.entries(v).map(([k, x]) => `${KEY[k] ?? k}: ${fmtVal(x)}`).join(" · ") : typeof v === "boolean" ? (v ? "да" : "нет") : String(v);

function Timeline({ c }: { c: Clip }) {
  const items = c.trace ?? []; const t0 = items[0]?.t ?? 0;
  if (!items.length) return <div className="mt-4 text-sm text-muted">Для этого клипа хронологии нет: она ведётся только у клипов, нарезанных после обновления.</div>;
  return <ol className="mt-4 space-y-3">{items.map((e, i) => { const d = e.detail ?? {}; const v = e.verdict ? VERDICT[e.verdict] : null;
    const skip = new Set(e.stage === "judge" ? ["virality", "hook", "payoff", "standalone", "pros", "cons", "why", "safety", "model", "cost", "title", "overlay", "themes", "trim", "hook_at"] : e.stage === "speech" ? ["excerpt"] : []);
    return <li key={i} className="flex gap-3">
      <div className="flex w-16 shrink-0 flex-col items-end text-[11px] text-muted"><span className="tabular-nums">+{Math.round(e.t - t0)} с</span><span className="font-medium uppercase tracking-wide">{STAGE[e.stage] ?? e.stage}</span></div>
      <div className={cx("min-w-0 flex-1 border-l-2 pl-3", v?.[1] === "err" ? "border-err" : v?.[1] === "ok" ? "border-ok" : v?.[1] === "warn" ? "border-warn" : "border-line")}>
        <div className="flex items-center gap-2 font-medium">{e.title}{v && <Badge tone={v[1]}>{v[0]}</Badge>}</div>
        {e.stage === "judge" && <div className="mt-2 space-y-2">
          <div className="flex flex-wrap gap-2">{[["виральность", d.virality, 100], ["хук", d.hook, 10], ["развязка", d.payoff, 10], ["понятно без контекста", d.standalone, 10]].map(([l, x, m]: any) => x != null &&
            <div key={l} className="rounded-lg bg-bg px-2.5 py-1.5"><div className="text-[11px] text-muted">{l}</div><div className="font-semibold tabular-nums">{x}<span className="text-xs font-normal text-muted"> / {m}</span></div></div>)}</div>
          {d.why && <div className="rounded-lg bg-bg px-3 py-2 text-xs italic">«{d.why}»</div>}
          {(d.pros ?? []).length > 0 && <ul className="space-y-0.5 text-xs text-ok">{d.pros.map((x: string, k: number) => <li key={k}>＋ {x}</li>)}</ul>}
          {(d.cons ?? []).length > 0 && <ul className="space-y-0.5 text-xs text-err">{d.cons.map((x: string, k: number) => <li key={k}>− {x}</li>)}</ul>}
          {d.safety && Object.keys(d.safety).length > 0 && <div className="text-xs text-warn">Безопасность: {fmtVal(d.safety)}</div>}
          <div className="text-[11px] text-muted">{d.model} · ${d.cost ?? "?"}{d.hook_at != null ? ` · пик на ${d.hook_at} с` : ""}{d.trim ? ` · обрезка ${d.trim.start}–${d.trim.end} с` : ""}</div></div>}
        {e.stage === "speech" && d.excerpt && <div className="mt-1 rounded-lg bg-bg px-3 py-2 text-xs">«{d.excerpt}»</div>}
        {Object.entries(d).filter(([k, x]) => !skip.has(k) && x != null && x !== "" && !(Array.isArray(x) && !x.length)).length > 0 &&
          <div className="mt-1 flex flex-wrap gap-x-4 gap-y-0.5 text-xs text-muted">{Object.entries(d).filter(([k, x]) => !skip.has(k) && x != null && x !== "" && !(Array.isArray(x) && !x.length))
            .map(([k, x]) => <span key={k}>{KEY[k] ?? k}: <b className="font-medium text-fg">{fmtVal(x)}</b></span>)}</div>}
      </div></li>; })}</ol>;
}


function Feedback({ c, onSaved }: { c: Clip; onSaved: () => void }) {
  const { busy, run } = useAction(); const [note, setNote] = useState(c.human_note ?? ""); const [open, setOpen] = useState(!!c.human_note);
  const rejected = c.status === "expired" || c.status === "rejected";
  const set = (value: string | null) => run("label", () => api(`/api/clips/${c.id}/label`, { body: { value } })).then(() => onSaved());
  return <div className="mt-2 border-t border-line pt-2">
    <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
      <span title="Оценки и комментарии настраивают отбор: Статистика → «Аудит оценки»">{rejected ? "Система отсеяла. Зря?" : "Оценка клипа:"}</span>
      <Button size="sm" variant={c.human === "good" ? "primary" : "ghost"} loading={busy === "label"} onClick={() => set(c.human === "good" ? null : "good")}>{rejected ? "Зря отсеяли" : "Хороший"}</Button>
      <Button size="sm" variant={c.human === "bad" ? "primary" : "ghost"} loading={busy === "label"} onClick={() => set(c.human === "bad" ? null : "bad")}>{rejected ? "Отсеяли верно" : "Слабый"}</Button>
      <button className="hover:text-fg" onClick={() => setOpen(!open)}>{c.human_note ? "Комментарий ✓" : "Комментарий…"}</button>
    </div>
    {open && <div className="mt-2 flex items-start gap-2"><Textarea rows={2} value={note} placeholder="Что не так или что хорошо: начало скучное, нет игрового момента, плашка путает…" onChange={(e) => setNote(e.target.value)} />
      <Button size="sm" variant="primary" disabled={note.trim() === (c.human_note ?? "")} loading={busy === "note"}
        onClick={() => run("note", () => api(`/api/clips/${c.id}/label`, { body: { note } }), "Комментарий сохранён").then(() => onSaved())}>Сохранить</Button></div>}
  </div>;
}

function Detail({ id, targets, onChanged, onNext, focus }: { id: number; targets: any[]; onChanged: () => void; onNext: () => void; focus?: boolean }) {
  const { data: c, setData, reload } = useApi<Clip>(`/api/clips/${id}`);
  const { busy, run } = useAction(); const [hd, setHd] = useState(false); const [scheduleAt, setScheduleAt] = useState("");
  const [tab, setTab] = useState<"post" | "edit" | "why" | "trace">("post");
  const [nextAcc, setNextAcc] = useState<string | null>(null); const [showSchedule, setShowSchedule] = useState(false);
  useEffect(() => { if (c?.project_id == null) return; api<{ next: { name: string } | null }>(`/api/carousel/next?project=${c.project_id}&login=${c.login}`).then((r) => setNextAcc(r.next?.name.replace(/^TikTok\s+/, "") ?? null)).catch(() => setNextAcc(null)); }, [c?.project_id, c?.login, c?.publications?.length]);
  const [meta, setMeta] = useState({ title: "", description: "" });
  const [edit, setEdit] = useState<any>(null);
  const [subs, setSubs] = useState<{ start: number; end: number; text: string }[]>([]);
  const [sel, setSel] = useState<number[]>([]); const [carousel, setCarousel] = useState(true);
  useEffect(() => { if (!c) return; setMeta({ title: c.meta?.title ?? "", description: c.meta?.description ?? "" });
    setEdit({ ...c.edit, overlay: c.edit?.overlay ?? c.meta?.overlay ?? "" }); setSubs(c.subs ?? []); }, [c?.id, c?.version, c?.updated_at]);
  useEffect(() => { if (c && (["rendering", "detected"].includes(c.status) || c.publications.some((p) => ["queued", "publishing"].includes(p.status)))) {
    const t = setTimeout(() => reload().then(onChanged), 3000); return () => clearTimeout(t); } }, [c]);
  useEffect(() => setSel(targets.filter((t) => t.enabled).map((t) => t.id)), [id, targets.length]);
  useEffect(() => {
    const key = (e: KeyboardEvent) => { if ((e.target as HTMLElement).closest("input,textarea,select")) return;
      if (e.key === "p" && c) publish(); if (e.key === "r" && c) reject(); };
    window.addEventListener("keydown", key); return () => window.removeEventListener("keydown", key);
  });
  if (!c) return <Card className="h-full" />;
  const saveMeta = () => run("meta", () => api<Clip>(`/api/clips/${c.id}`, { method: "PATCH", body: meta }), "Текст сохранён").then((r) => r && setData(r));
  const publish = () => (sel.length || carousel) && run("pub", async () => {
    await api(`/api/clips/${c.id}`, { method: "PATCH", body: meta });
    const manual = carousel ? sel.filter((id) => targets.find((t) => t.id === id)?.kind !== "tiktok_bridge") : sel;
    const r = await api<Clip>(`/api/clips/${c.id}/publish`, { body: { target_ids: manual, carousel: carousel ? 1 : 0 } });
    if (scheduleAt) {
      const at = new Date(scheduleAt).getTime() / 1000;
      for (const p of r.publications.filter((p) => p.status === "queued"))
        await api(`/api/publications/${p.id}/schedule`, { body: { scheduled_at: at } });
    }
    return r;
  }, scheduleAt ? "Поставлено в очередь на выбранное время" : "Поставлено в очередь публикации").then((r) => { if (r) { setData(r); onNext(); onChanged(); } });
  const reject = () => run("rej", () => api(`/api/clips/${c.id}/reject`, { body: {} }), "Отклонён").then(() => { onNext(); onChanged(); });
  const render = () => run("render", () => api<Clip>(`/api/clips/${c.id}/render`, { body: { ...edit, subs } }), "Пересобираю клип").then((r) => { if (r) { setData(r); onChanged(); } });
  const pubFor = (tid: number) => c.publications.find((p) => p.target_id === tid);
  const rendering = ["rendering", "detected"].includes(c.status);
  const r = c.reasons ?? {};
  return <Card className="overflow-hidden">
    <div className="flex items-center gap-2 border-b border-line px-4 py-3">
      {c.streamer.avatar && <img src={c.streamer.avatar} className="size-7 rounded-full" />}
      <div className="flex-1"><div className="font-semibold">{c.streamer.name} · клип #{c.id}</div>
        <div className="text-xs text-muted">★ {c.score.toFixed(1)} · {ago(c.created_at)}{c.timings?.rendered != null ? ` · готов через ${Math.round(c.timings.rendered)} с после момента` : ""}{c.stream_title ? ` · «${c.stream_title.slice(0, 60)}»` : ""}</div></div>
      {c.edit?.broadcast === "official" && <Badge tone="warn" title="В кадре официальная трансляция турнира (графика организатора, студия, официальные комментаторы). Правила PGL запрещают её перетрансляцию: возможны жалобы и блокировки. Лучше публиковать клипы, где главное реакция стримера.">официальный эфир · риск жалоб</Badge>}
      {c.edit?.broadcast === "creator" && <Badge tone="ok" title="В кадре главное стример или комментатор: безопаснее по правам">реакция стримера</Badge>}
      <Badge tone={(STATUS[c.status] ?? ["", "muted"])[1]}>{(STATUS[c.status] ?? [c.status])[0]}</Badge>
      {c.has_file && <a href={`/media/${c.id}/clip.mp4`} download={`clip_${c.id}.mp4`}><Button size="sm" variant="ghost" icon={<Download className="size-3.5" />} /></a>}
    </div>
    {c.duplicate_of && <div className="border-b border-warn/30 bg-warn/10 px-4 py-2 text-sm text-warn">Этот же момент снят с другого стрима (клип #{c.duplicate_of}), авто-публикация его пропустит.
      <button className="ml-2 underline" onClick={() => run("restore", () => api<Clip>(`/api/clips/${c.id}/restore`, { body: {} })).then((x) => x && setData(x))}>это не дубль</button></div>}
    {c.status === "error" && <div className="border-b border-err/30 bg-err/10 px-4 py-2 text-sm text-err">{c.error}</div>}
    <div className={cx("grid gap-5 p-4", focus ? "lg:grid-cols-[420px_1fr]" : "lg:grid-cols-[300px_1fr]")}>
      <div>
        {!c.has_file && c.has_review && !rendering ? <><video key={`rv${c.id}`} src={`/media/${c.id}/review.mp4`} controls playsInline preload="metadata" className="aspect-video w-full rounded-lg bg-black" />
          <div className="mt-1 text-[11px] text-muted">Лёгкая копия отсеянного момента (360p, без монтажа, как в записи). {c.error}</div></>
          : c.has_file && !rendering ? <><video key={c.version + (hd ? "hd" : "lo")} poster={`/media/${c.id}/thumb.jpg?v=${c.version}`} src={`/media/${c.id}/${hd || !c.has_preview ? "clip" : "preview"}.mp4?v=${c.version}`} controls preload={hd ? "metadata" : "auto"} playsInline className="aspect-[9/16] w-full rounded-lg bg-black" />
          {c.has_preview && <button className="mt-1 text-[11px] text-muted underline" onClick={() => setHd(!hd)}>{hd ? "лёгкое превью (быстрее)" : "полное качество (тяжелее)"}</button>}</>
          : <div className="grid aspect-[9/16] w-full place-items-center rounded-lg bg-black text-sm text-muted">{rendering ? <span className="flex items-center gap-2"><RefreshCw className="size-4 animate-spin" />собирается…</span>
            : c.status === "expired" && c.error ? <span className="px-6 text-center"><b className="mb-1 block text-fg">Отсеян автоматически</b>{c.error}<span className="mt-2 block text-xs">Видео для него не собиралось. Пороги отсева меняются в «Настройках → Очередь и рассылка».</span></span>
            : c.status === "error" && c.error ? <span className="px-6 text-center"><b className="mb-1 block text-err">Не удалось собрать</b>{c.error}</span>
            : "файл удалён по сроку хранения"}</div>}
      </div>
      <div className="min-w-0">
        <Segmented value={tab} onChange={setTab} options={[{ value: "post", label: "Публикация" }, { value: "edit", label: "Монтаж" }, { value: "why", label: "Почему нарезан" }, { value: "trace", label: "Хронология решений" }]} />
        {tab === "trace" && <Timeline c={c} />}
        {tab === "post" && <div className="mt-4 space-y-4">
          <Field label="Заголовок" hint={`${meta.title.length}/100 · для YouTube и VK — название ролика, в Telegram — первая строка`}><Input value={meta.title} maxLength={100} onChange={(e) => setMeta({ ...meta, title: e.target.value })} /></Field>
          <Field label="Описание" hint="Ссылка на стримера и хэштеги добавляются по шаблону площадки."><Textarea rows={3} value={meta.description} onChange={(e) => setMeta({ ...meta, description: e.target.value })} /></Field>
          <div className="flex gap-2"><Button size="sm" onClick={saveMeta} loading={busy === "meta"}>Сохранить текст</Button>
            <Button size="sm" variant="ghost" icon={<Sparkles className="size-3.5" />} loading={busy === "retitle"} onClick={() => run("retitle", () => api<Clip>(`/api/clips/${c.id}/retitle`, { body: {} })).then((x) => x && (setData(x), setMeta({ title: x.meta?.title ?? "", description: x.meta?.description ?? "" })))}>Сгенерировать заново</Button></div>
          <div>
            <div className="mb-2 flex flex-wrap items-center gap-2"><span className="text-xs font-medium text-muted">Куда публикуем</span>
              <Segmented value={carousel ? "c" : "m"} onChange={(v) => setCarousel(v === "c")} options={[{ value: "c", label: "Карусель (по кругу)" }, { value: "m", label: "Выбрать вручную" }]} /></div>
            {carousel && <div className="mb-2 rounded-lg bg-bg px-3 py-2 text-sm">{nextAcc ? <>Следующий по кругу: <b>@{nextAcc}</b></> : <span className="text-warn">Нет свободных аккаунтов: все на паузе или исчерпали лимит</span>}</div>}
            {targets.length === 0 ? <div className="text-sm text-muted">Площадок нет — добавьте во вкладке «Площадки».</div> :
              <div className="space-y-2">{targets.filter((t) => !carousel || t.kind !== "tiktok_bridge" || pubFor(t.id)).map((t) => { const p = pubFor(t.id); const post = c.posts?.[t.id];
                return <div key={t.id} className="rounded-lg border border-line bg-bg p-3">
                  <div className="flex items-center gap-2">
                    <input type="checkbox" disabled={!t.enabled || p?.status === "done"} checked={sel.includes(t.id) && p?.status !== "done"} onChange={(e) => setSel(e.target.checked ? [...sel, t.id] : sel.filter((x) => x !== t.id))} />
                    <span className="font-medium">{t.name}</span><Badge>{KIND_LABEL[t.kind as Kind]}</Badge>{!t.enabled && <Badge tone="muted">выключена</Badge>}
                    <span className="flex-1" />{p && <Badge tone={PUB[p.status]?.[1]} title={p.error ?? ""}>{PUB[p.status]?.[0]}</Badge>}
                    {p?.url && <a href={p.url} target="_blank" className="text-xs text-accent">открыть ↗</a>}
                  </div>
                  {p?.error && <div className="mt-1 text-xs text-err">{p.error}</div>}
                  {post && <details className="mt-2 text-xs text-muted"><summary className="cursor-pointer">как будет выглядеть подпись</summary>
                    <pre className="mt-2 whitespace-pre-wrap font-sans text-fg">{post.caption}</pre></details>}
                </div>; })}</div>}
          </div>
        </div>}
        {tab === "post" && <div className="sticky bottom-0 z-10 -mx-1 mt-4 border-t border-line bg-panel/95 px-1 py-3 backdrop-blur">
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="primary" icon={<Send className="size-4" />} disabled={!c.has_file || rendering || (carousel ? !nextAcc && !sel.length : !sel.length)} loading={busy === "pub"} onClick={publish}>
              {carousel ? (nextAcc ? `Опубликовать на @${nextAcc}` : "Опубликовать") : `Опубликовать (${sel.length})`} <kbd className="ml-1 text-[10px] opacity-70">P</kbd></Button>
            {c.status !== "rejected" ? <Button variant="danger" icon={<X className="size-4" />} loading={busy === "rej"} onClick={reject}>Отклонить <kbd className="ml-1 text-[10px] opacity-70">R</kbd></Button>
              : <Button icon={<RotateCcw className="size-4" />} onClick={() => run("restore", () => api<Clip>(`/api/clips/${c.id}/restore`, { body: {} })).then((x) => x && setData(x))}>Вернуть</Button>}
            <Button variant="ghost" onClick={onNext}>Дальше <kbd className="ml-1 text-[10px] opacity-70">J</kbd></Button>
            <span className="flex-1" />
            <button className="text-xs text-muted hover:text-fg" onClick={() => setShowSchedule(!showSchedule)}>{scheduleAt ? "Отложено" : "Отложить…"}</button>
            <a className="text-xs text-muted hover:text-fg" href={`/api/clips/${c.id}/package`} download title="Видео и готовый текст одним файлом для ручной публикации">Скачать пакет</a>
          </div>
          <Feedback key={c.id} c={c} onSaved={reload} />
          {showSchedule && <div className="mt-2 flex items-center gap-2 text-xs text-muted">Опубликовать в:
            <input type="datetime-local" value={scheduleAt} onChange={(e) => setScheduleAt(e.target.value)} className="h-9 rounded-lg border border-line bg-bg px-2 text-xs" />
            {scheduleAt && <button className="hover:text-fg" onClick={() => setScheduleAt("")}>сбросить</button>} <span>пусто = как можно скорее</span></div>}
        </div>}
        {tab === "edit" && edit && <div className="mt-4 space-y-4">
          {!c.has_source ? <div className="rounded-lg bg-bg p-4 text-sm text-muted">Исходник уже удалён по сроку хранения (настройка «Хранить исходники»). Можно менять только текст.</div> : <>
            <Trim c={c} value={[edit.trim_start, edit.trim_end]} onChange={([a, b]) => setEdit({ ...edit, trim_start: a, trim_end: b })} />
            <div className="grid gap-4 md:grid-cols-2">
              <Field label="Текст на видео (плашка)"><Input value={edit.overlay} maxLength={60} onChange={(e) => setEdit({ ...edit, overlay: e.target.value })} /></Field>
              <Field label="Плашка контекста" hint="Сверху: команды, счёт, стадия. Для киберспорта судья заполняет сам, только если это видно на кадре"><Input value={edit.context ?? ""} maxLength={40} placeholder="NAVI vs FaZe · 12:10" onChange={(e) => setEdit({ ...edit, context: e.target.value })} /></Field>
              <Field label="Раскладка"><Select value={edit.layout ?? ""} onChange={(e) => setEdit({ ...edit, layout: e.target.value || undefined })}>
                <option value="">как у стримера / по умолчанию</option><option value="blur">геймплей по центру, размытый фон</option><option value="wide">игра целиком, счёт и HUD видны</option><option value="facecam">вебка сверху, игра снизу</option><option value="full">игра на весь экран</option></Select></Field>
            </div>
            <Toggle checked={edit.subtitles !== false} onChange={(v) => setEdit({ ...edit, subtitles: v })} label="Субтитры" />
            {edit.subtitles !== false && <div>
              <div className="mb-1 text-xs font-medium text-muted">Субтитры (можно исправить текст строки)</div>
              <div className="max-h-64 space-y-1 overflow-y-auto rounded-lg bg-bg p-2">{subs.filter((s) => s.end > edit.trim_start && s.start < edit.trim_end).map((s) => { const i = subs.indexOf(s);
                return <div key={i} className="flex items-center gap-2"><span className="w-12 text-[11px] text-muted tabular-nums">{fmt(s.start - edit.trim_start)}</span>
                  <Input className="h-7 text-xs" value={s.text} onChange={(e) => setSubs(subs.map((x, j) => (j === i ? { ...x, text: e.target.value } : x)))} /></div>; })}
                {subs.length === 0 && <div className="p-2 text-xs text-muted">Речь не распознана.</div>}</div>
            </div>}
            <Button variant="primary" icon={<Scissors className="size-4" />} loading={busy === "render"} disabled={rendering} onClick={render}>Пересобрать клип</Button>
          </>}
        </div>}
        {tab === "why" && <div className="mt-4 space-y-4 text-sm">
          {r.manual ? <div className="text-muted">Клип нарезан вручную кнопкой «Клип сейчас».</div> : <div className="grid grid-cols-3 gap-3">
            <Card className="p-3"><div className="text-xs text-muted">Всплеск чата</div><div className="text-xl font-semibold">{r.chat ?? "—"}</div><div className="text-[11px] text-muted">{r.chat_msgs ?? 0} сообщений за пик</div></Card>
            <Card className="p-3"><div className="text-xs text-muted">Всплеск звука</div><div className="text-xl font-semibold">{r.audio ?? "—"}</div><div className="text-[11px] text-muted">крик, смех, взрыв</div></Card>
            <Card className="p-3"><div className="text-xs text-muted">Порог</div><div className="text-xl font-semibold">{r.threshold ?? "—"}</div><div className="text-[11px] text-muted">итог ★ {c.score.toFixed(1)}</div></Card></div>}
          {r.critic && <Card className="p-3"><div className="flex items-center gap-2 text-sm font-semibold">Критик готового ролика
            <Badge tone={r.critic.score >= 4 ? "ok" : r.critic.score >= 3 ? "warn" : "err"}>{r.critic.score} из 5</Badge></div>
            {(r.critic.issues ?? []).length > 0 ? <ul className="mt-2 list-disc space-y-0.5 pl-5 text-xs text-muted">{r.critic.issues.map((x: string, i: number) => <li key={i}>{x}</li>)}</ul> : <div className="mt-1 text-xs text-muted">Замечаний нет.</div>}
            {r.critic.overlay_fix && !r.critic.overlay_ok && <div className="mt-2 text-xs">Предложенная плашка: <b>{r.critic.overlay_fix}</b> (поменять можно на вкладке «Монтаж»)</div>}</Card>}
          {(r.emotes ?? []).length > 0 && <div className="flex flex-wrap gap-1.5">{r.emotes.map(([e, n]: [string, number]) => <Badge key={e} tone="accent">{e} ×{n}</Badge>)}</div>}
          {(r.chat_sample ?? []).length > 0 && <div><div className="mb-1 text-xs text-muted">Чат в момент пика</div>
            <div className="max-h-64 space-y-0.5 overflow-y-auto rounded-lg bg-bg p-3 text-xs">{r.chat_sample.map((m: string, i: number) => <div key={i}>{m}</div>)}</div></div>}
          {c.transcript && <div><div className="mb-1 text-xs text-muted">Речь стримера</div><div className="rounded-lg bg-bg p-3 text-xs">{c.transcript}</div></div>}
        </div>}
      </div>
    </div>
  </Card>;
}

export default function Clips() {
  const { id } = useParams(); const nav = useNavigate(); const live = useLive(); const toast = useToast();
  const [view, setView] = useState<string>("review"); const [login, setLogin] = useState(""); const [sort, setSort] = useState("new"); const [minScore, setMinScore] = useState(0);
  const [search, setSearch] = useState(""); const [qd, setQd] = useState(""); const [clean, setClean] = useState(false);
  const [sel, setSel] = useState<Set<number>>(new Set()); const [pubOpen, setPubOpen] = useState(false); const [pickT, setPickT] = useState<number[]>([]); const [bCarousel, setBCarousel] = useState(true);
  const [focus, setFocus_] = useState(localStorage.getItem("clips_focus") === "1"); const setFocus = (v: boolean) => { localStorage.setItem("clips_focus", v ? "1" : "0"); setFocus_(v); };
  useEffect(() => { const t = setTimeout(() => setQd(search), 350); return () => clearTimeout(t); }, [search]);
  useEffect(() => { setSel(new Set()); }, [view, login, qd, clean, sort, minScore]);
  const q = `/api/clips?view=${view}&login=${login}&sort=${sort}&min_score=${minScore}&limit=80&q=${encodeURIComponent(qd)}&clean=${clean ? 1 : 0}`;
  const list = useApi<{ items: Clip[]; counts: Record<string, number> }>(q);
  const targets = useApi<{ targets: any[] }>("/api/targets");
  const tick = live?.rendering.join(",") + "|" + live?.day.clips;
  useEffect(() => { list.reload(); }, [tick]);
  const items = list.data?.items ?? [];
  const current = id ? +id : items[0]?.id;
  const idx = items.findIndex((c) => c.id === current);
  useEffect(() => { const key = (e: KeyboardEvent) => { if ((e.target as HTMLElement).closest("input,textarea,select")) return;
    if (e.key === "j" && items[idx + 1]) nav(`/clips/${items[idx + 1].id}`); if (e.key === "k" && idx > 0) nav(`/clips/${items[idx - 1].id}`); };
    window.addEventListener("keydown", key); return () => window.removeEventListener("keydown", key); }, [items, idx]);
  const logins = useMemo(() => Array.from(new Set([...(live?.channels.map((c) => c.login) ?? []), ...(live?.whitelist ?? [])])), [live?.channels.length]);
  return <div className="flex h-[calc(100vh-48px)] flex-col">
    <div className="mb-3 flex flex-wrap items-center gap-2">
      <h1 className="mr-2 text-xl font-semibold">Клипы</h1>
      <GameFilter />
      <div className="flex flex-wrap gap-1">{VIEWS.map(([v, label]) => <button key={v} onClick={() => { setView(v); nav("/clips"); }}
        className={cx("rounded-lg px-3 py-1.5 text-xs font-medium", view === v ? "bg-panel2 text-fg" : "text-muted hover:text-fg")}>{label}
        {v && list.data?.counts[v] ? <span className="ml-1.5 text-muted">{list.data.counts[v]}</span> : null}</button>)}</div>
      <div className="relative"><Search className="pointer-events-none absolute left-2 top-2 size-3.5 text-muted" />
        <Input className="h-8 w-48 pl-7 text-xs" placeholder="поиск по заголовку, речи" value={search} onChange={(e) => setSearch(e.target.value)} /></div>
      {getProject() !== 0 && <button title="Собрать видео «Топ-5 моментов» из лучших клипов за сутки: формат списка набирает больше просмотров"
        className="h-8 rounded-lg border border-line px-3 text-xs font-medium text-muted hover:text-fg"
        onClick={async () => { try { await api(`/api/projects/${getProject()}/compilation`, { body: { n: 5, hours: 24 } }); toast("Подборка собирается, через 1–2 минуты появится в «Ждут решения»"); setTimeout(() => list.reload(), 90000); } catch (e) { toast((e as Error).message, "err"); } }}>Собрать Топ-5</button>}
      {view === "review" && <a href="/api/clips-package?today=1&limit=20" download title="Скачать одним архивом лучшие готовые клипы за сутки с подписями для ручной загрузки в TikTok, пока автоматическая публикация не работает"
        className="inline-flex h-8 items-center rounded-lg border border-line px-3 text-xs font-medium text-muted hover:text-fg">Скачать лучшие за сутки</a>}
      <button onClick={() => setFocus(!focus)} title="Только карточка клипа, без списка: листайте клавишами J и K"
        className={cx("h-8 rounded-lg border px-3 text-xs font-medium", focus ? "border-accent/60 bg-accent/10 text-accent" : "border-line text-muted hover:text-fg")}>быстрый режим</button>
      <button onClick={() => setClean(!clean)} title="Оценены ИИ-судьёй, без явных рисков (18+, реклама, мат, политика и т.п.)"
        className={cx("h-8 rounded-lg border px-3 text-xs font-medium", clean ? "border-ok/40 bg-ok/10 text-ok" : "border-line text-muted hover:text-fg")}>только чистые</button>
      <span className="flex-1" />
      {view === "review" && <Button size="sm" variant="ghost" icon={<Trash2 className="size-3.5" />} onClick={async () => {
        const v = prompt("Отклонить все клипы в очереди слабее этой виральности (0–100, обычно 40–50):", "45"); if (!v) return;
        const below = +v; if (!(below > 0)) return;
        const only = confirm("Только клипы с пометками (18+, реклама, мат)?\nOK — только с пометками, Отмена — все слабые.");
        const body = { action: "reject", below, flagged_only: only, login, project: getProject() };
        try { const pre = await api<any>("/api/clips/bulk", { body: { ...body, dry_run: true } });
          if (!pre.count) { toast("Таких клипов нет", "warn"); return; }
          if (!confirm(`Будет отклонено клипов: ${pre.count} из ${pre.of}. Продолжить?`)) return;
          const r = await api<any>("/api/clips/bulk", { body }); toast(`Отклонено: ${r.count}`); list.reload(); } catch (e) { toast((e as Error).message, "err"); } }}>Отклонить слабые…</Button>}
      <Select className="h-8 w-40 text-xs" value={login} onChange={(e) => setLogin(e.target.value)}><option value="">все стримеры</option>{logins.map((l) => <option key={l}>{l}</option>)}</Select>
      <Select className="h-8 w-36 text-xs" value={minScore} onChange={(e) => setMinScore(+e.target.value)}>{[0, 6, 8, 10, 15].map((v) => <option key={v} value={v}>{v ? `балл от ${v}` : "любой балл"}</option>)}</Select>
      <Select className="h-8 w-44 text-xs" value={sort} onChange={(e) => setSort(e.target.value)}><option value="new">сначала новые</option><option value="score">сначала сильные</option><option value="virality">по оценке судьи</option></Select>
    </div>
    <div className={cx("grid min-h-0 flex-1 gap-4", focus ? "lg:grid-cols-1" : "lg:grid-cols-[360px_1fr]")}>
      <Card className={cx("min-h-0 overflow-y-auto", focus && "hidden")}>
        {items.length > 0 && <div className="sticky top-0 z-10 flex flex-wrap items-center gap-2 border-b border-line bg-panel px-3 py-2 text-xs">
          <button className="text-muted hover:text-fg" onClick={() => setSel(sel.size === items.length ? new Set() : new Set(items.map((c) => c.id)))}><span className="whitespace-nowrap">{sel.size === items.length ? "снять выбор" : "выбрать все"}</span></button>
          {sel.size > 0 && <><span className="whitespace-nowrap text-muted">выбрано {sel.size}</span><span className="flex-1" />
            <Button size="sm" variant="primary" icon={<Send className="size-3.5" />} onClick={() => { setPickT((targets.data?.targets ?? []).filter((t: any) => t.enabled && t.check_ok === 1).map((t: any) => t.id)); setPubOpen(true); }}>Опубликовать</Button>
            <Button size="sm" variant="danger" icon={<X className="size-3.5" />} onClick={async () => { if (!confirm(`Отклонить выбранные клипы (${sel.size})?`)) return;
              try { const r = await api<any>("/api/clips/batch", { body: { action: "reject", ids: [...sel] } }); toast(`Отклонено: ${r.done}`); setSel(new Set()); list.reload(); } catch (e) { toast((e as Error).message, "err"); } }}>Отклонить</Button></>}
        </div>}
        {list.loading && !list.data ? <div className="grid place-items-center py-16 text-sm text-muted">Загружаю клипы…</div>
          : items.length === 0 ? <Empty icon={<Check className="size-8" />} title={clean || qd || login || minScore ? "Ничего не найдено" : view === "review" ? "Всё разобрано" : "Клипов нет"}>{clean || qd || login || minScore ? "Нет клипов по этим фильтрам. Снимите фильтр или поменяйте условие." : view === "review" ? "Новые клипы появятся здесь сразу после нарезки." : ""}</Empty>
          : items.map((c) => <Row key={c.id} c={c} active={c.id === current} onClick={() => nav(`/clips/${c.id}`)} checked={sel.has(c.id)}
            onToggle={() => setSel((p) => { const n = new Set(p); n.has(c.id) ? n.delete(c.id) : n.add(c.id); return n; })} />)}
        {items.length > 0 && <div className="p-3 text-center text-[11px] text-muted">J / K — следующий / предыдущий · P — опубликовать · R — отклонить</div>}
      </Card>
      <div className="min-h-0 overflow-y-auto">{focus && items.length > 0 && <div className="mb-2 text-xs text-muted">Клип {idx + 1} из {items.length} · J дальше, K назад</div>}{current ? <Detail key={current} id={current} targets={targets.data?.targets ?? []} onChanged={list.reload} focus={focus} onNext={() => { const i = items.findIndex((x) => x.id === current); const nx = items[i + 1] ?? items[i - 1]; nav(nx ? `/clips/${nx.id}` : "/clips"); }} />
        : <Card><CardHeader title="Выберите клип" /><div className="p-4 text-sm text-muted"><Copy className="inline size-4" /> Клип откроется здесь.</div></Card>}</div>
    </div>
    <Modal open={pubOpen} onClose={() => setPubOpen(false)} title={`Опубликовать выбранные (${sel.size})`}>
      <div className="space-y-2 text-sm">
        {(targets.data?.targets ?? []).filter((t: any) => t.enabled && t.check_ok === 1).length === 0
          ? <div className="rounded-lg bg-warn/10 p-3 text-warn">Нет включённых площадок с проверенными правами. Подключите и включите площадку в разделе «Площадки».</div>
          : <><label className="flex items-center gap-2 rounded-lg border border-line px-3 py-2"><input type="checkbox" className="accent-[#ff3d8b]" checked={bCarousel} onChange={(e) => setBCarousel(e.target.checked)} />
            <span className="flex-1">Карусель: каждый клип на следующий по кругу аккаунт TikTok</span></label>
            {(targets.data?.targets ?? []).filter((t: any) => t.enabled && t.check_ok === 1 && (!bCarousel || t.kind !== "tiktok_bridge")).map((t: any) => <label key={t.id} className="flex items-center gap-2 rounded-lg border border-line px-3 py-2">
            <input type="checkbox" className="accent-[#ff3d8b]" checked={pickT.includes(t.id)} onChange={() => setPickT(pickT.includes(t.id) ? pickT.filter((x) => x !== t.id) : [...pickT, t.id])} />
            <span className="flex-1">{t.name}</span><Badge>{KIND_LABEL[t.kind as Kind]}</Badge></label>)}
            <p className="text-xs text-muted">Каждый клип уйдёт на выбранные площадки; публикации разводятся по времени и лимитам площадки.</p>
            <Button variant="primary" className="w-full" disabled={!pickT.length && !bCarousel} onClick={async () => { try { const r = await api<any>("/api/clips/batch", { body: { action: "publish", ids: [...sel], target_ids: pickT, carousel: bCarousel ? 1 : 0 } });
              toast(`В очередь публикации: ${r.done}`); setPubOpen(false); setSel(new Set()); list.reload(); } catch (e) { toast((e as Error).message, "err"); } }}>В очередь публикации</Button></>}
      </div>
    </Modal>
  </div>;
}
