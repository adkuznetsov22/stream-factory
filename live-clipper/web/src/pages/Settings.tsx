import { useEffect, useState } from "react";
import { X } from "lucide-react";
import { api, useApi } from "../api";
import { Button, Card, CardHeader, Field, Input, PageHeader, Select, Toggle, useAction } from "../ui";

function Tags({ value, onChange }: { value: string[]; onChange: (v: string[]) => void }) {
  const [t, setT] = useState("");
  const add = () => { const v = "#" + t.trim().replace(/^#/, ""); if (v.length > 1 && !value.includes(v)) onChange([...value, v]); setT(""); };
  return <div className="flex min-h-9 flex-wrap items-center gap-1.5 rounded-lg border border-line bg-bg px-2 py-1.5">
    {value.map((x) => <span key={x} className="inline-flex items-center gap-1 rounded bg-panel2 px-2 py-0.5 text-xs">{x}<button onClick={() => onChange(value.filter((y) => y !== x))}><X className="size-3" /></button></span>)}
    <input className="min-w-24 flex-1 bg-transparent text-sm outline-none" placeholder="добавить и Enter" value={t} onChange={(e) => setT(e.target.value)}
      onKeyDown={(e) => { if (e.key === "Enter" || e.key === ",") { e.preventDefault(); add(); } }} onBlur={add} />
  </div>;
}
export { Tags };


function StatsProvider({ f, set }: { f: any; set: (k: string) => (v: any) => void }) {
  const { data, reload } = useApi<any>("/api/stats-sync");
  const { busy, run } = useAction(); const [handle, setHandle] = useState(""); const [res, setRes] = useState<any>(null);
  const last = data?.last;
  return <Card><CardHeader title="Статистика TikTok: внешний поставщик" hint="У аккаунтов фермы нет официального доступа к статистике, поэтому просмотры берутся с публичной страницы аккаунта у стороннего сервиса. Это неофициальный источник: данные могут запаздывать и не содержать часть постов." />
    <div className="grid gap-4 p-4 sm:grid-cols-2">
      <Field label="Поставщик"><Select value={f.stats_provider ?? ""} onChange={(e) => set("stats_provider")(e.target.value)}><option value="">не подключён</option><option value="scrapecreators">ScrapeCreators (оплата за запросы, кредиты не сгорают)</option></Select></Field>
      <Field label="Ключ поставщика"><Input value={f.stats_api_key ?? ""} placeholder="ключ из кабинета поставщика" onChange={(e) => set("stats_api_key")(e.target.value || null)} /></Field>
      <Field label="Как часто обновлять, мин" hint="Чаще 15 минут нельзя. Каждое обновление это по одному запросу на аккаунт."><Input type="number" value={f.stats_interval_min ?? 180} onChange={(e) => set("stats_interval_min")(+e.target.value)} /></Field>
      <Field label="Лимит запросов в сутки" hint="Жёсткая защита от неожиданного счёта."><Input type="number" value={f.stats_daily_cap ?? 400} onChange={(e) => set("stats_daily_cap")(+e.target.value)} /></Field>
    </div>
    <div className="space-y-2 border-t border-line px-4 py-3 text-sm">
      {data?.connected ? <div className="text-muted">Аккаунтов под наблюдением: <b className="text-fg">{data.accounts}</b>, постов найдено в TikTok: <b className="text-fg">{data.matched}</b>. Ориентировочно {data.estimate_requests_day} запросов в сутки, около ${data.estimate_usd_month} в месяц; сегодня потрачено запросов: {data.requests_today} из {data.daily_cap}.</div>
        : <div className="text-muted">Выберите поставщика и вставьте ключ, затем сохраните настройки (кнопка вверху).</div>}
      {last?.at ? <div className={last.ok ? "text-ok" : "text-err"}>Последний запуск: {new Date(last.at * 1000).toLocaleTimeString("ru-RU")}, {last.message}; найдено новых постов {last.matched}, обновлено {last.updated}{last.rescued ? `, ошибочных у DeadSouls, но вышедших в TikTok: ${last.rescued}` : ""}.</div> : null}
      <div className="flex flex-wrap items-center gap-2">
        <Input className="w-56" placeholder="ник аккаунта для проверки" value={handle} onChange={(e) => setHandle(e.target.value)} />
        <Button size="sm" loading={busy === "chk"} disabled={!data?.connected || !handle.trim()} onClick={() => run("chk", () => api("/api/stats-sync/check", { body: { handle: handle.trim() } })).then((r) => setRes(r))}>Проверить ник</Button>
        <Button size="sm" loading={busy === "run"} disabled={!data?.connected} onClick={() => run("run", () => api("/api/stats-sync/run", { body: {} }), "Синхронизация выполнена").then(() => reload())}>Обновить сейчас</Button>
        {res && <span className={res.ok ? "text-ok" : "text-err"}>{res.ok ? `найден @${res.handle}: подписчиков ${res.followers}, видео ${res.videos}` : res.message}</span>}
      </div>
    </div></Card>;
}

export default function SettingsPage() {
  const { data, setData } = useApi<any>("/api/settings");
  const [f, setF] = useState<any>(null); const { busy, run } = useAction();
  useEffect(() => { data && setF(data); }, [data]);
  if (!f) return null;
  const set = (k: string) => (v: any) => setF({ ...f, [k]: v });
  const n = (k: string, step = 1) => <Input type="number" step={step} value={f[k]} onChange={(e) => set(k)(e.target.value === "" ? "" : +e.target.value)} />;
  const dirty = JSON.stringify(f) !== JSON.stringify(data);
  return <>
    <PageHeader title="Настройки" hint="Применяются сразу, без перезапуска."
      right={<Button variant="primary" disabled={!dirty} loading={busy === "s"} onClick={() => run("s", () => api("/api/settings", { method: "PUT", body: f }), "Настройки сохранены").then((r) => r && setData(r))}>Сохранить</Button>} />
    <div className="grid gap-5 xl:grid-cols-2">
      <Card><CardHeader title="Детектор моментов" hint="Балл = всплеск чата + половина всплеска звука относительно последних 5 минут этого стрима." />
        <div className="grid gap-4 p-4 sm:grid-cols-2">
          <Field label="Порог балла" hint="Ниже — больше клипов, выше — только самые яркие. Для каждого стримера можно поправить чувствительность.">{n("trigger_score", 0.5)}</Field>
          <Field label="Пауза между клипами одного стримера, с">{n("cooldown")}</Field>
          <Field label="Разогрев после старта записи, с" hint="Сколько копить базовую активность чата перед первым клипом.">{n("warmup_seconds")}</Field>
          <Field label="Задержка реакции чата, с" hint="Чат реагирует позже картинки.">{n("reaction_delay", 0.5)}</Field>
          <Field label="Секунд до момента">{n("clip_before")}</Field>
          <Field label="Секунд после момента">{n("clip_after")}</Field>
          <Field label="Окно поиска дублей, с" hint="Совместные стримы: один момент у двух стримеров публикуется один раз.">{n("dedup_window")}</Field>
          <Field label="Запас исходника для монтажа, с" hint="Сколько секунд вокруг клипа сохранять, чтобы можно было сдвинуть начало.">{n("source_padding")}</Field>
        </div></Card>
      <Card><CardHeader title="Ролик" />
        <div className="space-y-4 p-4">
          <Field label="Раскладка по умолчанию" hint="Для стримеров с отмеченной вебкой можно выбрать «вебка сверху» в их профиле."><Select value={f.layout} onChange={(e) => set("layout")(e.target.value)}>
            <option value="blur">геймплей по центру, размытый фон</option><option value="full">игра на весь экран</option><option value="wide">игра целиком, счёт и HUD видны</option><option value="facecam">вебка сверху, игра снизу</option></Select></Field>
          <div><Toggle checked={f.subtitles} onChange={set("subtitles")} label="Субтитры по речи стримера" /></div>
          <div><Toggle checked={f.mask_subtitles} onChange={set("mask_subtitles")} label="Скрывать мат в субтитрах (б***)" /></div>
          <div><Toggle checked={f.cold_open} onChange={set("cold_open")} label="Холодный старт: первые 3 секунды — кульминация" /></div>
          <div><Toggle checked={f.sfx} onChange={set("sfx")} label="Звуковое оформление: удар в начале и «свист» на склейке" /></div>
          <Field label="Хэштеги для всех площадок"><Tags value={f.hashtags} onChange={set("hashtags")} /></Field>
        </div></Card>
      <Card><CardHeader title="Видео-сканирование стримов" hint="Видеомодель смотрит эти стримы постоянно, независимо от чата, и находит моменты, которые детектор пропускает. Каждый просмотр около $0,005. Начните с 3–4 лучших стримов." />
        <div className="grid gap-4 p-4 sm:grid-cols-3">
          <Field label="Ники стримов через запятую"><Input value={(f.scan_logins ?? []).join(", ")} placeholder="strogo, bysl4m" onChange={(e) => set("scan_logins")(e.target.value.split(/[,\s]+/).map((x: string) => x.trim().toLowerCase()).filter(Boolean))} /></Field>
          <Field label="Как часто смотреть, с"><Input type="number" value={f.scan_interval_s ?? 45} onChange={(e) => set("scan_interval_s")(+e.target.value)} /></Field>
          <Field label="С какой оценки брать момент (0–100)"><Input type="number" value={f.scan_min_score ?? 55} onChange={(e) => set("scan_min_score")(+e.target.value)} /></Field>
        </div></Card>
      <StatsProvider f={f} set={set} />
      <Card><CardHeader title="Заголовки" hint="Без ключа заголовок собирается из речи стримера по шаблону. С ключом его пишет нейросеть по речи и чату." />
        <div className="grid gap-4 p-4 sm:grid-cols-2">
          <Field label="Ключ OpenRouter"><Input value={f.openrouter_api_key ?? ""} placeholder="sk-or-…" onChange={(e) => set("openrouter_api_key")(e.target.value || null)} /></Field>
          <Field label="Модель"><Input value={f.openrouter_model} onChange={(e) => set("openrouter_model")(e.target.value)} /></Field>
        </div></Card>
      <Card><CardHeader title="Публикация и хранение" />
        <div className="grid gap-4 p-4 sm:grid-cols-2">
          <Field label="Авто-режим берёт клипы не старше, мин" hint="Чтобы не выкладывать протухшее.">{n("max_publish_age_min")}</Field>
          <Field label="Хранить исходники для монтажа, ч">{n("retention_source_hours")}</Field>
          <Field label="Хранить неопубликованные клипы, ч">{n("retention_hours")}</Field>
          <Field label="Хранить опубликованные клипы, ч">{n("retention_published_hours")}</Field>
        </div></Card>
      <Card><CardHeader title="Очередь и рассылка" hint="Чтобы очередь на одобрение не копилась и один клип не уходил на все аккаунты разом." />
        <div className="grid gap-4 p-4 sm:grid-cols-2">
          <Field label="Клип без решения просрочивается через, мин" hint="После этого уходит во вкладку «Просрочены».">{n("review_ttl_min")}</Field>
          <Field label="Не собирать момент, если рендер ждал дольше, с" hint="Когда сервер не успевает, устаревшие моменты пропускаются.">{n("max_render_queue_sec")}</Field>
          <Field label="Автоотсев: не показывать клипы с оценкой судьи ниже" hint="Слабые клипы сразу уходят во «Просрочены» и не засоряют очередь. 0 — выключить. Работает только с ключом ИИ-судьи.">{n("auto_skip_virality")}</Field>
          <Field label="Минимальный балл детектора для обработки" hint="Моменты слабее отбрасываются сразу, до распознавания речи, судьи и рендера: экономит и сервер, и бюджет ИИ.">{n("process_min_score")}</Field>
          <Field label="Минимум слов речи в клипе" hint="Тихие моменты без комментариев почти не заходят. 0 — не проверять.">{n("min_speech_words")}</Field>
          <Field label="Минимальный хук по оценке судьи (из 10)" hint="Клипы со слабым началом не рендерятся.">{n("min_hook")}</Field>
          <Field label="Максимум площадок на один клип">{n("max_targets_per_clip")}</Field>
          <Field label="Интервал между постами одного клипа, мин">{n("clip_stagger_min")}</Field>
        </div></Card>
    </div>
  </>;
}
