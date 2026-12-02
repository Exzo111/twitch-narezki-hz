"""StreamClipper — автонарезка стримов Twitch в вертикальные клипы для TikTok.

Запуск:
  python main.py                      — последний стрим канала из config.json
  python main.py <ссылка или id VOD>  — конкретная запись
  python main.py --local файл.mp4 [--chat chat.json] — уже скачанный стрим
  python main.py --watch              — следить за каналом и резать каждый новый стрим
"""
import argparse
import json
import os
import shutil
import sys
import time
import traceback
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import moments  # noqa: E402
import pick  # noqa: E402
import render  # noqa: E402
import source as src_mod  # noqa: E402
import transcribe  # noqa: E402
from util import OUTPUT, WORK, Cancelled, check_cancel, ensure_dirs, load_config, log, progress  # noqa: E402

STATE = os.path.join(WORK, "processed.json")


def _state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _mark(key):
    st = _state()
    st[key] = time.strftime("%Y-%m-%d %H:%M")
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)


def _fmt(t):
    t = int(t)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}"


def process(source, cfg):
    name = source.name()
    work = os.path.join(WORK, name)
    os.makedirs(work, exist_ok=True)

    wav = os.path.join(work, "audio.wav")
    progress(0.02, "audio", "Скачиваю звук стрима")
    source.get_audio(wav)
    check_cancel()
    progress(0.15, "chat", "Скачиваю чат")
    chat = source.get_chat(os.path.join(work, "chat.json"))
    check_cancel()
    progress(0.2, "moments", "Ищу яркие моменты")
    log("Анализирую громкость…")
    loud = moments.loudness_per_second(wav)
    duration = source.duration or len(loud)

    want = int(cfg["clips_per_stream"])
    n_cand = want * 2 + 2 if cfg.get("anthropic_api_key") else want + 2
    found = moments.find_moments(duration, chat, loud, cfg, n_cand)
    if not found:
        log("Не нашёл ни одного яркого момента. Стрим слишком короткий или тихий?")
        return None

    cands = []
    for i, m in enumerate(found, 1):
        ws, we = max(0, m["peak"] - pick.PRE), min(duration, m["peak"] + pick.POST)
        check_cancel()
        progress(0.25 + 0.3 * (i - 1) / len(found), "transcribe", f"Делаю субтитры: момент {i} из {len(found)}")
        log(f"Расшифровываю момент {i}/{len(found)} ({_fmt(m['peak'])})…")
        words = transcribe.transcribe(wav, ws, we, cfg)
        cands.append({**m, "win_start": ws, "words": words})

    chosen = pick.choose(cands, cfg)
    out_dir = os.path.join(OUTPUT, name)
    os.makedirs(out_dir, exist_ok=True)
    report = [f"Стрим: {getattr(source, 'title', '')}", f"Источник: {getattr(source, 'url', '') or getattr(source, 'video_path', '')}", ""]
    made = []
    for i, c in enumerate(chosen, 1):
        try:
            dur = c["end"] - c["start"]
            check_cancel()
            progress(0.55 + 0.45 * (i - 1) / len(chosen), "render", f"Монтирую ролик {i} из {len(chosen)}")
            log(f"Монтирую ролик {i}/{len(chosen)} ({_fmt(c['start'])}, {dur:.0f} сек)…")
            raw = os.path.join(work, f"src_{i:02d}.mp4")
            source.cut(c["start"], dur, raw)
            out = os.path.join(out_dir, f"clip_{i:02d}.mp4")
            note = render.render_clip(raw, c["words"], c["start"], out, work, i, cfg)
            made.append(out)
            progress(0.55 + 0.45 * i / len(chosen), "clip", out)
            text = " ".join(w["text"] for w in c["words"] if c["start"] <= w["start"] <= c["end"])
            report.append(f"clip_{i:02d}.mp4 — {_fmt(c['start'])}–{_fmt(c['end'])} ({dur:.0f} сек), {note}")
            if c.get("why"):
                report.append(f"  почему: {c['why']}")
            report.append(f"  текст: {text[:300]}")
            report.append("")
        except Cancelled:
            raise
        except Exception as e:
            log(f"Ролик {i} не получился: {e}")
    if not made:
        log("Ни один ролик не смонтировался :(")
        return None

    with open(os.path.join(out_dir, "описание.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(report))
    zpath = out_dir + ".zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED) as z:
        for p in made + [os.path.join(out_dir, "описание.txt")]:
            z.write(p, os.path.basename(p))
    if not cfg.get("keep_temp_files"):
        shutil.rmtree(work, ignore_errors=True)
    log(f"Готово! Роликов: {len(made)}. Архив: {zpath}")
    progress(1.0, "done", f"Готово: {len(made)} роликов")
    if os.name == "nt" and cfg.get("open_folder_when_done", True):
        try:
            os.startfile(OUTPUT)
        except Exception:
            pass
    return zpath


def run_twitch(url, cfg):
    work = WORK
    s = src_mod.TwitchSource(url, cfg, work)
    s.work = os.path.join(WORK, s.name())
    os.makedirs(s.work, exist_ok=True)
    res = process(s, cfg)
    if res:
        _mark(s.vod_id)
    return res


def watch(cfg):
    ch = cfg["channel"]
    every = max(5, int(cfg.get("watch_interval_minutes", 20)))
    log(f"Слежу за каналом {ch}. Проверка каждые {every} мин. Закрой окно, чтобы остановить.")
    while True:
        try:
            if src_mod.is_live(ch):
                log("Стрим идёт — подожду, пока закончится.")
            else:
                url = src_mod.latest_vod_url(ch)
                vid = src_mod.vod_id_from(url) if url else None
                if vid and vid not in _state():
                    log(f"Новая запись стрима: {url}")
                    run_twitch(url, cfg)
                else:
                    log("Новых стримов нет.")
        except Exception as e:
            log(f"Ошибка: {e}")
        time.sleep(every * 60)


def main():
    ap = argparse.ArgumentParser(description="Автонарезка стримов в TikTok-клипы")
    ap.add_argument("vod", nargs="?", help="ссылка на запись Twitch или её номер")
    ap.add_argument("--local", help="путь к уже скачанному видео стрима")
    ap.add_argument("--chat", help="JSON чата (TwitchDownloader) для --local")
    ap.add_argument("--watch", action="store_true", help="следить за каналом")
    ap.add_argument("--clips", type=int, help="сколько роликов сделать")
    a = ap.parse_args()

    ensure_dirs()
    cfg = load_config()
    if a.clips:
        cfg["clips_per_stream"] = a.clips
    try:
        if a.watch:
            watch(cfg)
        elif a.local:
            work = os.path.join(WORK, "local")
            os.makedirs(work, exist_ok=True)
            s = src_mod.LocalSource(a.local, a.chat, cfg, work)
            s.work = os.path.join(WORK, s.name())
            os.makedirs(s.work, exist_ok=True)
            process(s, cfg)
        else:
            url = a.vod or src_mod.latest_vod_url(cfg["channel"])
            if not url:
                log(f"У канала {cfg['channel']} нет записей стримов (может, они скрыты или удалены).")
                return
            run_twitch(url, cfg)
    except KeyboardInterrupt:
        log("Остановлено.")
    except Exception:
        traceback.print_exc()
        log("Что-то пошло не так. Скопируй текст ошибки выше и пришли его Claude.")


if __name__ == "__main__":
    main()
