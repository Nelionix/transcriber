"""Loopback desktop host for the Windows x64 distribution."""

import ctypes
import os
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import replace
from pathlib import Path

ROOT = Path(sys.executable).resolve().parent.parent
URL = "http://127.0.0.1:7641"
user = ctypes.windll.user32


def message(text, flags=0):
    return user.MessageBoxW(None, text, "Transcriber 2.0", flags | 0x10000)


def start():
    # Keep multiprocessing children on the same isolated interpreter and package path.
    os.environ["PATH"] = str(ROOT / "runtime") + os.pathsep + os.environ.get("PATH", "")
    installed = (ROOT / "installed.flag").is_file()
    home = (
        Path(os.environ["LOCALAPPDATA"]) / "Transcriber"
        if installed
        else ROOT / "Workspace"
    )
    home.mkdir(exist_ok=True, parents=True)
    os.chdir(home)
    for name in ("TRANSCRIBER_PUBLIC_ORIGIN", "TRANSCRIBER_PASSWORD"):
        os.environ.pop(name, None)
    if not all(
        (ROOT / "runtime" / app).is_file() for app in ("ffmpeg.exe", "ffprobe.exe")
    ):
        raise OSError(
            "Распакуйте архив целиком. В папке runtime не найдены FFmpeg и ffprobe."
        )
    try:
        ctypes.WinDLL("msvcp140_1.dll")
        ctypes.WinDLL("msvcp140.dll")
    except OSError:
        if (
            message(
                "Нужен Microsoft Visual C++ Runtime x64. Открыть загрузку с сайта Microsoft?",
                36,
            )
            == 6
        ):
            os.startfile("https://aka.ms/vs/17/release/vc_redist.x64.exe")
        return
    from transcriber import catalog, privacy
    from transcriber.config import Settings
    from transcriber.storage import save_document

    mode = home / "mode.txt"
    if not mode.is_file():
        answer = message(
            "Где взять модели для распознавания?\n\nДа — скачать с проверкой SHA-256. Первая загрузка требует интернета.\nНет — использовать только локальную папку models.\n\nДля смены режима выберите настройку в трее.",
            35,
        )
        if answer not in (6, 7):
            return
        save_document(mode, "offline" if answer == 7 else "online")
    offline = mode.read_text(encoding="utf-8").strip() == "offline"
    privacy.configure(offline, False)
    import uvicorn
    from PIL import Image, ImageDraw
    from pystray import Icon, Menu, MenuItem

    from transcriber.web import create_app

    settings = catalog.last_working(Settings(offline=offline, idle_minutes=10))
    if not (home / "models/last-model.json").is_file() and not offline:
        settings = replace(settings, model="gigaam-v4-e2e-rnnt", precision="int8")
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(settings),
            host="127.0.0.1",
            port=settings.port,
            access_log=False,
            proxy_headers=False,
            log_config=None,
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(300):
        if server.started or not thread.is_alive():
            break
        time.sleep(0.1)
    if not server.started or not thread.is_alive():
        server.should_exit = True
        raise OSError(
            "Не удалось запустить локальный сервер. Проверьте, свободен ли порт 7641."
        )
    edge = next(
        (
            path
            for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")
            if key in os.environ
            and (
                path := Path(os.environ[key]) / "Microsoft/Edge/Application/msedge.exe"
            ).is_file()
        ),
        None,
    )

    def show():
        if not server.started or not thread.is_alive() or server.should_exit:
            message("Локальный сервер остановлен. Перезапустите Transcriber.")
            return
        if edge:
            subprocess.Popen(
                [
                    str(edge),
                    "--app=" + URL,
                    "--user-data-dir=" + str(home / "WebUI"),
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-sync",
                ]
            )
        else:
            os.startfile(URL)

    def models():
        (home / "models").mkdir(exist_ok=True)
        os.startfile(str(home / "models"))

    def change():
        mode.unlink(missing_ok=True)
        message("При следующем запуске можно будет выбрать режим загрузки моделей.")

    def update():
        if message("Открыть последний релиз на GitHub в браузере?", 36) == 6:
            os.startfile("https://github.com/Nelionix/transcriber/releases/latest")

    def quit_app(icon):
        if (
            message(
                "Остановить локальный сервер и завершить работу? Незавершённые задания будут прерваны.",
                36,
            )
            == 6
        ):
            server.should_exit = True
            icon.stop()

    def shortcuts():
        handlers = {1: show, 2: models}
        registered = [
            key
            for key, letter in [(1, "T"), (2, "M")]
            if user.RegisterHotKey(None, key, 0x4003, ord(letter))
        ]
        try:
            msg = wintypes.MSG()
            while not server.should_exit:
                while user.PeekMessageW(ctypes.byref(msg), None, 0x312, 0x312, 1):
                    if msg.wParam in registered:
                        handlers[msg.wParam]()
                time.sleep(0.12)
        finally:
            for key in registered:
                user.UnregisterHotKey(None, key)

    image = Image.new("RGBA", (64, 64))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((1, 1, 62, 62), radius=15, fill="#6042d9")
    for x, h in enumerate([8, 15, 22, 12, 6]):
        draw.line((12 + x * 10, 32 - h, 12 + x * 10, 32 + h), fill="white", width=5)
    tray = Icon(
        "Transcriber",
        image,
        "Transcriber 2.0",
        Menu(
            MenuItem("Открыть · Ctrl+Alt+T", show, default=True),
            MenuItem("Модели · Ctrl+Alt+M", models),
            MenuItem("Сменить режим при запуске", change),
            MenuItem("Проверить обновления", update),
            MenuItem("Выход", quit_app),
        ),
    )
    threading.Thread(target=shortcuts, daemon=True).start()
    try:
        show()
        tray.run()
    finally:
        server.should_exit = True
        thread.join(timeout=20)


if __name__ == "__main__":
    with open(os.devnull, "w", encoding="utf-8") as sink:
        sys.stdout = sys.stderr = sink
        try:
            start()
        except (OSError, ValueError, ImportError, RuntimeError) as exc:
            message("Ошибка запуска.\n" + str(exc), 16)
