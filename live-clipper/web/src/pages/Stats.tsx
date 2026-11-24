import { useState } from "react";
import { ExternalLink } from "lucide-react";
import { KIND_LABEL, num, useApi, type Kind } from "../api";
import { Badge, Card, CardHeader, PageHeader, Segmented, Stat } from "../ui";

type S = {
  totals: { clips: number; published: number; rejected: number; expired: number };
  by_streamer: { login: string; clips: number; published: number; rejected: number; expired: number; errors: number; avg_score: number | null; views: number }[];
  by_target: { id: number; name: string; kind: Kind; posts: number; views: number; errors: number }[];
  top: { id: number; url: string; views: number; clip_id: number; login: string; title: string; kind: Kind }[];
};

type Report = { usd_rub: number; projects: { id: number; name: string; goal_views_day: number | null; ai_budget_day: number | null; clips: number; published: number; posts: number; posts_with_views: number;
  views: number; avg_views: number | null; gain_24h: number; goal_pct: number | null; ai_usd: number; ai_rub: number; fixed_rub: number; total_rub: number; ai_day_usd: number; cost_per_1000_rub: number | null; daily: { day: string; posts: number; views: number }[] }[] };

function Bars({ rows }: { rows: { day: string; views: number }[] }) {
  const max = Math.max(...rows.map((r) => r.views), 1);
  return <div className="flex h-8 items-end gap-0.5">{rows.slice(-14).map((r) => <div key={r.day} title={`${r.day}: ${num(r.views)} просмотров`} className="w-2 rounded-sm bg-accent/60" style={{ height: `${Math.max(8, (r.views / max) * 100)}%` }} />)}</div>;
}

export default function Stats() {
  const [days, setDays] = useState("7");
  const { data } = useApi<S>(`/api/stats?days=${days}`);
  const ins = useApi<{ variants: { key: number; posts: number; avg_views: number }[]; hours: { key: number; posts: number; avg_views: number }[]; samples: number }>("/api/stats/insights");
  const audit = useApi<{ judged: number; judge_pass_pct: number | null; shadow: { n: number; would_pass: number; pass_pct: number | null }; virality: { p10: number | null; p50: number | null; p90: number | null };
    buckets: { from: number; to: number | null; judged: number; would_pass: number; pass_pct: number | null }[]; thresholds: { virality: number; hook: number; detector: number };
    human: { good: number; bad: number; good_judge_passed: number; good_judge_rejected: number; bad_judge_passed: number; bad_judge_rejected: number }; hints: string[];
    notes: { id: number; login: string; title: string | null; status: string; human: string | null; note: string; virality: number | null; hook: number | null }[] }>(`/api/scoring-audit?days=${days === "1" ? 7 : days}`).data;
  const cal = useApi<{ n: number; correlation: number | null; verdict: string; buckets: { label: string; posts: number; avg_views: number | null }[] }>(`/api/stats/calibration?days=${days === "1" ? 7 : days}`).data;
  const exp = useApi<{ groups: { group: string; accounts: number; posts: number; avg_views: number; median_views: number; share_over_1000: number }[]; verdict: string }>("/api/stats/experiments").data;
  const rep = useApi<Report>(`/api/projects/report?days=${days}`).data;
  const t = data?.totals;
  const pct = (a: number, b: number) => (b ? `${Math.round((a / b) * 100)}%` : "—");
  return <>
    <PageHeader title="Статистика" hint="Сколько клипов собрано, сколько из них дошло до публикации и какие просмотры набрали. Просмотры подтягиваются из VK и YouTube раз в 15 минут."
      right={<Segmented value={days} onChange={setDays} options={[{ value: "1", label: "сутки" }, { value: "7", label: "7 дней" }, { value: "30", label: "30 дней" }]} />} />
    <Card className="mb-5 overflow-x-auto"><CardHeader title="Цели проектов: план и факт" hint="Факт за сутки — прирост просмотров постов за последние 24 часа. Расход: ИИ (судья и заголовки) плюс прочие расходы проекта, заданные в «Проектах». Просмотры TikTok нужно вносить в «Публикациях»: сам DeadSouls их не отдаёт." />
      <table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted"><th className="px-4 py-2">Проект</th><th>Цель в сутки</th><th>Факт за 24 ч</th><th>Постов</th><th>Просмотры</th><th>На пост</th><th>Динамика</th><th>Расход</th><th>1000 просмотров</th></tr></thead>
        <tbody>{rep?.projects.map((p) => <tr key={p.id} className="border-t border-line">
          <td className="px-4 py-2 font-medium">{p.name}</td>
          <td>{p.goal_views_day ? num(p.goal_views_day) : <span className="text-muted" title="Задайте цель в «Проектах»">не задана</span>}</td>
          <td><span className="tabular-nums font-semibold">{num(p.gain_24h)}</span>{p.goal_pct != null && <span className={`ml-2 text-xs ${p.goal_pct >= 100 ? "text-ok" : p.goal_pct >= 50 ? "text-warn" : "text-err"}`}>{p.goal_pct}%</span>}</td>
          <td className="tabular-nums">{p.posts}{p.posts_with_views < p.posts && <span className="ml-1 text-xs text-muted" title="Постов, по которым нет просмотров">({p.posts - p.posts_with_views} без цифр)</span>}</td>
          <td className="tabular-nums">{num(p.views)}</td><td className="tabular-nums">{num(p.avg_views)}</td>
          <td><Bars rows={p.daily} /></td>
          <td className="tabular-nums" title={`ИИ: ${num(p.ai_rub)} ₽ ($${p.ai_usd}) · прочие: ${num(p.fixed_rub)} ₽`}>{num(p.total_rub)} ₽{p.ai_budget_day ? <span className={`ml-1 text-xs ${p.ai_day_usd >= p.ai_budget_day ? "text-err" : "text-muted"}`}>сутки ${p.ai_day_usd} из ${p.ai_budget_day}</span> : null}</td>
          <td className="tabular-nums">{p.cost_per_1000_rub != null ? `${num(p.cost_per_1000_rub)} ₽` : <span className="text-muted" title="Нет просмотров">—</span>}</td></tr>)}
          {rep && !rep.projects.length && <tr><td colSpan={9} className="p-6 text-center text-muted">Нет проектов.</td></tr>}</tbody></table></Card>
    <Card className="mb-5"><CardHeader title="Эксперименты: группы аккаунтов" hint="Группу задаёте у аккаунта («Аккаунты» → раскрыть → «Группа эксперимента»). Сравниваются посты старше суток за 14 дней." />
      {exp && exp.groups.length > 0 && <table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted"><th className="px-4 py-2">Группа</th><th>Аккаунтов</th><th>Постов</th><th>Просмотров на пост</th><th>Медиана</th><th>Постов от 1000</th></tr></thead>
        <tbody>{exp.groups.map((g) => <tr key={g.group} className="border-t border-line"><td className="px-4 py-2 font-medium">{g.group}</td><td>{g.accounts}</td><td className="tabular-nums">{g.posts}</td><td className="tabular-nums font-semibold">{num(g.avg_views)}</td><td className="tabular-nums">{num(g.median_views)}</td><td className="tabular-nums">{Math.round(g.share_over_1000 * 100)}%</td></tr>)}</tbody></table>}
      <div className="border-t border-line px-4 py-2 text-sm text-muted">{exp?.verdict}</div></Card>
    <Card className="mb-5"><CardHeader title="Аудит оценки: почему клипы отсеиваются" hint="Показывает, строг ли судья и не теряем ли мы хорошие моменты на пороге детектора. Часть отсеянных моментов (контрольная выборка) всё равно оценивается судьёй, а вы можете отмечать любые клипы «хороший» или «слабый»." />
      <div className="grid gap-3 p-4 sm:grid-cols-4">
        <div><div className="text-xs text-muted">Оценено судьёй</div><div className="text-xl font-semibold tabular-nums">{audit?.judged ?? 0}</div><div className="text-[11px] text-muted">проходят пороги: {audit?.judge_pass_pct ?? "—"}%</div></div>
        <div><div className="text-xs text-muted">Контрольная выборка</div><div className="text-xl font-semibold tabular-nums">{audit?.shadow.n ?? 0}</div><div className="text-[11px] text-muted">отсечены детектором, прошли бы судью: {audit?.shadow.pass_pct ?? "—"}%</div></div>
        <div><div className="text-xs text-muted">Виральность (медиана / p90)</div><div className="text-xl font-semibold tabular-nums">{audit?.virality.p50 ?? "—"} / {audit?.virality.p90 ?? "—"}</div><div className="text-[11px] text-muted">порог {audit?.thresholds.virality}, хук от {audit?.thresholds.hook}</div></div>
        <div><div className="text-xs text-muted">Ваши отметки</div><div className="text-xl font-semibold tabular-nums">{(audit?.human.good ?? 0) + (audit?.human.bad ?? 0)}</div><div className="text-[11px] text-muted">хороших {audit?.human.good ?? 0}, слабых {audit?.human.bad ?? 0}</div></div>
      </div>
      {audit && audit.buckets.length > 0 && <table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted"><th className="px-4 py-2">Сигнал детектора</th><th>Оценено судьёй</th><th>Прошли бы пороги</th><th>Доля</th></tr></thead>
        <tbody>{audit.buckets.map((b) => <tr key={b.from} className="border-t border-line"><td className="px-4 py-2">{b.from}–{b.to ?? "…"}{b.to != null && b.to <= audit.thresholds.detector ? <span className="ml-2 text-xs text-muted">ниже порога {audit.thresholds.detector}</span> : null}</td><td className="tabular-nums">{b.judged}</td><td className="tabular-nums">{b.would_pass}</td><td className="tabular-nums">{b.pass_pct}%</td></tr>)}</tbody></table>}
      {audit && (audit.human.good + audit.human.bad) > 0 && <div className="border-t border-line px-4 py-2 text-sm text-muted">Из отмеченных вами хорошими судья пропустил {audit.human.good_judge_passed} и отверг {audit.human.good_judge_rejected}; из слабых пропустил {audit.human.bad_judge_passed} и отверг {audit.human.bad_judge_rejected}.</div>}
      {audit?.hints.map((h, i) => <div key={i} className="border-t border-line px-4 py-2 text-sm">{h}</div>)}
      {audit && audit.notes.length > 0 && <div className="border-t border-line px-4 py-3"><div className="mb-2 text-sm font-semibold">Ваши комментарии к клипам</div>
        <ul className="space-y-2 text-sm">{audit.notes.map((n) => <li key={n.id}><a className="text-accent hover:underline" href={`#/clips/${n.id}`}>#{n.id} {n.login}</a>
          <span className="ml-2 text-xs text-muted">{n.human === "good" ? "хороший" : n.human === "bad" ? "слабый" : "без оценки"} · судья {n.virality ?? "—"}/хук {n.hook ?? "—"}</span><div>{n.note}</div></li>)}</ul></div>}</Card>
    <Card className="mb-5"><CardHeader title="Насколько судья угадывает просмотры" hint="Сравнение оценки ИИ-судьи с тем, сколько просмотров реально набрали посты (старше суток, с внесёнными цифрами). Если связи нет, оценка не помогает отбору, и критерии надо менять в профиле проекта." />
      <div className="grid gap-3 p-4 sm:grid-cols-4">
        <div><div className="text-xs text-muted">Постов в выборке</div><div className="text-xl font-semibold tabular-nums">{cal?.n ?? 0}</div></div>
        <div><div className="text-xs text-muted">Связь оценки и просмотров</div><div className="text-xl font-semibold tabular-nums">{cal?.correlation != null ? cal.correlation : "—"}</div><div className="text-[11px] text-muted">от −1 до 1, хорошо — от 0,3</div></div>
        {cal?.buckets.map((b) => <div key={b.label}><div className="text-xs text-muted">Оценка судьи {b.label}</div><div className="text-xl font-semibold tabular-nums">{b.avg_views != null ? num(b.avg_views) : "—"}</div><div className="text-[11px] text-muted">средние просмотры, постов: {b.posts}</div></div>)}
      </div>
      <div className="border-t border-line px-4 py-2 text-sm text-muted">{cal?.verdict}</div></Card>
    <div className="mb-5 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      <Stat label="Клипов собрано" value={num(t?.clips ?? 0)} />
      <Stat label="Опубликовано" value={num(t?.published ?? 0)} sub={`${pct(t?.published ?? 0, t?.clips ?? 0)} от собранных`} tone="ok" />
      <Stat label="Отклонено вручную" value={num(t?.rejected ?? 0)} />
      <Stat label="Отсеяно" value={num(t?.expired ?? 0)} sub="фильтры качества и просрочка без решения" />
    </div>
    <div className="grid gap-5 lg:grid-cols-2">
      <Card><CardHeader title="По стримерам" hint="Чьи клипы чаще доходят до публикации и набирают просмотры." />
        <div className="overflow-x-auto"><table className="w-full text-sm">
          <thead><tr className="text-left text-xs text-muted"><th className="px-4 py-2">Стример</th><th>Клипов</th><th>Опубл.</th><th>Отклон.</th><th>Отсеяно</th><th>Ср. балл</th><th className="pr-4 text-right">Просмотры</th></tr></thead>
          <tbody>{data?.by_streamer.map((r) => <tr key={r.login} className="border-t border-line"><td className="px-4 py-2 font-medium">{r.login}</td><td>{r.clips}</td><td className="text-ok">{r.published}</td><td>{r.rejected}</td><td className="text-muted">{r.expired}</td><td>{r.avg_score ?? "—"}</td><td className="pr-4 text-right tabular-nums">{num(r.views)}</td></tr>)}</tbody>
        </table>{data && !data.by_streamer.length && <div className="p-6 text-center text-sm text-muted">За этот период клипов нет.</div>}</div></Card>
      <Card><CardHeader title="По площадкам" hint="Сколько постов ушло и сколько просмотров они дали." />
        <div className="divide-y divide-line">{data?.by_target.map((r) => <div key={r.id} className="flex items-center gap-3 px-4 py-2.5 text-sm">
          <span className="flex-1 font-medium">{r.name}</span><Badge>{KIND_LABEL[r.kind]}</Badge><span className="w-24 text-right">{r.posts} постов</span>
          <span className="w-28 text-right tabular-nums">{num(r.views)} просм.</span>{r.errors ? <Badge tone="err">{r.errors} ошибок</Badge> : null}</div>)}
          {data && !data.by_target.length && <div className="p-6 text-center text-sm text-muted">Постов ещё не было: подключите площадку и опубликуйте первые клипы.</div>}</div></Card>
    </div>
    <div className="mt-5 grid gap-5 lg:grid-cols-2">
      <Card><CardHeader title="Какой заголовок заходит лучше" hint="Один клип выходит с разными заголовками на разных аккаунтах. «Исходный» — главный вариант, остальные — запасные от судьи. Нужно хотя бы 20–30 постов с просмотрами." />
        <div className="divide-y divide-line">{ins.data?.variants.map((v) => <div key={v.key} className="flex items-center gap-3 px-4 py-2 text-sm"><span className="flex-1">{v.key === 0 ? "Исходный" : `Вариант ${v.key + 1}`}</span><span className="text-muted">{v.posts} постов</span><span className="w-28 text-right tabular-nums font-semibold">{num(v.avg_views)} просм.</span></div>)}
          {ins.data && !ins.data.variants.length && <div className="p-6 text-center text-sm text-muted">Пока нет постов с просмотрами. Внесите просмотры в «Публикациях» или подключите площадки.</div>}</div></Card>
      <Card><CardHeader title="В какие часы лучше выкладывать (МСК)" hint="Средние просмотры по часу выхода. Выводы имеют смысл, когда набралось хотя бы 50 постов." />
        <div className="divide-y divide-line">{ins.data?.hours.sort((a, b) => b.avg_views - a.avg_views).slice(0, 8).map((h) => <div key={h.key} className="flex items-center gap-3 px-4 py-2 text-sm"><span className="w-16 tabular-nums">{String(h.key).padStart(2, "0")}:00</span><span className="flex-1 text-muted">{h.posts} постов</span><span className="tabular-nums font-semibold">{num(h.avg_views)} просм.</span></div>)}
          {ins.data && !ins.data.hours.length && <div className="p-6 text-center text-sm text-muted">Пока нет данных.</div>}</div></Card>
    </div>
    <Card className="mt-5"><CardHeader title="Лучшие посты" hint="Топ по просмотрам за период." />
      <div className="divide-y divide-line">{data?.top.map((r) => <div key={r.id} className="flex items-center gap-3 px-4 py-2 text-sm">
        <span className="w-20 tabular-nums font-semibold">{num(r.views)}</span><span className="min-w-0 flex-1 truncate">{r.title}</span><span className="text-muted">{r.login}</span><Badge>{KIND_LABEL[r.kind]}</Badge>
        <a href={r.url} target="_blank" className="text-accent"><ExternalLink className="size-4" /></a></div>)}
        {data && !data.top.length && <div className="p-6 text-center text-sm text-muted">Просмотры появятся через 15–30 минут после первых публикаций.</div>}</div></Card>
  </>;
}
