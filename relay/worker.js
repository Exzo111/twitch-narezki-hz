// StreamClipper relay — общий Telegram-бот для всех пользователей StreamClipper.
// Работает на Cloudflare Workers (бесплатно). Токен бота хранится только здесь, в секретах Cloudflare.
//
// Нужно в настройках воркера:
//   секрет BOT_TOKEN      — токен бота от @BotFather
//   секрет WEBHOOK_SECRET — любая длинная случайная строка (пароль для настройки)
//   привязка D1 с именем DB — база для кодов и команд (таблицы создаются сами)
//
// «Сообщить о проблеме» — отдельный, второй бот:
//   секрет REPORT_BOT_TOKEN — токен второго бота от @BotFather (подключается сам, /setup для него не нужен)
//   переменная ADMIN_ID     — кому присылать сообщения: твой номер, второй бот скажет его по команде /id
//
// Как устроено:
//   человек пишет боту /start → бот выдаёт код SC-XXXX-XXXX → код вставляется в StreamClipper;
//   программа шлёт ролики на /tg/<метод> с этим кодом → воркер подставляет чат и пересылает в Telegram;
//   команды из чата (/cut, /status…) воркер складывает в очередь, программа забирает их с /poll.

const ALLOWED = new Set(["sendMessage", "sendVideo", "sendMediaGroup", "sendDocument"]);
const DAY_LIMIT = 400; // сколько отправок в сутки на один код (защита от злоупотреблений)
const ALPHA = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    try {
      await schema(env);
      await supportHook(url, env);
      if (url.pathname === "/tg" && req.method === "POST") return await telegramUpdate(req, env);
      if (url.pathname === "/tg2" && req.method === "POST") return await supportUpdate(req, env);
      if (url.pathname === "/setup") return await setup(url, env);
      if (url.pathname === "/info") return json({ ok: true, bot: await botName(env) });
      if (url.pathname === "/check") return await check(req, env);
      if (url.pathname === "/report" && req.method === "POST") return await report(req, env);
      if (url.pathname === "/report/file" && req.method === "POST") return await reportFile(req, env);
      if (url.pathname === "/poll") return await poll(req, env);
      if (url.pathname.startsWith("/tg/") && req.method === "POST") return await forward(req, env, url.pathname.slice(4));
      return new Response("StreamClipper relay работает", { headers: { "content-type": "text/plain; charset=utf-8" } });
    } catch (e) {
      return json({ ok: false, description: "relay: " + (e && e.message || e) }, 500);
    }
  },
};

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj), { status, headers: { "content-type": "application/json; charset=utf-8" } });
}

async function tg(env, method, body) {
  const r = await fetch(`https://api.telegram.org/bot${env.BOT_TOKEN}/${method}`, {
    method: "POST",
    ...(body instanceof FormData ? { body } : { headers: { "content-type": "application/json" }, body: JSON.stringify(body || {}) }),
  });
  return await r.json();
}

let _schemaReady = false;
async function schema(env) {
  if (_schemaReady) return;
  await env.DB.batch([
    env.DB.prepare("CREATE TABLE IF NOT EXISTS codes (code TEXT PRIMARY KEY, chat_id INTEGER NOT NULL, created INTEGER)"),
    env.DB.prepare("CREATE INDEX IF NOT EXISTS codes_chat ON codes(chat_id)"),
    env.DB.prepare("CREATE TABLE IF NOT EXISTS cmds (id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT, text TEXT, ts INTEGER)"),
    env.DB.prepare("CREATE TABLE IF NOT EXISTS usage (code TEXT, day TEXT, n INTEGER, PRIMARY KEY (code, day))"),
    // «Сообщить о проблеме»: сообщения, чьи они, какому сообщению в Telegram соответствуют, ответы для тех, кто ещё не открыл бота
    env.DB.prepare("CREATE TABLE IF NOT EXISTS reports (id INTEGER PRIMARY KEY AUTOINCREMENT, client TEXT, ip TEXT, ts INTEGER)"),
    env.DB.prepare("CREATE INDEX IF NOT EXISTS reports_client ON reports(client)"),
    env.DB.prepare("CREATE TABLE IF NOT EXISTS clients (client TEXT PRIMARY KEY, chat INTEGER)"),
    env.DB.prepare("CREATE INDEX IF NOT EXISTS clients_chat ON clients(chat)"),
    env.DB.prepare("CREATE TABLE IF NOT EXISTS links (chat INTEGER, msg INTEGER, report INTEGER, PRIMARY KEY (chat, msg))"),
    env.DB.prepare("CREATE TABLE IF NOT EXISTS pending (id INTEGER PRIMARY KEY AUTOINCREMENT, client TEXT, report INTEGER, msg TEXT, ts INTEGER)"),
    env.DB.prepare("CREATE TABLE IF NOT EXISTS bans (who TEXT PRIMARY KEY)"),
    env.DB.prepare("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)"),
  ]);
  _schemaReady = true;
}

function newCode() {
  const b = new Uint8Array(8);
  crypto.getRandomValues(b);
  const s = [...b].map((x) => ALPHA[x % ALPHA.length]).join("");
  return `SC-${s.slice(0, 4)}-${s.slice(4)}`;
}

async function codeFor(env, chatId, fresh = false) {
  if (!fresh) {
    const row = await env.DB.prepare("SELECT code FROM codes WHERE chat_id = ?").bind(chatId).first();
    if (row) return row.code;
  }
  await env.DB.prepare("DELETE FROM codes WHERE chat_id = ?").bind(chatId).run();
  const code = newCode();
  await env.DB.prepare("INSERT INTO codes (code, chat_id, created) VALUES (?, ?, ?)").bind(code, chatId, Date.now()).run();
  return code;
}

async function chatFor(env, code) {
  code = (code || "").trim().toUpperCase();
  if (!/^SC-[A-Z0-9]{4}-[A-Z0-9]{4}$/.test(code)) return null;
  const row = await env.DB.prepare("SELECT chat_id FROM codes WHERE code = ?").bind(code).first();
  return row ? { code, chat: row.chat_id } : null;
}

async function bump(env, code) {
  const day = new Date().toISOString().slice(0, 10);
  await env.DB.prepare("INSERT INTO usage (code, day, n) VALUES (?, ?, 1) ON CONFLICT(code, day) DO UPDATE SET n = n + 1")
    .bind(code, day).run();
  const row = await env.DB.prepare("SELECT n FROM usage WHERE code = ? AND day = ?").bind(code, day).first();
  return row ? row.n : 0;
}

const _bots = {};
async function botName(env) {
  if (_bots[env.BOT_TOKEN]) return _bots[env.BOT_TOKEN];
  const r = await tg(env, "getMe");
  if (r.ok) _bots[env.BOT_TOKEN] = r.result.username;
  return r.ok ? r.result.username : "";
}

// ---------- сообщения боту ----------
async function telegramUpdate(req, env) {
  if (req.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env.WEBHOOK_SECRET) return new Response("no", { status: 403 });
  const u = await req.json();
  const m = u.message || u.edited_message;
  if (!m || !m.chat || m.chat.type !== "private") return json({ ok: true });
  const chat = m.chat.id;
  const text = (m.text || "").trim();
  const cmd = text.split(/\s+/)[0].split("@")[0].toLowerCase();

  if (cmd === "/start" || cmd === "/code" || cmd === "/newcode") {
    const code = await codeFor(env, chat, cmd === "/newcode");
    await tg(env, "sendMessage", {
      chat_id: chat, parse_mode: "HTML",
      text: (cmd === "/newcode" ? "🔑 Новый код (старый больше не работает):\n\n" : "👋 Это бот StreamClipper — сюда будут приходить готовые ролики.\n\nТвой код:\n\n") +
        `<code>${code}</code>\n\nСкопируй его (нажми на код) и вставь в StreamClipper: <b>Настройки → Telegram → Код из бота</b>.\n\n` +
        "Код — как пароль: не показывай его никому. Сменить код: /newcode",
    });
    return json({ ok: true });
  }

  const row = await env.DB.prepare("SELECT code FROM codes WHERE chat_id = ?").bind(chat).first();
  if (!row) {
    await tg(env, "sendMessage", { chat_id: chat, text: "Сначала нажми /start — я выдам код для программы." });
    return json({ ok: true });
  }
  // всё остальное — команды для программы: /cut, /status, /stop, /last, /channels, /help или ссылка на стрим
  await env.DB.prepare("INSERT INTO cmds (code, text, ts) VALUES (?, ?, ?)").bind(row.code, text.slice(0, 500), Date.now()).run();
  await env.DB.prepare("DELETE FROM cmds WHERE ts < ?").bind(Date.now() - 24 * 3600 * 1000).run();
  return json({ ok: true });
}

// ---------- программа забирает команды ----------
async function poll(req, env) {
  const who = await chatFor(env, req.headers.get("X-SC-Code"));
  if (!who) return json({ ok: false, description: "Код не найден. Напиши боту /start и вставь новый код." }, 403);
  const rows = (await env.DB.prepare("SELECT id, text, ts FROM cmds WHERE code = ? ORDER BY id LIMIT 20").bind(who.code).all()).results || [];
  if (rows.length) await env.DB.prepare(`DELETE FROM cmds WHERE id IN (${rows.map(() => "?").join(",")})`).bind(...rows.map((r) => r.id)).run();
  return json({ ok: true, result: rows.filter((r) => Date.now() - r.ts < 30 * 60 * 1000).map((r) => r.text) });
}

async function check(req, env) {
  const who = await chatFor(env, req.headers.get("X-SC-Code"));
  if (!who) return json({ ok: false, description: "Код не найден. Напиши боту /start и вставь новый код." }, 403);
  return json({ ok: true, bot: await botName(env) });
}

// ---------- программа шлёт ролики и сообщения ----------
async function forward(req, env, method) {
  if (!ALLOWED.has(method)) return json({ ok: false, description: "метод не разрешён" }, 400);
  const who = await chatFor(env, req.headers.get("X-SC-Code"));
  if (!who) return json({ ok: false, description: "Код не найден. Напиши боту /start и вставь новый код." }, 403);
  if ((await bump(env, who.code)) > DAY_LIMIT) return json({ ok: false, description: "лимит отправок на сегодня исчерпан" }, 429);

  const ct = req.headers.get("content-type") || "";
  let body;
  if (ct.includes("multipart/form-data")) {
    const f = await req.formData();
    body = new FormData();
    for (const [k, v] of f.entries()) if (k !== "chat_id") body.append(k, v);
    body.append("chat_id", String(who.chat));
  } else if (ct.includes("application/json")) {
    body = { ...(await req.json()), chat_id: who.chat };
  } else {
    const p = new URLSearchParams(await req.text());
    body = Object.fromEntries(p.entries());
    body.chat_id = who.chat;
  }
  const r = await tg(env, method, body);
  return json(r, r.ok ? 200 : 400);
}

// ---------- «Сообщить о проблеме»: приходит создателю, он отвечает реплаем, ответ уходит человеку от имени бота ----------
// Всё это делает второй бот; support(env) — те же настройки, но с его токеном.
const support = (env) => ({ DB: env.DB, WEBHOOK_SECRET: env.WEBHOOK_SECRET, ADMIN_ID: env.ADMIN_ID, BOT_TOKEN: env.REPORT_BOT_TOKEN });

// второй бот подключается сам при первом же обращении к серверу после добавления токена
let _hooked = false;
async function supportHook(url, env) {
  if (_hooked || !env.REPORT_BOT_TOKEN || !env.WEBHOOK_SECRET || url.protocol !== "https:") return;
  const h = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(url.origin + env.REPORT_BOT_TOKEN + env.WEBHOOK_SECRET));
  const mark = [...new Uint8Array(h)].slice(0, 12).map((x) => x.toString(16).padStart(2, "0")).join("");
  const row = await env.DB.prepare("SELECT v FROM meta WHERE k = 'hook2'").first();
  if (!row || row.v !== mark) {
    const r = await tg(support(env), "setWebhook", { url: `${url.origin}/tg2`, secret_token: env.WEBHOOK_SECRET, allowed_updates: ["message"] });
    if (!r.ok) return;
    await env.DB.prepare("INSERT OR REPLACE INTO meta (k, v) VALUES ('hook2', ?)").bind(mark).run();
  }
  _hooked = true;
}

async function supportUpdate(req, env0) {
  if (!env0.WEBHOOK_SECRET || req.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env0.WEBHOOK_SECRET) return new Response("no", { status: 403 });
  const env = support(env0), m = (await req.json()).message;
  if (!m || !m.chat || m.chat.type !== "private") return json({ ok: true });
  const chat = m.chat.id, text = (m.text || "").trim();
  const from = /^\/start\s+r([a-f0-9]{32})$/.exec(text);
  if (from) await supportStart(env, chat, from[1]);
  else if (text === "/id") await tg(env, "sendMessage", { chat_id: chat, parse_mode: "HTML", text: `Твой номер: <code>${chat}</code>` });
  else if (!(await supportMessage(env, m)))
    await tg(env, "sendMessage", { chat_id: chat, text: isAdmin(env, chat) ? "Чтобы ответить человеку, сделай реплай на его сообщение."
      : "👋 Это поддержка StreamClipper. Напиши, что случилось, можно со скриншотом: создатель программы ответит прямо здесь." });
  return json({ ok: true });
}

const isAdmin = (env, chat) => !!env.ADMIN_ID && String(chat) === String(env.ADMIN_ID).trim();
const link = (env, chat, msg, report) =>
  env.DB.prepare("INSERT OR REPLACE INTO links (chat, msg, report) VALUES (?, ?, ?)").bind(chat, msg, report).run();

async function ipMark(req, env) { // вместо адреса храним его отпечаток
  const h = await crypto.subtle.digest("SHA-256", new TextEncoder().encode((req.headers.get("cf-connecting-ip") || "") + env.WEBHOOK_SECRET));
  return "ip:" + [...new Uint8Array(h)].slice(0, 8).map((x) => x.toString(16).padStart(2, "0")).join("");
}

async function report(req, env0) {
  const env = support(env0);
  if (!env.ADMIN_ID || !env.BOT_TOKEN) return json({ ok: false, description: "приём сообщений ещё не настроен" }, 503);
  const f = await req.formData();
  const client = String(f.get("client") || ""), text = String(f.get("text") || "").trim(), info = String(f.get("info") || "").slice(0, 400);
  if (!/^[a-f0-9]{32}$/.test(client) || !text) return json({ ok: false, description: "пустое сообщение" }, 400);
  const ip = await ipMark(req, env);
  if (await env.DB.prepare("SELECT 1 FROM bans WHERE who IN (?, ?)").bind(client, ip).first())
    return json({ ok: false, description: "создатель программы отключил приём сообщений от тебя" }, 403);
  const known = await env.DB.prepare("SELECT chat FROM clients WHERE client = ?").bind(client).first();
  const id = (await env.DB.prepare("INSERT INTO reports (client, ip, ts) VALUES (?, ?, ?)").bind(client, ip, Date.now()).run()).meta.last_row_id;

  const parts = `🐞 Сообщение о проблеме №${id}\n\n${text}\n\n💻 ${info}\n↩️ Ответь на это сообщение, и человек получит ответ от бота`.match(/[\s\S]{1,4000}/g).slice(0, 30);
  for (const t of parts) {
    const r = await tg(env, "sendMessage", { chat_id: env.ADMIN_ID, text: t, link_preview_options: { is_disabled: true } });
    if (!r.ok) return json({ ok: false, description: "Telegram не принял сообщение: " + r.description }, 502);
    await link(env, Number(env.ADMIN_ID), r.result.message_id, id);
  }
  return json({ ok: true, result: { report: id, chat: !!known, bot: await botName(env) } });
}

// файлы идут отдельно, по одному: так их может быть сколько угодно
async function reportFile(req, env0) {
  const env = support(env0);
  const f = await req.formData(), id = Number(f.get("report")), file = f.get("file");
  const row = await env.DB.prepare("SELECT id FROM reports WHERE id = ? AND client = ? AND ts > ?")
    .bind(id || 0, String(f.get("client") || ""), Date.now() - 3600 * 1000).first();
  if (!row || !file || typeof file === "string") return json({ ok: false, description: "сообщение не найдено" }, 404);
  const send = (method, field) => {
    const b = new FormData();
    b.append("chat_id", String(env.ADMIN_ID).trim());
    b.append("caption", `к сообщению №${id}`);
    b.append(field, file, file.name || "file");
    return tg(env, method, b);
  };
  let r = await (file.type.startsWith("image/") ? send("sendPhoto", "photo") : send("sendDocument", "document"));
  if (!r.ok && r.error_code === 429) return json({ ok: false, description: "подожди", wait: (r.parameters || {}).retry_after || 5 }, 429);
  if (!r.ok && file.type.startsWith("image/")) r = await send("sendDocument", "document"); // слишком длинная картинка и т.п.
  if (!r.ok) return json({ ok: false, description: r.description }, 502);
  await link(env, Number(env.ADMIN_ID), r.result.message_id, id);
  return json({ ok: true, result: {} });
}

// копия сообщения m из одного чата в другой, с заголовком
async function pass(env, m, to, head, report) {
  let r;
  if (m.text && m.text.length < 3800) {
    r = await tg(env, "sendMessage", { chat_id: to, text: `${head}\n\n${m.text}` });
  } else {
    r = await tg(env, "sendMessage", { chat_id: to, text: head });
    if (r.ok) {
      await link(env, to, r.result.message_id, report);
      r = await tg(env, "copyMessage", { chat_id: to, from_chat_id: m.chat.id, message_id: m.message_id });
    }
  }
  if (r.ok) await link(env, to, r.result.message_id, report);
  return r.ok;
}
const FROM_ADMIN = "💬 Ответ создателя StreamClipper:";

// true — сообщение относится к переписке о проблеме и уже обработано
async function supportMessage(env, m) {
  const chat = m.chat.id, text = (m.text || "").trim();
  const re = m.reply_to_message && (await env.DB.prepare(
    "SELECT r.id, r.client, r.ip, c.chat FROM links l JOIN reports r ON r.id = l.report LEFT JOIN clients c ON c.client = r.client WHERE l.chat = ? AND l.msg = ?")
    .bind(chat, m.reply_to_message.message_id).first());
  const say = async (t) => { // на ответ бота тоже можно сделать реплай
    const r = await tg(env, "sendMessage", { chat_id: chat, text: t, reply_parameters: { message_id: m.message_id } });
    if (r.ok && re) await link(env, chat, r.result.message_id, re.id);
  };

  if (isAdmin(env, chat)) {
    if (!re) return false;
    if (text === "/ban" || text === "/unban") {
      for (const w of [re.client, re.ip])
        await env.DB.prepare(text === "/ban" ? "INSERT OR IGNORE INTO bans (who) VALUES (?)" : "DELETE FROM bans WHERE who = ?").bind(w).run();
      await say(text === "/ban" ? "🚫 Больше не буду принимать сообщения от этого человека. Вернуть: ответь /unban" : "✅ Снова принимаю сообщения от этого человека");
    } else if (!re.chat) {
      await env.DB.prepare("INSERT INTO pending (client, report, msg, ts) VALUES (?, ?, ?, ?)").bind(re.client, re.id, JSON.stringify({
        text: m.text, message_id: m.message_id, chat: { id: chat } }), Date.now()).run();
      await say("⏳ Человек ещё не открыл бота. Ответ придёт ему, как только он нажмёт Start.");
    } else if (await pass(env, m, re.chat, FROM_ADMIN, re.id)) {
      const ok = await tg(env, "setMessageReaction", { chat_id: chat, message_id: m.message_id, reaction: [{ type: "emoji", emoji: "👍" }] });
      if (!ok.ok) await say("✅ Доставлено");
    } else await say("❌ Не доставлено: похоже, человек заблокировал бота");
    return true;
  }

  // человек отвечает реплаем или просто пишет — это продолжение переписки
  if (text.startsWith("/") || !env.ADMIN_ID) return false;
  let last = re || (await env.DB.prepare(
    "SELECT r.id, r.client, r.ip FROM clients c JOIN reports r ON r.client = c.client WHERE c.chat = ? ORDER BY r.id DESC LIMIT 1").bind(chat).first());
  if (!last) { // написал боту сам, не из программы — заводим новое сообщение о проблеме
    const me = "tg" + chat;
    await env.DB.prepare("INSERT OR REPLACE INTO clients (client, chat) VALUES (?, ?)").bind(me, chat).run();
    const r = await env.DB.prepare("INSERT INTO reports (client, ip, ts) VALUES (?, ?, ?)").bind(me, me, Date.now()).run();
    last = { id: r.meta.last_row_id, client: me, ip: me };
  }
  if (await env.DB.prepare("SELECT 1 FROM bans WHERE who IN (?, ?)").bind(last.client, last.ip).first()) return true;
  const from = m.from && m.from.username ? " от @" + m.from.username : "";
  if (await pass(env, m, Number(env.ADMIN_ID), `💬 Сообщение${from} (проблема №${last.id}):`, last.id))
    await tg(env, "setMessageReaction", { chat_id: chat, message_id: m.message_id, reaction: [{ type: "emoji", emoji: "👍" }] });
  else await say("Не получилось передать сообщение, попробуй позже");
  return true;
}

// /start r<номер программы>: человек открыл бота из программы, чтобы получить ответ
async function supportStart(env, chat, client) {
  await env.DB.prepare("INSERT OR REPLACE INTO clients (client, chat) VALUES (?, ?)").bind(client, chat).run();
  await tg(env, "sendMessage", { chat_id: chat, text: "✅ Готово! Ответ на твоё сообщение о проблеме придёт сюда. Можешь и сам дописать что-нибудь: просто отправь текст или скриншот." });
  const rows = (await env.DB.prepare("SELECT id, report, msg FROM pending WHERE client = ? ORDER BY id").bind(client).all()).results || [];
  for (const p of rows) {
    if (await pass(env, JSON.parse(p.msg), chat, FROM_ADMIN, p.report)) await env.DB.prepare("DELETE FROM pending WHERE id = ?").bind(p.id).run();
  }
}

// ---------- одноразовая настройка: /setup?key=WEBHOOK_SECRET ----------
async function setup(url, env) {
  if (!env.BOT_TOKEN || !env.WEBHOOK_SECRET) return json({ ok: false, description: "Не заданы секреты BOT_TOKEN и WEBHOOK_SECRET" }, 500);
  if (url.searchParams.get("key") !== env.WEBHOOK_SECRET) return json({ ok: false, description: "неверный key" }, 403);
  const hook = `${url.origin}/tg`;
  const a = await tg(env, "setWebhook", { url: hook, secret_token: env.WEBHOOK_SECRET, allowed_updates: ["message"], drop_pending_updates: true });
  const b = await tg(env, "setMyCommands", {
    commands: [
      { command: "start", description: "Получить код для программы" },
      { command: "cut", description: "Нарезать последний стрим (или /cut ссылка)" },
      { command: "status", description: "Что сейчас делает программа" },
      { command: "stop", description: "Остановить нарезку" },
      { command: "last", description: "Прислать последние ролики ещё раз" },
      { command: "channels", description: "Кто сейчас в эфире" },
      { command: "newcode", description: "Сменить код" },
    ],
  });
  return json({ ok: a.ok && b.ok, webhook: a, commands: b, bot: await botName(env) });
}
