import { useState } from "react";
import { Layers, Plus, Trash2 } from "lucide-react";
import { api, setProject, getProject, useApi } from "../api";
import { Badge, Button, Card, Field, Input, PageHeader, Select, Toggle, useAction } from "../ui";

type P = { id: number; name: string; game_name: string; language: string; min_viewers: number; max_streams: number; auto_discover: boolean; streamers: number; targets: number; clips_24h: number; live: number };

function ProjectCard({ p, onChange }: { p: P; onChange: () => void }) {
  const [f, setF] = useState<P>(p);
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
      <div className="flex items-end"><Toggle checked={f.auto_discover} onChange={(v) => setF({ ...f, auto_discover: v })} label="Искать стримы по категории автоматически" /></div>
    </div>
    <div className="flex gap-2 border-t border-line px-4 py-3">
      <Button variant="primary" loading={busy === "save"} onClick={save}>Сохранить</Button><span className="flex-1" />
      <Button variant="ghost" icon={<Trash2 className="size-4" />} onClick={() => confirm(`Удалить проект «${p.name}»?`) && run("del", () => api(`/api/projects/${p.id}`, { method: "DELETE" }), "Удалён").then(onChange)}>Удалить</Button>
    </div>
  </Card>;
}

export default function Projects() {
  const { data, reload } = useApi<P[]>("/api/projects");
  const { busy, run } = useAction();
  const add = () => { const name = prompt("Название проекта (например, продукт или игра)"); if (name) run("add", () => api("/api/projects", { body: { name } }), "Проект создан").then(reload); };
  return <>
    <PageHeader title="Проекты" hint="Проект объединяет свои стримы, площадки и правила. Клипы проекта публикуются только в его площадки. Один клип выходит на один аккаунт TikTok один раз; на остальных площадках — не больше заданного лимита и с интервалом."
      right={<Button variant="primary" icon={<Plus className="size-4" />} loading={busy === "add"} onClick={add}>Новый проект</Button>} />
    <div className="space-y-5">{data?.map((p) => <ProjectCard key={p.id + ":" + p.name} p={p} onChange={reload} />)}
      {data && !data.length && <Card className="p-8 text-center text-sm text-muted"><Layers className="mx-auto mb-2 size-6" />Проектов нет.</Card>}</div>
  </>;
}
