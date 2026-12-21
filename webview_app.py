#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FLP Tool — компактный интерфейс на WebView2 (pywebview) поверх flp_bridge.

Окно рисует тот же HTML/CSS/JS из папки app, что и Electron-версия, но через
системный WebView2 (Microsoft Edge), без Electron. Бэкенд (очередь, теги,
рендер, стоп) работает в этом же процессе через flp_bridge.Bridge.
"""

from __future__ import annotations

import json
import os
import sys
import time
import traceback

import webview

import flp_bridge


def _app_dir() -> str:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return os.path.join(sys._MEIPASS, "app")
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "app")


class JsApi:
    """Методы, доступные из JS как window.pywebview.api.*."""

    def __init__(self) -> None:
        self._window = None  # проставляется после create_window
        self._allow_close = False
        # sink: события бэкенда сразу уходят в JS
        self._bridge = flp_bridge.Bridge(sink=self._sink)

    # ------------------------------------------------------------------ JS -> Python
    def rpc(self, cmd, payload=None):
        payload = payload if isinstance(payload, dict) else {}
        cmd = str(cmd or "")
        handler = getattr(self._bridge, "cmd_" + cmd, None)
        if handler is None:
            return {"ok": False, "code": "unknown_command", "error": "unknown command: " + cmd}
        try:
            result = handler(payload)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc(file=sys.stderr)
            return {"ok": False, "code": "internal", "error": str(e)}
        return {"ok": True, "result": result}

    def open_files(self, opts=None):
        o = opts if isinstance(opts, dict) else {}
        file_types = (
            "%s (*.flp;*.zip)" % (o.get("filterProjects") or "FL Studio projects"),
            "%s (*.flp)" % (o.get("filterFlp") or "FL Studio project"),
            "%s (*.zip)" % (o.get("filterZip") or "ZIP archive"),
            "%s (*.*)" % (o.get("filterAll") or "All files"),
        )
        paths = self._dialog(webview.FileDialog.OPEN, o.get("defaultPath") or "", True, file_types)
        return {"canceled": not paths, "paths": paths}

    def open_folder(self, opts=None):
        o = opts if isinstance(opts, dict) else {}
        paths = self._dialog(webview.FileDialog.FOLDER, o.get("defaultPath") or "", False, ())
        return {"canceled": not paths, "paths": paths}

    def open_exe(self, opts=None):
        o = opts if isinstance(opts, dict) else {}
        file_types = (
            "%s (*.exe)" % (o.get("filterExe") or "FL Studio program"),
            "%s (*.*)" % (o.get("filterAll") or "All files"),
        )
        paths = self._dialog(webview.FileDialog.OPEN, o.get("defaultPath") or "", False, file_types)
        return {"canceled": not paths, "paths": paths}

    def confirm_close(self):
        self._allow_close = True
        try:
            self._bridge.cmd_quit_app({})
        except Exception:  # noqa: BLE001
            traceback.print_exc(file=sys.stderr)
        try:
            if self._window is not None:
                self._window.destroy()
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True}

    def _dialog(self, dialog_type, directory: str, multiple: bool, file_types) -> list[str]:
        if self._window is None:
            return []
        try:
            res = self._window.create_file_dialog(
                dialog_type, directory=directory, allow_multiple=multiple, file_types=file_types)
        except Exception:  # noqa: BLE001
            traceback.print_exc(file=sys.stderr)
            res = None
        return [str(p) for p in (res or [])]

    # ------------------------------------------------------------------ Python -> JS
    def _sink(self, obj: dict) -> None:
        if "event" not in obj:
            return
        self._eval_js("window.api && window.api._emit(%s)" % json.dumps(obj, ensure_ascii=False))

    def _eval_js(self, code: str) -> None:
        if self._window is None:
            return
        try:
            self._window.evaluate_js(code)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ окно
    def on_closing(self):
        if self._allow_close:
            return True
        if self._bridge.running:
            self._eval_js("window.api && window.api._closeRequest && window.api._closeRequest()")
            return False
        try:
            self._bridge.cmd_quit_app({})
        except Exception:  # noqa: BLE001
            pass
        return True

    def on_drop(self, event) -> None:
        """DOM drop из pywebview: в files есть pywebviewFullPath (полный путь)."""
        try:
            files = ((event or {}).get("dataTransfer") or {}).get("files") or []
            paths = [f.get("pywebviewFullPath") for f in files
                     if isinstance(f, dict) and f.get("pywebviewFullPath")]
            if paths:
                self._eval_js("window.api && window.api._dropped(%s)" % json.dumps(paths, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            traceback.print_exc(file=sys.stderr)

    def register_dom(self) -> None:
        """После загрузки страницы подключает приём файлов drag & drop."""
        try:
            if self._window is None:
                return
            self._window.events.loaded.wait()
            time.sleep(0.4)
            self._window.dom.document.events.drop += self.on_drop
        except Exception:  # noqa: BLE001
            traceback.print_exc(file=sys.stderr)


def main() -> int:
    index = os.path.join(_app_dir(), "index.html")
    api = JsApi()
    window = webview.create_window(
        "FLP Tool",
        url=index,
        js_api=api,
        width=1280,
        height=940,
        min_size=(1120, 760),
        background_color="#131313",
        text_select=False,
        confirm_close=False,
    )
    api._window = window
    window.events.closing += api.on_closing
    gui = "edgechromium" if sys.platform == "win32" else None
    webview.start(api.register_dom, gui=gui, debug=bool(os.environ.get("FLP_DEBUG")),
                  private_mode=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
