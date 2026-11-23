import { useState } from "react";
import { Layers, Plus, Trash2, X } from "lucide-react";
import { api, setProject, getProject, useApi } from "../api";
import { Badge, Button, Card, Field, Input, PageHeader, Select, Textarea, Toggle, useAction } from "../ui";

type Profile = { genre: string; topic: string; moments: string; titles: string; judge_notes: string; safety_notes: string; glossary: string[] };
type Presets = { presets: Record<string, { label: string; moments: string; titles: string }>; defaults: Record<string, any> };
type P = { fixed_cost_month: number | null; goal_views_day: number | null; ai_budget_day: number | null; profile: Profile; overrides: Record<string, any>; id: number; name: string; game_name: string; language: string; min_viewers: number; max_streams: number; auto_discover: boolean; streamers: number; targets: number; clips_24h: number; live: number };

function Words({ value, onChange, plain }: { value: string[]; onChange: (v: string[]) => void; plain?: boolean }) {
  const [t, setT] = useState("");
  const add = () => { let v = t.trim(); if (plain) v = v.replace(/^#/, ""); else if (v) v = "#" + v.replace(/^#/, ""); if (v && !value.includes(v)) onChange([...value, v]); setT(""); };
  return <div className="flex min-h-9 flex-wrap items-center gap-1.5 rounded-lg border border-line bg-bg px-2 py-1.5">
    {value.map((x) => <span key={x} className="inline-flex items-center gap-1 rounded bg-panel2 px-2 py-0.5 text-xs">{x}<button onClick={() => onChange(value.filter((y) => y !== x))}><X className="size-3" /></button></span>)}
    <input className="min-w-24 flex-1 bg-transparent text-sm outline-none" placeholder="добавить и Enter" value={t} onChange={(e) => setT(e.target.value)}
      onKeyDown={(e) => { if (e.key === "Enter" || e.key === ",") { e.preventDefault(); add(); } }} onBlur={add} />
  </div>;
}

const RULES: { key: string; label: string; hint: string; step?: number }[] = [
  { key: "trigger_score", label: "Порог детектора", hint: "Ниже — больше клипов, выше — только самые яркие", step: 0.5 },
  { key: "cooldown", label: "Пауза между клипами одного стримера, с", hint: "" },
  { key: "clip_before", label: "Секунд до момента", hint: "" },
  { key: "clip_after", label: "Секунд после момента", hint: "" },
  { key: "process_min_score", label: "Мин. балл детектора для обработки", hint: "Слабее — отбрасывается сразу" },
  { key: "min_speech_words", label: "Мин. слов речи в клипе", hint: "0 — не проверять" },
  { key: "min_hook", label: "Мин. хук по оценке судьи (из 10)", hint: "" },
  { key: "auto_skip_virality", label: "Порог оценки судьи (из 100)", hint: "Ниже — клип отсеивается" },
];

function ProjectCard({ p, presets, onChange }: { p: P; presets?: Presets; onChange: () => void }) {
  const [f, setF] = useState<P>(p);
  const [more, setMore] = useState(false);
  const pr = f.profile, ov = f.overrides ?? {}, def = presets?.defaults ?? {};
  const setPr = (k: keyof Profile, v: any) => setF({ ...f, profile: { ...pr, [k]: v } });
  const setOv = (k: string, v: any) => setF({ ...f, overrides: { ...ov, [k]: v === "" ? undefined : v } });
  const preset = presets?.presets[pr.genre];
  const { busy, run } = useAction();
  const save = () => run("save", () => api(`/api/projects/${p.id}`, { method: "PUT", body: f }), "Сохранено").then((r) => r && onChange());
  return <Card className="overflow-hidden">
    <div className="flex items-center gap-3 border-b border-line px-4 py-3">
      <div className="flex-1"><div className="flex items-center gap-2 font-semibold">{p.name}{getProject() === p.id && <Badge tone="accent">выбран</Badge>}</div>
        <div className="mt-0.5 text-xs text-muted">{p.live} в эфире · {p.streamers} стримеров · {p.targets} площадок · {p.clips_24h} клипов за сутки</div></div>
      <Button size="sm" onClick={() => { setProject(p.id); location.reload(); }}>Открыть</Button>
    </div>
    <div className="grid gap-4 p-4 sm:grid-cols-2 lg:grid-cols-4">
      <Field label="Название"><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
      <Field label="Игра / категория Twitch" hint="Точное название категории, например Grand Theft Auto VI"><Input value={f.game_name} onChange={(e) => setF({ ...f, game_name: e.target.value })} /></Field>
      <Field label="Язык стримов"><Select value={f.language} onChange={(e) => setF({ ...f, language: e.target.value })}><option value="RU">Русский</option><option value="EN">Английский</option><option value="UK">Украинский</option><option value="KK">Казахский</option></Select></Field>
      <Field label="Мин. зрителей"><Input type="number" value={f.min_viewers} onChange={(e) => setF({ ...f, min_viewers: +e.target.value })} /></Field>
      <Field label="Макс. стримов одновременно"><Input type="number" min={1} max={50} value={f.max_streams} onChange={(e) => setF({ ...f, max_streams: +e.target.value })} /></Field>
      <Field label="Цель: просмотров в сутки" hint="Статистика сравнивает с ней прирост за 24 часа"><Input type="number" min={0} value={f.goal_views_day ?? ""} placeholder="не задана" onChange={(e) => setF({ ...f, goal_views_day: e.target.value ? +e.target.value : null })} /></Field>
      <Field label="Лимит ИИ в сутки, $" hint="Исчерпан — новые клипы без оценки судьи (публикуете вручную). Пусто — без лимита"><Input type="number" min={0} step={0.5} value={f.ai_budget_day ?? ""} placeholder="без лимита" onChange={(e) => setF({ ...f, ai_budget_day: e.target.value ? +e.target.value : null })} /></Field>
      <Field label="Прочие расходы, ₽/мес" hint="Сервер, аккаунты, софт — доля этого проекта. Входит в цену 1000 просмотров"><Input type="number" min={0} value={f.fixed_cost_month ?? ""} placeholder="не учитывать" onChange={(e) => setF({ ...f, fixed_cost_month: e.target.value ? +e.target.value : null })} /></Field>
      <div className="flex items-end"><Toggle checked={f.auto_discover} onChange={(v) => setF({ ...f, auto_discover: v })} label="Искать стримы по категории автоматически" /></div>
    </div>
    <div className="border-t border-line">
      <button className="flex w-full items-center gap-2 px-4 py-3 text-left text-sm font-semibold" onClick={() => setMore(!more)}>
        <span className="text-muted">{more ? "▾" : "▸"}</span>Контент и правила проекта
        <span className="text-xs font-normal text-muted">что считается моментом, стиль заголовков, свои пороги и хэштеги</span></button>
      {more && <div className="space-y-5 px-4 pb-4">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Жанр проекта" hint="Задаёт, по каким правилам судья оценивает моменты и как пишутся заголовки"><Select value={pr.genre} onChange={(e) => setPr("genre", e.target.value)}>
            {Object.entries(presets?.presets ?? {}).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}</Select></Field>
          <Field label="Тема в заголовках и подсказках" hint="Коротко, как зритель назовёт тему, например CS2 Major. Пусто — название проекта"><Input value={pr.topic} onChange={(e) => setPr("topic", e.target.value)} placeholder={p.name} /></Field>
          <Field label="Что считается сильным моментом" hint={`Пусто — правила жанра: ${preset?.moments ?? ""}`}><Textarea rows={3} value={pr.moments} onChange={(e) => setPr("moments", e.target.value)} /></Field>
          <Field label="Стиль заголовков" hint={`Пусто — правила жанра: ${preset?.titles ?? ""}`}><Textarea rows={3} value={pr.titles} onChange={(e) => setPr("titles", e.target.value)} /></Field>
          <Field label="Имена, команды, термины" hint="Судья и заголовки будут писать их точно: ники игроков, названия команд, стадии турнира"><Words plain value={pr.glossary} onChange={(v) => setPr("glossary", v)} /></Field>
          <Field label="Дополнительно судье" hint="Любые правила проекта: что любит аудитория, чего не публиковать"><Textarea rows={3} value={pr.judge_notes} onChange={(e) => setPr("judge_notes", e.target.value)} /></Field>
        </div>
        <div>
          <div className="mb-2 text-xs font-semibold uppercase tracking-wide text-muted">Свои значения вместо общих настроек (пусто — как в «Настройках»)</div>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            {RULES.map((r) => <Field key={r.key} label={r.label} hint={r.hint}><Input type="number" step={r.step ?? 1} value={ov[r.key] ?? ""} placeholder={`общее: ${def[r.key] ?? ""}`} onChange={(e) => setOv(r.key, e.target.value)} /></Field>)}
            <Field label="Холодный старт" hint="Первые секунды — кульминация"><Select value={ov.cold_open === undefined ? "" : ov.cold_open ? "1" : "0"} onChange={(e) => setOv("cold_open", e.target.value === "" ? "" : e.target.value === "1")}>
              <option value="">как в общих ({def.cold_open ? "вкл" : "выкл"})</option><option value="1">включён</option><option value="0">выключен</option></Select></Field>
          </div>
          <div className="mt-4"><Field label="Хэштеги проекта" hint={`Заменяют общие (${(def.hashtags ?? []).join(" ")}); пусто — используются общие`}><Words value={ov.hashtags ?? []} onChange={(v) => setOv("hashtags", v.length ? v : "")} /></Field></div>
        </div>
      </div>}
    </div>
    <div className="flex gap-2 border-t border-line px-4 py-3">
      <Button variant="primary" loading={busy === "save"} onClick={save}>Сохранить</Button><span className="flex-1" />
      <Button variant="ghost" icon={<Trash2 className="size-4" />} onClick={() => confirm(`Удалить проект «${p.name}»?`) && run("del", () => api(`/api/projects/${p.id}`, { method: "DELETE" }), "Удалён").then(onChange)}>Удалить</Button>
    </div>
  </Card>;
}

export default function Projects() {
  const { data, reload } = useApi<P[]>("/api/projects");
  const presets = useApi<Presets>("/api/project-presets").data;
  const { busy, run } = useAction();
  const add = () => { const name = prompt("Название проекта (например, продукт или игра)"); if (name) run("add", () => api("/api/projects", { body: { name } }), "Проект создан").then(reload); };
  return <>
    <PageHeader title="Проекты" hint="Проект объединяет свои стримы, площадки и правила. Клипы проекта публикуются только в его площадки. Один клип выходит на один аккаунт TikTok один раз; на остальных площадках — не больше заданного лимита и с интервалом."
      right={<Button variant="primary" icon={<Plus className="size-4" />} loading={busy === "add"} onClick={add}>Новый проект</Button>} />
    <div className="space-y-5">{data?.map((p) => <ProjectCard key={p.id + ":" + p.name} p={p} presets={presets ?? undefined} onChange={reload} />)}
      {data && !data.length && <Card className="p-8 text-center text-sm text-muted"><Layers className="mx-auto mb-2 size-6" />Проектов нет.</Card>}</div>
  </>;
}
