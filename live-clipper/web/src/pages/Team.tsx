import { useState } from "react";
import { Plus, UserCog } from "lucide-react";
import { ago, api, useApi } from "../api";
import { Badge, Button, Card, Field, Input, Modal, PageHeader, Select, useAction } from "../ui";

type U = { id: number; login: string; name: string; role: string; active: number; last_login_at: number | null };
const ROLE: Record<string, string> = { owner: "владелец", moderator: "модератор" };

export default function Team() {
  const users = useApi<U[]>("/api/users");
  const audit = useApi<any[]>("/api/audit?limit=100");
  const { busy, run } = useAction();
  const [open, setOpen] = useState(false);
  const [f, setF] = useState({ login: "", name: "", password: "", role: "moderator" });
  const create = () => run("add", () => api("/api/users", { body: f }), "Сотрудник добавлен").then((r) => { if (r) { setOpen(false); setF({ login: "", name: "", password: "", role: "moderator" }); users.reload(); } });
  const put = (u: U, body: any, ok: string) => run(`u${u.id}`, () => api(`/api/users/${u.id}`, { method: "PUT", body }), ok).then(users.reload);
  return <>
    <PageHeader title="Команда" hint="Владелец управляет площадками, проектами, ключами и настройками. Модератор смотрит клипы, правит текст, одобряет и отклоняет. Ключи площадок модератору не показываются."
      right={<Button variant="primary" icon={<Plus className="size-4" />} onClick={() => setOpen(true)}>Добавить сотрудника</Button>} />
    <Card className="mb-6 divide-y divide-line">
      {users.data?.map((u) => <div key={u.id} className="flex items-center gap-3 px-4 py-3">
        <UserCog className="size-5 text-muted" />
        <div className="flex-1"><div className="flex items-center gap-2 font-medium">{u.name} <span className="text-xs text-muted">@{u.login}</span>
          <Badge tone={u.role === "owner" ? "accent" : "muted"}>{ROLE[u.role]}</Badge>{!u.active && <Badge tone="err">отключён</Badge>}</div>
          <div className="text-xs text-muted">{u.last_login_at ? `вход ${ago(u.last_login_at)}` : "ещё не входил"}</div></div>
        <Select className="w-36" value={u.role} onChange={(e) => put(u, { role: e.target.value }, "Роль изменена")}><option value="moderator">модератор</option><option value="owner">владелец</option></Select>
        <Button size="sm" loading={busy === `u${u.id}`} onClick={() => { const p = prompt(`Новый пароль для ${u.login} (от 8 символов)`); if (p) put(u, { password: p }, "Пароль изменён"); }}>Сбросить пароль</Button>
        <Button size="sm" variant={u.active ? "danger" : "default"} onClick={() => put(u, { active: !u.active }, u.active ? "Отключён" : "Включён")}>{u.active ? "Отключить" : "Включить"}</Button>
      </div>)}
    </Card>
    <h2 className="mb-2 text-sm font-semibold">Журнал действий</h2>
    <Card className="divide-y divide-line text-sm">
      {audit.data?.map((a) => <div key={a.id} className="flex gap-3 px-4 py-1.5"><span className="w-28 shrink-0 text-xs text-muted">{ago(a.ts)}</span><span className="w-28 shrink-0 font-medium">{a.user_login}</span><span className="flex-1 truncate text-muted">{a.action}{a.detail ? ` · ${a.detail}` : ""}</span></div>)}
      {audit.data && !audit.data.length && <div className="px-4 py-6 text-center text-muted">Пока пусто</div>}
    </Card>
    <Modal open={open} onClose={() => setOpen(false)} title="Новый сотрудник">
      <div className="space-y-3">
        <Field label="Логин" hint="латиница, цифры, _ . -"><Input value={f.login} onChange={(e) => setF({ ...f, login: e.target.value })} /></Field>
        <Field label="Имя"><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
        <Field label="Пароль" hint="от 8 символов; сотрудник сможет сменить его сам"><Input type="password" autoComplete="new-password" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} /></Field>
        <Field label="Роль"><Select value={f.role} onChange={(e) => setF({ ...f, role: e.target.value })}><option value="moderator">модератор</option><option value="owner">владелец</option></Select></Field>
        <Button variant="primary" className="w-full" loading={busy === "add"} onClick={create}>Создать</Button>
      </div>
    </Modal>
  </>;
}
