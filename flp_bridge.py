#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""JSON-lines мост между Electron-интерфейсом и ядром flp_render.

Читает команды из stdin (по одной JSON-строке), пишет ответы и события в
stdout (тоже по одной JSON-строке). Вся логика окна (очередь, настройки,
теги, рендер, остановка, закрытие) живёт здесь, интерфейс только показывает
состояние и шлёт команды.

Формат ответа:  {"id": <id>, "ok": true, "result": {...}}
                {"id": <id>, "ok": false, "error": "...", "code": "..."}
Формат события: {"event": "<name>", ...}
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import traceback

import flp_render as core

_LANG = "ru"


def _t(ru: str, en: str) -> str:
    return ru if _LANG == "ru" else en


def _set_lang(lang: str) -> str:
    global _LANG
    _LANG = "en" if str(lang or "").strip().lower().startswith("en") else "ru"
    core.set_lang(_LANG)
    return _LANG


class Bridge:
    def __init__(self, sink=None) -> None:
        """sink(obj) — приёмник исходящих сообщений; по умолчанию — stdout (JSON-строки)."""
        self._out_lock = threading.Lock()
        self._sink = sink
        self.cfg = core.load_config()
        _set_lang(self.cfg.get("lang", "ru"))
        self.keywords: list[str] = core.normalize_keywords(
            self.cfg.get("tag_keywords") or core.DEFAULT_TAG_KEYWORDS)
        self.items: list[core.ProjectItem] = []
        self.running = False
        self.stop_event: threading.Event | None = None
        self.worker: threading.Thread | None = None
        self.total = 0
        self.fl = core.find_fl_install((self.cfg.get("fl_path") or "").strip() or None)

        self.startup_messages: list[str] = []
        try:
            core.recover_registry_backup(log=lambda m: self.startup_messages.append(m))
        except Exception as e:  # noqa: BLE001
            self.startup_messages.append(
                _t(f"Восстановление backup настроек FL: {e}",
                   f"Restoring the FL settings backup: {e}"))

    # ------------------------------------------------------------------ output
    def send(self, obj: dict) -> None:
        if self._sink is not None:
            try:
                self._sink(obj)
            except Exception:  # noqa: BLE001
                pass
            return
        line = json.dumps(obj, ensure_ascii=False)
        with self._out_lock:
            try:
                sys.stdout.write(line + "\n")
                sys.stdout.flush()
            except Exception:  # noqa: BLE001
                pass

    def emit(self, event: str, **payload) -> None:
        self.send({"event": event, **payload})

    def log(self, msg: str, level: str = "info") -> None:
        if level not in ("info", "ok", "warn", "err", "accent"):
            level = "info"
        self.emit("log", msg=msg, level=level, ts=time.strftime("%H:%M:%S"))

    # ------------------------------------------------------------------ state
    @staticmethod
    def fl_payload(fl: core.FLInstall | None) -> dict | None:
        if not fl:
            return None
        return {"version_name": fl.version_name, "exe": fl.exe, "folder": fl.folder}

    @staticmethod
    def item_payload(it: core.ProjectItem) -> dict:
        return {
            "id": it.id,
            "name": it.name,
            "source": it.source,
            "source_path": it.source_path,
            "member": it.member,
            "status": it.status,
            "error": it.error,
            "warning": it.warning,
            "tags": [
                {"name": t.get("name", ""), "rel": t.get("rel", ""),
                 "keyword": t.get("keyword", ""), "supported": bool(t.get("supported", True))}
                for t in (it.tags or [])
            ],
            "outputs": [os.path.basename(p) for p in (it.outputs or [])],
        }

    def emit_queue(self) -> None:
        self.emit("queue", items=[self.item_payload(it) for it in self.items])

    def save_cfg(self) -> None:
        self.cfg["tag_keywords"] = list(self.keywords)
        self.cfg["lang"] = _LANG
        core.save_config(self.cfg)

    def _refresh_fl(self) -> None:
        custom = (self.cfg.get("fl_path") or "").strip()
        self.fl = core.find_fl_install(custom or None)

    @staticmethod
    def _used_names(items: list[core.ProjectItem]) -> set[str]:
        return {it.name.casefold() for it in items}

    def _startup_logs(self) -> list[dict]:
        logs: list[dict] = []

        def add(msg: str, level: str = "info") -> None:
            logs.append({"msg": msg, "level": level, "ts": time.strftime("%H:%M:%S")})

        if self.fl:
            add(f"FL Studio: {self.fl.version_name} ({self.fl.exe})", "ok")
        elif (self.cfg.get("fl_path") or "").strip():
            add(_t("FL Studio не найдена по пути из настроек: проверьте путь кнопкой «Настройки».",
                   "FL Studio was not found at the path from settings: check it with the Settings button."), "err")
        else:
            add(_t("FL Studio не найден: нужен FL64.exe и ключ WAVRenderForm в реестре.",
                   "FL Studio was not found: FL64.exe and the WAVRenderForm registry key are required."), "err")
        for m in self.startup_messages:
            add(m, "warn")
        if core.fl_running():
            add(_t("FL Studio сейчас запущен — перед рендером его нужно закрыть.",
                   "FL Studio is running now — close it before rendering."), "warn")
        add(_t("Готов к работе. Добавьте проекты .flp, .zip или папку — или перетащите их в окно.",
               "Ready. Add .flp projects, .zip archives or a folder — or drag them into the window."), "info")
        return logs

    # ------------------------------------------------------------------ commands
    def cmd_init(self, _payload: dict) -> dict:
        auto = core.find_fl_install()
        self.save_cfg()
        return {
            "ok": True,
            "cfg": dict(self.cfg),
            "keywords": list(self.keywords),
            "defaults": {"tag_keywords": list(core.DEFAULT_TAG_KEYWORDS),
                         "bitrates": list(core.MP3_BITRATES),
                         "depths": ["16", "24", "32"]},
            "fl": self.fl_payload(self.fl),
            "auto_fl": self.fl_payload(auto),
            "items": [self.item_payload(it) for it in self.items],
            "running": self.running,
            "lang": _LANG,
            "startup_logs": self._startup_logs(),
        }

    def cmd_set_lang(self, payload: dict) -> dict:
        lang = _set_lang(payload.get("lang", "ru"))
        self.cfg["lang"] = lang
        self.save_cfg()
        return {"ok": True, "lang": lang}

    def cmd_add_paths(self, payload: dict) -> dict:
        if self.running:
            return {"ok": True, "added": 0, "tagged": 0, "locked": True}
        paths = [str(p) for p in (payload.get("paths") or [])]
        last_dir = payload.get("last_dir")
        if last_dir:
            self.cfg["last_dir"] = str(last_dir)
            self.save_cfg()
        new_items = core.expand_inputs(paths)
        if not new_items:
            return {"ok": True, "added": 0, "tagged": 0}
        used = self._used_names(self.items)
        kws = list(self.keywords) if self.cfg.get("remove_tags", True) else []
        added = 0
        tagged = 0
        for it in new_items:
            it.name = core.unique_name(it.name, used)
            it.tags = core.scan_item_tags(it, kws) if self.cfg.get("remove_tags", True) else []
            if it.tags:
                tagged += 1
            self.items.append(it)
            added += 1
        self.emit_queue()
        msg = _t(f"Добавлено проектов: {added}.", f"Projects added: {added}.")
        if tagged:
            msg += _t(f" С тегами: {tagged}.", f" With tags: {tagged}.")
        self.log(msg, "warn" if tagged else "accent")
        if tagged:
            for it in self.items[-added:]:
                if it.tags:
                    names = ", ".join(t["name"] for t in it.tags[:4])
                    more = "…" if len(it.tags) > 4 else ""
                    self.log(_t(f"  {it.name}: теги — {names}{more}",
                                f"  {it.name}: tags — {names}{more}"), "warn")
        return {"ok": True, "added": added, "tagged": tagged}

    def cmd_remove_item(self, payload: dict) -> dict:
        if self.running:
            return {"ok": True}
        idx = int(payload.get("index", -1))
        if 0 <= idx < len(self.items):
            it = self.items.pop(idx)
            self.emit_queue()
            self.log(_t(f"Удалён из очереди: {it.name}", f"Removed from queue: {it.name}"), "info")
        return {"ok": True}

    def cmd_clear_queue(self, _payload: dict) -> dict:
        if self.running or not self.items:
            return {"ok": True}
        self.items.clear()
        self.emit_queue()
        self.log(_t("Очередь очищена.", "Queue cleared."), "info")
        return {"ok": True}

    def cmd_update_settings(self, payload: dict) -> dict:
        if self.running:
            return {"ok": False, "code": "running",
                    "error": _t("Идёт рендер — настройки заблокированы.",
                                "Rendering is in progress — settings are locked.")}
        patch = payload.get("patch") or {}
        c = self.cfg
        old_tags_state = (bool(c.get("remove_tags", True)), list(self.keywords))
        if "formats" in patch:
            fmts = patch.get("formats")
            if isinstance(fmts, str):
                fmts = [x.strip() for x in fmts.replace(";", ",").split(",")]
            chosen = {str(x).strip().lower() for x in (fmts or [])}
            new_fmts = [m for m in core.ALL_FORMATS if m in chosen]
            c["formats"] = new_fmts or (c.get("formats") or ["mp3"])
        if "mp3_bitrate" in patch:
            try:
                b = int(patch["mp3_bitrate"])
            except (TypeError, ValueError):
                b = 192
            c["mp3_bitrate"] = b if b in core.MP3_BITRATES else (c.get("mp3_bitrate") or 192)
        if "wav_depth" in patch:
            d = str(patch["wav_depth"])
            c["wav_depth"] = d if d in ("16", "24", "32") else (c.get("wav_depth") or "24")
        for key in ("remove_tags", "skip_existing", "per_project_folder", "beep"):
            if key in patch:
                c[key] = bool(patch[key])
        if "tag_formats" in patch:
            tf = patch.get("tag_formats")
            if isinstance(tf, str):
                tf = [x.strip() for x in tf.replace(";", ",").split(",")]
            chosen_tf = {str(x).strip().lower() for x in (tf or [])}
            c["tag_formats"] = [m for m in core.ALL_FORMATS if m in chosen_tf]
        if "tag_keywords" in patch:
            kws = patch.get("tag_keywords")
            if not isinstance(kws, (list, tuple)):
                kws = core.parse_keywords(str(kws or ""))
            self.keywords = core.normalize_keywords(list(kws))
        if "out_dir" in patch:
            c["out_dir"] = str(patch.get("out_dir") or "").strip() or core.DEFAULT_CONFIG["out_dir"]
        for old in ("format", "stems", "custom_keywords"):
            c.pop(old, None)
        self.save_cfg()

        new_tags_state = (bool(c.get("remove_tags", True)), list(self.keywords))
        tags_changed = (old_tags_state != new_tags_state) and bool(payload.get("refresh_tags", True))
        if tags_changed:
            self._refresh_all_tags(show_log=True)
        return {"ok": True, "cfg": dict(c), "keywords": list(self.keywords)}

    def _refresh_all_tags(self, show_log: bool = False) -> int:
        if self.running:
            return sum(len(it.tags) for it in self.items)
        remove = bool(self.cfg.get("remove_tags", True))
        kws = list(self.keywords) if remove else []
        total = 0
        for it in self.items:
            it.tags = core.scan_item_tags(it, kws) if remove else []
            total += len(it.tags)
        self.emit_queue()
        if show_log:
            if remove:
                self.log(_t(f"Проверка тегов: найдено файлов-тегов — {total}.",
                            f"Tag check: tag files found — {total}."),
                         "warn" if total else "info")
            else:
                self.log(_t("Удаление голосовых тегов выключено.",
                            "Voice tag removal is off."), "info")
        return total

    def cmd_open_item(self, payload: dict) -> dict:
        try:
            idx = int(payload.get("index", -1))
        except (TypeError, ValueError):
            idx = -1
        if not (0 <= idx < len(self.items)):
            return {"ok": False, "error": _t("Проект не найден в очереди.", "Project not found in the queue.")}
        it = self.items[idx]
        path = os.path.abspath(it.source_path)
        target = path if os.path.exists(path) else os.path.dirname(path)
        if not os.path.exists(target):
            return {"ok": False, "error": _t("Файл или папка проекта не найдены: ", "Project file or folder not found: ") + path}
        try:
            if sys.platform == "win32":
                if os.path.isfile(target):
                    subprocess.Popen(["explorer", "/select,", os.path.normpath(target)])
                else:
                    subprocess.Popen(["explorer", os.path.normpath(target)])
            elif sys.platform == "darwin":
                if os.path.isfile(target):
                    subprocess.Popen(["open", "-R", target])
                else:
                    subprocess.Popen(["open", target])
            else:
                folder = target if os.path.isdir(target) else os.path.dirname(target)
                subprocess.Popen(["xdg-open", folder])
            return {"ok": True}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    def cmd_open_out(self, payload: dict) -> dict:
        p = str(payload.get("path") or self.cfg.get("out_dir") or "").strip()
        if not p:
            return {"ok": True}
        try:
            os.makedirs(p, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(p)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.run(["open", p], check=False)
            else:
                subprocess.run(["xdg-open", p], check=False)
            return {"ok": True}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    def cmd_validate_fl(self, payload: dict) -> dict:
        raw = str(payload.get("path") or "").strip().strip('"')
        if not raw:
            auto = core.find_fl_install()
            return {"ok": True, "resolved": "", "fl": self.fl_payload(auto)}
        res = core._fl_install_from_path(raw)
        if res is None:
            return {"ok": False, "code": "invalid"}
        resolved = res.folder if os.path.isdir(os.path.expanduser(raw)) else res.exe
        return {"ok": True, "resolved": resolved, "fl": self.fl_payload(res)}

    def cmd_set_fl_path(self, payload: dict) -> dict:
        path = str(payload.get("path") or "")
        self.cfg["fl_path"] = path
        self.save_cfg()
        self._refresh_fl()
        if path:
            self.log(_t(f"Путь к FL Studio: {path}", f"FL Studio path: {path}"), "info")
        else:
            self.log(_t("Путь к FL Studio: автоматический поиск.",
                        "FL Studio path: automatic search."), "info")
        if self.fl:
            self.log(f"FL Studio: {self.fl.version_name} ({self.fl.exe})", "ok")
        else:
            self.log(_t("FL Studio не найдена по указанному пути — проверьте настройки.",
                        "FL Studio was not found at the specified path — check settings."), "err")
        return {"ok": True, "fl": self.fl_payload(self.fl), "cfg": dict(self.cfg)}

    def _collect_opts(self) -> core.RenderOptions:
        c = self.cfg
        sel = set(c.get("formats") or ["mp3"])
        out_dir = str(c.get("out_dir") or core.DEFAULT_CONFIG["out_dir"]).strip() or core.DEFAULT_CONFIG["out_dir"]
        try:
            bitrate = int(c.get("mp3_bitrate", 192))
        except (TypeError, ValueError):
            bitrate = 192
        if bitrate not in core.MP3_BITRATES:
            bitrate = 192
        depth = str(c.get("wav_depth", "24"))
        if depth not in ("16", "24", "32"):
            depth = "24"
        tf_raw = c.get("tag_formats")
        if tf_raw is None:
            tag_formats = list(core.ALL_FORMATS)
        else:
            if isinstance(tf_raw, str):
                tf_raw = tf_raw.replace(";", ",").split(",")
            chosen_tf = {str(x).strip().lower() for x in (tf_raw or [])}
            tag_formats = [m for m in core.ALL_FORMATS if m in chosen_tf]
        return core.RenderOptions(
            out_dir=os.path.abspath(os.path.expanduser(out_dir)),
            mp3="mp3" in sel,
            wav="wav" in sel,
            stems="stems" in sel,
            mp3_bitrate=bitrate,
            wav_depth=depth,
            remove_tags=bool(c.get("remove_tags", True)),
            tag_keywords=list(self.keywords),
            tag_formats=tag_formats,
            skip_existing=bool(c.get("skip_existing", True)),
            per_project_folder=bool(c.get("per_project_folder", True)),
            timeout=600,
        )

    def cmd_start_render(self, payload: dict) -> dict:
        if self.running:
            return {"ok": True, "started": False, "already_running": True}
        self.save_cfg()
        if not self.items:
            return {"ok": False, "code": "no_items"}
        self._refresh_fl()
        if not self.fl:
            custom = bool((self.cfg.get("fl_path") or "").strip())
            return {"ok": False, "code": "fl_not_found", "custom": custom}
        if core.fl_running():
            return {"ok": False, "code": "fl_running"}
        opts = self._collect_opts()
        try:
            os.makedirs(opts.out_dir, exist_ok=True)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "mkdir", "path": opts.out_dir, "detail": str(e)}

        # теги — показать список до рендера (интерфейс спрашивает подтверждение)
        tag_active_modes = [m for m in opts.modes() if m in (opts.tag_formats or [])]
        total_tags = self._refresh_all_tags(show_log=False)
        if opts.remove_tags and tag_active_modes and total_tags and not payload.get("confirm_tags"):
            lines: list[str] = []
            for it in self.items:
                if not it.tags:
                    continue
                lines.append(f"{it.name}:")
                for t in it.tags:
                    extra = "" if t["supported"] else _t(
                        "   [не WAV/MP3 — останется как есть]",
                        "   [not WAV/MP3 — will stay as is]")
                    lines.append(_t(
                        f"    {t['rel']}   (совпадение: «{t['keyword']}»){extra}",
                        f"    {t['rel']}   (match: “{t['keyword']}”){extra}"))
            details = "\n".join(lines[:80])
            if len(lines) > 80:
                details += _t(f"\n… и ещё {len(lines) - 80} строк",
                              f"\n… and {len(lines) - 80} more lines")
            return {"ok": True, "needs_tag_confirm": True, "total": total_tags,
                    "details": details}
        if not opts.remove_tags:
            for it in self.items:
                it.tags = []

        # сброс статусов
        for it in self.items:
            it.status = "pending"
            it.error = ""
            it.warning = ""
            it.outputs = []
        self.total = len(self.items)
        self.emit_queue()
        self.running = True
        self.emit("running", running=True)
        parts: list[str] = []
        if opts.mp3:
            parts.append(f"MP3 {opts.mp3_bitrate} kbps")
        if opts.wav:
            parts.append(_t(f"WAV {opts.wav_depth} бит", f"WAV {opts.wav_depth} bit"))
        if opts.stems:
            parts.append(_t(f"стемы WAV {opts.wav_depth} бит", f"WAV stems {opts.wav_depth} bit"))
        mode_txt = " + ".join(parts)
        self.log(_t(f"── Запуск рендера: {self.total} проект(ов), {mode_txt} ──",
                    f"── Render started: {self.total} project(s), {mode_txt} ──"), "accent")
        if opts.remove_tags and opts.modes() and not tag_active_modes:
            self.log(_t("Теги не убираются: ни один выбранный формат не отмечен в «Убрать теги в».",
                        "Tags are not removed: no selected format is checked in “Remove tags in”."), "warn")
        self.log(_t("Рендер идёт через окно экспорта FL Studio (горячие клавиши) — не трогайте мышь и клавиатуру до завершения.",
                    "Rendering goes through the FL Studio export window (hotkeys) — do not touch the mouse or keyboard until it ends."), "warn")
        self.stop_event = threading.Event()
        self.worker = threading.Thread(target=self._worker, args=(opts, self.fl), daemon=True)
        self.worker.start()
        return {"ok": True, "started": True}

    def cmd_cancel_render_start(self, _payload: dict) -> dict:
        self.log(_t("Рендер отменён пользователем (найдены теги).",
                    "Render cancelled by the user (tags found)."), "warn")
        return {"ok": True}

    def cmd_stop_render(self, _payload: dict) -> dict:
        if not self.running:
            return {"ok": True}
        self.emit("stopping")
        if self.stop_event is not None:
            self.stop_event.set()
        try:
            core.kill_fl_processes()
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True}

    def cmd_quit_app(self, _payload: dict) -> dict:
        if self.running:
            if self.stop_event is not None:
                self.stop_event.set()
            try:
                core.kill_fl_processes()
            except Exception:  # noqa: BLE001
                pass
            w = self.worker
            if w is not None and w.is_alive():
                w.join(timeout=8.0)
        self.save_cfg()
        return {"ok": True}

    def cmd_set_last_dir(self, payload: dict) -> dict:
        last_dir = str(payload.get("last_dir") or "")
        if last_dir:
            self.cfg["last_dir"] = last_dir
            self.save_cfg()
        return {"ok": True}

    # ------------------------------------------------------------------ worker
    def _worker(self, opts: core.RenderOptions, fl: core.FLInstall) -> None:
        done = skipped = errors = 0
        stopped = False
        items = self.items
        total = len(items)
        stop = self.stop_event

        def log_cb(msg: str, level: str = "info") -> None:
            self.log(msg, level)

        try:
            settings = core.RenderSettings(mp3=opts.mp3, wav=opts.wav, stems=opts.stems,
                                           mp3_bitrate=opts.mp3_bitrate,
                                           wav_depth=opts.wav_depth,
                                           timeout=opts.timeout)
            with core.RegistrySession(fl, settings, log=log_cb) as session:
                log_cb(_t("Настройки рендера FL применены (backup создан).",
                          "FL render settings applied (backup created)."), "info")
                for idx, it in enumerate(items):
                    if stop is not None and stop.is_set():
                        stopped = True
                        break
                    self.emit("progress", idx=idx, total=total, name=it.name)
                    if opts.skip_existing and core.is_already_rendered(it, opts):
                        it.status = "skipped"
                        it.error = ""
                        it.outputs = []
                        self.emit_queue()
                        skipped += 1
                        log_cb(_t(f"{it.name}: уже готово — пропускаю",
                                  f"{it.name}: already rendered — skipping"), "info")
                        continue
                    it.warning = ""
                    it.status = "rendering"
                    it.error = ""
                    it.outputs = []
                    self.emit_queue()
                    log_cb(_t(f"[{idx + 1}/{total}] {it.name} — рендер…",
                              f"[{idx + 1}/{total}] {it.name} — rendering…"), "accent")
                    try:
                        outputs = core.render_project(it, opts, fl, session=session,
                                                      stop_event=stop, log=log_cb)
                        it.status = "done"
                        it.outputs = list(outputs)
                        self.emit_queue()
                        done += 1
                    except core.RenderCancelled:
                        it.status = "pending"
                        it.error = ""
                        it.outputs = []
                        self.emit_queue()
                        stopped = True
                        log_cb(_t("Остановлено пользователем.", "Stopped by user."), "warn")
                        break
                    except Exception as e:  # noqa: BLE001
                        it.status = "error"
                        it.error = str(e)
                        it.outputs = []
                        self.emit_queue()
                        errors += 1
                        log_cb(_t(f"Ошибка «{it.name}»: {e}", f"Error “{it.name}”: {e}"), "err")
        except Exception as e:  # noqa: BLE001
            errors += 1
            log_cb(_t(f"Критическая ошибка: {e}", f"Fatal error: {e}"), "err")
            self.emit("fatal", error=str(e))
        finally:
            self._worker_done(done, skipped, errors, stopped)

    def _worker_done(self, done: int, skipped: int, errors: int, stopped: bool) -> None:
        self.running = False
        self.emit("running", running=False)
        warned = sum(1 for it in self.items if it.status == "done" and getattr(it, "warning", ""))
        summary = _t(
            f"── Итог: готово {done}, пропущено {skipped}, ошибок {errors}"
            f"{f', с ошибкой {warned}' if warned else ''}{' · остановлено' if stopped else ''} ──",
            f"── Result: done {done}, skipped {skipped}, errors {errors}"
            f"{f', with error {warned}' if warned else ''}{' · stopped' if stopped else ''} ──")
        level = "ok" if (not errors and not stopped and not warned) else ("err" if errors else "warn")
        self.log(summary, level)
        self._refresh_fl()
        self.emit("fl", fl=self.fl_payload(self.fl))
        if self.cfg.get("beep") and not stopped:
            try:
                if sys.platform == "win32":
                    import winsound
                    winsound.MessageBeep(winsound.MB_ICONASTERISK if errors == 0 else winsound.MB_ICONHAND)
                elif sys.platform == "darwin":
                    subprocess.run(["afplay", "/System/Library/Sounds/Glass.aiff"], check=False)
            except Exception:  # noqa: BLE001
                pass
        self.save_cfg()
        self.emit("done", done=done, skipped=skipped, errors=errors, stopped=stopped, warned=warned,
                  total=max(1, self.total))

    # ------------------------------------------------------------------ dispatch
    def handle(self, req: dict) -> None:
        rid = req.get("id")
        cmd = str(req.get("cmd") or "")
        payload = req.get("payload") or {}
        if cmd == "quit_app":
            # отвечаем после остановки рендера и сохранения настроек
            try:
                res = self.cmd_quit_app(payload)
                self.send({"id": rid, "ok": True, "result": res})
            except Exception as e:  # noqa: BLE001
                self.send({"id": rid, "ok": False, "error": str(e), "code": "internal"})
            return
        handler = getattr(self, f"cmd_{cmd}", None)
        if handler is None:
            self.send({"id": rid, "ok": False, "code": "unknown_command",
                       "error": f"unknown command: {cmd}"})
            return
        try:
            result = handler(payload)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc(file=sys.stderr)
            self.send({"id": rid, "ok": False, "code": "internal", "error": str(e)})
            return
        self.send({"id": rid, "ok": True, "result": result})


def main() -> int:
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    bridge = Bridge()
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(req, dict):
            continue
        if req.get("cmd") == "_ping":
            bridge.send({"id": req.get("id"), "ok": True, "result": {"pong": True}})
            continue
        bridge.handle(req)
        if req.get("cmd") == "quit_app":
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
