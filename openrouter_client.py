"""
OpenRouter client + local regex-based fallback parser.

Supports:
  - Text-only models (send OCR text)
  - Vision models (send screenshot directly as base64 image)

Exports:
    parse_items_via_openrouter(ocr_text, api_key, model, image) -> list[dict]
    parse_items_fallback(ocr_text) -> list[dict]
"""

from __future__ import annotations

import base64
import io
import json
import logging
import re
import time
from typing import List, Optional

import requests

logger = logging.getLogger(__name__)

# ── Vision prompt (for models that accept images) ──────────────────────
VISION_PROMPT = (
    "На изображении — таблица товаров из счёта/накладной. "
    "Найди все товарные позиции. Каждая позиция обычно имеет порядковый номер (1, 2, 3…), "
    "наименование товара, единицу измерения (шт, кг, м, л, упак и т.д.), "
    "количество, цену за единицу и сумму за позицию (количество × цена). "
    "Верни ТОЛЬКО JSON-объект вида {\"items\": [...], \"total\": число}. "
    "Каждый элемент items содержит поля: "
    "\"артикул\" (строка, пусто если нет), "
    "\"наименование\" (строка), "
    "\"единица\" (строка), "
    "\"количество\" (число), "
    "\"цена_за_единицу\" (число), "
    "\"сумма\" (число) — это количество × цена за единицу. "
    "Поле \"total\" — общая сумма документа (сумма всех позиций). "
    "Не добавляй никаких пояснений, только JSON."
)

# ── Text-only prompt (for models without vision) ────────────────────────
TEXT_PROMPT_TEMPLATE = (
    "Ниже — текст, распознанный со скриншота таблицы товаров из счёта/накладной. "
    "Каждая строка обычно начинается с порядкового номера (1, 2, 3…), "
    "затем идёт наименование товара, единица измерения (шт, кг, м, л, упак и т.д.), "
    "количество, цена за единицу и сумма за позицию.\n\n"
    "Извлеки все товарные позиции. "
    "Верни ТОЛЬКО JSON-объект вида {\"items\": [...], \"total\": число}. "
    "Каждый элемент items содержит поля: "
    "\"артикул\" (строка, пусто если нет), "
    "\"наименование\" (строка), "
    "\"единица\" (строка), "
    "\"количество\" (число), "
    "\"цена_за_единицу\" (число), "
    "\"сумма\" (число) — это количество × цена за единицу. "
    "Поле \"total\" — общая сумма документа (сумма всех позиций). "
    "Не добавляй никаких пояснений, только JSON.\n\n"
    "Текст:\n{ocr_text}"
)

# Known vision-capable models on OpenRouter (verified via /api/v1/models)
VISION_MODELS = {
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "moonshotai/kimi-k2.6:free",
    "nex-agi/nex-n2-pro:free",
    "nvidia/nemotron-nano-12b-v2-vl:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "openrouter/owl-alpha",
    "openrouter/owl-alpha:free",
}

# ── Helpers ─────────────────────────────────────────────────────────────

def _is_vision_model(model: str) -> bool:
    """Check if the model supports image input."""
    m = model.lower().strip()
    for vm in VISION_MODELS:
        if vm.lower() in m or m in vm.lower():
            return True
    return any(tag in m for tag in ("vl", "vision", "owl", "gemini", "pixtral", "llava", "gpt-4v", "claude"))

# Common Russian units
_UNITS = {"шт", "кг", "г", "м", "см", "л", "мл", "упак", "уп", "рул", "лист",
          "пар", "комп", "ед", "бан", "бут", "кор", "ящ"}

_OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"


# ── Helpers ─────────────────────────────────────────────────────────────

def _is_vision_model(model: str) -> bool:
    """Check if the model supports image input."""
    m = model.lower().strip()
    for vm in VISION_MODELS:
        if vm.lower() in m or m in vm.lower():
            return True
    # Heuristic: models with 'vl', 'vision', 'owl', 'gemini' in name
    return any(tag in m for tag in ("vl", "vision", "owl", "gemini", "pixtral", "llava"))


def _pil_to_base64(image) -> str:
    """Convert PIL Image to base64 data URL."""
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("utf-8")
    return f"data:image/png;base64,{b64}"


def _to_float(val) -> float:
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).replace(",", ".").replace(" ", "")
    try:
        return float(s)
    except ValueError:
        return 0.0


# ── Main API function ──────────────────────────────────────────────────

def parse_items_via_openrouter(
    ocr_text: str,
    api_key: str,
    model: str = "google/gemini-2.5-flash-lite:free",
    max_retries: int = 3,
    retry_delay: float = 15.0,
    image=None,
) -> Optional[List[dict]]:
    """
    Send OCR text (or screenshot image for vision models) to OpenRouter.
    Returns list of parsed items, or None on fatal error.
    """
    if not api_key:
        logger.warning("API-ключ OpenRouter не задан.")
        return None

    use_vision = image is not None and _is_vision_model(model)
    logger.info("parse_items_via_openrouter: model=%s, vision=%s, text_len=%d",
                model, use_vision, len(ocr_text))

    if use_vision:
        # Build vision message with image + text hint
        image_url = _pil_to_base64(image)
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": image_url}},
                    {"type": "text", "text": VISION_PROMPT},
                ],
            }
        ]
        logger.info("Отправляю скриншот напрямую в vision-модель (base64, %d chars)", len(image_url))
    else:
        prompt = TEXT_PROMPT_TEMPLATE.replace("{ocr_text}", ocr_text)
        messages = [{"role": "user", "content": prompt}]
        logger.info("Отправляю OCR-текст в text-модель (%d chars)", len(prompt))

    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.1,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "http://localhost",
    }

    for attempt in range(1, max_retries + 1):
        try:
            logger.info("OpenRouter attempt %d/%d …", attempt, max_retries)
            resp = requests.post(
                _OPENROUTER_URL, json=payload, headers=headers, timeout=120
            )
            logger.info("OpenRouter response: status=%d", resp.status_code)

            # Fatal errors — don't retry
            if resp.status_code in (400, 401, 402, 404):
                logger.error("OpenRouter %d: fatal error, прекращаю попытки. Body: %s",
                             resp.status_code, resp.text[:500])
                return None

            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After")
                try:
                    wait = float(retry_after) if retry_after else retry_delay * attempt
                except (ValueError, TypeError):
                    wait = retry_delay * attempt
                logger.warning("OpenRouter 429: rate limit, ждём %.1f с …", wait)
                if attempt < max_retries:
                    time.sleep(wait)
                    continue
                return None

            resp.raise_for_status()
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            logger.info("OpenRouter ответ (%d chars): %s…", len(content), content[:300])
            result = _extract_items_from_content(content)
            if not result and use_vision:
                logger.warning("Vision модель вернула 0 позиций, пробую текстовый промпт…")
                # Fallback: send OCR text instead of image
                fallback_prompt = TEXT_PROMPT_TEMPLATE.replace("{ocr_text}", ocr_text)
                fallback_payload = {
                    "model": model,
                    "messages": [{"role": "user", "content": fallback_prompt}],
                    "temperature": 0.1,
                }
                try:
                    resp2 = requests.post(
                        _OPENROUTER_URL, json=fallback_payload, headers=headers, timeout=60
                    )
                    resp2.raise_for_status()
                    data2 = resp2.json()
                    content2 = data2["choices"][0]["message"]["content"]
                    logger.info("Text fallback ответ (%d chars): %s…", len(content2), content2[:300])
                    result = _extract_items_from_content(content2)
                except Exception as exc2:
                    logger.error("Text fallback error: %s", exc2)
            return result

        except requests.exceptions.Timeout:
            logger.warning("OpenRouter timeout attempt %d.", attempt)
            if attempt < max_retries:
                time.sleep(retry_delay)
        except requests.exceptions.RequestException as exc:
            logger.error("OpenRouter request error: %s", exc)
            if attempt < max_retries:
                time.sleep(retry_delay)
        except (KeyError, IndexError) as exc:
            logger.error("OpenRouter response parse error: %s", exc)
            return None

    return None


def _extract_items_from_content(content: str) -> List[dict]:
    """Extract JSON items from the LLM response text."""
    # Try to find JSON blob (handle nested braces)
    json_match = re.search(r'\{.*\}', content, re.DOTALL)
    if not json_match:
        logger.warning("JSON не найден в ответе: %s…", content[:200])
        return []

    raw = json_match.group()
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        # Try to fix common issues: trailing commas, single quotes
        fixed = re.sub(r',\s*([}\]])', r'\1', raw)
        try:
            obj = json.loads(fixed)
        except json.JSONDecodeError as exc:
            logger.error("JSON decode failed: %s\nRaw: %s…", exc, raw[:300])
            return []

    items_raw = obj.get("items", [])
    if not items_raw:
        logger.warning("Поле 'items' пустое или отсутствует в ответе.")
        return []

    result = []
    for it in items_raw:
        price = _to_float(it.get("цена_за_единицу", it.get("price", it.get("цена", 0))))
        qty = _to_float(it.get("количество", it.get("quantity", 0)))
        amount = _to_float(it.get("сумма", it.get("amount", 0)))
        # If no price but have amount and qty — calculate price
        if price == 0 and amount > 0 and qty > 0:
            price = round(amount / qty, 2)
        # If no price and no amount but have qty — can't calculate
        if price == 0 and amount == 0:
            price = 0
        result.append({
            "article": str(it.get("артикул", it.get("article", ""))),
            "name": str(it.get("наименование", it.get("name", it.get("наименование товара", "")))),
            "unit": str(it.get("единица", it.get("unit", "шт"))),
            "price": price,
            "quantity": qty,
            "amount": amount,
            "total": _to_float(it.get("total", 0)),
        })

    logger.info("Извлечено %d позиций из ответа модели.", len(result))
    return result


# ── Local fallback parser ───────────────────────────────────────────────

def parse_items_fallback(ocr_text: str) -> List[dict]:
    """
    3-pass heuristic regex-based parser for tabular product data.

    Strategy:
      1. Split by whitespace columns → identify article/unit/numbers
      2. Match lines starting with ordinal numbers (1, 2, 3… or 1. 1) 1.)
      3. Per-line number extraction as last resort
    """
    items: List[dict] = []
    lines = ocr_text.splitlines()

    # Pass 1: whitespace-column alignment
    for line in lines:
        line = line.strip()
        if not line or len(line) < 5:
            continue
        parts = re.split(r'\t| {2,}', line)
        parts = [p.strip() for p in parts if p.strip()]
        if len(parts) >= 3:
            parsed = _try_parse_table_row(parts)
            if parsed:
                items.append(parsed)

    if items:
        _distribute_total(items)
        logger.info("Fallback parser (pass 1: table columns): %d items", len(items))
        return items

    # Pass 2: lines starting with ordinal numbers
    ordinal_pat = re.compile(
        r'^\s*(?P<num>\d{1,3})[.\)]\s+'     # "1. " or "2) " or "1 "
        r'(?P<article>[\d\w\-/]{2,})?\s*'    # optional article/code
        r'(?P<name>.+?)'                      # product name
        r'(?:\s+(?P<unit>'
        + '|'.join(re.escape(u) for u in sorted(_UNITS, key=len, reverse=True))
        + r'))?'
        r'\s+(?P<qty>[\d\s]+[.,]?\d*)'        # quantity
        r'(?:\s+(?P<amt>[\d\s]+[.,]?\d*))?'   # optional amount
        r'\s*$',
        re.IGNORECASE,
    )

    for line in lines:
        line = line.strip()
        if not line or len(line) < 5:
            continue
        m = ordinal_pat.match(line)
        if m:
            name_raw = m.group("name").strip()
            name_clean = re.sub(r'[^\w\s\-–—()/,.]', '', name_raw).strip()
            if len(name_clean) < 2:
                name_clean = name_raw
            unit = (m.group("unit") or "шт").lower()
            qty = _to_float(m.group("qty"))
            amt = _to_float(m.group("amt")) if m.group("amt") else 0.0
            if qty > 0 or amt > 0:
                price = round(amt / qty, 2) if amt > 0 and qty > 0 else 0.0
                items.append({
                    "article": (m.group("article") or "").strip(),
                    "name": name_clean,
                    "unit": unit,
                    "price": price,
                    "quantity": qty,
                    "amount": amt,
                    "total": 0.0,
                })

    if items:
        _distribute_total(items)
        logger.info("Fallback parser (pass 2: ordinal numbers): %d items", len(items))
        return items

    # Pass 3: last resort — extract numbers from any line
    for line in lines:
        line = line.strip()
        if not line or len(line) < 3:
            continue
        found_unit = "шт"
        for u in sorted(_UNITS, key=len, reverse=True):
            if re.search(rf'\b{re.escape(u)}\b', line, re.IGNORECASE):
                found_unit = u
                break
        numbers = re.findall(r'(?<![.,])\b(\d[\d\s]*[.,]?\d*)\b(?![.,])', line)
        numbers_clean = [_to_float(n) for n in numbers if _to_float(n) > 0]
        if len(numbers_clean) >= 2:
            qty = numbers_clean[0]
            amt = numbers_clean[-1]
        elif len(numbers_clean) == 1:
            qty = numbers_clean[0]
            amt = 0.0
        else:
            continue
        name = line
        for n in numbers:
            name = name.replace(n, "", 1)
        name = re.sub(rf'\b{re.escape(found_unit)}\b', "", name, flags=re.IGNORECASE)
        name = re.sub(r'[:\-–—|/\\\\]+', "", name).strip()
        name = re.sub(r'\s{2,}', ' ', name).strip()
        if not name:
            name = line[:60]
        price = round(amt / qty, 2) if amt > 0 and qty > 0 else 0.0
        items.append({
            "article": "", "name": name, "unit": found_unit,
            "price": price,
            "quantity": qty, "amount": amt, "total": 0.0,
        })

    _distribute_total(items)
    logger.info("Fallback parser (pass 3: brute force): %d items", len(items))
    return items


def _try_parse_table_row(parts: list) -> Optional[dict]:
    article = ""
    name_parts: list = []
    unit = "шт"
    numbers: list = []

    for p in parts:
        p_clean = p.strip()
        if not p_clean:
            continue
        num_val = _to_float_multi(p_clean)
        if num_val is not None and num_val >= 0:
            numbers.append((p_clean, num_val))
            continue
        pu = p_clean.lower().rstrip('.')
        if pu in _UNITS or pu + '.' in _UNITS:
            unit = pu.rstrip('.')
            continue
        if re.match(r'^[\d\-/]{3,}$', p_clean):
            article = p_clean
            continue
        name_parts.append(p_clean)

    if not name_parts:
        return None

    name = " ".join(name_parts).strip()
    qty = 0.0
    amt = 0.0
    if len(numbers) >= 2:
        nums_sorted = sorted(numbers, key=lambda x: x[1])
        qty = nums_sorted[0][1]
        amt = nums_sorted[-1][1]
    elif len(numbers) == 1:
        qty = numbers[0][1]

    if qty == 0 and amt == 0:
        return None

    price = round(amt / qty, 2) if amt > 0 and qty > 0 else 0.0
    return {
        "article": article, "name": name, "unit": unit,
        "price": price,
        "quantity": qty, "amount": amt, "total": 0.0,
    }


def _to_float_multi(s: str) -> Optional[float]:
    s = s.strip()
    if not s:
        return None
    s_clean = re.sub(r'(\d) (?=\d)', '', s)
    return _to_float(s_clean)


def _distribute_total(items: List[dict]):
    total = sum(it["amount"] for it in items)
    if items and total > 0:
        for it in items:
            it["total"] = total
