import { useState } from "react";
import { ExternalLink } from "lucide-react";
import { ago, getProject, num, useApi } from "../api";
import { Badge, Card, CardHeader, PageHeader, Segmented, Stat } from "../ui";

type Dim = { key: string; posts: number; avg: number | null; median: number | null; p90: number | null; hit_pct: number | null; vs_median: number | null; reliable: boolean };
type PostRow = { id: number; clip_id: number; title: string; login: string; account: string; url: string | null; views: number; v24: number | null; virality: number | null; hook: number | null; age_h: number };
type A = {
  metric: string; provisional: boolean; baseline_median: number | null; insights: string[];
  overview: { posts: number; with_data: number; coverage_pct: number | null; views_total: number; avg: number | null; median: number | null; p90: number | null; hit_pct: number | null; mature: number; hit_threshold: number };
  horizons: { hours: number; posts: number; avg: number | null; median: number | null; hit_pct: number | null }[];
  by_day: { day: string; posts: number; views: number }[];
  dims: Record<string, Dim[]>;
  accounts: { id: number; name: string; handle: string; state: string; followers: number | null; followers_week: number | null; likes: number | null; posts: number; avg: number | null; median: number | null; dead_pct: number | null; last_post: number | null }[];
  top: PostRow[]; bottom: PostRow[]; judge: { correlation: number | null; n: number };
  source: { provider: string; connected: boolean; last: { at: number | null; ok: boolean | null; message: string } };
};
const DIMS: [string, string][] = [["streamer", "Стример"], ["theme", "Тема"], ["hour", "Время"], ["weekday", "День недели"], ["hook", "Хук"], ["virality", "Оценка судьи"], ["duration", "Длительность"], ["ab", "Эксперимент длины"], ["credit", "Подпись в видео"], ["question", "Вопрос зрителям"], ["hook_type", "Тип хука"], ["variant", "Заголовок"], ["account", "Аккаунт"], ["project", "Проект"]];

function Chart({ rows }: { rows: { day: string; posts: number; views: number }[] }) {
  const max = Math.max(...rows.map((r) => r.views), 1);
  return <div className="flex h-32 items-end gap-1 px-4 pt-4">{rows.map((r) => <div key={r.day} className="flex flex-1 flex-col items-center gap-1" title={`${r.day}: ${r.posts} постов, ${num(r.views)} просмотров`}>
    <div className="w-full rounded-t bg-accent/70" style={{ height: `${Math.max(r.views / max * 100, 2)}%` }} /><span className="text-[10px] text-muted">{r.day.slice(5)}</span></div>)}</div>;
}

export default function Analytics() {
  const [days, setDays] = useState("14"); const [dim, setDim] = useState("streamer");
  const { data: a } = useApi<A>(`/api/analytics?days=${days}&project=${getProject() || 0}`);
  if (!a) return null;
  const o = a.overview; const rows = a.dims[dim] ?? [];
  return <>
    <PageHeader title="Аналитика" hint="Что реально набрали посты и что это говорит о контенте, аккаунтах и оценке судьи. Данные приходят от внешнего поставщика по публичным страницам аккаунтов: возможны задержки и пропуски."
      right={<Segmented value={days} onChange={setDays} options={[{ value: "7", label: "7 дней" }, { value: "14", label: "14 дней" }, { value: "30", label: "30 дней" }]} />} />
    {!a.source.connected && <Card className="mb-4 border-warn/40 bg-warn/10 p-3 text-sm text-warn">Поставщик статистики не подключён: цифры берутся только из ручного ввода. Подключение: Настройки → «Статистика TikTok».</Card>}
    <div className="mb-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
      <Stat label="Постов в периоде" value={num(o.posts)} sub={`с цифрами: ${o.with_data} (${o.coverage_pct ?? 0}%)`} />
      <Stat label="Просмотров всего" value={num(o.views_total)} />
      <Stat label="Медиана на пост" value={num(o.median ?? 0)} sub={`среднее ${num(o.avg ?? 0)}, топ-10% от ${num(o.p90 ?? 0)}`} />
      <Stat label={`Постов от ${num(o.hit_threshold)}`} value={o.hit_pct != null ? `${o.hit_pct}%` : "—"} tone={(o.hit_pct ?? 0) >= 20 ? "ok" : undefined} />
      <Stat label="Созрели (старше суток)" value={o.mature} sub={a.provisional ? "мало: выводы предварительные" : "хватает для выводов"} tone={a.provisional ? "warn" : "ok"} />
    </div>
    {a.insights.length > 0 && <Card className="mb-4 p-4"><div className="mb-2 text-sm font-semibold">Что видно</div><ul className="space-y-1 text-sm">{a.insights.map((t, i) => <li key={i}>• {t}</li>)}</ul></Card>}
    <div className="mb-4 grid gap-4 lg:grid-cols-2">
      <Card><CardHeader title="Просмотры по дням публикации" hint="Сумма просмотров постов, вышедших в этот день (МСК)." />{a.by_day.length ? <Chart rows={a.by_day} /> : <div className="p-6 text-sm text-muted">Пока нет постов с цифрами.</div>}</Card>
      <Card><CardHeader title="Набор просмотров по времени после публикации" hint="Сколько в среднем и в медиане пост набирает за 1, 6, 24 и 72 часа. Считаются только достаточно старые посты." />
        <table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted"><th className="px-4 py-2">Через</th><th>Постов</th><th>Медиана</th><th>Среднее</th><th>От {num(o.hit_threshold)}</th></tr></thead>
          <tbody>{a.horizons.map((h) => <tr key={h.hours} className="border-t border-line"><td className="px-4 py-2">{h.hours} ч</td><td className="tabular-nums">{h.posts}</td><td className="tabular-nums">{h.median != null ? num(h.median) : "—"}</td><td className="tabular-nums">{h.avg != null ? num(h.avg) : "—"}</td><td className="tabular-nums">{h.hit_pct != null ? `${h.hit_pct}%` : "—"}</td></tr>)}</tbody></table></Card>
    </div>
    <Card className="mb-4"><CardHeader title="Что работает" hint={`Метрика: ${a.metric}. Медиана по всем постам: ${a.baseline_median != null ? num(a.baseline_median) : "—"}. Группы меньше 8 постов показаны серым: на них нельзя опираться.`} />
      <div className="border-b border-line px-4 py-2"><Segmented value={dim} onChange={setDim} options={DIMS.filter(([k]) => k in a.dims).map(([value, label]) => ({ value, label }))} /></div>
      {rows.length === 0 ? <div className="p-6 text-sm text-muted">Нет данных по этому срезу.</div> :
        <table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted"><th className="px-4 py-2">Группа</th><th>Постов</th><th>Медиана</th><th>Среднее</th><th>Топ-10%</th><th>От {num(o.hit_threshold)}</th><th>К общей медиане</th></tr></thead>
          <tbody>{rows.map((r) => <tr key={r.key} className={`border-t border-line ${r.reliable ? "" : "text-muted"}`}><td className="px-4 py-2 font-medium">{r.key}{!r.reliable && <Badge className="ml-2">мало данных</Badge>}</td>
            <td className="tabular-nums">{r.posts}</td><td className="tabular-nums">{r.median != null ? num(r.median) : "—"}</td><td className="tabular-nums">{r.avg != null ? num(r.avg) : "—"}</td><td className="tabular-nums">{r.p90 != null ? num(r.p90) : "—"}</td>
            <td className="tabular-nums">{r.hit_pct != null ? `${r.hit_pct}%` : "—"}</td><td className={`tabular-nums ${(r.vs_median ?? 1) >= 1.3 ? "text-ok" : (r.vs_median ?? 1) <= 0.7 ? "text-err" : ""}`}>{r.vs_median != null ? `×${r.vs_median}` : "—"}</td></tr>)}</tbody></table>}
    </Card>
    <Card className="mb-4"><CardHeader title="Аккаунты" hint="Рост самого аккаунта (подписчики за неделю) и как идут его посты. «Мёртвые» это посты, не набравшие и 100 просмотров: много таких может значить ограничение охватов." />
      <table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted"><th className="px-4 py-2">Аккаунт</th><th>Подписчики</th><th>За неделю</th><th>Постов</th><th>Медиана</th><th>Среднее</th><th>Мёртвых</th><th>Последний пост</th></tr></thead>
        <tbody>{a.accounts.map((r) => <tr key={r.id} className="border-t border-line"><td className="px-4 py-2 font-medium">@{r.handle}{r.state === "paused" && <Badge tone="warn" className="ml-2">пауза</Badge>}</td>
          <td className="tabular-nums">{r.followers != null ? num(r.followers) : "—"}</td><td className={`tabular-nums ${(r.followers_week ?? 0) > 0 ? "text-ok" : ""}`}>{r.followers_week != null ? (r.followers_week > 0 ? "+" : "") + r.followers_week : "—"}</td>
          <td className="tabular-nums">{r.posts}</td><td className="tabular-nums">{r.median != null ? num(r.median) : "—"}</td><td className="tabular-nums">{r.avg != null ? num(r.avg) : "—"}</td>
          <td className={`tabular-nums ${(r.dead_pct ?? 0) >= 50 ? "text-err" : ""}`}>{r.dead_pct != null ? `${r.dead_pct}%` : "—"}</td><td className="text-xs text-muted">{r.last_post ? ago(r.last_post) : "—"}</td></tr>)}</tbody></table></Card>
    <div className="mb-4 grid gap-4 lg:grid-cols-2">
      {([["Лучшие посты", a.top], ["Слабые посты", a.bottom]] as [string, PostRow[]][]).map(([title, list]) => <Card key={title}><CardHeader title={title} hint="Посты старше 6 часов." />
        {list.length === 0 ? <div className="p-6 text-sm text-muted">Пока нет.</div> : <ul>{list.map((p) => <li key={p.id} className="flex items-start gap-3 border-t border-line px-4 py-2.5 text-sm first:border-0">
          <div className="w-16 shrink-0 text-right font-semibold tabular-nums">{num(p.views)}</div>
          <div className="min-w-0 flex-1"><div className="line-clamp-2">{p.title}</div><div className="text-xs text-muted">@{p.account} · {p.login}{p.virality != null ? ` · судья ${p.virality}, хук ${p.hook}` : ""}</div></div>
          {p.url && <a href={p.url} target="_blank" rel="noreferrer" className="text-muted hover:text-fg"><ExternalLink className="size-4" /></a>}</li>)}</ul>}</Card>)}
    </div>
    <Card className="mb-8 p-4 text-sm"><div className="font-semibold">Оценка судьи против просмотров</div>
      <div className="mt-1 text-muted">{a.judge.correlation == null || a.judge.n < 20 ? `Нужно хотя бы 20 постов с цифрами (сейчас ${a.judge.n}).` : `Корреляция ${a.judge.correlation} по ${a.judge.n} постам: ${a.judge.correlation >= 0.3 ? "судья хорошо угадывает охваты" : a.judge.correlation >= 0.1 ? "связь слабая, критерии стоит пересмотреть" : "судья охваты не предсказывает"}.`}</div>
      <div className="mt-2 text-xs text-muted">Источник: {a.source.provider || "ручной ввод"}{a.source.last?.at ? `, обновлено ${ago(a.source.last.at)}` : ""}{a.source.last?.ok === false ? `, ошибка: ${a.source.last.message}` : ""}.</div></Card>
  </>;
}
