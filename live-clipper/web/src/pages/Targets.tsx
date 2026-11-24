import { useState } from "react";
import { CheckCircle2, Plus, Send, ShieldCheck, Trash2, XCircle, Zap } from "lucide-react";
import { KIND_LABEL, ago, api, clock, getProject, useApi, type Kind } from "../api";
import PolicyEditor from "./Policy";
import { Badge, Button, Card, CardHeader, Empty, Field, Input, PageHeader, Segmented, Select, Textarea, Toggle, cx, useAction } from "../ui";

const LABEL: Record<string, [string, string]> = {
  account_id: ["ID аккаунта в DeadSouls", "из GET /accounts локального API DeadSouls; один аккаунт — одна площадка, лимиты у каждой свои"],
  bot_token: ["Токен бота", "@BotFather → /newbot → скопировать токен"], chat_id: ["Канал", "@username канала или числовой id -100…; бот должен быть админом с правом «Публикация сообщений»"],
  access_token: ["Токен VK", "права video, wall, groups, offline; аккаунт — админ сообщества"], group_id: ["ID сообщества", "цифры из адреса club123456"],
  client_id: ["OAuth Client ID", "Google Cloud → APIs & Services → Credentials"], client_secret: ["OAuth Client Secret", ""],
  refresh_token: ["Refresh token", "скрипт youtube_token.py: права youtube.upload и youtube (для удаления постов и просмотров)"], privacy: ["Видимость", "public, unlisted или private"],
};
const HELP: Record<Kind, string> = {
  telegram: "1) Создайте бота в @BotFather. 2) Добавьте его в канал администратором с правом «Публикация сообщений». 3) Вставьте токен и @канал, нажмите «Проверить».",
  vk: "1) Сообщество с включёнными разделами «Видео» и «Клипы». 2) Токен админа сообщества с правами video, wall, groups, offline. 3) ID сообщества — цифры из club123456.",
  tiktok_bridge: "Публикует локальный мост (bridge/deadsouls_bridge.py на компьютере с DeadSouls), только загрузка роликов. Один клип уходит на один аккаунт один раз. Суточный лимит, паузы и тихие часы задаются у каждого аккаунта отдельно. Прогрев не используется.",
  youtube: "1) Проект в Google Cloud с YouTube Data API v3, экран согласия External, ваша почта в Test users. 2) OAuth-клиент типа Desktop app. 3) Refresh token получите скриптом youtube_token.py (инструкция в docs/TESTING.md). В режиме Testing токен живёт 7 дней. Квота: 100 загрузок в сутки на проект.",
};
const hours = Array.from({ length: 24 }, (_, i) => i);

function TargetCard({ t, fields, meta, onChange, defaultOpen = true }: { t: any; fields: string[]; meta: any; onChange: () => void; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  const [f, setF] = useState<any>({ ...t, config: { ...t.config }, caption: t.caption ?? "" });
  const [res, setRes] = useState<{ ok: boolean; message: string } | null>(t.check_message ? { ok: !!t.check_ok, message: t.check_message } : null);
  const { busy, run } = useAction();
  const body = () => ({ name: f.name, mode: f.mode, daily_limit: +f.daily_limit, min_score: +f.min_score, min_interval_min: +f.min_interval_min,
    caption: f.caption || null, quiet_from: f.quiet_from ?? null, quiet_to: f.quiet_to ?? null, niche: f.niche || null, config: f.config, policy: f.policy });
  const save = (extra: any = {}) => run("save", () => api(`/api/targets/${t.id}`, { method: "PUT", body: { ...body(), ...extra } }), "Сохранено").then((r) => r && onChange());
  const check = (kind: "check" | "test") => run(kind, async () => { await api(`/api/targets/${t.id}`, { method: "PUT", body: body() }); return api<any>(`/api/targets/${t.id}/${kind}`, { body: {} }); }).then((r) => { if (r) { setRes(r); onChange(); } });
  const quiet = f.quiet_from != null && f.quiet_to != null && f.quiet_from !== f.quiet_to;
  return <Card className={cx("overflow-hidden", !open && "[&>:not(:first-child)]:hidden")}>
    <div className="flex items-center gap-3 border-b border-line px-4 py-3">
      <div className="flex-1 cursor-pointer select-none" onClick={() => setOpen(!open)} title={open ? "Свернуть" : "Развернуть настройки"}><span className="float-left mr-2 mt-0.5 text-muted">{open ? "▾" : "▸"}</span><div className="flex items-center gap-2 font-semibold">{t.name}<Badge>{KIND_LABEL[t.kind as Kind]}</Badge>
        {t.check_ok === 1 ? <Badge tone="ok"><ShieldCheck className="size-3" />права проверены</Badge> : t.check_ok === 0 ? <Badge tone="err">проверка не пройдена</Badge> : <Badge tone="warn">не проверена</Badge>}</div>
        <div className="mt-0.5 text-xs text-muted">{t.plan.reason}{t.plan.at && t.plan.at > Date.now() / 1000 + 30 ? ` · следующий пост в ${clock(t.plan.at)}` : ""} · сегодня {t.plan.today} из {t.daily_limit}</div></div>
      <Toggle checked={!!t.enabled} disabled={busy === "save"} onChange={(v) => save({ enabled: v })} label={t.enabled ? "включена" : "выключена"} />
    </div>
    <div className="grid gap-5 p-4 lg:grid-cols-2">
      <div className="space-y-3">
        <div className="text-xs font-semibold uppercase tracking-wide text-muted">Подключение</div>
        <div className="rounded-lg bg-bg p-3 text-xs leading-relaxed text-muted">{HELP[t.kind as Kind]}</div>
        <Field label="Название в админке"><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
        {fields.map((k) => <Field key={k} label={LABEL[k]?.[0] ?? k} hint={LABEL[k]?.[1]}>
          {k === "privacy" ? <Select value={f.config[k] ?? "public"} onChange={(e) => setF({ ...f, config: { ...f.config, [k]: e.target.value } })}><option>public</option><option>unlisted</option><option>private</option></Select>
            : <Input value={f.config[k] ?? ""} autoComplete="off" onChange={(e) => setF({ ...f, config: { ...f.config, [k]: e.target.value } })} />}</Field>)}
        <div className="flex flex-wrap gap-2">
          <Button icon={<ShieldCheck className="size-4" />} loading={busy === "check"} onClick={() => check("check")}>Проверить права</Button>
          <Button icon={<Zap className="size-4" />} loading={busy === "test"} onClick={() => check("test")}>Тестовый пост</Button>
        </div>
        {res && <div className={`flex gap-2 rounded-lg p-3 text-sm ${res.ok ? "bg-ok/10 text-ok" : "bg-err/10 text-err"}`}>{res.ok ? <CheckCircle2 className="mt-0.5 size-4 shrink-0" /> : <XCircle className="mt-0.5 size-4 shrink-0" />}
          <div>{res.message}{t.checked_at && <div className="text-xs opacity-70">проверено {ago(t.checked_at)}</div>}</div></div>}
      </div>
      <div className="space-y-3">
        <div className="text-xs font-semibold uppercase tracking-wide text-muted">Правила публикации</div>
        <Field label="Режим"><Segmented value={f.mode} onChange={(v) => setF({ ...f, mode: v })} options={[{ value: "auto", label: "Авто" }, { value: "manual", label: "На одобрении" }]} /></Field>
        <div className="text-xs text-muted">{f.mode === "auto" ? "Сервис сам выбирает самый сильный свежий клип, который проходит порог, и публикует с учётом лимита и паузы. Клипы, отправленные вручную, тоже уходят." : "Публикуются только клипы, отправленные кнопкой «Опубликовать» во вкладке «Клипы»."}</div>
        <div className="grid grid-cols-3 gap-3">
          <Field label="Мин. балл"><Input type="number" step={0.5} value={f.min_score} onChange={(e) => setF({ ...f, min_score: e.target.value })} /></Field>
          <Field label="Постов в сутки"><Input type="number" value={f.daily_limit} onChange={(e) => setF({ ...f, daily_limit: e.target.value })} /></Field>
          <Field label="Пауза, мин"><Input type="number" value={f.min_interval_min} onChange={(e) => setF({ ...f, min_interval_min: e.target.value })} /></Field>
        </div>
        <Field label="Ниша аккаунта" hint="Ники стримеров через запятую. Аккаунт берёт только их клипы (и в карусели, и в авто). Пусто: любые клипы проекта. Аккаунты с одной темой растут лучше.">
          <Input value={f.niche ?? ""} placeholder="strogo, bysl4m" onChange={(e) => setF({ ...f, niche: e.target.value })} /></Field>
        <Field label="Тихие часы (по Москве)" hint="В это время посты не выходят, клипы копятся.">
          <div className="flex items-center gap-2"><Toggle checked={quiet} onChange={(v) => setF({ ...f, quiet_from: v ? 2 : null, quiet_to: v ? 8 : null })} />
            {quiet && <><Select className="w-24" value={f.quiet_from} onChange={(e) => setF({ ...f, quiet_from: +e.target.value })}>{hours.map((h) => <option key={h} value={h}>с {h}:00</option>)}</Select>
              <Select className="w-24" value={f.quiet_to} onChange={(e) => setF({ ...f, quiet_to: +e.target.value })}>{hours.map((h) => <option key={h} value={h}>до {h}:00</option>)}</Select></>}</div></Field>
        <Field label="Шаблон подписи" hint="{title} {description} {streamer} {link} {hashtags}. Пусто — шаблон по умолчанию.">
          <Textarea rows={4} placeholder={t.default_caption} value={f.caption} onChange={(e) => setF({ ...f, caption: e.target.value })} /></Field>
      </div>
    </div>
    <div className="border-t border-line p-4">
      <div className="mb-3 text-xs font-semibold uppercase tracking-wide text-muted">Стратегия и безопасность контента</div>
      <PolicyEditor value={f.policy} meta={meta} onChange={(p) => setF({ ...f, policy: p })} />
    </div>
    <div className="flex gap-2 border-t border-line px-4 py-3">
      <Button variant="primary" loading={busy === "save"} onClick={() => save()}>Сохранить</Button><span className="flex-1" />
      <Button variant="ghost" icon={<Trash2 className="size-4" />} onClick={() => confirm(`Удалить площадку «${t.name}»?`) && run("del", () => api(`/api/targets/${t.id}`, { method: "DELETE" })).then(onChange)}>Удалить</Button>
    </div>
  </Card>;
}

export default function Targets() {
  const { data, reload } = useApi<any>("/api/targets"); const { run } = useAction();
  const defaults: Record<Kind, any> = { telegram: { daily_limit: 100, min_score: 8, min_interval_min: 5 }, vk: { daily_limit: 50, min_score: 9, min_interval_min: 10 }, youtube: { daily_limit: 6, min_score: 12, min_interval_min: 60 }, tiktok_bridge: { daily_limit: 2, min_score: 12, min_interval_min: 120 } };
  const add = (kind: Kind) => run("add", () => api("/api/targets", { body: { kind, name: KIND_LABEL[kind], mode: "auto", ...defaults[kind], config: {} } })).then(reload);
  const bridge = useApi<{ online: boolean; last_ping: number | null; health: any; bridges?: { id: string; online: boolean; accounts: number }[]; accounts: { id: string; name?: string; status?: string; accountGroup?: string; bridge?: string; target_id: number | null }[] }>("/api/bridge-info");
  const bridgeCard = bridge.data && (bridge.data.last_ping || bridge.data.accounts.length) ? <Card className="mb-5"><CardHeader title="Аккаунты DeadSouls"
    right={<div className="flex items-center gap-2">{(bridge.data.bridges?.length ?? 0) > 1
        ? bridge.data.bridges!.map((b) => <Badge key={b.id} tone={b.online ? "ok" : "err"} title={`${b.accounts} аккаунтов`}>{b.id}: {b.online ? "на связи" : "не на связи"}</Badge>)
        : <Badge tone={bridge.data.online ? "ok" : "err"}>{bridge.data.online ? "мост на связи" : "мост не на связи"}</Badge>}
      <Button size="sm" disabled={!bridge.data.accounts.some((a) => !a.target_id)} onClick={() => run("imp", () => api<{ created: number }>("/api/bridge-import", { body: getProject() ? { project_id: getProject() } : {} }), "Аккаунты добавлены как площадки (выключены)").then(() => { bridge.reload(); reload(); })}>Добавить все как площадки</Button></div>} />
    <div className="divide-y divide-line">{bridge.data.accounts.map((a) => <div key={a.id} className="flex items-center gap-3 px-4 py-2 text-sm"><span className="font-medium">{a.name || a.id}</span><span className="text-muted">{a.id}</span>
      {a.accountGroup && <Badge>{a.accountGroup}</Badge>}{(bridge.data?.bridges?.length ?? 0) > 1 && a.bridge && <Badge tone="muted" title="Компьютер, на котором работает этот аккаунт">ПК {a.bridge}</Badge>}<span className="flex-1" />{a.status && <Badge tone={/ok|active|ready/i.test(a.status) ? "ok" : "warn"}>{a.status}</Badge>}
      {a.target_id ? <Badge tone="info">площадка создана</Badge> : <Badge>нет площадки</Badge>}</div>)}
      {!bridge.data.accounts.length && <div className="p-4 text-sm text-muted">Мост на связи, но DeadSouls не вернул аккаунты: проверьте, что API включён и ключ верный.</div>}</div></Card> : null;
  return <>
    <PageHeader title="Площадки" hint="Площадка включается только после успешной проверки прав. Одна и та же платформа может быть подключена несколько раз (несколько каналов)."
      right={<div className="flex gap-2"><Button variant="ghost" onClick={async () => { if (!confirm("Создать новый токен моста? Старый перестанет работать.")) return; const r = await api<{ token: string }>("/api/bridge-token", { body: {} }); prompt("Токен моста: показан один раз, скопируйте и положите в CLIPPER_BRIDGE_TOKEN на компьютере с DeadSouls:", r.token); }}>Токен моста</Button>{(["telegram", "vk", "youtube", "tiktok_bridge"] as Kind[]).map((k) => <Button key={k} icon={<Plus className="size-4" />} onClick={() => add(k)}>{KIND_LABEL[k]}</Button>)}</div>} />
    {bridgeCard}
    {data && !data.targets.length && <Card><Empty icon={<Send className="size-8" />} title="Пока нет ни одной площадки">
      Клипы уже собираются и ждут в разделе «Клипы», но публиковать их некуда. Выберите, с чего начать: самый быстрый старт — Telegram (канал и бот за 2 минуты).
      <div className="mt-4 flex flex-wrap justify-center gap-2">{(["telegram", "vk", "youtube", "tiktok_bridge"] as Kind[]).map((k) => <Button key={k} variant={k === "telegram" ? "primary" : "default"} icon={<Plus className="size-4" />} onClick={() => add(k)}>{KIND_LABEL[k]}</Button>)}</div>
      <div className="mt-4 space-y-1.5 text-left text-xs">{(["telegram", "vk", "youtube", "tiktok_bridge"] as Kind[]).map((k) => <div key={k}><b>{KIND_LABEL[k]}.</b> {HELP[k]}</div>)}</div>
    </Empty></Card>}
    <div className="space-y-5">{data?.targets.map((t: any) => <TargetCard key={t.id + ":" + (t.checked_at ?? 0) + ":" + t.enabled} defaultOpen={data.targets.length <= 3} t={t} fields={data.fields[t.kind]} meta={data.policy} onChange={reload} />)}</div>
  </>;
}
