import { Fragment, useState } from "react";
import { api, ago, KIND_LABEL, num, useApi, type Kind } from "../api";
import { Badge, Button, Card, CardHeader, Field, Input, PageHeader, Select, useAction, type Tone } from "../ui";

type Health = { label: string; text: string; tone: Tone; autonomy: string; avg_7d: number | null; posts_7d: number; posts_mature: number; trend: number | null; zero_share: number | null; days_since_post: number | null };
type Advice = { id: number; text: string; action: { action: string; value?: number } };
type Ev = { id: number; ts: number; kind: string; text: string; auto: number; applied: number; dismissed: number };
const AUTONOMY: Record<string, string> = { observe: "только наблюдать", suggest: "советовать", act: "защитные меры сам" };

function Rubric({ a, themes, onSaved }: { a: Acc; themes: Record<string, string>; onSaved: () => void }) {
  const { busy, run } = useAction();
  const [name, setName] = useState(a.rubric.name);
  const [sel, setSel] = useState<string[]>(a.rubric.themes);
  const [tags, setTags] = useState(a.rubric.tags.join(" "));
  const [grp, setGrp] = useState(a.exp_group);
  const [lang, setLang] = useState(a.lang);
  const save = () => run("rub", async () => {
    await api(`/api/accounts/${a.id}`, { method: "PUT", body: { exp_group: grp, lang } });
    return api(`/api/accounts/${a.id}`, { method: "PUT", body: { rubric: { name, themes: sel, tags: tags.split(/[\s,]+/).filter(Boolean) } } });
  }, "Сохранено").then(onSaved);
  return <div className="space-y-3 rounded-lg border border-line p-3">
    <div className="text-xs font-semibold uppercase tracking-wide text-muted">Рубрика и эксперимент</div>
    <div className="grid gap-3 sm:grid-cols-2">
      <Field label="Рубрика аккаунта" hint="Узнаваемая серия, например «Клатчи недели»"><Input value={name} onChange={(e) => setName(e.target.value)} /></Field>
      <Field label="Язык контента" hint="English: заголовок, текст на видео и субтитры переводятся, видео собирается отдельно перед публикацией (+1–2 минуты). Нужен исходник клипа"><Select value={lang} onChange={(e) => setLang(e.target.value)}><option value="ru">Русский</option><option value="en">English</option></Select></Field>
      <Field label="Группа эксперимента" hint="Аккаунты с одной буквой (A, B, EN…) сравниваются в «Статистике»"><Input value={grp} maxLength={20} onChange={(e) => setGrp(e.target.value)} /></Field>
    </div>
    <div><div className="mb-1 text-xs text-muted">Темы клипов для этого аккаунта (ни одна — любые)</div>
      <div className="flex flex-wrap gap-1.5">{Object.entries(themes).map(([k, label]) => <button key={k} onClick={() => setSel(sel.includes(k) ? sel.filter((x) => x !== k) : [...sel, k])}
        className={`rounded-full border px-2.5 py-1 text-xs ${sel.includes(k) ? "border-accent bg-accent/15 text-fg" : "border-line text-muted"}`}>{label}</button>)}</div></div>
    <Field label="Хэштеги рубрики" hint="Через пробел; добавляются к хэштегам проекта"><Input value={tags} placeholder="#клатчи #cs2" onChange={(e) => setTags(e.target.value)} /></Field>
    <Button size="sm" variant="primary" loading={busy === "rub"} onClick={save}>Сохранить</Button>
  </div>;
}

function Detail({ a, reload, themes }: { a: Acc; reload: () => void; themes: Record<string, string> }) {
  const ev = useApi<{ events: Ev[] }>(`/api/accounts/${a.id}/events`);
  const { busy, run } = useAction();
  const h = a.health;
  const act = (id: number, verb: "apply" | "dismiss") => run(`${verb}${id}`, () => api(`/api/accounts/${a.id}/advice/${id}/${verb}`, { body: {} }), verb === "apply" ? "Применено" : "Отклонено").then(() => { reload(); ev.reload(); });
  return <tr className="bg-panel2/40"><td colSpan={9} className="px-4 py-3"><div className="grid gap-4 lg:grid-cols-2">
    <div className="space-y-3 text-sm">
      <div className="flex flex-wrap gap-x-6 gap-y-1 text-xs text-muted">
        <span>постов с цифрами (созрели): <b className="text-fg">{h.posts_mature}</b></span><span>за 7 дней: <b className="text-fg">{h.posts_7d}</b></span>
        <span>средний охват: <b className="text-fg">{num(h.avg_7d)}</b></span><span>доля «пустых»: <b className="text-fg">{h.zero_share != null ? `${Math.round(h.zero_share * 100)}%` : "—"}</b></span>
        <span>динамика: <b className="text-fg">{h.trend != null ? `${Math.round(h.trend * 100)}% к прежним` : "—"}</b></span>
        <span>без поста: <b className="text-fg">{h.days_since_post != null ? `${h.days_since_post} дн.` : "—"}</b></span></div>
      <div className="text-xs text-muted">Оценка идёт только по постам старше суток и только если есть цифры просмотров (у TikTok их нужно вносить в «Публикациях»). Меньше 5 таких постов: «мало данных».</div>
      <div className="flex items-center gap-2"><span className="text-xs text-muted">Агент:</span>
        <Select className="h-8 w-52 text-xs" value={h.autonomy} onChange={(e) => run(`au${a.id}`, () => api(`/api/accounts/${a.id}`, { method: "PUT", body: { autonomy: e.target.value } }), "Сохранено").then(() => { reload(); ev.reload(); })}>
          {Object.entries(AUTONOMY).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</Select></div>
      <div className="text-xs text-muted">«Защитные меры сам»: агент сам ставит на паузу при обвале охватов и снижает частоту при падении. Поднимать частоту он никогда не будет без вашего «Применить». Прогрев он не трогает.</div>
      <Rubric a={a} themes={themes} onSaved={() => { reload(); ev.reload(); }} />
      {a.advice.map((v) => <div key={v.id} className="rounded-lg border border-warn/40 bg-warn/5 p-3 text-sm"><div>{v.text}</div>
        <div className="mt-2 flex gap-2"><Button size="sm" variant="primary" loading={busy === `apply${v.id}`} onClick={() => act(v.id, "apply")}>Применить</Button>
          <Button size="sm" variant="ghost" loading={busy === `dismiss${v.id}`} onClick={() => act(v.id, "dismiss")}>Отклонить</Button></div></div>)}
    </div>
    <div><div className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">История аккаунта</div>
      <div className="max-h-56 space-y-1 overflow-y-auto text-xs">{ev.data?.events.map((e) => <div key={e.id} className="flex gap-2"><span className="w-24 shrink-0 text-muted">{ago(e.ts)}</span>
        <span>{e.auto ? <Badge tone="info">агент</Badge> : null} {e.text}{e.kind === "advice" && (e.applied ? " — применён" : e.dismissed ? " — отклонён" : "")}</span></div>)}
        {ev.data && !ev.data.events.length && <div className="text-muted">Пока ничего не происходило.</div>}</div></div>
  </div></td></tr>;
}

type Acc = {
  rubric: { name: string; themes: string[]; tags: string[] }; exp_group: string; lang: string;
  health: Health; advice: Advice[];
  id: number; name: string; project_id: number | null; kind: Kind; enabled: number; acct_state: string; note: string; error_streak: number; daily_limit: number;
  day: number; week: number; queued: number; remote_status: string | null; remote_group: string | null;
  last: { status: string; url: string | null; error: string | null; done_at: number | null } | null;
};
const STATES: Record<string, [string, Tone]> = { new: ["новый", "muted"], ready: ["в работе", "ok"], paused: ["на паузе", "warn"], limited: ["ограничен", "warn"], banned: ["заблокирован", "err"] };

export default function Accounts() {
  const { data, reload } = useApi<{ accounts: Acc[]; themes: Record<string, string> }>("/api/accounts");
  const projects = useApi<{ id: number; name: string }[]>("/api/projects").data ?? [];
  const { run } = useAction();
  const [open, setOpen] = useState<number | null>(null);
  const set = (id: number, body: object) => run(`a${id}`, () => api(`/api/accounts/${id}`, { method: "PUT", body }), "Сохранено").then(reload);
  const rows = data?.accounts ?? [];
  const count = (s: string) => rows.filter((a) => a.acct_state === s).length;
  return <>
    <PageHeader title="Аккаунты" hint="Все аккаунты в одном месте: в каком состоянии, сколько выложено, что с последним постом. Паузу, ограничение или блокировку выставляете вы; аккаунт на паузе клипов не получает. После 3 ошибок подряд аккаунт встаёт на паузу сам." />
    <div className="mb-4 flex flex-wrap gap-2 text-xs">{Object.entries(STATES).map(([k, [label, tone]]) => <Badge key={k} tone={tone}>{label}: {count(k)}</Badge>)}</div>
    <Card><CardHeader title={`Аккаунты (${rows.length})`} />
      <div className="overflow-x-auto"><table className="w-full text-sm">
        <thead><tr className="text-left text-xs text-muted"><th className="px-4 py-2">Аккаунт</th><th>Проект</th><th>Здоровье</th><th>Состояние</th><th>Сутки / лимит</th><th>За 7 дней</th><th>В очереди</th><th>Последний пост</th><th>Заметка</th></tr></thead>
        <tbody>{rows.map((a) => <Fragment key={a.id}><tr className="border-t border-line align-top">
          <td className="px-4 py-2"><div className="cursor-pointer font-medium" title="Показать здоровье, рубрику, советы агента и историю" onClick={() => setOpen(open === a.id ? null : a.id)}><span className="mr-1 text-muted">{open === a.id ? "▾" : "▸"}</span>{a.name}</div><div className="flex gap-1 text-[11px] text-muted"><Badge>{KIND_LABEL[a.kind]}</Badge>{a.remote_group && <Badge>{a.remote_group}</Badge>}{a.remote_status && <span>DeadSouls: {a.remote_status}</span>}{!a.enabled && <Badge>выключена</Badge>}</div></td>
          <td><Select className="h-8 w-36 text-xs" value={a.project_id ?? projects[0]?.id ?? ""} onChange={(e) => set(a.id, { project_id: +e.target.value })} title="Проект, в который публикует этот аккаунт">{projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</Select></td>
          <td><Badge tone={a.health.tone} title={a.health.avg_7d != null ? `Средний охват за 7 дней: ${a.health.avg_7d}` : "Нужно хотя бы 5 постов с цифрами просмотров"}>{a.health.text}</Badge>{a.advice.length > 0 && <Badge tone="warn" className="ml-1">совет</Badge>}</td>
          <td><Select className="h-8 w-36 text-xs" value={a.acct_state} onChange={(e) => set(a.id, { acct_state: e.target.value })}>{Object.entries(STATES).map(([k, [label]]) => <option key={k} value={k}>{label}</option>)}</Select>
            {a.error_streak > 0 && <div className="mt-1 text-[11px] text-warn">ошибок подряд: {a.error_streak}</div>}</td>
          <td className="tabular-nums">{a.day} / {a.daily_limit}</td><td className="tabular-nums">{a.week}</td><td className="tabular-nums">{a.queued}</td>
          <td className="text-xs">{a.last ? <>{a.last.status === "done" ? <span className="text-ok">опубликовано</span> : <span className="text-err" title={a.last.error ?? ""}>ошибка</span>} · {ago(a.last.done_at ?? 0)}</> : <span className="text-muted">ещё не было</span>}</td>
          <td><input defaultValue={a.note} placeholder="заметка…" className="h-8 w-48 rounded-lg border border-line bg-bg px-2 text-xs" onBlur={(e) => e.target.value !== a.note && set(a.id, { note: e.target.value })} /></td>
        </tr>{open === a.id && <Detail key={a.id + ":" + a.rubric.name} a={a} reload={reload} themes={data?.themes ?? {}} />}</Fragment>)}</tbody>
      </table>{data && !rows.length && <div className="p-6 text-center text-sm text-muted">Аккаунтов пока нет: добавьте площадки в разделе «Площадки».</div>}</div></Card>
  </>;
}
