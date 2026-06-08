"""
Screen capture module.

Provides a transparent fullscreen Tkinter overlay (Toplevel) where the user
draws a rectangle with the mouse. The selected region is captured as a PIL
Image and appended to an internal queue.

Usage:
    capturer = ScreenCapturer()
    img = capturer.capture_region()   # returns PIL Image or None
    capturer.get_queue()              # list of captured PIL Images
"""

from __future__ import annotations

import tkinter as tk
from typing import Callable, List, Optional

from PIL import Image, ImageGrab


class SelectionOverlay:
    """
    Transparent fullscreen Toplevel for area selection.
    Uses grab_set so it receives all input even when the main window is withdrawal.
    """

    def __init__(self, parent: tk.Tk):
        self.parent = parent
        self.result: Optional[tuple[int, int, int, int]] = None

        self.win = tk.Toplevel(parent)
        self.win.attributes("-fullscreen", True)
        self.win.attributes("-alpha", 0.25)
        self.win.attributes("-topmost", True)
        self.win.overrideredirect(True)
        self.win.configure(bg="black")

        # Ensure this window gets focus and events
        self.win.grab_set()
        self.win.focus_force()

        self.canvas = tk.Canvas(
            self.win, cursor="crosshair", bg="black", highlightthickness=0
        )
        self.canvas.pack(fill=tk.BOTH, expand=True)

        sw = self.win.winfo_screenwidth()
        self.canvas.create_text(
            sw // 2, 40,
            text="Выделите область мышью  |  Esc — отмена",
            fill="yellow", font=("Segoe UI", 18, "bold"),
        )

        self.rect_id = None

        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.win.bind("<Escape>", self._on_cancel)

        # Center cursor
        self.win.after(100, lambda: self.canvas.event_generate(
            "<Motion>", x=sw // 2, y=400))

    # ─── event handlers ─────────────────────────────────────────────

    def _on_press(self, event):
        self._sx, self._sy = event.x, event.y
        if self.rect_id is not None:
            self.canvas.delete(self.rect_id)
        self.rect_id = self.canvas.create_rectangle(
            self._sx, self._sy, self._sx, self._sy,
            outline="red", width=3, fill="yellow", stipple="gray25",
        )

    def _on_drag(self, event):
        if self.rect_id is not None:
            self.canvas.coords(self.rect_id, self._sx, self._sy, event.x, event.y)

    def _on_release(self, event):
        x1, y1 = self._sx, self._sy
        x2, y2 = event.x, event.y
        x1, x2 = min(x1, x2), max(x1, x2)
        y1, y2 = min(y1, y2), max(y1, y2)
        if abs(x2 - x1) > 5 and abs(y2 - y1) > 5:
            self.result = (x1, y1, x2, y2)
        else:
            self.result = None
        self.win.grab_release()
        self.win.destroy()

    def _on_cancel(self, _event):
        self.result = None
        self.win.grab_release()
        self.win.destroy()


class ScreenCapturer:
    """Manages a queue of captured screenshots."""

    def __init__(self):
        self._queue: List[Image.Image] = []

    def capture_region(self) -> Optional[Image.Image]:
        """
        Open the selection overlay on the current Tk root, capture the region,
        and enqueue the screenshot.
        """
        # Find the default Tk root (must exist — created by App)
        try:
            root = tk._default_root  # type: ignore[attr-defined]
        except AttributeError:
            # Fallback: create a temporary root and hide it
            root = tk.Tk()
            root.withdraw()

        overlay = SelectionOverlay(root)

        # Wait for the overlay window to be destroyed (modal behaviour)
        root.wait_window(overlay.win)

        rect = overlay.result
        if rect is None:
            return None

        x1, y1, x2, y2 = rect
        screenshot = ImageGrab.grab(bbox=(x1, y1, x2, y2))
        self._queue.append(screenshot)
        return screenshot

    def get_queue(self) -> List[Image.Image]:
        return list(self._queue)

    def clear_queue(self):
        self._queue.clear()

    @property
    def count(self) -> int:
        return len(self._queue)
