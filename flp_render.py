#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FLP Render — пакетный рендер проектов FL Studio.

Ядро:
  * поиск установленного FL Studio и его настроек рендера в реестре;
  * безопасное временное переопределение настроек рендера с backup/restore;
  * рендер через командную строку FL (/R ... /E...);
  * рендер через окно экспорта FL (Split mixer tracks) с управлением горячими
    клавишами: Ctrl+R (WAV/стемы, плюс MP3 в том же окне), Ctrl+Shift+R (только
    MP3), Enter в диалогах; MP3 включается оконным сообщением без курсора мыши;
  * ожидание полной загрузки проекта по заголовку окна FL Studio и пропуск
    диалога «Problems loading the project» (нет плагина) клавишей Enter;
  * распаковка zip, поиск .flp, замена файлов голосовых тегов тишиной;
  * CLI (render / list-tags / restore-registry / gui).

Запуск без аргументов открывает графический интерфейс.
"""

from __future__ import annotations

import argparse
import csv
import ctypes
import dataclasses
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import uuid
try:
    import winreg
except ImportError:  # macOS / Linux
    winreg = None
import zipfile
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

if getattr(sys, "frozen", False):
    # Один exe (PyInstaller): config.json, _work и backup реестра лежат рядом с exe.
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
REG_BACKUP_PATH = os.path.join(APP_DIR, "fl_render_reg_backup.json")
WORK_ROOT = os.path.join(APP_DIR, "_work")

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# ---------------------------------------------------------------------------
# Язык сообщений интерфейса (RU / EN)
# ---------------------------------------------------------------------------

_LANG = "ru"


def set_lang(lang: str) -> None:
    global _LANG
    _LANG = "en" if str(lang or "").strip().lower().startswith("en") else "ru"


def get_lang() -> str:
    return _LANG


def tr(ru: str, en: str) -> str:
    """Возвращает русский или английский вариант строки для интерфейса."""
    return ru if _LANG == "ru" else en

# ---------------------------------------------------------------------------
# Константы FL Studio
# ---------------------------------------------------------------------------

FL_IMAGE_NAMES = {"fl64.exe", "fl64 (scaled).exe", "fl32.exe", "fl.exe"}
WAV_DEPTH_TO_WFBOX = {"16": "0", "24": "1", "32": "2"}
MP3_BITRATES = [128, 160, 192, 224, 256, 320]
MP3_BITRATE_TO_SLIDER = {128: "8", 160: "9", 192: "10", 224: "11", 256: "12", 320: "13"}
ALL_MP3_SLIDER = {0: 32, 1: 40, 2: 48, 3: 56, 4: 64, 5: 80, 6: 96, 7: 112,
                  8: 128, 9: 160, 10: 192, 11: 224, 12: 256, 13: 320}

# ---------------------------------------------------------------------------
# Ошибки
# ---------------------------------------------------------------------------


class RenderError(Exception):
    pass


class RenderCancelled(RenderError):
    pass


class RegistryError(RenderError):
    pass


# ---------------------------------------------------------------------------
# WinAPI (аккуратные типы для 64-битных HWND)
# ---------------------------------------------------------------------------

if sys.platform == "win32":
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
else:
    user32 = None
    kernel32 = None

if sys.platform == "win32":
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
else:
    EnumWindowsProc = None

if sys.platform == "win32":
    user32.EnumWindows.argtypes = [EnumWindowsProc, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.EnumChildWindows.argtypes = [wintypes.HWND, EnumWindowsProc, wintypes.LPARAM]
    user32.EnumChildWindows.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetDlgCtrlID.argtypes = [wintypes.HWND]
    user32.GetDlgCtrlID.restype = ctypes.c_int
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = wintypes.LPARAM
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.SetActiveWindow.argtypes = [wintypes.HWND]
    user32.SetActiveWindow.restype = wintypes.HWND
    user32.SetFocus.argtypes = [wintypes.HWND]
    user32.SetFocus.restype = wintypes.HWND
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

BM_CLICK = 0x00F5
WM_SETTEXT = 0x000C
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
MK_LBUTTON = 1
WM_CLOSE = 0x0010
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
SW_RESTORE = 9

VK_RETURN = 0x0D
VK_MENU = 0x12
VK_CONTROL = 0x11
VK_SHIFT = 0x10
VK_R = 0x52
VK_F5 = 0x74
KEYEVENTF_KEYUP = 0x0002
PROBLEM_DIALOG_CLASSES = ("TMissingPluginsForm", "TMsgForm")


def _enum_top_windows() -> list[tuple[int, int, str, str, bool, tuple[int, int, int, int]]]:
    """Все top-level окна: (hwnd, pid, class, title, visible, rect)."""
    out: list[tuple[int, int, str, str, bool, tuple[int, int, int, int]]] = []

    def cb(hwnd, _lparam):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        cls = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(hwnd, cls, 128)
        title = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, title, 512)
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        out.append((int(hwnd), int(pid.value), cls.value, title.value,
                    bool(user32.IsWindowVisible(hwnd)),
                    (rect.left, rect.top, rect.right, rect.bottom)))
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return out


def _enum_child_windows(parent: int) -> list[dict]:
    out: list[dict] = []

    def cb(hwnd, _lparam):
        cls = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(hwnd, cls, 128)
        title = ctypes.create_unicode_buffer(1024)
        user32.GetWindowTextW(hwnd, title, 1024)
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        out.append({
            "hwnd": int(hwnd),
            "cls": cls.value,
            "text": title.value,
            "id": int(user32.GetDlgCtrlID(hwnd)),
            "rect": (rect.left, rect.top, rect.right, rect.bottom),
        })
        return True

    user32.EnumChildWindows(parent, EnumWindowsProc(cb), 0)
    return out


# ---------------------------------------------------------------------------
# Поиск FL Studio
# ---------------------------------------------------------------------------

@dataclass
class FLInstall:
    exe: str
    folder: str
    version_name: str
    registry_root: str
    registry_key: str


def _registry_key_exists(path: str) -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_READ):
            return True
    except OSError:
        return False


def _candidate_fl_dirs() -> list[str]:
    dirs: list[str] = []
    if sys.platform != "win32":
        # macOS: FL Studio shipped as an .app bundle in /Applications.
        for base in ("/Applications", os.path.expanduser("~/Applications")):
            if not os.path.isdir(base):
                continue
            try:
                for name in os.listdir(base):
                    if name.lower().startswith("fl studio") and name.lower().endswith(".app"):
                        p = os.path.join(base, name)
                        if os.path.isdir(p) and p not in dirs:
                            dirs.append(p)
            except OSError:
                pass
        return dirs
    for env in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        base = os.environ.get(env)
        if not base:
            continue
        root = os.path.join(base, "Image-Line")
        if not os.path.isdir(root):
            continue
        try:
            for name in os.listdir(root):
                if name.lower().startswith("fl studio"):
                    p = os.path.join(root, name)
                    if os.path.isdir(p) and p not in dirs:
                        dirs.append(p)
        except OSError:
            pass
    return dirs


def _version_number_from_name(name: str) -> int:
    m = re.search(r"FL Studio\s+(\d+)", name, re.I)
    if not m:
        return 0
    n = int(m.group(1))
    return n if n >= 2000 else n  # 21..26 or 2024..2026


def _registry_root_candidates(version_num: int) -> list[str]:
    vals: list[str] = []
    if version_num >= 2000:
        vals.append(str(version_num % 100))
        vals.append(str(version_num))
    else:
        vals.append(str(version_num))
    return [f"Software\\Image-Line\\FL Studio {v}" for v in vals]


def _fl_install_from_path(path: str) -> Optional[FLInstall]:
    """Собирает FLInstall по пути, указанному пользователем (папка FL или exe)."""
    p = str(path or "").strip().strip('"')
    if not p:
        return None
    p = os.path.expanduser(p)
    folder = ""
    exe = ""
    if os.path.isdir(p) and p.lower().endswith(".app"):
        folder = p
        # macOS bundle executable
        cand = os.path.join(folder, "Contents", "MacOS", "FL Studio")
        if os.path.isfile(cand):
            exe = cand
        else:
            macos_dir = os.path.join(folder, "Contents", "MacOS")
            if os.path.isdir(macos_dir):
                for name in os.listdir(macos_dir):
                    if name.lower().startswith("fl"):
                        exe = os.path.join(macos_dir, name)
                        break
    elif os.path.isdir(p):
        folder = p
        for name in ("FL64.exe", "FL64 (scaled).exe", "FL32.exe", "FL.exe"):
            cand = os.path.join(folder, name)
            if os.path.isfile(cand):
                exe = cand
                break
    elif os.path.isfile(p) and os.path.basename(p).lower() in FL_IMAGE_NAMES:
        exe = p
        folder = os.path.dirname(p)
    if not exe or not folder:
        return None
    folder = os.path.abspath(folder)
    exe = os.path.abspath(exe)
    if sys.platform != "win32":
        # macOS: no Windows registry; FL settings handled by FL Studio itself.
        return FLInstall(exe=exe, folder=folder, version_name=os.path.basename(folder),
                         registry_root="", registry_key="")
    vn = _version_number_from_name(os.path.basename(folder))
    roots: list[str] = _registry_root_candidates(vn) if vn else []
    for root in roots:
        key = root + "\\General\\WAVRenderForm"
        if _registry_key_exists(key):
            return FLInstall(exe=exe, folder=folder, version_name=os.path.basename(folder),
                             registry_root=root, registry_key=key)
    # версия в имени папки не распознана — ищем любой ключ FL Studio с настройками рендера
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Software\\Image-Line", 0, winreg.KEY_READ) as k:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(k, i)
                except OSError:
                    break
                i += 1
                if not sub.lower().startswith("fl studio"):
                    continue
                root = "Software\\Image-Line\\" + sub
                key = root + "\\General\\WAVRenderForm"
                if _registry_key_exists(key):
                    return FLInstall(exe=exe, folder=folder, version_name=os.path.basename(folder),
                                     registry_root=root, registry_key=key)
    except OSError:
        pass
    return None


def find_fl_install(preferred_path: Optional[str] = None) -> Optional[FLInstall]:
    """Находит FL Studio. Если задан preferred_path — берёт его, иначе ищет самый свежий."""
    if preferred_path and str(preferred_path).strip():
        return _fl_install_from_path(str(preferred_path))
    if sys.platform != "win32":
        # macOS: pick the newest .app bundle; no registry validation.
        cands = []
        for d in _candidate_fl_dirs():
            exe = os.path.join(d, "Contents", "MacOS", "FL Studio")
            if not os.path.isfile(exe):
                macos_dir = os.path.join(d, "Contents", "MacOS")
                if os.path.isdir(macos_dir):
                    for name in os.listdir(macos_dir):
                        if name.lower().startswith("fl"):
                            exe = os.path.join(macos_dir, name)
                            break
            if not os.path.isfile(exe):
                continue
            vn = _version_number_from_name(os.path.basename(d))
            cands.append((vn, d, exe))
        if not cands:
            return None
        cands.sort(key=lambda x: x[0], reverse=True)
        vn, folder, exe = cands[0]
        return FLInstall(exe=exe, folder=folder, version_name=os.path.basename(folder),
                         registry_root="", registry_key="")
    cands: list[tuple[int, str, str]] = []
    for d in _candidate_fl_dirs():
        exe = os.path.join(d, "FL64.exe")
        if not os.path.isfile(exe):
            exe = os.path.join(d, "FL64 (scaled).exe")
        if not os.path.isfile(exe):
            continue
        vn = _version_number_from_name(os.path.basename(d))
        cands.append((vn, d, exe))
    cands.sort(key=lambda x: x[0], reverse=True)

    for vn, folder, exe in cands:
        roots = _registry_root_candidates(vn)
        # если точный ключ не найден, ищем любой FL Studio XX с WAVRenderForm
        for root in roots:
            key = root + "\\General\\WAVRenderForm"
            if _registry_key_exists(key):
                return FLInstall(exe=exe, folder=folder,
                                 version_name=os.path.basename(folder),
                                 registry_root=root, registry_key=key)
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Software\\Image-Line", 0, winreg.KEY_READ) as k:
                i = 0
                while True:
                    try:
                        sub = winreg.EnumKey(k, i)
                    except OSError:
                        break
                    i += 1
                    if not sub.lower().startswith("fl studio"):
                        continue
                    root = "Software\\Image-Line\\" + sub
                    key = root + "\\General\\WAVRenderForm"
                    if _registry_key_exists(key):
                        return FLInstall(exe=exe, folder=folder,
                                         version_name=os.path.basename(folder),
                                         registry_root=root, registry_key=key)
        except OSError:
            pass
    return None


# ---------------------------------------------------------------------------
# Процессы FL Studio
# ---------------------------------------------------------------------------

def list_fl_processes() -> list[tuple[int, str]]:
    """Список (pid, image_name) запущенных процессов FL Studio."""
    if sys.platform != "win32":
        # macOS: best-effort via pgrep.
        try:
            r = subprocess.run(["pgrep", "-f", "FL Studio"], capture_output=True, text=True)
        except OSError:
            return []
        out: list[tuple[int, str]] = []
        for line in (r.stdout or "").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append((int(line), "FL Studio"))
            except ValueError:
                pass
        return out
    try:
        r = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                           creationflags=CREATE_NO_WINDOW, errors="replace")
    except OSError:
        return []
    out: list[tuple[int, str]] = []
    for row in csv.reader(io.StringIO(r.stdout)):
        if len(row) < 2:
            continue
        name = row[0].strip()
        if name.lower() in FL_IMAGE_NAMES:
            try:
                out.append((int(row[1].strip()), name))
            except ValueError:
                pass
    return out


def fl_running() -> bool:
    return bool(list_fl_processes())


def kill_fl_processes() -> None:
    """Принудительно закрывает все процессы FL Studio и ждёт их завершения."""
    if sys.platform != "win32":
        for pid, _name in list_fl_processes():
            try:
                subprocess.run(["kill", "-9", str(pid)], capture_output=True)
            except OSError:
                pass
        deadline = time.time() + 6.0
        while time.time() < deadline and list_fl_processes():
            time.sleep(0.2)
        return
    for pid, _name in list_fl_processes():
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True,
                       creationflags=CREATE_NO_WINDOW)
    deadline = time.time() + 6.0
    while time.time() < deadline and list_fl_processes():
        time.sleep(0.2)


def wait_fl_exit(timeout: float = 6.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not list_fl_processes():
            return True
        time.sleep(0.15)
    return not list_fl_processes()


def close_fl_gracefully(timeout: float = 2.0) -> None:
    """Пытается закрыть FL штатно (WM_CLOSE главному окну), затем kill."""
    procs = {pid for pid, _ in list_fl_processes()}
    if not procs:
        return
    for w in _enum_top_windows():
        if w[1] in procs and w[2] == "TFruityLoopsMainForm":
            user32.PostMessageW(w[0], WM_CLOSE, 0, 0)
    if wait_fl_exit(timeout):
        return
    kill_fl_processes()


def _fl_dialogs(pids: Iterable[int], cls_name: str) -> list[dict]:
    pidset = set(pids)
    res = []
    for hwnd, pid, cls, title, vis, rect in _enum_top_windows():
        if vis and pid in pidset and cls == cls_name:
            res.append({"hwnd": hwnd, "pid": pid, "cls": cls, "title": title, "rect": rect})
    return res


def _dialog_text(hwnd: int) -> str:
    parts: list[str] = []
    for c in _enum_child_windows(hwnd):
        if c["text"] and c["text"] not in parts:
            parts.append(c["text"])
    if not parts:
        buf = ctypes.create_unicode_buffer(1024)
        user32.GetWindowTextW(hwnd, buf, 1024)
        if buf.value:
            parts.append(buf.value)
    return " | ".join(parts)[:500]


def _visible_windows_for_pid(pid: int) -> list[dict]:
    out = []
    for hwnd, wpid, cls, title, vis, rect in _enum_top_windows():
        if wpid == pid and vis:
            out.append({"hwnd": hwnd, "pid": wpid, "cls": cls, "title": title, "rect": rect})
    return out


# ---------------------------------------------------------------------------
# Реестр: снимок / применение / восстановление
# ---------------------------------------------------------------------------

def read_registry_values(key_path: str) -> dict[str, list]:
    values: dict[str, list] = {}
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_READ) as k:
        i = 0
        while True:
            try:
                name, val, typ = winreg.EnumValue(k, i)
            except OSError:
                break
            values[name] = [val, typ]
            i += 1
    return values


def write_registry_values(key_path: str, values: dict[str, list]) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as k:
        for name, pair in values.items():
            val, typ = pair[0], pair[1]
            winreg.SetValueEx(k, name, 0, typ, val)


def registry_diff(key_path: str, snapshot: dict[str, list]) -> list[str]:
    cur = read_registry_values(key_path)
    diffs: list[str] = []
    for k, pair in snapshot.items():
        if k not in cur:
            diffs.append(tr(f"нет значения {k}", f"missing value {k}"))
        elif cur[k][0] != pair[0] or cur[k][1] != pair[1]:
            diffs.append(k)
    for k in cur:
        if k not in snapshot:
            diffs.append(tr(f"лишнее значение {k}", f"extra value {k}"))
    return diffs


def _write_reg_backup(fl: FLInstall, snapshot: dict[str, list]) -> None:
    data = {"key_path": fl.registry_key, "registry_root": fl.registry_root,
            "fl_exe": fl.exe, "values": snapshot}
    tmp = REG_BACKUP_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, REG_BACKUP_PATH)


def recover_registry_backup(log: Optional[Callable[[str], None]] = None) -> bool:
    if sys.platform != "win32":
        return False
    """Восстанавливает настройки из оставшегося backup-файла (после сбоя).

    Если FL Studio запущен, восстановление откладывается (нельзя менять ключи
    под работающим FL). Возвращает True, если backup был обработан/удалён.
    """
    if not os.path.isfile(REG_BACKUP_PATH):
        return False
    if fl_running():
        if log:
            log(tr("FL Studio запущен — отложено восстановление настроек рендера.",
                   "FL Studio is running — restoring render settings is postponed."))
        return False
    try:
        with open(REG_BACKUP_PATH, encoding="utf-8") as f:
            data = json.load(f)
        key = data.get("key_path")
        vals = data.get("values") or {}
        if key and _registry_key_exists(key):
            write_registry_values(key, vals)
            diffs = registry_diff(key, vals)
            if diffs:
                raise RegistryError(tr("не удалось сверить восстановленные значения: ",
                                        "restored values check failed: ") + ", ".join(diffs))
        os.remove(REG_BACKUP_PATH)
        if log:
            log(tr("Восстановлены настройки рендера FL Studio, оставшиеся от прошлого запуска.",
                   "Restored FL Studio render settings left from the previous run."))
        return True
    except Exception as e:  # noqa: BLE001
        if log:
            log(tr(f"Не удалось восстановить backup настроек FL: {e}",
                   f"Could not restore the FL settings backup: {e}"))
        return False


@dataclass
class RenderSettings:
    mp3: bool = False
    wav: bool = False
    stems: bool = False
    mp3_bitrate: int = 192
    wav_depth: str = "24"         # 16 | 24 | 32
    timeout: int = 600


class RegistrySession:
    """Временное переопределение WAVRenderForm с обязательным восстановлением."""

    def __init__(self, fl: FLInstall, settings: RenderSettings,
                 log: Optional[Callable[[str], None]] = None):
        self.fl = fl
        self.settings = settings
        self.log = log
        self.snapshot: Optional[dict[str, list]] = None
        self.applied: Optional[dict[str, list]] = None
        self._entered = False

    def _say(self, msg: str, level: str = "info") -> None:
        if self.log:
            try:
                self.log(msg, level)  # type: ignore[misc]
            except TypeError:
                self.log(msg)  # type: ignore[misc]

    def _override(self, values: dict[str, list], name: str, new_val: str) -> None:
        if name in values:
            _old, typ = values[name]
            values[name] = [new_val if typ in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) else int(new_val), typ]
        else:
            values[name] = [new_val, winreg.REG_SZ]

    def apply(self, settings: RenderSettings) -> None:
        if sys.platform != "win32":
            self.settings = settings
            return
        """Применяет настройки для очередного режима рендера (FL должен быть закрыт)."""
        if self.snapshot is None:
            raise RegistryError(tr("сессия реестра не открыта", "registry session is not open"))
        if fl_running():
            raise RegistryError(tr("FL Studio запущен — нельзя менять настройки рендера.",
                                    "FL Studio is running — render settings cannot be changed."))
        mod = {k: list(v) for k, v in self.snapshot.items()}
        # Всегда: не открывать проводник после рендера, стерео, нужный batch.
        self._override(mod, "OpenRenderLocationBox", "0")
        self._override(mod, "ChannelsBox", "0")
        self._override(mod, "BatchBox", "1" if settings.stems else "0")
        if settings.wav or settings.stems:
            depth = settings.wav_depth if settings.wav_depth in WAV_DEPTH_TO_WFBOX else "24"
            self._override(mod, "WFBox", WAV_DEPTH_TO_WFBOX[depth])
        if settings.mp3:
            bitrate = settings.mp3_bitrate if settings.mp3_bitrate in MP3_BITRATE_TO_SLIDER else 192
            self._override(mod, "MP3BitrateSlider", MP3_BITRATE_TO_SLIDER[bitrate])
        write_registry_values(self.fl.registry_key, mod)
        self.applied = mod
        self.settings = settings

    def __enter__(self) -> "RegistrySession":
        if sys.platform != "win32":
            self.snapshot = {}
            self._entered = True
            self.settings = self.settings
            return self
        if fl_running():
            raise RegistryError(tr("FL Studio уже запущен. Закройте его перед рендером.",
                                    "FL Studio is already running. Close it before rendering."))
        if not _registry_key_exists(self.fl.registry_key):
            raise RegistryError(tr("Не найден ключ настроек рендера FL Studio в реестре: ",
                                    "FL Studio render settings key not found in the registry: ") + self.fl.registry_key)
        recover_registry_backup()
        self.snapshot = read_registry_values(self.fl.registry_key)
        _write_reg_backup(self.fl, self.snapshot)
        try:
            self.apply(self.settings)
            self._entered = True
        except Exception:
            # немедленно откатываем
            try:
                write_registry_values(self.fl.registry_key, self.snapshot)
            finally:
                try:
                    os.remove(REG_BACKUP_PATH)
                except OSError:
                    pass
            raise
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if sys.platform != "win32":
            return False
        # FL не должен остаться запущенным до восстановления реестра.
        try:
            if fl_running():
                close_fl_gracefully(1.5)
                if fl_running():
                    kill_fl_processes()
        except Exception:
            try:
                kill_fl_processes()
            except Exception:
                pass
        if self.snapshot is not None:
            try:
                write_registry_values(self.fl.registry_key, self.snapshot)
                diffs = registry_diff(self.fl.registry_key, self.snapshot)
                if diffs:
                    raise RegistryError(tr("после восстановления остались отличия: ",
                                            "differences remain after restore: ") + ", ".join(diffs))
                try:
                    os.remove(REG_BACKUP_PATH)
                except OSError:
                    pass
                self._say(tr("Настройки рендера FL Studio восстановлены.",
                             "FL Studio render settings restored."), "ok")
            except Exception as e:  # noqa: BLE001
                self._say(tr(f"ОШИБКА восстановления настроек FL: {e}. Backup: {REG_BACKUP_PATH}",
                             f"FL settings restore ERROR: {e}. Backup: {REG_BACKUP_PATH}"), "err")
                # backup-файл не удаляем — восстановится при следующем запуске
        return False


# ---------------------------------------------------------------------------
# Голосовые теги: поиск и замена тишиной
# ---------------------------------------------------------------------------

DEFAULT_TAG_KEYWORDS = [
    "voicetag",
    "voice tag",
    "voice tags",
    "watermark",
    "prod by",
    "produced by",
    "prodby",
    "beats by",
    "beat by",
    "tag",
    "tags",
    "tagged",
]
SILENCE_SUPPORTED = {".wav", ".mp3"}
AUDIO_EXTS = {".wav", ".mp3", ".ogg", ".flac", ".aiff", ".aif", ".m4a", ".opus", ".wma"}
_TAG_BEFORE = r"(?<![0-9a-zа-яё])"
_TAG_AFTER = r"(?![0-9a-zа-яё])"
_tag_regex_cache: dict[str, re.Pattern] = {}


def normalize_keywords(keywords: Optional[Iterable[str]]) -> list[str]:
    """Убирает пустые слова и дубликаты (без учёта регистра), сохраняя порядок."""
    out: list[str] = []
    seen: set[str] = set()
    for kw in keywords or ():
        if not isinstance(kw, str):
            continue
        k = " ".join(kw.split()).strip()
        if k and k.casefold() not in seen:
            seen.add(k.casefold())
            out.append(k)
    return out


def parse_keywords(text) -> list[str]:
    if text is None:
        return []
    if isinstance(text, str):
        parts = re.split(r"[,;\n]+", text)
    else:
        parts = list(text)
    return normalize_keywords(parts)


def _keyword_pattern(kw: str) -> re.Pattern:
    k = kw.casefold().strip()
    pat = _tag_regex_cache.get(k)
    if pat is None:
        parts = [re.escape(p) for p in re.split(r"[\s._\-]+", k) if p]
        if not parts:
            parts = [re.escape(k)]
        body = r"[\s._\-]+".join(parts)
        pat = re.compile(_TAG_BEFORE + body + _TAG_AFTER)
        _tag_regex_cache[k] = pat
    return pat


def _basename_any(path: str) -> str:
    """Имя файла для путей Windows и POSIX независимо от текущей ОС."""
    return re.split(r"[\\/]", str(path or ""))[-1]


def _match_tag_stem(stem: str, keywords: Optional[Iterable[str]] = None) -> Optional[str]:
    """Возвращает совпавшее слово словаря для строки без расширения или None."""
    low = str(stem or "").casefold()
    kws = DEFAULT_TAG_KEYWORDS if keywords is None else keywords
    for kw in kws:
        k = str(kw).strip()
        if not k:
            continue
        if _keyword_pattern(k).search(low):
            return k
    return None


def match_tag(filename: str, keywords: Optional[Iterable[str]] = None) -> Optional[str]:
    """Возвращает совпавшее слово словаря или None.

    Совпадение ищется по имени файла без расширения, без учёта регистра.
    Слово должно стоять целиком (по краям — не буква/цифра); пробелы, точки,
    «_» и «-» внутри слова взаимозаменяемы: «prod by» найдёт «prod_by_mike».
    """
    stem = os.path.splitext(_basename_any(filename))[0]
    return _match_tag_stem(stem, keywords)


def _skip_dir(name: str) -> bool:
    return name.lower() == "backup"


def scan_tags_in_dir(root_dir: str, keywords: Optional[Iterable[str]] = None) -> list[dict]:
    """Ищет аудиофайлы-теги в папке проекта (рекурсивно, кроме Backup)."""
    kws = list(DEFAULT_TAG_KEYWORDS) if keywords is None else list(keywords)
    found: list[dict] = []
    if not root_dir or not os.path.isdir(root_dir):
        return found
    for cur, dirs, files in os.walk(root_dir):
        dirs[:] = [d for d in dirs if not _skip_dir(d) and d != "_work"]
        for fn in files:
            ext = os.path.splitext(fn)[1].lower()
            if ext not in AUDIO_EXTS:
                continue
            kw = match_tag(fn, kws)
            if kw:
                full = os.path.join(cur, fn)
                found.append({
                    "path": full,
                    "rel": os.path.relpath(full, root_dir),
                    "name": fn,
                    "ext": ext,
                    "keyword": kw,
                    "supported": ext in SILENCE_SUPPORTED,
                })
    found.sort(key=lambda x: x["rel"].lower())
    return found


# --- WAV ---

def make_silent_wav(src: str, dst: str) -> None:
    """Создаёт валидный беззвучный WAV той же длительности/формата (PCM/float)."""
    with open(src, "rb") as f:
        riff = f.read(12)
        if len(riff) < 12 or riff[:4] not in (b"RIFF", b"RF64") or riff[8:12] != b"WAVE":
            raise ValueError("не WAV (RIFF/WAVE)")
        fmt = None
        data_size = None
        file_size = os.path.getsize(src)
        while True:
            hdr = f.read(8)
            if len(hdr) < 8:
                break
            cid, size = struct.unpack("<4sI", hdr)
            if cid == b"fmt ":
                fmt = f.read(size)
                if size & 1:
                    f.read(1)
            elif cid == b"data":
                pos = f.tell()
                remaining = max(0, file_size - pos)
                data_size = remaining if (size == 0 or size > remaining or size == 0xFFFFFFFF) else size
                break
            else:
                if size > file_size:
                    break
                f.seek(size + (size & 1), os.SEEK_CUR)
    if fmt is None or data_size is None or len(fmt) < 16:
        raise ValueError("в WAV не найден fmt/data")
    tag, ch, rate, _avg, align, bits = struct.unpack_from("<HHIIHH", fmt, 0)
    if tag == 0xFFFE and len(fmt) >= 26:
        tag = struct.unpack_from("<H", fmt, 24)[0]
    if tag not in (1, 3):
        raise ValueError(f"WAV формат {tag} не PCM/float — замена тишиной не поддерживается")
    if ch <= 0 or rate <= 0 or bits <= 0:
        raise ValueError("некорректный fmt WAV")
    if align <= 0:
        align = max(1, ch * ((bits + 7) // 8))
    data_len = (int(data_size) // align) * align
    if data_len <= 0:
        raise ValueError("пустой data в WAV")
    byte_rate = rate * align
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + data_len, b"WAVE", b"fmt ", 16,
        tag, ch, rate, byte_rate, align, bits, b"data", data_len,
    )
    zero_block = b"\x00" * (1024 * 1024 // align * align)
    tmp = dst + ".tmp"
    with open(tmp, "wb") as o:
        o.write(header)
        left = data_len
        while left > 0:
            n = min(left, len(zero_block))
            o.write(zero_block[:n])
            left -= n
    os.replace(tmp, dst)


# --- MP3 ---

_MP3_BITRATES = {
    (1, 1): [0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448],
    (1, 2): [0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384],
    (1, 3): [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
    (2, 1): [0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256],
    (2, 2): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
    (2, 3): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
}
_MP3_SR = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}


def mp3_duration(path: str) -> float:
    """Длительность MP3 сканированием кадров (поддержка CBR/VBR, MPEG1/2/2.5 L3)."""
    try:
        data = open(path, "rb").read()
    except OSError:
        return 0.0
    n = len(data)
    i = 0
    if n >= 10 and data[:3] == b"ID3":
        sz = ((data[6] & 0x7F) << 21) | ((data[7] & 0x7F) << 14) | ((data[8] & 0x7F) << 7) | (data[9] & 0x7F)
        i = 10 + sz + (10 if data[5] & 0x10 else 0)
    end = n
    if n >= 128 and data[-128:-125] == b"TAG":
        end = n - 128
    dur = 0.0
    frames = 0
    while i + 4 <= end:
        b0, b1, b2, b3 = data[i], data[i + 1], data[i + 2], data[i + 3]
        if b0 != 0xFF or (b1 & 0xE0) != 0xE0:
            i += 1
            continue
        ver_bits = (b1 >> 3) & 3      # 3=MPEG1, 2=MPEG2, 0=MPEG2.5
        layer_bits = (b1 >> 1) & 3    # 1=Layer III
        br_idx = (b2 >> 4) & 0xF
        sr_idx = (b2 >> 2) & 3
        pad = (b2 >> 1) & 1
        if ver_bits == 1 or layer_bits != 1 or br_idx in (0, 15) or sr_idx == 3:
            i += 1
            continue
        ver_group = 1 if ver_bits == 3 else 2
        br = _MP3_BITRATES[(ver_group, 3)][br_idx] * 1000
        sr = _MP3_SR[ver_bits][sr_idx]
        spf = 1152 if ver_bits == 3 else 576
        flen = (144 if ver_bits == 3 else 72) * br // sr + pad
        if flen < 4:
            i += 1
            continue
        dur += spf / sr
        frames += 1
        i += flen
    if frames == 0:
        # грубая оценка: 128 kbps
        return max(0.05, (end - 0) * 8.0 / 128000.0)
    return dur


def make_silent_mp3(src: str, dst: str) -> None:
    """Создаёт валидный беззвучный MP3 (MPEG1 Layer III, 128 kbps, 44.1 kHz)."""
    dur = mp3_duration(src)
    rate, frame_len, spf = 44100, 417, 1152
    frames = max(1, int(round(dur * rate / spf)))
    header = bytes([0xFF, 0xFB, 0x90, 0x00])
    frame = header + b"\x00" * (frame_len - 4)
    tmp = dst + ".tmp"
    with open(tmp, "wb") as o:
        block = frame * 256
        left = frames
        while left > 0:
            k = min(left, 256)
            o.write(block if k == 256 else frame * k)
            left -= k
    os.replace(tmp, dst)


def silence_file(src: str, dst: Optional[str] = None) -> None:
    target = dst or src
    ext = os.path.splitext(src)[1].lower()
    tmp = target + ".silence.tmp" + ext
    try:
        if ext == ".wav":
            make_silent_wav(src, tmp)
        elif ext == ".mp3":
            make_silent_mp3(src, tmp)
        else:
            raise ValueError(tr(f"формат {ext or '?'} не поддерживается для замены тишиной",
                               f"format {ext or '?'} is not supported for silence replacement"))
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _silence_rel_files(work_root: str, tags: list[dict]) -> tuple[list[str], list[str]]:
    """Заменяет теги в рабочей копии. Возвращает (заменённые, пропущенные)."""
    done, skipped = [], []
    for t in tags:
        rel = t["rel"]
        target = os.path.join(work_root, rel)
        if not os.path.isfile(target):
            skipped.append(f"{rel} {tr('(нет в копии)', '(missing in copy)')}")
            continue
        if t["ext"] not in SILENCE_SUPPORTED:
            skipped.append(f"{rel} ({tr(t['ext'] + ' не поддерживается', t['ext'] + ' is not supported')})")
            continue
        try:
            silence_file(target)
            done.append(rel)
        except Exception as e:  # noqa: BLE001
            skipped.append(f"{rel} ({e})")
    return done, skipped


# ---------------------------------------------------------------------------
# Проекты: входные файлы, zip, рабочая копия
# ---------------------------------------------------------------------------

@dataclass
class ProjectItem:
    id: int
    name: str
    source: str                 # flp | zip | folder
    source_path: str            # исходный .flp / .zip / папка
    member: str = ""            # путь .flp внутри zip (для source == zip)
    root_dir: str = ""          # папка проекта для source != zip
    status: str = "pending"     # pending | rendering | done | skipped | error
    error: str = ""
    warning: str = ""           # проект отрендерен, но с ошибкой (например, нет плагина)
    tags: list = field(default_factory=list)
    outputs: list = field(default_factory=list)


@dataclass
class RenderOptions:
    out_dir: str
    mp3: bool = True
    wav: bool = False
    stems: bool = False
    mp3_bitrate: int = 192
    wav_depth: str = "24"
    remove_tags: bool = True
    tag_keywords: list[str] = field(default_factory=list)
    tag_formats: list[str] = field(default_factory=lambda: ["mp3", "wav", "stems"])
    skip_existing: bool = True
    per_project_folder: bool = True
    timeout: int = 600

    def modes(self) -> list[str]:
        return [m for m in ("mp3", "wav", "stems") if bool(getattr(self, m))]


def _is_backup_path(parts: Iterable[str]) -> bool:
    return any(p.lower() == "backup" for p in parts)


def find_flp_files(root_dir: str) -> list[str]:
    out: list[str] = []
    for cur, dirs, files in os.walk(root_dir):
        dirs[:] = [d for d in dirs if not _skip_dir(d) and d != "_work"]
        for fn in files:
            if fn.lower().endswith(".flp"):
                out.append(os.path.join(cur, fn))
    out.sort(key=lambda p: p.lower())
    return out


def find_zip_files(root_dir: str) -> list[str]:
    out: list[str] = []
    for cur, dirs, files in os.walk(root_dir):
        dirs[:] = [d for d in dirs if not _skip_dir(d) and d != "_work"]
        for fn in files:
            if fn.lower().endswith(".zip"):
                out.append(os.path.join(cur, fn))
    out.sort(key=lambda p: p.lower())
    return out


def _decode_zip_name(info: zipfile.ZipInfo) -> str:
    name = info.filename
    if not (info.flag_bits & 0x800):
        try:
            name = name.encode("cp437").decode("cp866")
        except Exception:  # noqa: BLE001
            try:
                name = name.encode("cp437").decode("utf-8")
            except Exception:  # noqa: BLE001
                pass
    return name.replace("\\", "/")


def list_zip_flps(zip_path: str) -> list[tuple[str, str]]:
    """[(decoded_name, original_member_name)] для .flp в zip (кроме Backup)."""
    out: list[tuple[str, str]] = []
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            dec = _decode_zip_name(info)
            parts = dec.split("/")
            if _is_backup_path(parts[:-1]):
                continue
            if dec.lower().endswith(".flp"):
                out.append((dec, info.filename))
    out.sort(key=lambda x: x[0].lower())
    return out


def _safe_extract_member(dst_root: str, name: str) -> Optional[str]:
    name = name.replace("\\", "/")
    # убираем диск/ведущие слэши
    name = re.sub(r"^[A-Za-z]:", "", name).lstrip("/")
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    if _is_backup_path(parts[:-1]):
        return None
    target = os.path.abspath(os.path.join(dst_root, *parts))
    root_abs = os.path.abspath(dst_root)
    if not (target == root_abs or target.startswith(root_abs + os.sep)):
        return None
    return target


def extract_zip(zip_path: str, dst_root: str) -> None:
    """Безопасно распаковывает zip (без Backups, с исправлением кодировки имён)."""
    os.makedirs(dst_root, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            dec = _decode_zip_name(info)
            target = _safe_extract_member(dst_root, dec)
            if not target:
                continue
            if info.is_dir() or dec.endswith("/"):
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, length=1024 * 1024)
            # базовое время модификации
            try:
                ts = time.mktime(info.date_time + (0, 0, -1))
                os.utime(target, (ts, ts))
            except Exception:  # noqa: BLE001
                pass


def _copy_project_tree(src_root: str, dst_root: str) -> None:
    def ignore(_dir, names):
        return {n for n in names if _skip_dir(n) or n == "_work"}

    shutil.copytree(src_root, dst_root, ignore=ignore, dirs_exist_ok=True)


def _decoded_member(zip_path: str, member: str) -> str:
    """Декодированное имя файла внутри zip (по исходному имени из ZipInfo)."""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            for info in zf.infolist():
                if info.filename == member:
                    return _decode_zip_name(info)
    except Exception:  # noqa: BLE001
        pass
    return member.replace("\\", "/")


def _scan_zip_tags(zip_path: str, keywords: Optional[Iterable[str]] = None,
                   base_dir: str = "") -> list[dict]:
    kws = list(DEFAULT_TAG_KEYWORDS) if keywords is None else list(keywords)
    prefix = base_dir.replace("\\", "/").strip("/")
    if prefix:
        prefix += "/"
    found: list[dict] = []
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            dec = _decode_zip_name(info)
            if prefix and not dec.casefold().startswith(prefix.casefold()):
                continue
            parts = dec.split("/")
            if _is_backup_path(parts[:-1]):
                continue
            fn = parts[-1]
            ext = os.path.splitext(fn)[1].lower()
            if ext not in AUDIO_EXTS:
                continue
            kw = match_tag(fn, kws)
            if kw:
                found.append({"path": dec, "rel": dec, "name": fn, "ext": ext,
                              "keyword": kw, "supported": ext in SILENCE_SUPPORTED})
    found.sort(key=lambda x: x["rel"].lower())
    return found


def _merge_flp_tags(tags: list[dict], flp_data: bytes,
                    keywords: Optional[Iterable[str]] = None,
                    root_dir: str = "") -> list[dict]:
    """Добавляет к найденным файлам теги из содержимого .flp (каналы/сэмплы)."""
    flp_tags = scan_flp_tags_bytes(flp_data, keywords, root_dir)
    if not flp_tags:
        return tags
    by_name = {str(t.get("name") or "").casefold(): t for t in tags}
    for ft in flp_tags:
        key = str(ft.get("name") or "").casefold()
        t = by_name.get(key)
        if t is None:
            tags.append(ft)
            by_name[key] = ft
            continue
        refs = t.setdefault("flp_refs", [])
        for ref in (ft.get("flp_refs") or []):
            if ref and ref not in refs:
                refs.append(ref)
        if not t.get("sample_path") and ft.get("sample_path"):
            t["sample_path"] = ft["sample_path"]
        t["in_flp"] = True
    return tags


def scan_item_tags(item: ProjectItem, keywords: Optional[Iterable[str]] = None) -> list[dict]:
    """Предварительный поиск тегов: файлы рядом с проектом и ссылки внутри .flp."""
    try:
        if item.source == "zip":
            dec = _decoded_member(item.source_path, item.member)
            tags = _scan_zip_tags(item.source_path, keywords, os.path.dirname(dec))
            try:
                with zipfile.ZipFile(item.source_path) as zf:
                    data = zf.read(item.member)
                tags = _merge_flp_tags(tags, data, keywords)
            except Exception:  # noqa: BLE001
                pass
            return tags
        root = item.root_dir or os.path.dirname(item.source_path)
        tags = scan_tags_in_dir(root, keywords)
        try:
            with open(item.source_path, "rb") as f:
                data = f.read()
            tags = _merge_flp_tags(tags, data, keywords, root)
        except Exception:  # noqa: BLE001
            pass
        return tags
    except Exception:  # noqa: BLE001
        return []


_next_item_id = 0


def _new_item_id() -> int:
    global _next_item_id
    _next_item_id += 1
    return _next_item_id


def expand_inputs(paths: Iterable[str]) -> list[ProjectItem]:
    """Превращает входные .flp/.zip/папки в список проектов (без рендера).

    Для zip имя проекта берётся из имени архива (а не из .flp внутри), потому что
    многие сохраняют проекты как «untitled.flp» внутри архива.
    """
    items: list[ProjectItem] = []
    for raw in paths:
        p = os.path.abspath(os.path.expanduser(raw))
        if os.path.isdir(p):
            entries: list[tuple[str, str]] = []
            for flp in find_flp_files(p):
                entries.append(("flp", flp))
            for zp in find_zip_files(p):
                entries.append(("zip", zp))
            entries.sort(key=lambda e: e[1].lower())
            for kind, path in entries:
                if kind == "flp":
                    items.append(ProjectItem(id=_new_item_id(),
                                             name=os.path.splitext(os.path.basename(path))[0],
                                             source="folder", source_path=path,
                                             root_dir=os.path.dirname(path)))
                else:
                    try:
                        flps = list_zip_flps(path)
                    except (zipfile.BadZipFile, OSError):
                        continue
                    zip_name = os.path.splitext(os.path.basename(path))[0]
                    for dec, member in flps:
                        items.append(ProjectItem(id=_new_item_id(), name=zip_name,
                                                 source="zip", source_path=path, member=member))
        elif os.path.isfile(p) and p.lower().endswith(".zip"):
            try:
                flps = list_zip_flps(p)
            except (zipfile.BadZipFile, OSError):
                continue
            zip_name = os.path.splitext(os.path.basename(p))[0]
            for dec, member in flps:
                items.append(ProjectItem(id=_new_item_id(), name=zip_name,
                                         source="zip", source_path=p, member=member))
        elif os.path.isfile(p) and p.lower().endswith(".flp"):
            items.append(ProjectItem(id=_new_item_id(), name=os.path.splitext(os.path.basename(p))[0],
                                     source="flp", source_path=p, root_dir=os.path.dirname(p)))
    return items


def unique_name(base: str, used: set[str]) -> str:
    name = base or "project"
    cand = name
    n = 2
    while cand.casefold() in used:
        cand = f"{name} ({n})"
        n += 1
    used.add(cand.casefold())
    return cand


def output_dir_for(item: ProjectItem, opts: RenderOptions) -> str:
    if opts.per_project_folder:
        return os.path.join(opts.out_dir, item.name)
    return opts.out_dir


def single_output_path(item: ProjectItem, opts: RenderOptions, ext: str) -> str:
    return os.path.join(output_dir_for(item, opts), item.name + "." + ext)


def stem_base_name(item: ProjectItem, opts: RenderOptions) -> str:
    """Базовое имя для стемов. В плоской папке добавляем суффикс, чтобы
    файлы одного проекта не пересекались с проектами-префиксами."""
    return item.name + ("" if opts.per_project_folder else "__stems")


def _is_valid_wav(path: str) -> bool:
    try:
        size = os.path.getsize(path)
        if size < 44:
            return False
        with open(path, "rb") as f:
            hdr = f.read(12)
        if hdr[:4] not in (b"RIFF", b"RF64") or hdr[8:12] != b"WAVE":
            return False
        if hdr[:4] == b"RIFF":
            riff_size = struct.unpack("<I", hdr[4:8])[0]
            return abs((riff_size + 8) - size) <= 64
        return True
    except OSError:
        return False


def _is_valid_mp3(path: str) -> bool:
    try:
        if os.path.getsize(path) < 128:
            return False
        with open(path, "rb") as f:
            head = f.read(4)
        return head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0)
    except OSError:
        return False


def list_stem_outputs(item: ProjectItem, opts: RenderOptions) -> list[str]:
    d = output_dir_for(item, opts)
    if not os.path.isdir(d):
        return []
    prefix = (stem_base_name(item, opts) + "_").casefold()
    out = []
    for fn in os.listdir(d):
        low = fn.casefold()
        if low.startswith(prefix) and low.endswith(".wav"):
            full = os.path.join(d, fn)
            if _is_valid_wav(full):
                out.append(full)
    out.sort(key=lambda p: p.casefold())
    return out


def mode_already_rendered(item: ProjectItem, opts: RenderOptions, mode: str) -> bool:
    if mode == "stems":
        return bool(list_stem_outputs(item, opts))
    p = single_output_path(item, opts, mode)
    if not os.path.isfile(p):
        return False
    if mode == "wav":
        return _is_valid_wav(p)
    if mode == "mp3":
        return _is_valid_mp3(p)
    return os.path.getsize(p) > 0


def is_already_rendered(item: ProjectItem, opts: RenderOptions) -> bool:
    modes = opts.modes()
    return bool(modes) and all(mode_already_rendered(item, opts, m) for m in modes)


# ---------------------------------------------------------------------------
# Channel Rack -> микшер: проверка и автоназначение треков (правка FLP)
# ---------------------------------------------------------------------------

_FL_MAX_INSERTS = 125
_FL_EV_ROUTED_LEGACY = 22      # FL <= 24.1: байт, -1 Current, 0 Master, 1.. вставки
_FL_EV_ROUTED_MODERN = 104     # FL >= 24.2: word, 0 = не назначен/Master, 1.. вставки


class _FlpEvent:
    __slots__ = ("id", "ext", "start", "data_start", "size")

    def __init__(self, eid, ext, start, data_start, size):
        self.id = eid
        self.ext = ext
        self.start = start
        self.data_start = data_start
        self.size = size


def _read_varint(data: bytes, i: int, end: int) -> tuple[int, int]:
    v = 0
    shift = 0
    while True:
        if i >= end:
            raise RenderError("повреждён FLP: обрезан размер события")
        c = data[i]
        i += 1
        v |= (c & 0x7F) << shift
        if not (c & 0x80):
            return v, i
        shift += 7
        if shift > 35:
            raise RenderError("повреждён FLP: слишком длинный размер события")


def _parse_flp(data: bytes) -> dict:
    """Разбирает контейнер FLP на события (без изменения данных)."""
    if len(data) < 22 or data[:4] != b"FLhd":
        raise RenderError("это не файл FL Studio (.flp)")
    hlen = struct.unpack_from("<I", data, 4)[0]
    dt = 8 + hlen
    if dt + 8 > len(data) or data[dt:dt + 4] != b"FLdt":
        raise RenderError("повреждён заголовок FLP")
    dlen = struct.unpack_from("<I", data, dt + 4)[0]
    d_start = dt + 8
    d_end = d_start + dlen
    if d_end > len(data):
        raise RenderError("файл FLP обрезан")
    events: list[_FlpEvent] = []
    i = d_start
    while i < d_end:
        start = i
        eid = data[i]
        i += 1
        ext = None
        if eid == 172:
            if i + 4 > d_end:
                raise RenderError("повреждён FLP: обрезан расширенный ID")
            ext = struct.unpack_from("<I", data, i)[0]
            i += 4
            cls = (ext >> 28) & 0xF
            if cls == 0:
                size = 1
            elif cls == 4:
                size = 2
            elif cls == 8:
                size = 4
            else:
                size, i = _read_varint(data, i, d_end)
        elif eid < 64:
            size = 1
        elif eid < 128:
            size = 2
        elif eid < 192:
            size = 4
        else:
            size, i = _read_varint(data, i, d_end)
        ds = i
        i += size
        if i > d_end:
            raise RenderError("повреждён FLP: событие выходит за границу данных")
        events.append(_FlpEvent(eid, ext, start, ds, size))
    return {"dt_len_pos": dt + 4, "data_start": d_start, "data_end": d_end, "events": events}


def _flp_text(data: bytes, ev: _FlpEvent) -> str:
    raw = data[ev.data_start:ev.data_start + ev.size]
    try:
        return raw.decode("utf-16-le", "ignore").rstrip("\x00")
    except Exception:  # noqa: BLE001
        return ""


def _flp_version(data: bytes, events: list[_FlpEvent]) -> tuple[int, int]:
    for ev in events:
        if ev.id == 199 and ev.ext is None:
            raw = data[ev.data_start:ev.data_start + ev.size].split(b"\x00")[0]
            m = re.match(rb"(\d+)\.(\d+)", raw)
            if m:
                return int(m.group(1)), int(m.group(2))
    return (0, 0)


# события, которые начинают новую секцию и закрывают блок канала
_FLP_CHANNEL_STOP_IDS = {64, 99, 98, 100, 233, 236, 238, 241}


def _flp_channels(data: bytes, events: list[_FlpEvent]) -> tuple[list[dict], int]:
    """Список каналов Channel Rack и индекс события, где каналы заканчиваются."""
    chans: list[dict] = []
    end_idx = len(events)
    n = len(events)
    i = 0
    while i < n:
        e = events[i]
        if not (e.id == 64 and e.ext is None and e.size == 2):
            i += 1
            continue
        iid = struct.unpack_from("<H", data, e.data_start)[0]
        ch = {"iid": iid, "type": None, "name": "", "sample": "", "internal": "",
              "r104": None, "r22": None, "ev104": None, "ev22": None, "ev21": None}
        j = i + 1
        while j < n:
            f = events[j]
            if f.ext is None and f.id in _FLP_CHANNEL_STOP_IDS:
                break
            if f.ext is None:
                if f.id == 21 and f.size == 1:
                    ch["type"] = data[f.data_start]
                    ch["ev21"] = f
                elif f.id == 104 and f.size == 2:
                    ch["r104"] = struct.unpack_from("<H", data, f.data_start)[0]
                    ch["ev104"] = f
                elif f.id == 22 and f.size == 1:
                    ch["r22"] = struct.unpack_from("<b", data, f.data_start)[0]
                    ch["ev22"] = f
                elif f.id == 203:
                    ch["name"] = _flp_text(data, f)
                elif f.id == 196:
                    ch["sample"] = _flp_text(data, f)
                elif f.id == 201:
                    ch["internal"] = _flp_text(data, f)
            j += 1
        chans.append(ch)
        i = j
    # конец секции каналов: индекс первого события-«стопа» после последнего канала
    if chans:
        last_i = None
        for k in range(n - 1, -1, -1):
            if events[k].id == 64 and events[k].ext is None and events[k].size == 2:
                last_i = k
                break
        if last_i is not None:
            for j in range(last_i + 1, n):
                if events[j].ext is None and events[j].id in _FLP_CHANNEL_STOP_IDS:
                    end_idx = j
                    break
    return chans, end_idx


def _flp_insert_names(data: bytes, events: list[_FlpEvent], start_idx: int) -> dict[int, str]:
    """Имена треков микшера: {номер вставки: имя} (0 — Master)."""
    names: dict[int, str] = {}
    blocks: list[list[_FlpEvent]] = []
    cur: list[_FlpEvent] = []
    for k in range(start_idx, len(events)):
        f = events[k]
        cur.append(f)
        if f.ext is None and f.id == 147 and f.size == 4:
            blocks.append(cur)
            cur = []
    for gi, blk in enumerate(blocks):
        if gi == 0:
            continue  # Master
        name = ""
        for f in blk:
            if f.ext is None and f.id == 204:
                name = _flp_text(data, f)
        names[gi] = name
    return names


def _channel_assignable(ch: dict) -> bool:
    typ = ch["type"]
    if typ in (3, 5) or typ is None:  # Layer и Automation не звучат сами
        return False
    if typ == 0 and not ch["sample"] and not ch["internal"]:
        if (ch["name"] or "").strip().casefold() in ("", "sampler"):
            return False  # пустой стандартный канал Sampler
    return True


def _audio_file_channel(ch: dict) -> bool:
    """Канал, привязанный к аудиофайлу (сэмпл / консолидированное аудио)."""
    typ = ch["type"]
    if typ == 4:  # Audio clip
        return True
    if typ == 0 and (ch.get("sample") or ch.get("internal")):
        return True
    return False


def plan_flp_channel_routing(data: bytes) -> tuple[list[dict], int]:
    """План автоназначения: каналы без выбранного трека микшера получают свой Insert.

    Возвращает ([(iid, channel, insert, insert_name), ...], id_события_маршрутизации).
    Уже назначенные каналы не меняются.
    """
    parsed = _parse_flp(data)
    events: list[_FlpEvent] = parsed["events"]
    ver = _flp_version(data, events)
    chans, ch_end = _flp_channels(data, events)
    if ver == (0, 0):
        has104 = any(ch["ev104"] is not None for ch in chans)
        modern = has104 or not any(ch["ev22"] is not None for ch in chans)
    else:
        modern = ver >= (24, 2)
    route_event = _FL_EV_ROUTED_MODERN if modern else _FL_EV_ROUTED_LEGACY
    inserts = _flp_insert_names(data, events, ch_end)

    used: set[int] = set()
    unassigned: list[dict] = []
    for ch in chans:
        if modern:
            r = ch["r104"]
            routed = r is not None and r > 0
        else:
            r = ch["r22"]
            if _audio_file_channel(ch):
                # Для аудиофайлов считаем Master (0) и отсутствие события «---» неназначенным,
                # чтобы каждый файл получил свой трек микшера (иначе не попадёт в стемы).
                routed = r is not None and r != 0
            else:
                routed = r is not None  # в старых FLP отсутствие события 22 = «---»
        if routed:
            if r and r > 0:
                used.add(int(r))
        elif _channel_assignable(ch):
            unassigned.append(ch)

    free = [i for i in range(1, _FL_MAX_INSERTS + 1) if i not in used]
    plan: list[dict] = []
    for ch in unassigned:
        if not free:
            break
        pick = None
        cname = (ch["name"] or "").strip().casefold()
        if cname:
            for ins in free:
                nm = (inserts.get(ins) or "").strip().casefold()
                if nm and nm == cname:
                    pick = ins
                    break
        if pick is None:
            pick = free[0]
        free.remove(pick)
        plan.append({"iid": ch["iid"],
                     "channel": ch["name"] or f"Канал {ch['iid']}",
                     "insert": pick,
                     "insert_name": inserts.get(pick) or ""})
    return plan, route_event


def apply_flp_channel_routing(data: bytes, plan: list[dict], route_event: int) -> bytes:
    """Записывает маршрутизацию каналов в FLP (возвращает новые байты файла)."""
    if not plan:
        return data
    parsed = _parse_flp(data)
    events: list[_FlpEvent] = parsed["events"]
    chans, _end = _flp_channels(data, events)
    by_iid = {ch["iid"]: ch for ch in chans}
    edits: list[tuple[int, int, bytes]] = []
    for p in plan:
        ch = by_iid.get(p["iid"])
        if ch is None:
            continue
        ins = int(p["insert"])
        if route_event == _FL_EV_ROUTED_MODERN:
            payload = struct.pack("<H", ins)
            ev = ch["ev104"]
            if ev is not None:
                edits.append((ev.data_start, ev.data_start + ev.size, payload))
            else:
                anchor = ch["ev21"]
                pos = (anchor.data_start + anchor.size) if anchor is not None else None
                if pos is None:
                    continue
                edits.append((pos, pos, bytes([route_event]) + payload))
        else:
            if 1 <= ins <= 127:
                payload = struct.pack("<b", ins)
            else:
                continue
            ev = ch["ev22"]
            if ev is not None:
                edits.append((ev.data_start, ev.data_start + ev.size, payload))
            else:
                anchor = ch["ev21"]
                pos = (anchor.data_start + anchor.size) if anchor is not None else None
                if pos is None:
                    continue
                edits.append((pos, pos, bytes([route_event]) + payload))
    if not edits:
        return data
    edits.sort(key=lambda x: (x[0], x[1]))
    out = bytearray()
    pos = 0
    for s, e, nb in edits:
        if s < pos:
            continue
        out += data[pos:s]
        out += nb
        pos = e
    out += data[pos:]
    new_len = len(out) - parsed["data_start"]
    struct.pack_into("<I", out, parsed["dt_len_pos"], new_len)
    return bytes(out)


def scan_flp_tags_bytes(data: bytes, keywords: Optional[Iterable[str]] = None,
                        root_dir: str = "") -> list[dict]:
    """Ищет голосовые теги по каналам внутри .flp (имя канала или файла сэмпла)."""
    kws = list(DEFAULT_TAG_KEYWORDS) if keywords is None else list(keywords)
    if not kws or not data:
        return []
    try:
        parsed = _parse_flp(data)
        events = parsed["events"]
        chans, _end = _flp_channels(data, events)
    except Exception:  # noqa: BLE001
        return []
    found: list[dict] = []
    seen: set[str] = set()
    for ch in chans:
        sample = str(ch.get("sample") or "").strip()
        cname = str(ch.get("name") or "").strip()
        typ = ch.get("type")
        is_audio = typ == 4 or (typ == 0 and bool(sample))
        base = _basename_any(sample) if sample else ""
        kw = None
        if base:
            kw = _match_tag_stem(os.path.splitext(base)[0], kws)
        if kw is None and is_audio and cname:
            kw = _match_tag_stem(cname, kws)
        if kw is None:
            continue
        fname = base or (cname + ".wav")
        ext = os.path.splitext(fname)[1].lower()
        key = (sample or cname).casefold()
        if key in seen:
            continue
        seen.add(key)
        refs = [sample] if sample else []
        found.append({
            "path": sample or fname,
            "rel": fname,
            "name": fname,
            "ext": ext,
            "keyword": kw,
            "supported": ext in SILENCE_SUPPORTED,
            "source": "flp",
            "sample_path": sample,
            "flp_refs": refs,
            "channel_name": cname,
            "in_flp": True,
        })
    return found


def _encode_varint(v: int) -> bytes:
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def rewrite_flp_sample_paths(data: bytes, replacements: dict[str, str]) -> bytes:
    """Меняет пути сэмплов (события 196) в копии FLP, сохраняя остальные байты."""
    if not replacements:
        return data
    parsed = _parse_flp(data)
    events: list[_FlpEvent] = parsed["events"]
    edits: dict[int, bytes] = {}
    for ev in events:
        if ev.ext is not None or ev.id != 196:
            continue
        old = _flp_text(data, ev)
        new = replacements.get(old)
        if not new or new == old:
            continue
        payload = new.encode("utf-16-le") + b"\x00\x00"
        edits[ev.start] = bytes([196]) + _encode_varint(len(payload)) + payload
    if not edits:
        return data
    out = bytearray(data[:parsed["data_start"]])
    for ev in events:
        if ev.start in edits:
            out += edits[ev.start]
        else:
            out += data[ev.start:ev.data_start + ev.size]
    out += data[parsed["data_end"]:]
    struct.pack_into("<I", out, parsed["dt_len_pos"], len(out) - parsed["data_start"])
    return bytes(out)


def _make_silent_placeholder(dst: str, ext: str, seconds: float = 1.0) -> None:
    """Создаёт короткий беззвучный WAV/MP3, если исходный файл тега недоступен."""
    ext = ext.lower()
    if ext == ".wav":
        rate, ch, bits = 44100, 2, 16
        align = ch * (bits // 8)
        data_len = int(rate * seconds) * align
        header = struct.pack(
            "<4sI4s4sIHHIIHH4sI",
            b"RIFF", 36 + data_len, b"WAVE", b"fmt ", 16,
            1, ch, rate, rate * align, align, bits, b"data", data_len,
        )
        tmp = dst + ".tmp"
        with open(tmp, "wb") as o:
            o.write(header)
            zero_block = b"\x00" * (1024 * 1024 // align * align)
            left = data_len
            while left > 0:
                n = min(left, len(zero_block))
                o.write(zero_block[:n])
                left -= n
        os.replace(tmp, dst)
        return
    if ext == ".mp3":
        rate, frame_len, spf = 44100, 417, 1152
        frames = max(1, int(round(seconds * rate / spf)))
        frame = bytes([0xFF, 0xFB, 0x90, 0x00]) + b"\x00" * (frame_len - 4)
        tmp = dst + ".tmp"
        with open(tmp, "wb") as o:
            o.write(frame * frames)
        os.replace(tmp, dst)
        return
    raise ValueError(tr(f"формат {ext or '?'} не поддерживается для замены тишиной",
                       f"format {ext or '?'} is not supported for silence replacement"))


def _silence_tags_in_work(work_root: str, tags: list[dict]) -> tuple[list[str], list[str], dict[str, str]]:
    """Заменяет теги тишиной в рабочей копии.

    Возвращает (заменённые, пропущенные, {исходный путь сэмпла в FLP: путь к тишине}).
    Оригинальные файлы тегов на диске не изменяются.
    """
    done: list[str] = []
    skipped: list[str] = []
    ref_map: dict[str, str] = {}
    root_abs = os.path.abspath(work_root)
    silent_dir = os.path.join(root_abs, "_tags_silent")
    used_names: set[str] = set()
    for idx, t in enumerate(tags):
        rel = str(t.get("rel") or "")
        name = str(t.get("name") or _basename_any(t.get("sample_path") or rel) or f"tag_{idx}")
        ext = str(t.get("ext") or os.path.splitext(name)[1]).lower()
        display = rel or name
        copy_path = ""
        if rel and not os.path.isabs(rel):
            cand = os.path.abspath(os.path.join(root_abs, rel))
            if (cand == root_abs or cand.startswith(root_abs + os.sep)) and os.path.isfile(cand):
                copy_path = cand
        target: Optional[str] = None
        if copy_path and ext in SILENCE_SUPPORTED:
            try:
                silence_file(copy_path)
                target = copy_path
                done.append(display)
            except Exception as e:  # noqa: BLE001
                skipped.append(f"{display} ({e})")
        elif ext and ext not in SILENCE_SUPPORTED:
            skipped.append(f"{display} ({tr(ext + ' не поддерживается', ext + ' is not supported')})")
        else:
            src = str(t.get("sample_path") or "")
            if src and not os.path.isfile(src):
                src = ""
            if not src and copy_path:
                src = copy_path
            if not src:
                base_low = name.casefold()
                for cur_dir, dirs, files in os.walk(root_abs):
                    dirs[:] = [d for d in dirs if d != "_tags_silent"]
                    for fn in files:
                        if fn.casefold() == base_low:
                            src = os.path.join(cur_dir, fn)
                            break
                    if src:
                        break
            if not src and ext not in SILENCE_SUPPORTED:
                skipped.append(f"{display} {tr('(файл не найден)', '(file not found)')}")
            else:
                os.makedirs(silent_dir, exist_ok=True)
                base_fn = _basename_any(src) if src else (name if os.path.splitext(name)[1] else name + ext)
                stem_fn, ext_fn = os.path.splitext(base_fn)
                fn = base_fn
                if fn.casefold() in used_names:
                    fn = f"{stem_fn}_{idx}{ext_fn}"
                used_names.add(fn.casefold())
                dst = os.path.join(silent_dir, fn)
                try:
                    if src:
                        silence_file(src, dst)
                    else:
                        # исходный файл недоступен — делаем беззвучную заглушку,
                        # чтобы FL не показывал ошибку отсутствующего сэмпла
                        _make_silent_placeholder(dst, ext)
                    target = dst
                    done.append(base_fn)
                except Exception as e:  # noqa: BLE001
                    skipped.append(f"{display} ({e})")
        if target:
            for ref in (t.get("flp_refs") or []):
                if ref:
                    ref_map[str(ref)] = target
            sp = t.get("sample_path")
            if sp and t.get("in_flp"):
                ref_map[str(sp)] = target
    return done, skipped, ref_map


@dataclass
class PreparedProject:
    flp_path: str
    work_root: str
    tags: list[dict]
    silenced: list[str]
    skipped_tags: list[str]
    routed: list[dict] = field(default_factory=list)
    cleanup_dir: Optional[str] = None


def prepare_project(item: ProjectItem, keywords: Optional[Iterable[str]] = None, log=None,
                    silence: bool = True) -> PreparedProject:
    """Готовит проект к рендеру: распаковка/копия, маршрутизация каналов и замена тегов тишиной."""
    os.makedirs(WORK_ROOT, exist_ok=True)
    kws = list(DEFAULT_TAG_KEYWORDS) if keywords is None else list(keywords)
    cleanup: Optional[str] = None

    def say(msg, level="info"):
        if log:
            try:
                log(msg, level)
            except TypeError:
                log(msg)

    try:
        flp_is_copy = False
        rel_flp = ""
        orig_root = ""
        if item.source == "zip":
            cleanup = os.path.join(WORK_ROOT, "zip_" + uuid.uuid4().hex[:10])
            extract_zip(item.source_path, cleanup)
            # ищем распакованный flp по декодированному имени
            decoded = _decoded_member(item.source_path, item.member)
            flp = os.path.join(cleanup, *[p for p in decoded.replace("\\", "/").split("/") if p not in ("", ".")])
            if not os.path.isfile(flp):
                # запасной поиск по имени
                cands = [f for f in find_flp_files(cleanup) if os.path.basename(f).casefold() == os.path.basename(flp).casefold()]
                if cands:
                    flp = cands[0]
                else:
                    raise RenderError(tr("в распакованном архиве не найден .flp", "no .flp found in the unpacked archive"))
            root = os.path.dirname(flp)
            flp_is_copy = True
        else:
            # flp / folder — оригинальная папка проекта
            orig_flp = item.source_path
            root = item.root_dir or os.path.dirname(orig_flp)
            rel_flp = os.path.relpath(orig_flp, root)
            orig_root = root
            flp = orig_flp

        try:
            with open(flp, "rb") as f:
                flp_data = f.read()
        except Exception:  # noqa: BLE001
            flp_data = b""
        tags = scan_tags_in_dir(root, kws) if silence else []
        if silence and flp_data:
            tags = _merge_flp_tags(tags, flp_data, kws, root)

        # маршрутизация каналов Channel Rack -> микшер (только чтение плана)
        routed: list[dict] = []
        route_plan: list[dict] = []
        route_event_id = 0
        try:
            route_plan, route_event_id = plan_flp_channel_routing(flp_data)
        except Exception as e:  # noqa: BLE001
            say(tr(f"Не удалось проверить маршрутизацию каналов FLP: {e}",
                   f"Could not check FLP channel routing: {e}"), "warn")
            route_plan = []

        need_routing = bool(route_plan)
        need_tags = bool(silence and tags)

        if flp_is_copy:
            work_root = root
        elif need_routing or need_tags:
            cleanup = os.path.join(WORK_ROOT, "copy_" + uuid.uuid4().hex[:10])
            _copy_project_tree(orig_root, cleanup)
            flp_work = os.path.join(cleanup, rel_flp)
            if not os.path.isfile(flp_work):
                raise RenderError(tr("не удалось создать рабочую копию проекта", "could not create a working copy of the project"))
            flp = flp_work
            work_root = os.path.dirname(flp_work)
        else:
            return PreparedProject(flp_path=flp, work_root=root, tags=[], silenced=[], skipped_tags=[],
                                   cleanup_dir=cleanup)

        if need_routing:
            with open(flp, "rb") as f:
                flp_data = f.read()
            new_data = apply_flp_channel_routing(flp_data, route_plan, route_event_id)
            with open(flp, "wb") as f:
                f.write(new_data)
            routed = route_plan

        silenced: list[str] = []
        skipped_tags: list[str] = []
        if need_tags:
            silenced, skipped_tags, ref_map = _silence_tags_in_work(work_root, tags)
            if ref_map:
                with open(flp, "rb") as f:
                    cur_data = f.read()
                new_data = rewrite_flp_sample_paths(cur_data, ref_map)
                with open(flp, "wb") as f:
                    f.write(new_data)
        return PreparedProject(flp_path=flp, work_root=work_root, tags=tags, silenced=silenced,
                               skipped_tags=skipped_tags, routed=routed, cleanup_dir=cleanup)
    except Exception:
        if cleanup:
            shutil.rmtree(cleanup, ignore_errors=True)
        raise


# ---------------------------------------------------------------------------
# Рендер через командную строку FL
# ---------------------------------------------------------------------------

def _render_error_dialogs(pids: Iterable[int]) -> list[dict]:
    return _fl_dialogs(pids, "TMsgForm")


def _cleanup_work(cleanup_dir: Optional[str]) -> None:
    if cleanup_dir and os.path.isdir(cleanup_dir):
        shutil.rmtree(cleanup_dir, ignore_errors=True)
    try:
        if os.path.isdir(WORK_ROOT) and not os.listdir(WORK_ROOT):
            os.rmdir(WORK_ROOT)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Рендер через окно экспорта FL (и обычные файлы, и стемы)
# ---------------------------------------------------------------------------

def _force_foreground(hwnd: int) -> bool:
    fg = user32.GetForegroundWindow()
    cur_tid = int(kernel32.GetCurrentThreadId())
    fg_tid = int(user32.GetWindowThreadProcessId(fg, None))
    tgt_tid = int(user32.GetWindowThreadProcessId(hwnd, None))
    tids = {t for t in (fg_tid, tgt_tid) if t}
    for tid in tids:
        user32.AttachThreadInput(cur_tid, tid, True)
    try:
        user32.ShowWindow(hwnd, SW_RESTORE)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.SetActiveWindow(hwnd)
        user32.SetFocus(hwnd)
    finally:
        for tid in tids:
            user32.AttachThreadInput(cur_tid, tid, False)
    time.sleep(0.35)
    if int(user32.GetForegroundWindow()) == hwnd:
        return True
    # Windows может блокировать SetForegroundWindow; нажатие Alt снимает блокировку.
    try:
        _key_press(VK_MENU)
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.25)
    except Exception:  # noqa: BLE001
        pass
    return int(user32.GetForegroundWindow()) == hwnd


def _key_press(vk: int, ctrl: bool = False, shift: bool = False) -> None:
    """Нажатие клавиши (с модификаторами) через keybd_event."""
    if ctrl:
        user32.keybd_event(VK_CONTROL, 0, 0, 0)
    if shift:
        user32.keybd_event(VK_SHIFT, 0, 0, 0)
    if ctrl or shift:
        time.sleep(0.03)
    user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.05)
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
    if shift:
        user32.keybd_event(VK_SHIFT, 0, KEYEVENTF_KEYUP, 0)
    if ctrl:
        user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)


def _press_enter(hwnd: int, settle: float = 0.15) -> None:
    """Выводит окно на передний план и нажимает Enter."""
    _force_foreground(hwnd)
    time.sleep(0.12)
    _key_press(VK_RETURN)
    time.sleep(settle)


def _main_form(pid: int) -> Optional[dict]:
    for w in _visible_windows_for_pid(pid):
        if w["cls"] == "TFruityLoopsMainForm":
            return w
    return None


def _wait_for(pred, timeout: float, interval: float = 0.25, stop_event=None):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if stop_event is not None and stop_event.is_set():
            raise RenderCancelled(tr("остановлено пользователем", "stopped by user"))
        v = pred()
        if v:
            return v
        time.sleep(interval)
    return None


def _problem_dialogs(pid: int) -> list[dict]:
    """Видимые диалоги-сообщения FL Studio (ошибки загрузки, отсутствие плагинов)."""
    out: list[dict] = []
    for w in _visible_windows_for_pid(pid):
        cls = w["cls"]
        if cls in PROBLEM_DIALOG_CLASSES:
            out.append(w)
        elif cls == "#32770":
            ctrls = _enum_child_windows(w["hwnd"])
            if any(c["cls"] == "Edit" and c["id"] == 1001 for c in ctrls):
                continue  # диалог сохранения файла — не ошибка
            if any(c["cls"] == "Button" and c["id"] in (1, 2, 6) for c in ctrls):
                out.append(w)
    return out


def _title_loaded(title: str, flp_path: str = "") -> bool:
    """Заголовок главного окна FL говорит, что проект уже загружен."""
    t = (title or "").strip()
    low = t.lower()
    if not t:
        return False
    if any(k in low for k in ("opening", "loading", "открытие", "загрузка", "подождите")):
        return False
    if " - fl studio" in low:
        return True
    stem = os.path.splitext(os.path.basename(flp_path))[0].strip().lower()
    if len(stem) >= 3 and stem in low and low != "fl studio 2026":
        return True
    return False


def _try_dismiss_problem_dialog(dlg: dict, stop_event=None) -> bool:
    """Пытается закрыть диалог ошибки FL клавишей Enter. True — если закрылся."""
    hwnd = dlg["hwnd"]
    pid = dlg["pid"]
    for _ in range(2):
        if stop_event is not None and stop_event.is_set():
            raise RenderCancelled(tr("остановлено пользователем", "stopped by user"))
        try:
            _press_enter(hwnd)
        except Exception:  # noqa: BLE001
            pass
        t0 = time.time()
        while time.time() - t0 < 3.0:
            if stop_event is not None and stop_event.is_set():
                raise RenderCancelled(tr("остановлено пользователем", "stopped by user"))
            if not any(w["hwnd"] == hwnd for w in _visible_windows_for_pid(pid)):
                return True
            time.sleep(0.1)
    return False


def _wait_project_loaded(pid: int, flp_path: str, timeout: float, stop_event=None,
                         warnings_out: Optional[list[str]] = None, say=None) -> str:
    """Ждёт, пока FL Studio полностью загрузит проект (заголовок с именем проекта)."""
    def log(msg, level="info"):
        if say:
            say(msg, level)
    deadline = time.time() + max(30.0, float(timeout))
    loaded_since: Optional[float] = None
    last_say = time.time()
    title = ""
    while time.time() < deadline:
        if stop_event is not None and stop_event.is_set():
            raise RenderCancelled(tr("остановлено пользователем", "stopped by user"))
        if pid not in [p for p, _ in list_fl_processes()]:
            raise RenderError(tr("FL Studio закрылся при открытии проекта", "FL Studio closed while opening the project"))
        dlgs = _problem_dialogs(pid)
        if dlgs:
            loaded_since = None
            dlg = dlgs[0]
            text = _dialog_text(dlg["hwnd"]) or dlg["title"] or dlg["cls"]
            log(tr(f"FL Studio: диалог «{text}» — пробую пропустить ошибку клавишей Enter…",
                   f"FL Studio: dialog “{text}” — trying to skip the error with Enter…"), "warn")
            if _try_dismiss_problem_dialog(dlg, stop_event):
                if warnings_out is not None:
                    w = tr(f"проблема загрузки проекта ({text})", f"project load problem ({text})")
                    if w not in warnings_out:
                        warnings_out.append(w)
                log(tr("Ошибка пропущена (Enter) — проект откроется без проблемного плагина/файла.",
                       "Error skipped (Enter) — the project will open without the problem plugin/file."), "warn")
                time.sleep(0.3)
                continue
            raise RenderError(tr(f"не удалось закрыть окно ошибки FL Studio: {text}",
                                 f"could not close the FL Studio error window: {text}"))
        m = _main_form(pid)
        if m:
            title = m["title"] or ""
            if _title_loaded(title, flp_path):
                if loaded_since is None:
                    loaded_since = time.time()
                elif time.time() - loaded_since >= 0.8 and not _problem_dialogs(pid):
                    return title
            else:
                loaded_since = None
        if time.time() - last_say > 8.0:
            now_txt = title or tr("запуск FL Studio", "FL Studio is starting")
            log(tr(f"Ждём полной загрузки проекта… (сейчас: {now_txt})",
                   f"Waiting for the project to finish loading… (now: {now_txt})"), "info")
            last_say = time.time()
        time.sleep(0.25)
    raise RenderError(tr(f"проект не загрузился за {int(timeout)} с — FL Studio не перешёл в рабочее состояние",
                         f"the project did not load in {int(timeout)} s — FL Studio did not become ready"))


def _main_form_any() -> Optional[dict]:
    """Главное окно любого запущенного процесса FL Studio."""
    pids = {p for p, _ in list_fl_processes()}
    if not pids:
        return None
    for hwnd, pid, cls, title, vis, rect in _enum_top_windows():
        if vis and pid in pids and cls == "TFruityLoopsMainForm":
            return {"hwnd": hwnd, "pid": pid, "cls": cls, "title": title, "rect": rect}
    return None


def _find_save_dialog(pid: int) -> Optional[dict]:
    """Диалог сохранения FL (#32770 с полем имени файла Edit id=1001)."""
    for w in _visible_windows_for_pid(pid):
        if w["cls"] != "#32770":
            continue
        controls = _enum_child_windows(w["hwnd"])
        if (any(c["cls"] == "Edit" and c["id"] == 1001 for c in controls)
                and any(c["cls"] == "Button" and c["id"] == 1 for c in controls)):
            return w
    return None


def _safe_remove(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        raise RenderError(tr(f"не удалось удалить старый файл {path}: {e}",
                             f"could not delete the old file {path}: {e}"))


def _click_window_client(hwnd: int, x: int, y: int) -> None:
    """Клик внутри окна оконными сообщениями: курсор мыши не двигается."""
    lp = ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)
    user32.PostMessageW(hwnd, WM_MOUSEMOVE, 0, lp)
    time.sleep(0.1)
    user32.PostMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lp)
    time.sleep(0.12)
    user32.PostMessageW(hwnd, WM_LBUTTONUP, 0, lp)


def _render_title_enabled_mp3(pid: int, rend_hwnd: int) -> bool:
    """FL добавляет «/mp3» в заголовок окна рендера, когда включён MP3."""
    for w in _visible_windows_for_pid(pid):
        if w["hwnd"] == rend_hwnd:
            return "mp3" in (w["title"] or "").lower()
    return False


def _enable_mp3_in_render(pid: int, rend_hwnd: int, stop_event=None) -> bool:
    """Включает MP3 в панели «Output format» окна рендера (WAV остаётся включён).

    Клик отправляется оконным сообщением непосредственно панели TVectorPanel:
    курсор мыши не перехватывается и не двигается.
    """
    if _render_title_enabled_mp3(pid, rend_hwnd):
        return True
    if sys.platform != "win32":
        return False
    for attempt in range(3):
        if stop_event is not None and stop_event.is_set():
            raise RenderCancelled(tr("остановлено пользователем", "stopped by user"))
        ctrls = _enum_child_windows(rend_hwnd)
        panels = [c for c in ctrls if c["cls"] == "TVectorPanel"
                  and "output format" in (c["text"] or "").lower()]
        if not panels:
            panels = [c for c in ctrls if c["cls"] == "TVectorPanel"
                      and "формат" in (c["text"] or "").lower()]
        if not panels:
            return False
        l, t, r, b = panels[0]["rect"]
        w = max(1, r - l)
        h = max(1, b - t)
        # Переключатель MP3 в первом ряду панели (WAV MP3 OGG FLAC MID M4A):
        # первый и третий раз — по кружку MP3, второй — по подписи «MP3».
        fx = (62.0 if attempt != 1 else 83.0) / 417.0
        x = int(round(w * fx))
        y = int(round(h * 9.0 / 139.0))
        try:
            _click_window_client(panels[0]["hwnd"], x, y)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.45)
        if _render_title_enabled_mp3(pid, rend_hwnd):
            return True
    return False


def render_gui(fl: FLInstall, flp_path: str, out_dir: str, base_name: str, modes,
               timeout: int = 600, stop_event: Optional[threading.Event] = None,
               log=None, warnings_out: Optional[list[str]] = None,
               stem_base: Optional[str] = None) -> list[str]:
    """Рендер через окно экспорта FL Studio горячими клавишами (без мыши).

    modes: "mp3" | "wav" | "stems" или список режимов. Несколько режимов
    рендерятся за один запуск FL Studio:
      * MP3 + WAV — Ctrl+R (WAV), затем в окне рендера включается MP3;
      * WAV + стемы, MP3 + стемы, MP3 + WAV + стемы — BatchBox=1
        (Split mixer tracks) и, если нужен MP3, включение MP3 в окне рендера.
        FL пишет стемы (Master-стем — это WAV-микс) и MP3 за один проход.
      * только MP3 — Ctrl+Shift+R (MP3 уже включён).

    MP3 включается оконным сообщением панели «Output format», без курсора мыши.

    FL открывает проект, программа ждёт полной загрузки (по заголовку окна),
    затем: Ctrl+R (WAV/стемы) или Ctrl+Shift+R (MP3) → диалог сохранения →
    Enter → окно рендера → включение MP3 при необходимости → Enter (Start).

    Если при загрузке FL сообщает об ошибке (например, нет плагина), программа
    пытается закрыть диалог клавишей Enter и продолжает: проект рендерится с
    ошибкой, её описание добавляется в warnings_out и лог.

    Возвращает список созданных файлов (абсолютные пути в out_dir) в порядке
    режимов: mp3, wav, stems.
    """
    def say(msg, level="info"):
        if log:
            try:
                log(msg, level)
            except TypeError:
                log(msg)

    if isinstance(modes, str):
        mode_list = [modes]
    else:
        wanted = {str(m).strip().lower() for m in (modes or [])}
        mode_list = [m for m in ("mp3", "wav", "stems") if m in wanted]
    if not mode_list or any(m not in ("mp3", "wav", "stems") for m in mode_list):
        raise ValueError(tr(f"неизвестный режим рендера: {modes}", f"unknown render mode: {modes}"))

    has_mp3 = "mp3" in mode_list
    has_wav = "wav" in mode_list
    has_stems = "stems" in mode_list
    mp3_only = mode_list == ["mp3"]
    stem_base = stem_base or base_name

    os.makedirs(out_dir, exist_ok=True)
    if fl_running():
        close_fl_gracefully(1.0)
        if fl_running():
            kill_fl_processes()

    tmp_dir: Optional[str] = None
    if has_stems:
        tmp_dir = os.path.join(out_dir, "flp_stems_" + uuid.uuid4().hex[:8])
        os.makedirs(tmp_dir, exist_ok=True)
        work_dir = tmp_dir
    else:
        work_dir = out_dir
        if has_mp3:
            _safe_remove(os.path.join(out_dir, base_name + ".mp3"))
        if has_wav:
            _safe_remove(os.path.join(out_dir, base_name + ".wav"))

    dlg_base = stem_base if has_stems else base_name
    save_target = os.path.join(work_dir, dlg_base + (".mp3" if mp3_only else ".wav"))

    # FL Studio не меняет заголовок окна для проектов с именем вроде «untitled»,
    # поэтому открываем копию проекта с уникальным именем — по нему надёжно
    # определяем момент полной загрузки. Копия лежит рядом с оригиналом, чтобы
    # относительные пути к сэмплам остались рабочими; оригинал не трогаем.
    open_path = flp_path
    temp_copy: Optional[str] = None
    try:
        if os.path.isfile(flp_path):
            src_dir = os.path.dirname(flp_path) or "."
            src_stem = os.path.splitext(os.path.basename(flp_path))[0]
            temp_copy = os.path.join(src_dir, f"{src_stem}_render_{uuid.uuid4().hex[:8]}.flp")
            shutil.copy2(flp_path, temp_copy)
            open_path = temp_copy
    except Exception:  # noqa: BLE001
        temp_copy = None
        open_path = flp_path

    t0 = time.time()
    try:
        args = f'"{fl.exe}" "{open_path}"'
        subprocess.Popen(args, cwd=os.path.dirname(open_path) or ".", stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        mainw = _wait_for(_main_form_any, 25, 0.3, stop_event)
        if not mainw:
            pids = [p for p, _ in list_fl_processes()]
            dialogs = _render_error_dialogs(pids) if pids else []
            if dialogs:
                raise RenderError(_dialog_text(dialogs[0]["hwnd"]) or tr("ошибка при открытии проекта", "error opening the project"))
            raise RenderError(tr("FL Studio не запустился или не появилось главное окно",
                                 "FL Studio did not start or its main window did not appear"))
        pid = mainw["pid"]

        # Ждём полной загрузки проекта: заголовок должен содержать имя проекта,
        # а не «Opening…» / «Loading…» / просто «FL Studio 2026».
        warnings: list[str] = []
        loaded_title = _wait_project_loaded(pid, open_path, timeout, stop_event, warnings, say)
        say(tr(f"Проект загружен: {loaded_title}", f"Project loaded: {loaded_title}"), "ok")
        if warnings_out is not None:
            for w in warnings:
                if w not in warnings_out:
                    warnings_out.append(w)
        mainw = _main_form(pid) or mainw

        # Экспорт горячими клавишами FL: Ctrl+R (WAV/стемы) или Ctrl+Shift+R (MP3).
        # Мышь не используется совсем: фокус возвращаем через SetForegroundWindow,
        # а перед экспортом клавишей F5 делаем активным окно Playlist — без этого
        # FL у части проектов не открывает диалог экспорта.
        # После диалога «Problems loading the project» фокус может остаться не на
        # главном окне, поэтому делаем несколько попыток с возвратом фокуса.
        save_dlg = None
        for attempt in range(1, 4):
            if stop_event is not None and stop_event.is_set():
                raise RenderCancelled(tr("остановлено пользователем", "stopped by user"))
            mwin = _main_form(pid) or mainw
            _force_foreground(mwin["hwnd"])
            time.sleep(0.35)
            # F5 — открыть/активировать Playlist.
            _key_press(VK_F5)
            time.sleep(0.45)
            if mp3_only:
                _key_press(VK_R, ctrl=True, shift=True)
            else:
                _key_press(VK_R, ctrl=True)
            wait_s = 6.0 if attempt < 3 else 8.0
            save_dlg = _wait_for(lambda: _find_save_dialog(pid), wait_s, 0.25, stop_event)
            if save_dlg:
                break
            dlgs = _problem_dialogs(pid)
            if dlgs:
                text = _dialog_text(dlgs[0]["hwnd"]) or dlgs[0]["title"] or dlgs[0]["cls"]
                say(tr(f"FL Studio: диалог «{text}» — закрываю Enter и повторяю экспорт…",
                       f"FL Studio: dialog “{text}” — closing it with Enter and retrying export…"), "warn")
                if _try_dismiss_problem_dialog(dlgs[0], stop_event):
                    if warnings_out is not None:
                        w = tr(f"проблема загрузки проекта ({text})", f"project load problem ({text})")
                        if w not in warnings_out:
                            warnings_out.append(w)
                    time.sleep(0.4)
                    continue
        if not save_dlg:
            dialogs = _problem_dialogs(pid)
            if dialogs:
                raise RenderError(_dialog_text(dialogs[0]["hwnd"]) or tr("ошибка при открытии экспорта", "error opening export"))
            raise RenderError(tr("не появилось окно сохранения файла (Ctrl+R / Ctrl+Shift+R)",
                                 "the save dialog did not appear (Ctrl+R / Ctrl+Shift+R)"))
        time.sleep(0.4)
        controls = _enum_child_windows(save_dlg["hwnd"])
        edits = [c for c in controls if c["cls"] == "Edit" and c["id"] == 1001]
        if not edits:
            edits = [c for c in controls if c["cls"] == "Edit"]
        save_btn = [c for c in controls if c["cls"] == "Button" and c["id"] == 1]
        if not edits:
            raise RenderError(tr("не удалось разобрать диалог сохранения FL Studio", "could not parse the FL Studio save dialog"))
        buf = ctypes.create_unicode_buffer(save_target)
        user32.SendMessageW(edits[0]["hwnd"], WM_SETTEXT, 0, ctypes.cast(buf, ctypes.c_void_p).value)
        time.sleep(0.25)
        # Enter в диалоге сохранения (если не сработал — повторно, затем кнопка «Сохранить»)
        user32.PostMessageW(save_dlg["hwnd"], WM_KEYDOWN, VK_RETURN, 0)
        user32.PostMessageW(save_dlg["hwnd"], WM_KEYUP, VK_RETURN, 0)
        time.sleep(0.8)
        if _find_save_dialog(pid) is not None:
            _press_enter(save_dlg["hwnd"])
            time.sleep(0.8)
        if _find_save_dialog(pid) is not None and save_btn:
            user32.PostMessageW(save_btn[0]["hwnd"], BM_CLICK, 0, 0)

        # Ждём окно рендера; при необходимости подтверждаем перезапись (Yes = 6)
        def find_render_dialog():
            for w in _visible_windows_for_pid(pid):
                if w["cls"] == "#32770" and w["hwnd"] != save_dlg["hwnd"]:
                    for c in _enum_child_windows(w["hwnd"]):
                        if c["cls"] == "Button" and c["id"] == 6:
                            user32.PostMessageW(c["hwnd"], BM_CLICK, 0, 0)
                            return None
            for w in _visible_windows_for_pid(pid):
                if w["cls"] == "TWAVRenderForm":
                    return w
            return None

        rend = _wait_for(find_render_dialog, 15, 0.25, stop_event)
        if not rend:
            dialogs = _problem_dialogs(pid)
            if dialogs:
                raise RenderError(_dialog_text(dialogs[0]["hwnd"]) or tr("ошибка при открытии рендера", "error opening render"))
            raise RenderError(tr("не появилось окно рендера FL Studio", "the FL Studio render window did not appear"))
        time.sleep(0.8)

        # WAV уже включён после Ctrl+R; если нужен ещё MP3 — включаем его в окне
        # рендера оконным сообщением (без курсора мыши).
        if has_mp3 and not mp3_only and not _render_title_enabled_mp3(pid, rend["hwnd"]):
            if not _enable_mp3_in_render(pid, rend["hwnd"], stop_event):
                raise RenderError(tr("не удалось включить MP3 в окне рендера FL Studio",
                                     "could not enable MP3 in the FL Studio render window"))
            time.sleep(0.4)

        # Запускаем рендер клавишей Enter в окне TWAVRenderForm (Render minimized / Start)
        _press_enter(rend["hwnd"])
        started = time.time()

        mp3_work = os.path.join(work_dir, dlg_base + ".mp3")
        wav_work = os.path.join(work_dir, dlg_base + ".wav")
        stems_prefix = (stem_base + "_").casefold()

        def outputs_now() -> list[tuple[str, int]]:
            res: list[tuple[str, int]] = []

            def add_file(p: str) -> None:
                try:
                    sz = os.path.getsize(p)
                except OSError:
                    sz = 0
                if sz > 0:
                    res.append((p, sz))

            if has_mp3:
                add_file(mp3_work)
            if has_wav and not has_stems:
                add_file(wav_work)
            if has_stems:
                try:
                    names = os.listdir(work_dir)
                except OSError:
                    names = []
                for fn in names:
                    low = fn.casefold()
                    if low.startswith(stems_prefix) and low.endswith(".wav"):
                        add_file(os.path.join(work_dir, fn))
            res.sort(key=lambda x: x[0].casefold())
            return res

        last_sig = None
        stable_since = None
        seen_files = False
        retried = False
        stable_need = 1.5 if has_stems else 1.8

        while True:
            if stop_event is not None and stop_event.is_set():
                raise RenderCancelled(tr("остановлено пользователем", "stopped by user"))
            now = time.time()
            pids = [p for p, _ in list_fl_processes()]
            if not pids:
                # FL закрылся сам — возможно, рендер завершён
                files = outputs_now()
                if files:
                    break
                raise RenderError(tr("FL Studio закрылся до создания файла", "FL Studio closed before creating the file"))
            dialogs = _render_error_dialogs(pids)
            if dialogs:
                raise RenderError(_dialog_text(dialogs[0]["hwnd"]) or tr("ошибка рендера FL Studio", "FL Studio render error"))
            rend_win = [w for w in _visible_windows_for_pid(pid) if w["cls"] == "TWAVRenderForm"]
            files = outputs_now()
            if files:
                seen_files = True
            sig = tuple((os.path.basename(p), sz) for p, sz in files)
            if sig != last_sig:
                last_sig = sig
                stable_since = now
            elif files and stable_since is not None and not rend_win:
                if now - stable_since >= stable_need:
                    break
            if not retried and now - started > 2.5 and not files and rend_win:
                # первый Enter мог не сработать — пробуем ещё раз
                _press_enter(rend_win[0]["hwnd"])
                retried = True
            if not seen_files and now - started > 25:
                raise RenderError(tr("рендер не запустился: файлы не создаются", "render did not start: no files are created"))
            if now - t0 > timeout:
                raise RenderError(tr(f"таймаут рендера ({timeout} с)", f"render timeout ({timeout} s)"))
            time.sleep(0.35)

        # Закрываем FL, чтобы он отпустил файлы и дозаписал их
        if list_fl_processes():
            close_fl_gracefully(1.5)
            if list_fl_processes():
                kill_fl_processes()
        time.sleep(0.3)

        # Проверяем и переносим результаты
        if has_stems:
            produced: list[str] = []
            for fn in sorted(os.listdir(tmp_dir)):
                low = fn.casefold()
                if not (low.startswith(stems_prefix) and low.endswith(".wav")):
                    continue
                src = os.path.join(tmp_dir, fn)
                if not _is_valid_wav(src):
                    continue
                produced.append(fn)
            if not produced:
                raise RenderError(tr("стемы не созданы или повреждены", "stems were not created or are damaged"))
            master_fn = None
            for fn in produced:
                track = fn[len(stem_base) + 1:-4]
                if track.casefold() == "master":
                    master_fn = fn
                    break
            if has_wav and not master_fn:
                raise RenderError(tr("не найден мастер-стем для WAV-микса",
                                     "the Master stem for the WAV mix was not found"))
            mp3_src = mp3_work
            if has_mp3:
                if not os.path.isfile(mp3_src):
                    raise RenderError(tr("MP3-файл не создан", "MP3 file was not created"))
                if not _is_valid_mp3(mp3_src) or mp3_duration(mp3_src) <= 0.05:
                    raise RenderError(tr("MP3-файл повреждён или не дописан", "MP3 file is damaged or incomplete"))
            # удаляем старые стемы этого проекта
            for fn in os.listdir(out_dir):
                low = fn.casefold()
                if low.startswith(stems_prefix) and low.endswith(".wav"):
                    try:
                        _safe_remove(os.path.join(out_dir, fn))
                    except RenderError:
                        pass
            new_wav = os.path.join(out_dir, base_name + ".wav")
            if has_wav:
                _safe_remove(new_wav)
                shutil.copy2(os.path.join(tmp_dir, master_fn), new_wav)
            stem_paths: list[str] = []
            for fn in produced:
                src = os.path.join(tmp_dir, fn)
                dst = os.path.join(out_dir, fn)
                _safe_remove(dst)
                os.replace(src, dst)
                stem_paths.append(dst)
            stem_paths.sort(key=lambda p: p.casefold())
            new_mp3 = os.path.join(out_dir, base_name + ".mp3")
            if has_mp3:
                _safe_remove(new_mp3)
                os.replace(mp3_src, new_mp3)
            by_mode = {
                "mp3": [new_mp3] if has_mp3 else [],
                "wav": [new_wav] if has_wav else [],
                "stems": stem_paths,
            }
            result: list[str] = []
            for m in mode_list:
                result.extend(by_mode[m])
            return result

        out: dict[str, list[str]] = {"mp3": [], "wav": []}
        if has_wav:
            if not os.path.isfile(wav_work):
                raise RenderError(tr("файл не создан", "file was not created"))
            if not _is_valid_wav(wav_work):
                raise RenderError(tr("WAV-файл повреждён или не дописан", "WAV file is damaged or incomplete"))
            out["wav"].append(wav_work)
        if has_mp3:
            if not os.path.isfile(mp3_work):
                raise RenderError(tr("MP3-файл не создан", "MP3 file was not created"))
            if not _is_valid_mp3(mp3_work) or mp3_duration(mp3_work) <= 0.05:
                raise RenderError(tr("MP3-файл повреждён или не дописан", "MP3 file is damaged or incomplete"))
            out["mp3"].append(mp3_work)
        result = []
        for m in mode_list:
            result.extend(out.get(m, []))
        return result
    finally:
        if temp_copy and os.path.isfile(temp_copy):
            try:
                os.remove(temp_copy)
            except OSError:
                pass
        if list_fl_processes():
            close_fl_gracefully(1.5)
            if list_fl_processes():
                kill_fl_processes()
        if tmp_dir and os.path.isdir(tmp_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Рендер одного проекта (подготовка + CLI/GUI)
# ---------------------------------------------------------------------------

MODE_TITLES = {"mp3": "MP3", "wav": "WAV", "stems": "Стемы"}


def mode_title(mode: str) -> str:
    if mode == "stems":
        return tr("Стемы", "Stems")
    return MODE_TITLES.get(mode, mode)


def render_project(item: ProjectItem, opts: RenderOptions, fl: FLInstall,
                   session: Optional[RegistrySession] = None,
                   stop_event: Optional[threading.Event] = None,
                   log: Optional[Callable[[str, str], None]] = None) -> list[str]:
    """Полный цикл одного проекта: подготовка тегов и рендер всех выбранных режимов."""
    def say(msg, level="info"):
        if log:
            try:
                log(msg, level)
            except TypeError:
                log(msg)

    own_session: Optional[RegistrySession] = None
    warnings: list[str] = []
    item.warning = ""
    try:
        if session is None:
            own_session = RegistrySession(fl, RenderSettings(mp3=True, timeout=opts.timeout), log=log)
            own_session.__enter__()
            session = own_session

        out_dir = output_dir_for(item, opts)
        os.makedirs(out_dir, exist_ok=True)
        outputs: list[str] = []
        errors: list[str] = []
        item.outputs = []

        modes = opts.modes()
        pending: list[str] = []
        for mode in modes:
            if stop_event is not None and stop_event.is_set():
                raise RenderCancelled(tr("остановлено пользователем", "stopped by user"))
            if opts.skip_existing and mode_already_rendered(item, opts, mode):
                say(tr(f"{MODE_TITLES[mode]}: уже готово — пропускаю",
                       f"{mode_title(mode)}: already rendered — skipping"), "info")
                if mode == "stems":
                    outputs.extend(list_stem_outputs(item, opts))
                else:
                    outputs.append(single_output_path(item, opts, mode))
                item.outputs = list(outputs)
                continue
            pending.append(mode)

        # Режимы с удалением тегов и без него идут разными проходами FL,
        # чтобы теги убирались только в отмеченных форматах.
        tag_fmts = set(opts.tag_formats or [])
        if opts.remove_tags and pending and opts.tag_formats:
            tag_on = [m for m in pending if m in tag_fmts]
            tag_off = [m for m in pending if m not in tag_fmts]
            if tag_on and tag_off:
                on_txt = ", ".join(mode_title(m) for m in tag_on)
                off_txt = ", ".join(mode_title(m) for m in tag_off)
                say(tr(f"Теги убираются в: {on_txt}; без удаления тегов: {off_txt}",
                       f"Tags are removed in: {on_txt}; without tag removal: {off_txt}"), "info")
        # Все выбранные форматы одного проекта (MP3 + WAV + стемы) рендерятся
        # за один проход FL Studio: Ctrl+R с BatchBox=1 для стемов и включение
        # MP3 в окне рендера оконным сообщением. Разные проходы нужны только
        # из-за режима удаления тегов (с заменой тишиной и без неё).
        groups: dict[bool, list[str]] = {}
        group_order: list[bool] = []
        for mode in pending:
            remove_here = bool(opts.remove_tags and mode in tag_fmts)
            if remove_here not in groups:
                groups[remove_here] = []
                group_order.append(remove_here)
            groups[remove_here].append(mode)

        for remove_here in group_order:
            gm = groups[remove_here]
            if stop_event is not None and stop_event.is_set():
                raise RenderCancelled(tr("остановлено пользователем", "stopped by user"))
            prep: Optional[PreparedProject] = None
            try:
                prep = prepare_project(item, opts.tag_keywords if remove_here else [], log,
                                       silence=remove_here)
                if remove_here:
                    item.tags = prep.tags
                if prep.routed:
                    say(tr(f"Channel Rack → микшер: назначено каналов — {len(prep.routed)}",
                           f"Channel Rack → mixer: channels assigned — {len(prep.routed)}"), "ok")
                    for rr in prep.routed:
                        ins_name = f" ({rr['insert_name']})" if rr.get("insert_name") else ""
                        say(f"  • {rr['channel']} → Insert {rr['insert']}{ins_name}", "info")
                if remove_here and prep.tags:
                    say(tr(f"Найдено тегов: {len(prep.tags)}", f"Tags found: {len(prep.tags)}"), "warn")
                    for t in prep.tags:
                        say(tr(f"  • {t['rel']}  (совпадение: «{t['keyword']}»)",
                               f"  • {t['rel']}  (match: “{t['keyword']}”)"), "warn")
                    if prep.silenced:
                        say(tr(f"Заменено тишиной в рабочей копии: {len(prep.silenced)}",
                               f"Replaced with silence in the working copy: {len(prep.silenced)}"), "ok")
                    for s in prep.skipped_tags:
                        say(tr(f"  ! не заменён: {s}", f"  ! not replaced: {s}"), "warn")

                settings = RenderSettings(
                    mp3=("mp3" in gm), wav=("wav" in gm), stems=("stems" in gm),
                    mp3_bitrate=opts.mp3_bitrate, wav_depth=opts.wav_depth, timeout=opts.timeout)
                session.apply(settings)
                for mode in gm:
                    if mode == "mp3":
                        say(tr(f"MP3 {opts.mp3_bitrate} kbps: рендер через окно экспорта FL…",
                               f"MP3 {opts.mp3_bitrate} kbps: rendering via the FL export window…"), "info")
                    elif mode == "wav":
                        say(tr(f"WAV {opts.wav_depth} бит: рендер через окно экспорта FL…",
                               f"WAV {opts.wav_depth} bit: rendering via the FL export window…"), "info")
                    else:
                        say(tr("Стемы (Split mixer tracks): рендер через окно экспорта FL…",
                               "Stems (Split mixer tracks): rendering via the FL export window…"), "info")
                if len(gm) > 1:
                    names_txt = " + ".join(MODE_TITLES[m] for m in gm)
                    say(tr(f"Один проход FL Studio: {names_txt}",
                           f"One FL Studio pass: {names_txt}"), "info")
                res = render_gui(fl, prep.flp_path, out_dir, item.name, gm,
                                 timeout=opts.timeout, stop_event=stop_event, log=log,
                                 warnings_out=warnings, stem_base=stem_base_name(item, opts))
                idx = 0

                def done_file(p: str) -> None:
                    try:
                        sz = os.path.getsize(p)
                        say(tr(f"Готово: {os.path.basename(p)} ({sz / 1024 / 1024:.2f} МБ)",
                               f"Done: {os.path.basename(p)} ({sz / 1024 / 1024:.2f} MB)"), "ok")
                    except OSError:
                        say(tr(f"Готово: {os.path.basename(p)}", f"Done: {os.path.basename(p)}"), "ok")

                if "mp3" in gm:
                    p = res[idx]
                    idx += 1
                    outputs.append(p)
                    item.outputs = list(outputs)
                    done_file(p)
                if "wav" in gm:
                    p = res[idx]
                    idx += 1
                    outputs.append(p)
                    item.outputs = list(outputs)
                    done_file(p)
                if "stems" in gm:
                    stem_res = res[idx:]
                    outputs.extend(stem_res)
                    item.outputs = list(outputs)
                    say(tr(f"Готово: {len(stem_res)} стем(ов) WAV",
                           f"Done: {len(stem_res)} WAV stems"), "ok")
            except RenderCancelled:
                raise
            except Exception as e:  # noqa: BLE001
                label = " + ".join(MODE_TITLES[m] for m in gm)
                errors.append(f"{label}: {e}")
                say(tr(f"Ошибка ({label}): {e}", f"Error ({label}): {e}"), "err")
            finally:
                if prep is not None:
                    _cleanup_work(prep.cleanup_dir)

        item.outputs = list(outputs)
        if warnings:
            uniq: list[str] = []
            for w in warnings:
                if w not in uniq:
                    uniq.append(w)
            item.warning = "; ".join(uniq)
            say(tr(f"Проект «{item.name}» отрендерен с ошибкой: {item.warning}",
                   f"Project “{item.name}” rendered with an error: {item.warning}"), "warn")
        if errors:
            raise RenderError("; ".join(errors))
        return outputs
    finally:
        if own_session is not None:
            own_session.__exit__(None, None, None)


# ---------------------------------------------------------------------------
# Конфигурация
# ---------------------------------------------------------------------------

ALL_FORMATS = ("mp3", "wav", "stems")
DEFAULT_CONFIG = {
    "out_dir": os.path.join(APP_DIR, "output"),
    "formats": ["mp3"],
    "mp3_bitrate": 192,
    "wav_depth": "24",
    "remove_tags": True,
    "tag_formats": list(ALL_FORMATS),
    "tag_keywords": list(DEFAULT_TAG_KEYWORDS),
    "skip_existing": True,
    "per_project_folder": True,
    "beep": True,
    "last_dir": "",
    "fl_path": "",
    "lang": "ru",
}


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    cfg["formats"] = list(DEFAULT_CONFIG["formats"])
    cfg["tag_keywords"] = list(DEFAULT_TAG_KEYWORDS)
    data: dict = {}
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            data = raw
    except Exception:  # noqa: BLE001
        pass

    # форматы: новый ключ formats, либо миграция старых format/stems
    if "formats" in data:
        fmts = data.get("formats")
        if isinstance(fmts, str):
            fmts = re.split(r"[,;\s]+", fmts)
        if not isinstance(fmts, (list, tuple, set)):
            fmts = []
        chosen = {str(x).strip().lower() for x in fmts}
        cfg["formats"] = [m for m in ALL_FORMATS if m in chosen] or ["mp3"]
    elif "format" in data or "stems" in data:
        old = []
        if data.get("stems"):
            old.append("stems")
        if data.get("format") in ("mp3", "wav"):
            old.append(data["format"])
        cfg["formats"] = [m for m in ALL_FORMATS if m in old] or ["mp3"]

    try:
        cfg["mp3_bitrate"] = int(data.get("mp3_bitrate", 192))
    except Exception:  # noqa: BLE001
        cfg["mp3_bitrate"] = 192
    if cfg["mp3_bitrate"] not in MP3_BITRATES:
        cfg["mp3_bitrate"] = 192
    if str(data.get("wav_depth", "24")) not in WAV_DEPTH_TO_WFBOX:
        cfg["wav_depth"] = "24"
    else:
        cfg["wav_depth"] = str(data.get("wav_depth", "24"))
    for k in ("remove_tags", "skip_existing", "per_project_folder", "beep"):
        if k in data:
            cfg[k] = bool(data[k])
    if "tag_formats" in data:
        tf = data.get("tag_formats")
        if isinstance(tf, str):
            tf = re.split(r"[,;\s]+", tf)
        if not isinstance(tf, (list, tuple, set)):
            tf = []
        chosen_tf = {str(x).strip().lower() for x in tf}
        cfg["tag_formats"] = [m for m in ALL_FORMATS if m in chosen_tf]
    else:
        cfg["tag_formats"] = list(ALL_FORMATS)
    # словарь тегов: новый список, либо миграция старых встроенных + custom_keywords
    if "tag_keywords" in data and isinstance(data.get("tag_keywords"), (list, tuple)):
        cfg["tag_keywords"] = normalize_keywords(data["tag_keywords"])
    else:
        extra = parse_keywords(data.get("custom_keywords", ""))
        cfg["tag_keywords"] = normalize_keywords(list(DEFAULT_TAG_KEYWORDS) + extra)
    cfg["out_dir"] = str(data.get("out_dir") or DEFAULT_CONFIG["out_dir"])
    cfg["last_dir"] = str(data.get("last_dir") or "")
    cfg["fl_path"] = str(data.get("fl_path") or "")
    cfg["lang"] = "en" if str(data.get("lang") or "ru").strip().lower().startswith("en") else "ru"
    return cfg


def save_config(cfg: dict) -> None:
    try:
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _cli_log(msg: str, level: str = "info") -> None:
    prefix = {"ok": "[OK] ", "warn": "[!] ", "err": "[ERR] "}.get(level, "")
    print(prefix + msg, flush=True)


def effective_tag_keywords(cfg: dict, extra=None) -> list[str]:
    """Словарь из config.json + дополнительные слова из --keywords."""
    return normalize_keywords(list(cfg.get("tag_keywords") or []) + parse_keywords(extra))


def cmd_list_tags(args) -> int:
    items = expand_inputs(args.inputs)
    if not items:
        print("Проекты не найдены.")
        return 1
    cfg = load_config()
    kws = effective_tag_keywords(cfg, args.keywords)
    used: set[str] = set()
    for it in items:
        it.name = unique_name(it.name, used)
    for it in items:
        tags = scan_item_tags(it, kws)
        print(f"{it.name}  [{it.source}]")
        if not tags:
            print("  теги не найдены")
        for t in tags:
            extra = "" if t["supported"] else "  (не WAV/MP3 — не будет заменён)"
            print(f"  • {t['rel']}  (совпадение: «{t['keyword']}»){extra}")
    return 0


def cmd_restore_registry(_args) -> int:
    if not os.path.isfile(REG_BACKUP_PATH):
        print("Backup-файл настроек не найден — восстанавливать нечего.")
        return 0
    if fl_running():
        print("FL Studio запущен. Закройте его и повторите восстановление.")
        return 1
    ok = recover_registry_backup(log=print)
    return 0 if ok else 1


def cmd_render(args) -> int:
    cfg = load_config()
    fl = find_fl_install(cfg.get("fl_path") or None)
    if not fl:
        print("FL Studio не найден (нужен FL64.exe и ключ WAVRenderForm в реестре).", file=sys.stderr)
        return 2
    items = expand_inputs(args.inputs)
    if not items:
        print("Не найдено ни одного проекта .flp или .zip во входных данных.", file=sys.stderr)
        return 2
    used: set[str] = set()
    for it in items:
        it.name = unique_name(it.name, used)

    out_dir = os.path.abspath(os.path.expanduser(args.out or cfg["out_dir"]))
    modes = [m for m in ALL_FORMATS if m in set(getattr(args, "formats", []) or cfg["formats"])]
    if not modes:
        modes = ["mp3"]
    opts = RenderOptions(
        out_dir=out_dir,
        mp3="mp3" in modes,
        wav="wav" in modes,
        stems="stems" in modes,
        mp3_bitrate=args.bitrate,
        wav_depth=str(args.depth),
        remove_tags=not args.no_tags,
        tag_keywords=effective_tag_keywords(cfg, args.keywords),
        tag_formats=[m for m in modes if m in set(cfg.get("tag_formats") or ALL_FORMATS)],
        skip_existing=not args.overwrite,
        per_project_folder=not args.no_per_project,
        timeout=args.timeout,
    )
    parts_desc: list[str] = []
    if opts.mp3:
        parts_desc.append(f"MP3 {opts.mp3_bitrate} kbps")
    if opts.wav:
        parts_desc.append(f"WAV {opts.wav_depth} бит")
    if opts.stems:
        parts_desc.append(f"стемы WAV {opts.wav_depth} бит")
    print(f"FL Studio: {fl.exe}")
    print(f"Проектов: {len(items)} | рендер: {' + '.join(parts_desc)} | папка: {out_dir}")
    if opts.remove_tags:
        found_any = False
        for it in items:
            tags = scan_item_tags(it, opts.tag_keywords)
            it.tags = tags
            if tags:
                if not found_any:
                    print("Найдены голосовые теги (будут заменены тишиной в рабочей копии):")
                    found_any = True
                for t in tags:
                    extra = "" if t["supported"] else " [не поддерживается — останется как есть]"
                    print(f"  {it.name}: {t['rel']}  (совпадение: «{t['keyword']}»){extra}")
        if not found_any:
            print("Голосовые теги не найдены.")
    os.makedirs(out_dir, exist_ok=True)

    settings = RenderSettings(mp3=opts.mp3, wav=opts.wav, stems=opts.stems,
                              mp3_bitrate=opts.mp3_bitrate, wav_depth=opts.wav_depth,
                              timeout=opts.timeout)
    done = skipped = errors = 0
    stop_event = threading.Event()
    try:
        with RegistrySession(fl, settings, log=lambda m, l="info": _cli_log(m, l)) as session:
            for idx, it in enumerate(items, 1):
                print(f"\n[{idx}/{len(items)}] {it.name} ({it.source})", flush=True)
                if opts.skip_existing and is_already_rendered(it, opts):
                    it.status = "skipped"
                    skipped += 1
                    _cli_log("уже готово — пропускаю", "info")
                    continue
                it.status = "rendering"
                try:
                    render_project(it, opts, fl, session=session, stop_event=stop_event, log=_cli_log)
                    it.status = "done"
                    done += 1
                except RenderCancelled:
                    it.status = "pending"
                    _cli_log("остановлено", "warn")
                    break
                except Exception as e:  # noqa: BLE001
                    it.status = "error"
                    it.error = str(e)
                    errors += 1
                    _cli_log(f"ошибка: {e}", "err")
    except KeyboardInterrupt:
        stop_event.set()
        kill_fl_processes()
        print("\nПрервано пользователем.")
        return 130
    except Exception as e:  # noqa: BLE001
        print(f"Критическая ошибка: {e}", file=sys.stderr)
        return 1
    print(f"\nИтог: готово {done}, пропущено {skipped}, ошибок {errors}.")
    if not args.no_beep:
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONASTERISK if errors == 0 else winsound.MB_ICONHAND)
        except Exception:  # noqa: BLE001
            pass
    return 0 if errors == 0 else 1


def cmd_gui(_args) -> int:
    try:
        import flp_gui
    except Exception as e:  # noqa: BLE001
        print(f"Не удалось загрузить GUI: {e}", file=sys.stderr)
        return 1
    return flp_gui.main()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="flp_render.py",
        description="FLP Render — пакетный рендер проектов FL Studio (.flp/.zip) в MP3/WAV, стемы, удаление голосовых тегов.")
    sub = p.add_subparsers(dest="cmd")

    g = sub.add_parser("gui", help="открыть графический интерфейс (по умолчанию)")
    g.set_defaults(func=cmd_gui)

    r = sub.add_parser("render", help="рендерить проекты из командной строки")
    r.add_argument("inputs", nargs="+", help=".flp, .zip или папки с проектами")
    r.add_argument("--out", "-o", default=None, help="папка для результатов")
    r.add_argument("--format", "-f", default=None, metavar="СПИСОК",
                   help="что рендерить через запятую: mp3, wav, stems (например mp3,wav,stems; по умолчанию из config.json)")
    r.add_argument("--bitrate", "-b", type=int, choices=MP3_BITRATES, default=None, help="битрейт MP3, kbps")
    r.add_argument("--depth", "-d", choices=["16", "24", "32"], default=None, help="глубина WAV: 16, 24 или 32 (float)")
    r.add_argument("--stems", action="store_true", help="добавить стемы: Split mixer tracks (то же, что --format stems)")
    r.add_argument("--no-tags", action="store_true", help="не убирать голосовые теги")
    r.add_argument("--keywords", "-k", default=None, help="дополнительные ключевые слова через запятую (добавляются к словарю из config.json)")
    r.add_argument("--overwrite", action="store_true", help="рендерить заново, даже если результат уже есть")
    r.add_argument("--no-per-project", action="store_true", help="не создавать отдельную папку на проект")
    r.add_argument("--timeout", type=int, default=600, help="таймаут на проект, секунд (по умолчанию 600)")
    r.add_argument("--no-beep", action="store_true", help="без звукового сигнала в конце")
    r.set_defaults(func=cmd_render)

    l = sub.add_parser("list-tags", help="показать найденные файлы голосовых тегов")
    l.add_argument("inputs", nargs="+", help=".flp, .zip или папки")
    l.add_argument("--keywords", "-k", default=None, help="дополнительные ключевые слова через запятую (добавляются к словарю из config.json)")
    l.set_defaults(func=cmd_list_tags)

    rr = sub.add_parser("restore-registry", help="восстановить настройки FL из оставшегося backup")
    rr.set_defaults(func=cmd_restore_registry)
    return p


def main(argv: Optional[list[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        return cmd_gui(None)
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        parser.print_help()
        return 0
    # значения по умолчанию из config.json для render
    if args.cmd == "render":
        cfg = load_config()
        if args.format is None:
            args.formats = list(cfg["formats"])
        else:
            raw = re.split(r"[,;\s]+", str(args.format).lower())
            bad = [x for x in raw if x and x not in ALL_FORMATS]
            if bad:
                parser.error("неизвестный формат: " + ", ".join(bad) + " (доступно: mp3, wav, stems)")
            args.formats = [m for m in ALL_FORMATS if m in raw]
            if not args.formats:
                parser.error("пустой список форматов")
        if args.stems and "stems" not in args.formats:
            args.formats.append("stems")
        if args.bitrate is None:
            args.bitrate = cfg["mp3_bitrate"]
        if args.depth is None:
            args.depth = cfg["wav_depth"]
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
