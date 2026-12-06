# language: Python 3.11, file: exam_relay.py, target: Windows 10/11
# OCR -> Multi-model (Gemini + Groq + Cloudflare) -> consensus "N.abc" -> click-through overlay.
# Browser keeps focus; overlay never activates. No tab switching, no capture flicker.

import sys, os, re, threading, time, logging, ctypes
from ctypes import wintypes
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from dotenv import load_dotenv
import mss
import pytesseract
from PIL import Image
from google import genai
from openai import OpenAI

from PySide6.QtCore import Qt, QTimer, QRect, QObject, Signal, Slot
from PySide6.QtGui import QFont, QColor, QPainter, QGuiApplication
from PySide6.QtWidgets import QApplication, QWidget

# ---------------- config ----------------
load_dotenv(Path(__file__).with_name(".env"))

CONFIG = {
    "first_capture_interval_ms": 40000,  # 40 s before the FIRST capture only
    "capture_interval_ms":       20000,  # 20 s between every subsequent cycle
    "overlay_show_ms":            3000,  # how long the answer stays on screen
    "region": None,                      # None = full active window / full screen
    "ocr_lang": "eng",
    "model": "gemini-3.5-flash-lite",
    "groq_model": "openai/gpt-oss-120b",
    "cf_model": "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
    "model_timeout_s": 12.0,
    "debug": True,
}
# ----------------------------------------

# ---------- logging ----------
def setup_logging():
    level = logging.DEBUG if CONFIG["debug"] else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )

log = logging.getLogger("exam_relay")

# ---------- capture + OCR ----------
def grab_region(region: dict) -> Image.Image:
    t0 = time.perf_counter()
    with mss.mss() as sct:
        shot = sct.grab(region)
        im = Image.frombytes("RGB", shot.size, shot.rgb)
    log.debug("grab_region: %dx%d (full page) in %.1f ms",
              im.width, im.height, (time.perf_counter() - t0) * 1000)
    return im

def ocr(im: Image.Image, lang: str) -> str:
    t0 = time.perf_counter()
    text = pytesseract.image_to_string(im, lang=lang)
    log.debug("ocr: %d chars in %.1f ms", len(text), (time.perf_counter() - t0) * 1000)
    return text

# ---------- Multi-Model Clients & Consensus ----------
def _clean_env(name: str) -> str | None:
    val = os.getenv(name)
    if not val:
        return None
    cleaned = val.strip().strip('"').strip("'").strip()
    return cleaned or None

_gemini_key = _clean_env("GEMINI_API_KEY")
_groq_key = _clean_env("GROQ_API_KEY")
_cf_account_id = _clean_env("ACCOUNT_ID")
_cf_api_token = _clean_env("CLOUD_FLARE_API")

if not _gemini_key and not _groq_key and not (_cf_account_id and _cf_api_token):
    raise SystemExit("No AI API keys found — configure .env next to the script.")

_gemini_client = genai.Client(api_key=_gemini_key) if _gemini_key else None
_groq_client = (
    OpenAI(base_url="https://api.groq.com/openai/v1", api_key=_groq_key)
    if _groq_key else None
)
_cf_client = (
    OpenAI(
        base_url=f"https://api.cloudflare.com/client/v4/accounts/{_cf_account_id}/ai/v1",
        api_key=_cf_api_token,
    )
    if (_cf_account_id and _cf_api_token) else None
)

_PROMPT = """You are given the raw OCR text of a single exam page.
The question is the text that appears at the TOP of the page — treat ONLY that as the question.
The answer options follow the question as a list (labelled A/B/C/D, 1/2/3/4, or unlabelled).

First decide the question type:
- If the question has 2 options (True/False, Yes/No, etc.) → position is 1 or 2 ONLY.
- If the question is single-answer multiple choice → return exactly ONE position.
- If the question is multiple-answer (e.g. "select all that apply", checkboxes) → return ALL correct positions.

IMPORTANT — how to compute the text snippet for single answers:
- IGNORE the option label (A, B, C, D, a, b, c, d, 1, 2, 3, 4, or any bullet/letter in front).
- Use ONLY the option's actual answer text.
- Take the first three characters of that answer text.
- Do NOT include the label letter in the snippet.

Return ONLY one line, in one of these exact formats:
- Single answer (incl. True/False):  <position>.<first three characters of the option TEXT, label stripped>
- Multiple answers:                  <p1>+<p2>+<p3>   (positions only, no text, no spaces)

Rules:
- <position> is the 1-based index of the correct option (1, 2, 3, or 4).
- For multiple answers, list positions in ascending order joined by '+'. Example: 2+3+4
- Never output the label letters (A/B/C/D) anywhere.
- No explanation. No punctuation beyond the dot / plus signs. Nothing else.

Examples (note the snippet comes from the TEXT, not the label):
- Options: A. United States  B. Canada  C. Mexico  D. Brazil
  If B is correct → output: 2.Can
- Options: A. True  B. False
  If A is correct → output: 1.Tru
- Options: 1) Red  2) Green  3) Blue  4) Yellow
  If 2, 3, 4 are correct → output: 2+3+4

--- OCR TEXT START ---
{ocr_text}
--- OCR TEXT END ---
"""

def _parse_answer(provider: str, raw_text: str) -> str | None:
    text = (raw_text or "").strip()
    # Extract last non-empty line in case a reasoning model added extra lines
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    candidate = lines[-1] if lines else ""

    # --- Single answer: "N.abc" ---
    m_single = re.match(r"^([1-4])\.(.{1,6})$", candidate)
    if m_single:
        pos, snippet = m_single.group(1), m_single.group(2)
        snippet = re.sub(r"^[A-Da-d1-4][\).\:\s]+", "", snippet).strip()
        snippet = snippet[:3]
        if not snippet:
            log.warning("%s: empty snippet after label strip: %r", provider, raw_text)
            return None
        result = f"{pos}.{snippet}"
        log.info("%s: parsed (single) = %s", provider, result)
        return result

    # --- Multiple answers: "2+3+4" ---
    if re.match(r"^[1-4](\+[1-4])+$", candidate):
        positions = sorted({int(p) for p in candidate.split("+")})
        result = "+".join(str(p) for p in positions)
        log.info("%s: parsed (multi) = %s", provider, result)
        return result

    log.warning("%s: response didn't match any accepted format: %r", provider, raw_text)
    return None

def _query_gemini(prompt: str) -> str | None:
    if not _gemini_client:
        return None
    t0 = time.perf_counter()
    resp = _gemini_client.models.generate_content(
        model=CONFIG["model"],
        contents=prompt,
    )
    raw = (resp.text or "").strip()
    log.debug("gemini raw=%r in %.1f ms", raw, (time.perf_counter() - t0) * 1000)
    return _parse_answer("gemini", raw)

def _query_groq(prompt: str) -> str | None:
    if not _groq_client:
        return None
    t0 = time.perf_counter()
    resp = _groq_client.chat.completions.create(
        model=CONFIG["groq_model"],
        messages=[{"role": "user", "content": prompt}],
        temperature=0.0,
    )
    raw = (resp.choices[0].message.content or "").strip()
    log.debug("groq raw=%r in %.1f ms", raw, (time.perf_counter() - t0) * 1000)
    return _parse_answer("groq", raw)

def _query_cloudflare(prompt: str) -> str | None:
    if not _cf_client:
        return None
    t0 = time.perf_counter()
    resp = _cf_client.chat.completions.create(
        model=CONFIG["cf_model"],
        messages=[{"role": "user", "content": prompt}],
        temperature=0.0,
    )
    raw = (resp.choices[0].message.content or "").strip()
    log.debug("cloudflare raw=%r in %.1f ms", raw, (time.perf_counter() - t0) * 1000)
    return _parse_answer("cloudflare", raw)

def _select_best_answer(votes: dict[str, str | None]) -> str | None:
    """
    Pick the most suitable & correct answer across all active models:
1. Exact consensus count (majority wins).
2. Position consensus fallback (if one model had a slightly different 3-char snippet for the same option index).
3. Tie-breaker priority: gemini -> groq -> cloudflare.
    """
    valid = [(provider, ans) for provider, ans in votes.items() if ans]
    if not valid:
        return None

    exact_counts = Counter(ans for _, ans in valid)
    top_count = max(exact_counts.values())
    top_exact = [ans for ans, cnt in exact_counts.items() if cnt == top_count]

    if len(top_exact) == 1:
        winner = top_exact[0]
        log.info("consensus: exact winner=%s (%d/%d valid votes) | votes=%s",
                 winner, top_count, len(valid), votes)
        return winner

    # Tie on exact string: check if option position ('1'..'4' or multi-set) agrees more broadly
    def _pos_key(a: str) -> str:
        return a.split(".", 1)[0] if "." in a else a

    pos_counts = Counter(_pos_key(ans) for _, ans in valid)
    best_pos = max(pos_counts.values())
    for provider, ans in valid:
        if pos_counts[_pos_key(ans)] == best_pos:
            log.info("consensus: tie-break winner=%s from %s | votes=%s",
                     ans, provider, votes)
            return ans

    return valid[0][1]

def ask_all_models(ocr_text: str) -> str | None:
    prompt = _PROMPT.format(ocr_text=ocr_text[:6000])
    log.debug("ask_all_models: sending OCR (prompt=%d chars, ocr=%d chars)",
              len(prompt), len(ocr_text))

    tasks = {
        "gemini": _query_gemini,
        "groq": _query_groq,
        "cloudflare": _query_cloudflare,
    }
    votes: dict[str, str | None] = {k: None for k in tasks}

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        future_to_name = {
            pool.submit(fn, prompt): name for name, fn in tasks.items()
        }
        try:
            for fut in as_completed(future_to_name, timeout=CONFIG["model_timeout_s"]):
                name = future_to_name[fut]
                try:
                    votes[name] = fut.result()
                except Exception as e:
                    log.error("%s: error=%r", name, e)
                    votes[name] = None
        except TimeoutError:
            log.warning("ask_all_models: timed out after %.1fs with partial votes=%s",
                        CONFIG["model_timeout_s"], votes)

    winner = _select_best_answer(votes)
    dt = (time.perf_counter() - t0) * 1000
    if winner is None:
        log.warning("ask_all_models: no valid answer from any model in %.1f ms", dt)
        return None

    log.info("ask_all_models: FINAL ANSWER = %s in %.1f ms", winner, dt)
    return winner

# ---------- overlay ----------
class Overlay(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("exam_relay")
        self.setWindowFlags(
            Qt.Tool | Qt.FramelessWindowHint |
            Qt.WindowStaysOnTopHint | Qt.WindowTransparentForInput |
            Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._text = ""
        self._font = QFont("Consolas", 9)  # unbold
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(CONFIG["overlay_show_ms"])
        self._hide_timer.timeout.connect(self.clear)
        self._place()

    def _place(self):
        # top-left corner of the primary screen (where Chrome's tabs sit)
        scr = QGuiApplication.primaryScreen().availableGeometry()
        w, h = 95, 28
        self.setGeometry(QRect(scr.left() + 8, scr.top() + 8, w, h))
        log.debug("overlay placed at top-left: %dx%d at (%d,%d)",
                  w, h, scr.left() + 8, scr.top() + 8)

    def set_text(self, t: str):
        if t != self._text:
            log.debug("overlay: text %r -> %r", self._text, t)
        self._text = t
        self.update()
        if t:
            self._hide_timer.start()
        else:
            self._hide_timer.stop()

    def clear(self):
        log.debug("overlay: auto-clear after %d ms", CONFIG["overlay_show_ms"])
        self._text = ""
        self.update()

    def paintEvent(self, e):
        if not self._text:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        # transparent background — only draw the text
        p.setPen(QColor(0, 0, 0))
        p.setFont(self._font)
        p.drawText(self.rect(), Qt.AlignLeft | Qt.AlignVCenter, self._text)

# ---------- Global Hotkeys (Ctrl+F1 Pause, Ctrl+F2 Resume) ----------
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
VK_F1 = 0x70
VK_F2 = 0x71
WM_HOTKEY = 0x0312
HOTKEY_PAUSE_ID = 1
HOTKEY_RESUME_ID = 2

class GlobalHotkeyListener(QObject):
    pause_requested = Signal()
    resume_requested = Signal()

    def __init__(self):
        super().__init__()
        self._stop_event = threading.Event()
        self._thread_id = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        if self._thread_id:
            ctypes.windll.user32.PostThreadMessageW(self._thread_id, 0x0012, 0, 0)  # WM_QUIT

    def _run(self):
        user32 = ctypes.windll.user32
        self._thread_id = ctypes.windll.kernel32.GetCurrentThreadId()

        reg1 = user32.RegisterHotKey(None, HOTKEY_PAUSE_ID, MOD_CONTROL | MOD_NOREPEAT, VK_F1)
        reg2 = user32.RegisterHotKey(None, HOTKEY_RESUME_ID, MOD_CONTROL | MOD_NOREPEAT, VK_F2)

        if not reg1:
            log.warning("hotkey: failed to register Ctrl+F1 (may already be in use)")
        if not reg2:
            log.warning("hotkey: failed to register Ctrl+F2 (may already be in use)")
        if reg1 or reg2:
            log.info("hotkeys active: Ctrl+F1 = PAUSE, Ctrl+F2 = RESUME")

        msg = wintypes.MSG()
        while not self._stop_event.is_set():
            ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret <= 0:
                break
            if msg.message == WM_HOTKEY:
                if msg.wParam == HOTKEY_PAUSE_ID:
                    log.info("hotkey: Ctrl+F1 pressed -> PAUSE")
                    self.pause_requested.emit()
                elif msg.wParam == HOTKEY_RESUME_ID:
                    log.info("hotkey: Ctrl+F2 pressed -> RESUME")
                    self.resume_requested.emit()
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        user32.UnregisterHotKey(None, HOTKEY_PAUSE_ID)
        user32.UnregisterHotKey(None, HOTKEY_RESUME_ID)

# ---------- relay ----------
class Relay(QObject):
    hit = Signal(str)
    _work_done = Signal()   # worker -> main thread (queued, safe)

    def __init__(self):
        super().__init__()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.tick)
        self._busy = False
        self._paused = False
        self._cycle = 0
        self._work_done.connect(self._on_work_done, Qt.QueuedConnection)

    def start(self):
        log.info("relay started — first capture in %d ms, then %d ms between cycles",
                 CONFIG["first_capture_interval_ms"],
                 CONFIG["capture_interval_ms"])
        if not self._paused:
            self.timer.start(CONFIG["first_capture_interval_ms"])

    @Slot()
    def pause(self):
        if self._paused:
            log.debug("relay: already paused")
            return
        self._paused = True
        self.timer.stop()
        log.info("relay PAUSED via Ctrl+F1")

    @Slot()
    def resume(self):
        if not self._paused:
            log.debug("relay: already running")
            return
        self._paused = False
        log.info("relay RESUMED via Ctrl+F2 — next capture in %d ms",
                 CONFIG["capture_interval_ms"])
        if not self._busy:
            self.timer.start(CONFIG["capture_interval_ms"])

    @Slot()
    def _on_work_done(self):
        # Runs on the main thread after the worker finishes.
        self._busy = False
        if self._paused:
            log.debug("relay: paused — skipping next timer start")
            return
        log.debug("relay: next cycle in %d ms (post-cycle delay)",
                  CONFIG["capture_interval_ms"])
        self.timer.start(CONFIG["capture_interval_ms"])

    def tick(self):
        if self._paused:
            log.debug("tick: skipped — paused")
            return
        if self._busy:
            log.warning("tick: skipped — still busy")
            return
        self._cycle += 1
        log.info("=== cycle %d START ===", self._cycle)
        self._busy = True
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self):
        t0 = time.perf_counter()
        try:
            region = CONFIG["region"] or self._full_page_region()
            if region is None:
                log.warning("work: no region found — skipping")
                self.hit.emit("")
                return
            log.debug("work: region=%s (whole page)", region)

            im = grab_region(region)
            txt = ocr(im, CONFIG["ocr_lang"])
            log.debug("work: ocr_first200=%r", txt[:200])

            if not txt or len(txt.strip()) < 10:
                log.warning("work: OCR produced almost nothing — skipping")
                self.hit.emit("")
                return

            display = ask_all_models(txt)
            if display is None:
                log.warning("work: all models returned nothing")
                self.hit.emit("")
                return

            log.info("work: display=%r", display)
            if not self._paused:
                self.hit.emit(display)
        except Exception:
            log.exception("work: unhandled exception")
            self.hit.emit("")
        finally:
            log.info("=== cycle %d DONE in %.1f ms ===",
                     self._cycle, (time.perf_counter() - t0) * 1000)
            self._work_done.emit()

    @staticmethod
    def _full_page_region():
        try:
            import pygetwindow as gw
            wins = [w for w in gw.getAllWindows()
                    if w.isActive and w.title and w.visible
                    and "exam_relay" not in (w.title or "").lower()]
            if wins:
                w = wins[0]
                top = max(w.top, 0)
                left = max(w.left, 0)
                log.debug("full_page: active window %r (%dx%d at %d,%d)",
                          w.title, w.width, w.height, left, top)
                return {"top": top, "left": left,
                        "width": w.width, "height": w.height}
            log.warning("full_page: no active window — using full monitor")
        except Exception as e:
            log.warning("full_page: pygetwindow failed (%r) — using full monitor", e)

        with mss.mss() as sct:
            m = sct.monitors[1]
            log.debug("full_page: full monitor %dx%d at %d,%d",
                      m["width"], m["height"], m["left"], m["top"])
            return {"top": m["top"], "left": m["left"],
                    "width": m["width"], "height": m["height"]}

def main():
    setup_logging()
    log.info("=" * 60)
    log.info("exam_relay starting")
    log.info("  models=%s, %s, %s  first_delay=%dms  cycle_delay=%dms  overlay_show=%dms  debug=%s",
             CONFIG["model"], CONFIG["groq_model"], CONFIG["cf_model"],
             CONFIG["first_capture_interval_ms"],
             CONFIG["capture_interval_ms"], CONFIG["overlay_show_ms"],
             CONFIG["debug"])
    log.info("  mode: WHOLE PAGE OCR -> Multi-Model Consensus (single / true-false / multi-answer)")
    log.info("=" * 60)

    app = QApplication(sys.argv)
    overlay = Overlay()
    overlay.show()

    relay = Relay()
    relay.hit.connect(overlay.set_text)

    hotkeys = GlobalHotkeyListener()
    hotkeys.pause_requested.connect(relay.pause, Qt.QueuedConnection)
    hotkeys.resume_requested.connect(relay.resume, Qt.QueuedConnection)
    hotkeys.start()

    app.aboutToQuit.connect(hotkeys.stop)

    relay.start()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()