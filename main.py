"""
Entry point for the PDF Capture → OCR → Excel application.

Starts the Tkinter GUI and registers global hotkeys:
    Ctrl+Shift+X      — capture screen area
    Ctrl+Shift+Enter  — process all captured screenshots
"""

from __future__ import annotations

import logging
import sys
import threading

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("app.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger(__name__)

# Global reference for hotkey callbacks — set after App is created
_app_instance = None


def register_hotkeys(app):
    """
    Register global hotkeys that call methods on the App instance.
    Must be called AFTER the App is created (Tk root must exist).
    """
    try:
        import keyboard

        def _on_capture():
            logger.info("Hotkey: Ctrl+Shift+X — capture")
            try:
                app.root.after(0, app._start_capture)
            except Exception as exc:
                logger.error("Capture hotkey error: %s", exc)

        def _on_process():
            logger.info("Hotkey: Ctrl+Shift+Enter — process")
            try:
                app.root.after(0, app._start_processing)
            except Exception as exc:
                logger.error("Process hotkey error: %s", exc)

        keyboard.add_hotkey("ctrl+shift+x", _on_capture)
        keyboard.add_hotkey("ctrl+shift+enter", _on_process)
        logger.info("Горячие клавиши зарегистрированы: Ctrl+Shift+X, Ctrl+Shift+Enter")
    except ImportError:
        logger.warning(
            "Модуль 'keyboard' не установлен. "
            "Горячие клавиши не будут работать. Используйте кнопки в GUI."
        )
    except Exception as exc:
        logger.warning("Не удалось зарегистрировать горячие клавиши: %s", exc)


def main():
    logger.info("Запуск приложения PDF Capture → OCR → Excel")

    from gui import App
    app = App()

    # Register hotkeys in a background thread so they don't block the GUI
    hotkey_thread = threading.Thread(target=register_hotkeys, args=(app,), daemon=True)
    hotkey_thread.start()

    # Run GUI (blocks until closed)
    app.run()

    logger.info("Приложение завершено.")


if __name__ == "__main__":
    main()
