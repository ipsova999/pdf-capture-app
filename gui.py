"""
Main GUI application — Tkinter-based desktop app with global hotkeys.

Modules used:
    config      — settings persistence
    capture     — screen area selection + screenshot
    ocr         — PaddleOCR / EasyOCR
    openrouter_client — LLM parsing + fallback regex parser
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Dict, List, Optional

from PIL import Image

from config import load_config, save_config
from capture import ScreenCapturer
from ocr import OCREngine
from openrouter_client import parse_items_via_openrouter, parse_items_fallback

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

# Column definitions
COLUMNS = [
    ("article", "Артикул", 100),
    ("name", "Наименование товара", 280),
    ("unit", "Ед. изм", 70),
    ("price", "Цена за ед.", 90),
    ("quantity", "Кол-во", 70),
    ("amount", "Сумма", 100),
]


def _fmt_num(val) -> str:
    if isinstance(val, (int, float)):
        if val == int(val) and abs(val) < 1e15:
            return str(int(val))
        return f"{val:.2f}"
    s = str(val).replace(",", ".")
    try:
        f = float(s)
        return _fmt_num(f)
    except ValueError:
        return str(val)


def _to_float(val) -> float:
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).replace(",", ".").replace(" ", "")
    try:
        return float(s)
    except ValueError:
        return 0.0


class App:
    def __init__(self):
        self.config = load_config()
        self.root = tk.Tk()
        self.root.title("PDF Capture → OCR → Excel")
        self.root.geometry("960x640")
        self.root.minsize(800, 500)

        self.capturer = ScreenCapturer()
        self.ocr_engine: Optional[OCREngine] = None
        self.items: List[Dict] = []
        self._processing = False

        self._status_text = tk.StringVar(value="Готово.")
        self._queue_text = tk.StringVar(value="Скриншотов: 0")
        self._total_text = tk.StringVar(value="Итого: 0.00")

        self._build_menu()
        self._build_toolbar()
        self._build_table()
        self._build_statusbar()

        self.status_label.configure(textvariable=self._status_text)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ─── UI construction ─────────────────────────────────────────────

    def _build_menu(self):
        menubar = tk.Menu(self.root)
        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="Настройки …", command=self._show_settings)
        file_menu.add_separator()
        file_menu.add_command(label="Выход", command=self._on_close)
        menubar.add_cascade(label="Файл", menu=file_menu)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="Горячие клавиши", command=self._show_hotkeys)
        help_menu.add_command(label="О программе", command=self._show_about)
        menubar.add_cascade(label="Справка", menu=help_menu)
        self.root.configure(menu=menubar)

    def _build_toolbar(self):
        toolbar = ttk.Frame(self.root, padding=4)
        toolbar.pack(fill=tk.X, side=tk.TOP)

        ttk.Button(
            toolbar, text="➕  Захватать  (Ctrl+Shift+X)",
            command=self._start_capture
        ).pack(side=tk.LEFT, padx=4)

        ttk.Button(
            toolbar, text="🔄  Обработать  (Ctrl+Shift+Enter)",
            command=self._start_processing
        ).pack(side=tk.LEFT, padx=4)

        ttk.Button(
            toolbar, text="🗑  Очистить таблицу",
            command=self._clear_table
        ).pack(side=tk.LEFT, padx=4)

        ttk.Button(
            toolbar, text="➕  Добавить строку",
            command=self._add_empty_row
        ).pack(side=tk.RIGHT, padx=4)

        ttk.Button(
            toolbar, text="📊  Сохранить в Excel",
            command=self._export_excel
        ).pack(side=tk.RIGHT, padx=4)

    def _build_table(self):
        frame = ttk.Frame(self.root)
        frame.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

        scroll_y = ttk.Scrollbar(frame, orient=tk.VERTICAL)
        scroll_y.pack(side=tk.RIGHT, fill=tk.Y)
        scroll_x = ttk.Scrollbar(frame, orient=tk.HORIZONTAL)
        scroll_x.pack(side=tk.BOTTOM, fill=tk.X)

        col_ids = [c[0] for c in COLUMNS]
        self.tree = ttk.Treeview(
            frame, columns=col_ids, show="headings",
            yscrollcommand=scroll_y.set, xscrollcommand=scroll_x.set,
            selectmode="extended",
        )
        scroll_y.configure(command=self.tree.yview)
        scroll_x.configure(command=self.tree.xview)

        for col_id, col_text, col_width in COLUMNS:
            self.tree.heading(col_id, text=col_text, anchor=tk.W)
            self.tree.column(col_id, width=col_width, minwidth=50, anchor=tk.W)

        self.tree.pack(fill=tk.BOTH, expand=True)
        self.tree.bind("<Double-1>", self._on_double_click)
        self.tree.bind("<Delete>", self._on_delete_key)

        # Summary bar below table
        summary = ttk.Frame(self.root)
        summary.pack(fill=tk.X, padx=8, pady=2, side=tk.BOTTOM)
        ttk.Label(summary, textvariable=self._queue_text,
                  font=("Segoe UI", 10)).pack(side=tk.LEFT, padx=8)
        ttk.Label(summary, textvariable=self._total_text,
                  font=("Segoe UI", 10, "bold")).pack(side=tk.RIGHT, padx=8)

    def _build_statusbar(self):
        status_frame = ttk.Frame(self.root)
        status_frame.pack(fill=tk.X, side=tk.BOTTOM)
        self.status_label = ttk.Label(
            status_frame, text="", relief=tk.SUNKEN, anchor=tk.W, padding=4
        )
        self.status_label.pack(fill=tk.X)

    # ─── Settings ────────────────────────────────────────────────────

    def _show_settings(self):
        dlg = tk.Toplevel(self.root)
        dlg.title("Настройки")
        dlg.geometry("540x280")
        dlg.transient(self.root)
        dlg.grab_set()

        frame = ttk.Frame(dlg, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)

        # API Key
        ttk.Label(frame, text="OpenRouter API Key:").grid(
            row=0, column=0, sticky=tk.W, pady=4)
        key_var = tk.StringVar(value=self.config.get("openrouter_api_key", ""))
        ttk.Entry(frame, textvariable=key_var, width=52, show="●").grid(
            row=0, column=1, pady=4, padx=4)

        # Model
        ttk.Label(frame, text="Модель:").grid(row=1, column=0, sticky=tk.W, pady=4)
        model_var = tk.StringVar(
            value=self.config.get("openrouter_model", "google/gemini-2.5-flash-lite:free"))
        ttk.Combobox(
            frame, textvariable=model_var,
            values=[
                "google/gemma-4-31b-it:free  ← vision",
                "google/gemma-4-26b-a4b-it:free  ← vision",
                "moonshotai/kimi-k2.6:free  ← vision",
                "nex-agi/nex-n2-pro:free  ← vision",
                "openrouter/owl-alpha  ← vision (платная)",
                "openai/gpt-oss-120b:free",
                "meta-llama/llama-3.3-70b-instruct:free",
                "nousresearch/hermes-3-llama-3.1-405b:free",
                "qwen/qwen3-next-80b-a3b-instruct:free",
                "z-ai/glm-4.5-air:free",
                "nvidia/nemotron-3-ultra-550b-a55b:free",
                "deepseek/deepseek-chat:free",
                "openrouter/auto:free",
            ], width=55
        ).grid(row=1, column=1, pady=4, padx=4)

        # OCR Engine
        ttk.Label(frame, text="OCR движок:").grid(row=2, column=0, sticky=tk.W, pady=4)
        ocr_var = tk.StringVar(value=self.config.get("ocr_engine", "paddle"))
        ttk.Combobox(
            frame, textvariable=ocr_var,
            values=["paddle", "easy"], width=20, state="readonly"
        ).grid(row=2, column=1, pady=4, padx=4, sticky=tk.W)

        # Last Excel path (read-only display)
        ttk.Label(frame, text="Последний Excel:").grid(
            row=3, column=0, sticky=tk.W, pady=4)
        path_var = tk.StringVar(value=self.config.get("last_excel_path", ""))
        ttk.Entry(frame, textvariable=path_var, width=52, state="readonly").grid(
            row=3, column=1, pady=4, padx=4)

        def _save():
            self.config["openrouter_api_key"] = key_var.get().strip()
            self.config["openrouter_model"] = model_var.get().strip()
            self.config["ocr_engine"] = ocr_var.get().strip()
            save_config(self.config)
            dlg.destroy()
            self._set_status("Настройки сохранены.")

        ttk.Button(frame, text="💾  Сохранить", command=_save).grid(
            row=10, column=0, columnspan=2, pady=16)

    # ─── Help dialogs ───────────────────────────────────────────────

    def _show_hotkeys(self):
        messagebox.showinfo(
            "Горячие клавиши",
            "Ctrl+Shift+X       Захватить область экрана\n"
            "Ctrl+Shift+Enter   Обработать все скриншоты\n"
            "Delete              Удалить выделенные строки\n"
            "Double-click        Редактировать ячейку",
        )

    def _show_about(self):
        messagebox.showinfo(
            "О программе",
            "PDF Capture → OCR → Excel\nВерсия 1.0\n\n"
            "Захват страниц PDF через скриншоты,\n"
            "OCR (PaddleOCR / EasyOCR), парсинг (OpenRouter),\n"
            "экспорт в Excel.",
        )

    # ─── Capture ────────────────────────────────────────────────────

    def _start_capture(self):
        """Open capture overlay (Toplevel covers the main window)."""
        self._run_capture()

    def _run_capture(self):
        img = self.capturer.capture_region()
        self.root.lift()
        self.root.focus_force()
        if img is not None:
            self._queue_text.set(f"Скриншотов: {self.capturer.count}")
            self._set_status(
                f"✓ Скриншот #{self.capturer.count} захвачен ({img.width}×{img.height}px)")
        else:
            self._set_status("Захват отменён.")

    # ─── Processing (OCR + Parsing) ─────────────────────────────────

    def _start_processing(self):
        if self._processing:
            messagebox.showwarning("Занято", "Обработка уже запущена.")
            return
        if self.capturer.count == 0:
            messagebox.showinfo(
                "Пусто",
                "Нет скриншотов.\nСначала захватите области (Ctrl+Shift+X).")
            return
        self._processing = True
        self._set_status("Инициализация OCR …")
        threading.Thread(target=self._process_all, daemon=True).start()

    def _process_all(self):
        try:
            eng_name = self.config.get("ocr_engine", "paddle")
            if self.ocr_engine is None:
                self._set_status_safe(f"Загрузка OCR ({eng_name}) … подождите")
                self.ocr_engine = OCREngine(engine=eng_name)
                logger.info("OCR инициализирован: %s", self.ocr_engine.engine_name)

            queue = self.capturer.get_queue()
            api_key = self.config.get("openrouter_api_key", "")
            model = self.config.get("openrouter_model", "google/gemini-2.5-flash-lite:free")

            for idx, image in enumerate(queue):
                self._set_status_safe(
                    f"OCR: скриншот {idx + 1}/{len(queue)} …")
                ocr_text = self.ocr_engine.recognize_pil(image)
                logger.info("OCR #%d → %d chars: %s…",
                            idx + 1, len(ocr_text), ocr_text[:80])

                self._set_status_safe(f"Парсинг: скриншот {idx + 1}/{len(queue)} …")

                parsed = None
                if api_key:
                    # Pass the raw image for vision models
                    parsed = parse_items_via_openrouter(
                        ocr_text, api_key, model, image=image)
                    logger.info("OpenRouter result: %s",
                                f"{len(parsed)} items" if parsed else "None (will use fallback)")
                    # Rate-limit delay between requests (skip after last)
                    if idx < len(queue) - 1:
                        self._set_status_safe("Пауза 10 с (rate limit) …")
                        time.sleep(10)

                if parsed:
                    logger.info("OpenRouter вернул %d позиций.", len(parsed))
                else:
                    if api_key:
                        self._show_warning_safe(
                            "OpenRouter недоступен (лимиты / нет кредитов).\n"
                            "Используется локальный парсер.")
                    logger.info("Fallback regex parser …")
                    parsed = parse_items_fallback(ocr_text)

                if not parsed:
                    parsed = [{
                        "article": "",
                        "name": ocr_text[:80].strip() or "(пусто)",
                        "unit": "шт", "quantity": 0, "amount": 0,
                    }]

                self._append_items_safe(parsed)

            self.capturer.clear_queue()
            self._queue_text_safe("Скриншотов: 0")
            self._set_status_safe(f"✓ Обработка завершена. Позиций: {len(self.items)}")

        except Exception as exc:
            logger.exception("Processing error")
            self._show_error_safe(f"Ошибка обработки:\n{exc}")
        finally:
            self._processing = False

    # ─── Thread-safe GUI helpers ────────────────────────────────────

    def _set_status_safe(self, text: str):
        self.root.after(0, lambda: self._status_text.set(text))

    def _queue_text_safe(self, text: str):
        self.root.after(0, lambda: self._queue_text.set(text))

    def _show_warning_safe(self, msg: str):
        self.root.after(0, lambda: messagebox.showwarning("Внимание", msg))

    def _show_error_safe(self, msg: str):
        self.root.after(0, lambda: messagebox.showerror("Ошибка", msg))

    # ─── Table operations ───────────────────────────────────────────

    def _item_to_tuple(self, item: dict):
        return (
            item.get("article", ""),
            item.get("name", ""),
            item.get("unit", "шт"),
            _fmt_num(item.get("price", 0)),
            _fmt_num(item.get("quantity", 0)),
            _fmt_num(item.get("amount", 0)),
        )

    def _append_items_safe(self, new_items: List[dict]):
        def _do():
            for it in new_items:
                self.items.append(it)
                self.tree.insert("", tk.END, values=self._item_to_tuple(it))
            self._update_total()
        self.root.after(0, _do)

    def _update_table(self):
        for child in self.tree.get_children():
            self.tree.delete(child)
        for item in self.items:
            self.tree.insert("", tk.END, values=self._item_to_tuple(item))
        self._update_total()

    def _update_total(self):
        total = sum(_to_float(item.get("amount", 0)) for item in self.items)
        self._total_text.set(f"Итого: {total:,.2f}")

    # ─── Cell editing (double-click) ────────────────────────────────

    def _on_double_click(self, event):
        region = self.tree.identify_region(event.x, event.y)
        if region != "cell":
            return
        col = self.tree.identify_column(event.x)
        row_id = self.tree.identify_row(event.y)
        if not row_id or not col:
            return
        col_idx = int(col[1:]) - 1
        if col_idx < 0 or col_idx >= len(COLUMNS):
            return
        col_key = COLUMNS[col_idx][0]
        x, y, w, h = self.tree.bbox(row_id, col)
        if not w:
            w = 100
        current = self.tree.set(row_id, col_key)

        entry = ttk.Entry(self.tree)
        entry.place(x=x, y=y, width=w, height=h)
        entry.insert(0, current)
        entry.select_range(0, tk.END)
        entry.focus_set()

        def _save(_ev=None):
            val = entry.get().strip()
            if col_key in ("quantity", "amount"):
                val_clean = val.replace(",", ".").replace(" ", "")
                try:
                    val = _fmt_num(float(val_clean))
                except ValueError:
                    pass
            self.tree.set(row_id, col_key, val)
            item_idx = self.tree.index(row_id)
            if item_idx < len(self.items):
                if col_key in ("quantity", "amount"):
                    try:
                        self.items[item_idx][col_key] = float(
                            str(val).replace(",", ".").replace(" ", ""))
                    except ValueError:
                        self.items[item_idx][col_key] = val
                else:
                    self.items[item_idx][col_key] = val
            entry.destroy()
            self._update_total()

        entry.bind("<Return>", _save)
        entry.bind("<FocusOut>", lambda _e: entry.destroy())
        entry.bind("<Escape>", lambda _e: entry.destroy())

    # ─── Delete rows (Delete key) ──────────────────────────────────

    def _on_delete_key(self, event):
        sel = self.tree.selection()
        if not sel:
            return
        if not messagebox.askyesno("Удалить", f"Удалить {len(sel)} строк(и)?"):
            return
        indices = sorted([self.tree.index(s) for s in sel])
        for s in sel:
            self.tree.delete(s)
        for idx in reversed(indices):
            if idx < len(self.items):
                self.items.pop(idx)
        self._update_total()

    # ─── Add / Clear rows ──────────────────────────────────────────

    def _add_empty_row(self):
        item = {"article": "", "name": "", "unit": "шт", "quantity": 0, "amount": 0}
        self.items.append(item)
        self.tree.insert("", tk.END, values=self._item_to_tuple(item))
        self._update_total()

    def _clear_table(self):
        if not self.items:
            return
        if not messagebox.askyesno("Очистить", "Удалить все строки из таблицы?"):
            return
        self.items.clear()
        self._update_table()

    # ─── Export to Excel ────────────────────────────────────────────

    def _export_excel(self):
        if not self.items:
            messagebox.showinfo("Пусто", "Нет данных для экспорта.")
            return

        init_dir = (
            os.path.dirname(self.config.get("last_excel_path", ""))
            or os.path.expanduser("~")
        )
        path = filedialog.asksaveasfilename(
            title="Сохранить как Excel",
            defaultextension=".xlsx",
            filetypes=[("Excel files", "*.xlsx"), ("All files", "*.*")],
            initialdir=init_dir,
        )
        if not path:
            return

        if os.path.exists(path):
            if not messagebox.askyesno(
                "Перезаписать?",
                f"Файл уже существует:\n{path}\n\nПерезаписать?"):
                base, ext = os.path.splitext(path)
                path = f"{base}_new{ext}"

        try:
            self._write_excel(path)
            self.config["last_excel_path"] = path
            save_config(self.config)
            self._set_status(f"✓ Сохранено: {os.path.basename(path)}")
            messagebox.showinfo("Готово", f"Файл сохранён:\n{path}")
        except Exception as exc:
            logger.exception("Excel export error")
            messagebox.showerror("Ошибка экспорта", str(exc))

    def _write_excel(self, path: str):
        import openpyxl
        from openpyxl.styles import Font, Alignment, Border, Side

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Товары"

        header_font = Font(bold=True, size=11)
        thin = Border(
            left=Side(style="thin"), right=Side(style="thin"),
            top=Side(style="thin"), bottom=Side(style="thin"),
        )

        headers = ["Артикул", "Наименование товара", "Ед. изм", "Цена за ед.", "Кол-во", "Сумма"]
        for c, h in enumerate(headers, 1):
            cell = ws.cell(row=1, column=c, value=h)
            cell.font = header_font
            cell.border = thin
            cell.alignment = Alignment(horizontal="center")

        for r, item in enumerate(self.items, 2):
            ws.cell(row=r, column=1, value=item.get("article", "")).border = thin
            ws.cell(row=r, column=2, value=item.get("name", "")).border = thin
            ws.cell(row=r, column=3, value=item.get("unit", "шт")).border = thin
            price = _to_float(item.get("price", 0))
            ws.cell(row=r, column=4, value=price).border = thin
            ws.cell(row=r, column=4).number_format = "#,##0.00"
            qty = _to_float(item.get("quantity", 0))
            ws.cell(row=r, column=5, value=qty).border = thin
            ws.cell(row=r, column=5).number_format = "#,##0.00"
            amt = _to_float(item.get("amount", 0))
            ws.cell(row=r, column=6, value=amt).border = thin
            ws.cell(row=r, column=6).number_format = "#,##0.00"

        total_row = len(self.items) + 2
        total = sum(_to_float(it.get("amount", 0)) for it in self.items)
        ws.cell(row=total_row, column=5, value="ИТОГО:").font = Font(bold=True)
        tc = ws.cell(row=total_row, column=6, value=total)
        tc.font = Font(bold=True)
        tc.number_format = "#,##0.00"
        tc.border = thin

        for col in ws.columns:
            mx = max((len(str(c.value)) for c in col if c.value), default=8)
            ws.column_dimensions[col[0].column_letter].width = min(mx + 4, 50)

        wb.save(path)

    # ─── Helpers ────────────────────────────────────────────────────

    def _set_status(self, text: str):
        self._status_text.set(text)

    def _on_close(self):
        save_config(self.config)
        self.root.destroy()

    # ─── Run ────────────────────────────────────────────────────────

    def run(self):
        self.root.mainloop()
