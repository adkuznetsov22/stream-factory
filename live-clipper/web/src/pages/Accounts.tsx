import { api, ago, KIND_LABEL, useApi, type Kind } from "../api";
import { Badge, Card, CardHeader, PageHeader, Select, useAction, type Tone } from "../ui";

type Acc = {
  id: number; name: string; project_id: number | null; kind: Kind; enabled: number; acct_state: string; note: string; error_streak: number; daily_limit: number;
  day: number; week: number; queued: number; remote_status: string | null; remote_group: string | null;
  last: { status: string; url: string | null; error: string | null; done_at: number | null } | null;
};
const STATES: Record<string, [string, Tone]> = { new: ["новый", "muted"], ready: ["в работе", "ok"], paused: ["на паузе", "warn"], limited: ["ограничен", "warn"], banned: ["заблокирован", "err"] };

export default function Accounts() {
  const { data, reload } = useApi<{ accounts: Acc[] }>("/api/accounts");
  const projects = useApi<{ id: number; name: string }[]>("/api/projects").data ?? [];
  const { run } = useAction();
  const set = (id: number, body: object) => run(`a${id}`, () => api(`/api/accounts/${id}`, { method: "PUT", body }), "Сохранено").then(reload);
  const rows = data?.accounts ?? [];
  const count = (s: string) => rows.filter((a) => a.acct_state === s).length;
  return <>
    <PageHeader title="Аккаунты" hint="Все аккаунты в одном месте: в каком состоянии, сколько выложено, что с последним постом. Паузу, ограничение или блокировку выставляете вы; аккаунт на паузе клипов не получает. После 3 ошибок подряд аккаунт встаёт на паузу сам." />
    <div className="mb-4 flex flex-wrap gap-2 text-xs">{Object.entries(STATES).map(([k, [label, tone]]) => <Badge key={k} tone={tone}>{label}: {count(k)}</Badge>)}</div>
    <Card><CardHeader title={`Аккаунты (${rows.length})`} />
      <div className="overflow-x-auto"><table className="w-full text-sm">
        <thead><tr className="text-left text-xs text-muted"><th className="px-4 py-2">Аккаунт</th><th>Проект</th><th>Состояние</th><th>Сутки / лимит</th><th>За 7 дней</th><th>В очереди</th><th>Последний пост</th><th>Заметка</th></tr></thead>
        <tbody>{rows.map((a) => <tr key={a.id} className="border-t border-line align-top">
          <td className="px-4 py-2"><div className="font-medium">{a.name}</div><div className="flex gap-1 text-[11px] text-muted"><Badge>{KIND_LABEL[a.kind]}</Badge>{a.remote_group && <Badge>{a.remote_group}</Badge>}{a.remote_status && <span>DeadSouls: {a.remote_status}</span>}{!a.enabled && <Badge>выключена</Badge>}</div></td>
          <td><Select className="h-8 w-36 text-xs" value={a.project_id ?? projects[0]?.id ?? ""} onChange={(e) => set(a.id, { project_id: +e.target.value })} title="Проект, в который публикует этот аккаунт">{projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</Select></td>
          <td><Select className="h-8 w-36 text-xs" value={a.acct_state} onChange={(e) => set(a.id, { acct_state: e.target.value })}>{Object.entries(STATES).map(([k, [label]]) => <option key={k} value={k}>{label}</option>)}</Select>
            {a.error_streak > 0 && <div className="mt-1 text-[11px] text-warn">ошибок подряд: {a.error_streak}</div>}</td>
          <td className="tabular-nums">{a.day} / {a.daily_limit}</td><td className="tabular-nums">{a.week}</td><td className="tabular-nums">{a.queued}</td>
          <td className="text-xs">{a.last ? <>{a.last.status === "done" ? <span className="text-ok">опубликовано</span> : <span className="text-err" title={a.last.error ?? ""}>ошибка</span>} · {ago(a.last.done_at ?? 0)}</> : <span className="text-muted">ещё не было</span>}</td>
          <td><input defaultValue={a.note} placeholder="заметка…" className="h-8 w-48 rounded-lg border border-line bg-bg px-2 text-xs" onBlur={(e) => e.target.value !== a.note && set(a.id, { note: e.target.value })} /></td>
        </tr>)}</tbody>
      </table>{data && !rows.length && <div className="p-6 text-center text-sm text-muted">Аккаунтов пока нет: добавьте площадки в разделе «Площадки».</div>}</div></Card>
  </>;
}
