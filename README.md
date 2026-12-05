# Packaging Line AI Troubleshooter

A hackathon-ready multimodal AI agent built with **Python + Streamlit + `google-genai`** (plus an optional **WhatsApp Group Bot** bridge).
It inspects packaging defect photos, checks live machine telemetry against your **PPQ Report**, looks up recent shift logs, and guides technicians through a ranked troubleshooting plan.

## 1. Python Setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Your `GEMINI_API_KEY` is read from `.env` (or can be entered in the Streamlit sidebar).

## 2. Run the Streamlit Dashboard

```powershell
streamlit run app.py
```

Upload your own **PPQ Report (PDF, MD, or TXT)** in the sidebar (redact any confidential company/product details before a public demo), or use the built-in `data/sample_ppq_spec.md`.

## 3. Run the WhatsApp Group Chat Bot (Optional)

Requires **Node.js 18+**. Use a **test/burner WhatsApp account** for the hackathon demo.

1. Start the Python Agent API in one terminal:
   ```powershell
   uvicorn api:app --host 127.0.0.1 --port 8000
   ```
2. Start the WhatsApp Web bridge in a second terminal:
   ```powershell
   cd whatsapp-bridge
   npm install
   npm start
   ```
3. Scan the QR code shown in the terminal with your test WhatsApp account.
4. Add that account to your technicians' WhatsApp group and send a photo or message starting with `!fix` (or `@mention` the bot), for example:
   * `!fix wrinkled seal on Line A` (with a photo attached)
   * `!fix tried adjusting tension, still wrinkling`
