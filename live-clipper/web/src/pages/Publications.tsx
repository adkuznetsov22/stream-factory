import { useState } from "react";
import { Link } from "react-router-dom";
import { ExternalLink, RotateCcw, Send, Trash2 } from "lucide-react";
import { KIND_LABEL, ago, api, getProject, num, useApi, type Kind } from "../api";
import { Badge, Button, Card, Empty, PageHeader, Select, useAction, type Tone } from "../ui";

const ST: Record<string, [string, Tone]> = { queued: ["в очереди", "warn"], publishing: ["загружается", "info"], done: ["опубликован", "ok"], error: ["ошибка", "err"], deleted: ["удалён с площадки", "muted"] };

export default function Publications() {
  const [target, setTarget] = useState(0); const [status, setStatus] = useState("");
  const targets = useApi<{ targets: any[] }>("/api/targets");
  const list = useApi<any[]>(`/api/publications?target_id=${target}&status_=${status}`);
  const [importOpen, setImportOpen] = useState(false); const [csv, setCsv] = useState(""); const [importResult, setImportResult] = useState<any>(null);
  const { busy, run } = useAction();
  const importCsv = async () => { try { const r = await api<any>("/api/publications/import-views", { body: { csv } }); setImportResult(r); list.reload(); } catch (e) { setImportResult({ error: (e as Error).message }); } };
  const STATE: Record<string, [string, Tone]> = { ready: ["готова к посту", "ok"], publishing: ["идёт загрузка", "info"], manual: ["ждёт ручной отправки", "muted"], waiting: ["ждёт подходящий клип", "warn"],
    interval: ["пауза между постами", "warn"], limit: ["дневной лимит", "warn"], quiet: ["тихие часы", "muted"], paused: ["вся публикация на паузе", "warn"], off: ["выключена", "muted"] };
  const when = (at: number | null) => at ? new Date(at * 1000).toLocaleTimeString("ru", { hour: "2-digit", minute: "2-digit" }) : null;
  return <>

    <PageHeader title="Публикации" hint="Каждый пост на каждой площадке: статус, ссылка, просмотры. Просмотры обновляются раз в 15 минут для VK и YouTube; Telegram Bot API просмотры не отдаёт."
      right={<div className="flex gap-2"><a href={`/api/publications/views-template.csv${getProject() ? `?project=${getProject()}` : ""}`} download><Button size="sm" variant="ghost">Скачать список для просмотров</Button></a><Button size="sm" variant="ghost" onClick={() => setImportOpen(true)}>Импорт просмотров (CSV)</Button>
        <Select className="w-44" value={target} onChange={(e) => setTarget(+e.target.value)}><option value={0}>все площадки</option>{targets.data?.targets.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}</Select>
        <Select className="w-40" value={status} onChange={(e) => setStatus(e.target.value)}><option value="">все статусы</option>{Object.entries(ST).map(([k, v]) => <option key={k} value={k}>{v[0]}</option>)}</Select>
      </div>} />
    {(targets.data?.targets.length ?? 0) > 0 && <Card className="mb-5"><div className="border-b border-line px-4 py-2.5 text-sm font-semibold">Ближайшие публикации</div>
      <div className="divide-y divide-line">{!targets.data!.targets.some((t: any) => t.enabled) && <div className="px-4 py-3 text-sm text-muted">Нет включённых площадок: включите нужный аккаунт в разделе «Площадки».</div>}{targets.data!.targets.filter((t: any) => t.enabled).map((t: any) => { const st = STATE[t.plan.state] ?? [t.plan.state, "muted" as Tone];
        return <div key={t.id} className="flex flex-wrap items-center gap-3 px-4 py-2 text-sm"><span className="min-w-40 font-medium">{t.name}</span><Badge tone={st[1]}>{st[0]}</Badge>
          <span className="flex-1 text-muted">{t.plan.reason}{t.plan.queued ? ` · в очереди ${t.plan.queued}` : ""}</span>
          {t.plan.at && t.plan.at > Date.now() / 1000 + 30 ? <span className="tabular-nums">следующий пост в {when(t.plan.at)}</span> : null}
          <span className="text-muted">сегодня {t.plan.today} из {t.daily_limit}</span></div>; })}</div></Card>}
    <Card>
      {(list.data ?? []).length === 0 ? <Empty icon={<Send className="size-8" />} title="Публикаций пока нет">Они появятся, когда включённая площадка опубликует первый клип.</Empty> :
        <table className="w-full text-sm"><thead><tr className="border-b border-line text-left text-xs text-muted">
          <th className="px-4 py-2.5 font-medium">Клип</th><th className="font-medium">Площадка</th><th className="font-medium">Статус</th><th className="font-medium">Когда</th><th className="font-medium">Просмотры</th><th /></tr></thead>
          <tbody>{list.data!.map((p) => <tr key={p.id} className="border-b border-line last:border-0 hover:bg-panel2/50">
            <td className="px-4 py-2.5"><Link to={`/clips/${p.clip_id}`} className="flex items-center gap-3">
              {p.has_file ? <img src={`/media/${p.clip_id}/thumb.jpg`} className="h-12 w-7 rounded object-cover bg-black" /> : <div className="h-12 w-7 rounded bg-panel2" />}
              <div className="min-w-0"><div className="max-w-md truncate">{p.title ?? `#${p.clip_id}`}</div><div className="text-xs text-muted">{p.login} · ★ {p.score?.toFixed(1)}</div></div></Link></td>
            <td>{p.target_name ?? "удалена"} {p.kind && <Badge>{KIND_LABEL[p.kind as Kind]}</Badge>}</td>
            <td><Badge tone={ST[p.status]?.[1]}>{ST[p.status]?.[0] ?? p.status}</Badge>{p.error && <div className="mt-1 max-w-xs truncate text-xs text-err" title={p.error}>{p.error}</div>}</td>
            <td className="text-muted">{ago(p.done_at ?? p.created_at)}</td>
            <td className="tabular-nums">{p.kind === "telegram" ? <span className="text-muted" title="Telegram Bot API не отдаёт просмотры">—</span>
              : p.status === "done" ? <input defaultValue={p.views ?? ""} placeholder="0" title="Просмотры: впишите число и нажмите вне поля"
                className="w-24 rounded-lg border border-line bg-bg px-2 py-1 text-right text-xs" onBlur={(e) => { const v = parseInt(e.target.value, 10); if (v >= 0 && v !== p.views) run(`v${p.id}`, () => api(`/api/publications/${p.id}`, { method: "PATCH", body: { views: v } }), "Просмотры сохранены").then(list.reload); }} />
              : num(p.views)}</td>
            <td className="pr-4 text-right"><div className="flex justify-end gap-1">
              {p.kind === "tiktok_bridge" && (p.status === "queued" || p.status === "publishing") && <Button size="sm" variant="ghost" loading={busy === `c${p.id}`} onClick={() => run(`c${p.id}`, () => api(`/api/publications/${p.id}/bridge-cancel`, { body: {} }), "Отмена передана мосту").then(() => list.reload())}>отменить</Button>}
              {p.url && <a href={p.url} target="_blank"><Button size="sm" variant="ghost" icon={<ExternalLink className="size-3.5" />}>открыть</Button></a>}
              {p.status === "error" && <Button size="sm" icon={<RotateCcw className="size-3.5" />} loading={busy === `r${p.id}`} onClick={() => run(`r${p.id}`, () => api(`/api/publications/${p.id}/retry`, { body: {} }), "Поставлено на повтор").then(list.reload)}>повторить</Button>}
              {["done", "queued", "error"].includes(p.status) && <Button size="sm" variant="ghost" icon={<Trash2 className="size-3.5" />} loading={busy === `d${p.id}`}
                onClick={() => confirm(p.status === "done" ? "Удалить пост с площадки?" : "Убрать из очереди?") && run(`d${p.id}`, () => api(`/api/publications/${p.id}`, { method: "DELETE" }), "Готово").then(list.reload)} />}
            </div></td></tr>)}</tbody></table>}
    </Card>
    {importOpen && <div className="fixed inset-0 z-50 grid place-items-center bg-black/60 p-4" onClick={() => setImportOpen(false)}>
      <div className="w-full max-w-lg rounded-xl border border-line bg-panel p-5" onClick={(e) => e.stopPropagation()}>
        <h3 className="mb-2 font-semibold">Импорт просмотров из CSV</h3>
        <p className="mb-3 text-xs text-muted">Одна строка на ролик: <code>ID публикации, просмотры</code> или <code>ссылка на пост, просмотры</code>. ID публикации виден в адресе API, ссылку можно вписать у поста. Проще всего: скачайте «список для просмотров», впишите цифры во вторую колонку и вставьте файл сюда целиком.</p>
        <textarea className="mb-3 h-40 w-full rounded-lg border border-line bg-bg p-3 font-mono text-xs" placeholder={"12,1540\nhttps://www.tiktok.com/@acc/video/123,890"} value={csv} onChange={(e) => setCsv(e.target.value)} />
        {importResult && <div className="mb-3 rounded-lg bg-panel2 p-3 text-xs">{importResult.error ? <span className="text-err">{importResult.error}</span>
          : <>Обновлено: {importResult.updated}{importResult.not_found?.length ? <span className="text-warn"> · не найдено: {importResult.not_found.join(", ")}</span> : null}</>}</div>}
        <div className="flex justify-end gap-2"><Button variant="ghost" onClick={() => setImportOpen(false)}>Закрыть</Button><Button variant="primary" disabled={!csv.trim()} onClick={importCsv}>Импортировать</Button></div>
      </div>
    </div>}
  </>;
}
