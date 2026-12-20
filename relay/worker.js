// StreamClipper relay — общий Telegram-бот для всех пользователей StreamClipper.
// Работает на Cloudflare Workers (бесплатно). Токен бота хранится только здесь, в секретах Cloudflare.
//
// Нужно в настройках воркера:
//   секрет BOT_TOKEN      — токен бота от @BotFather
//   секрет WEBHOOK_SECRET — любая длинная случайная строка (пароль для настройки)
//   привязка D1 с именем DB — база для кодов и команд (таблицы создаются сами)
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
      if (url.pathname === "/tg" && req.method === "POST") return await telegramUpdate(req, env);
      if (url.pathname === "/setup") return await setup(url, env);
      if (url.pathname === "/info") return json({ ok: true, bot: await botName(env) });
      if (url.pathname === "/check") return await check(req, env);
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

let _bot = null;
async function botName(env) {
  if (_bot) return _bot;
  const r = await tg(env, "getMe");
  _bot = r.ok ? r.result.username : "";
  return _bot;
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
