
# Exam Relay
### Gemini + Groq + Cloudflare Consensus

A lightweight Windows tool that reads exam questions from your screen using OCR, queries **Gemini**, **Groq**, and **Cloudflare Workers AI** in parallel, and displays a consensus answer in a tiny, always-on-top, click-through overlay — without stealing focus from your browser.

## Features

- **Multi-Model Consensus:** Queries Gemini, Groq, and Cloudflare Workers AI simultaneously.
- **OCR-Based Detection:** Uses Tesseract OCR to extract questions and options from your screen.
- **Whole-Page Capture:** No manual region selection or setup required.
- **Multiple Question Types:** Supports:
  - Single-choice questions
  - True/False questions
  - Multiple-choice (multi-select) questions
- **Consensus Voting:** Selects the winning answer using majority voting, position-level tie-breaking, and priority fallback.
- **Always-on-Top Overlay:** Displays answers in the top-left corner.
- **Click-Through:** The overlay never blocks mouse or keyboard interaction.
- **No Focus Stealing:** Your browser remains usable throughout the process.
- **Automatic Execution:** Runs continuously on a timer without manual interaction.

## How It Works

Each capture cycle follows this process:

1. Waits **40 seconds** before the first capture.
2. Captures the entire active window (or the primary monitor if no window is available).
3. Uses Tesseract OCR to extract the visible text.
4. Sends the extracted OCR text to Gemini, Groq, and Cloudflare Workers AI in parallel.
5. Collects responses from all available models.
6. Determines the winning answer using consensus voting.
7. Displays the selected answer in the top-left overlay for **3 seconds**.
8. Waits **20 seconds after the cycle finishes** before starting the next cycle.

### Answer Selection

The models receive a prompt instructing them to:

- Identify the question at the top of the page.
- Identify the available answer options.
- Return answers in a consistent format.

**Single-choice / True-False:**
```text
<position>.<first 3 characters of answer>
```

**Multiple-choice:**
```text
p1+p2+p3
```

The application compares model responses and selects the winning answer using exact consensus majority, position-based tie-breaking, and priority fallback.

## Requirements

**Operating System**
- Windows 10 or Windows 11

**Software**
- Python 3.11+
- Git
- Tesseract OCR

**API Credentials**

At least one API provider is required. For the best consensus results, configure all three.

| Provider | Requirements |
|---|---|
| Google Gemini | API Key |
| Groq | API Key |
| Cloudflare Workers AI | Account ID + API Token |

### Get API Credentials

- **Gemini:** https://aistudio.google.com/app/apikey
- **Groq:** https://console.groq.com/
- **Cloudflare:** https://dash.cloudflare.com/

---

## Installation

### 1. Clone the Repository

Open PowerShell or Command Prompt:

```bash
git clone <YOUR_REPO_URL> exam_relay
cd exam_relay
```

### 2. Create a Virtual Environment

```bash
python -m venv .venv
```

### 3. Activate the Virtual Environment

**PowerShell:**

```powershell
.\.venv\Scripts\Activate.ps1
```

If PowerShell blocks script execution, run:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

Then activate the environment again.

**Command Prompt (CMD):**

```bat
.\.venv\Scripts\activate.bat
```

You should now see `(.venv)` at the beginning of your terminal prompt.

### 4. Install Dependencies

If the repository contains a `requirements.txt` file:

```bash
pip install -r requirements.txt
```

Alternatively, install the dependencies manually:

```bash
pip install python-dotenv mss pytesseract pillow google-genai openai PySide6 pygetwindow
```

### 5. Configure Environment Variables

Copy the example environment file:

```bat
copy .env.example .env
```

Open `.env` and add your API credentials:

```env
GEMINI_API_KEY=your_gemini_api_key_here
GROQ_API_KEY=your_groq_api_key_here
ACCOUNT_ID=your_cloudflare_account_id_here
CLOUD_FLARE_API=your_cloudflare_api_token_here
```

**Important:**
- Keep your `.env` file private.
- Never upload API keys or tokens to GitHub.
- Make sure `.env` is included in your `.gitignore` file.

### 6. Install Tesseract OCR

Install Tesseract using Windows Package Manager:

```powershell
winget install --id UB-Mannheim.TesseractOCR -e
```

After installation, open a new terminal and verify:

```bash
tesseract --version
```

If Tesseract is not recognized, add its installation directory to your Windows PATH:

```text
C:\Program Files\Tesseract-OCR
```

Restart your terminal after updating PATH.

### 7. Run Exam Relay

Make sure your virtual environment is activated, then execute:

```bash
python main.py
```

You should see startup logs similar to:

```text
17:00:00 | INFO | ============================================================
17:00:00 | INFO | exam_relay starting
17:00:00 | INFO | models=gemini-3.5-flash-lite,
                  openai/gpt-oss-120b,
                  @cf/meta/llama-3.3-70b-instruct-fp8-fast

17:00:00 | INFO | first_delay=40000ms
17:00:00 | INFO | cycle_delay=20000ms
17:00:00 | INFO | overlay_show=3000ms
17:00:00 | INFO | debug=True

17:00:00 | INFO | mode: WHOLE PAGE OCR -> Multi-Model Consensus
17:00:00 | INFO | ============================================================
```

The first capture will run after 40 seconds. Subsequent cycles will run automatically.

---

## Configuration

All configuration options are available in the `CONFIG` dictionary at the top of `main.py`.

| Configuration | Default | Description |
|---|---|---|
| `first_capture_interval_ms` | `40000` | Delay before the first capture (40 seconds). |
| `capture_interval_ms` | `20000` | Delay after each completed cycle (20 seconds). |
| `overlay_show_ms` | `3000` | Duration for which the answer remains visible (3 seconds). |
| `region` | `None` | Optional fixed screen capture region. |
| `ocr_lang` | `"eng"` | Tesseract OCR language code. |
| `model` | `"gemini-3.5-flash-lite"` | Gemini model identifier. |
| `groq_model` | `"openai/gpt-oss-120b"` | Groq model identifier. |
| `cf_model` | `"@cf/meta/llama-3.3-70b-instruct-fp8-fast"` | Cloudflare Workers AI model identifier. |
| `model_timeout_s` | `12.0` | Maximum wait time per consensus round (seconds). |
| `debug` | `True` | Enables verbose logging. Set to `False` for quieter output. |

### Screen Capture Region

By default, `region` is set to `None`, which enables automatic full active-window capture.

To use a fixed capture region instead:

```python
region = {
    "top": 0,
    "left": 0,
    "width": 1920,
    "height": 1080
}
```

Adjust the dimensions according to your screen resolution.

---

## Overlay Behavior

The answer overlay is designed to remain unobtrusive:

- Always stays on top.
- Positioned in the top-left corner.
- Fully transparent background.
- Normal, unbold text.
- Automatically disappears after 3 seconds.
- Click-through functionality.
- Does not steal browser focus.
- Does not interfere with keyboard or mouse input.

## Project Structure

```text
exam_relay/
│
├── main.py
├── requirements.txt
├── .env.example
├── .env
├── .gitignore
│
└── .venv/
```

*The structure above represents the expected setup; additional files may exist depending on the implementation.*

## Disclaimer

This project is intended for educational and automation purposes.

Users are responsible for ensuring that their use of this software complies with the rules and policies of the platforms on which it is used.

---

**Built with Python, Tesseract OCR, Gemini, Groq, Cloudflare Workers AI, and PySide6.**
