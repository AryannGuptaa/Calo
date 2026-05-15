# CALO
Production-ready bilingual IVR system powered by Plivo Voice + SMS APIs with real-time call monitoring, multi-channel 2FA, and interactive dashboard.

## Tech Stack
- **Backend** — Python 3.11, FastAPI, aiosqlite, Plivo SDK
- **Frontend** — React 18 (CDN), Tailwind CSS, Vanta.js, SSE
- **Tunnel** — ngrok

## Setup

```bash
pip install -r requirements.txt
```

Create `.env`:
```
PLIVO_AUTH_ID=your_auth_id
PLIVO_AUTH_TOKEN=your_auth_token
PLIVO_FROM_NUMBER=+1XXXXXXXXXX
BASE_URL=https://your-ngrok-url.ngrok-free.dev
OTP_CODE=1503
SMS_OTP_ENABLED=false
WEBHOOK_VALIDATION=false
```

Start ngrok and the server:
```bash
ngrok http 8000
uvicorn main:app --reload --port 8000
```

Open `http://localhost:8000` and make a call.
