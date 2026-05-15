# CALO — Bilingual IVR (Plivo)
A lightweight, production-minded bilingual IVR built on Plivo Voice & SMS with a simple static UI, call-state persistence, and debugging helpers for local testing.

## Highlights
- Outbound and inbound voice flows using Plivo XML (Response / GetDigits / Speak / Dial)
- OTP verification via configurable code or (optionally) SMS
- English / Spanish voice prompts and transfer to a live associate
- Local development with ngrok for webhook testing

## Architecture
```mermaid
flowchart LR
	A[User / Phone] -->|Call| B[Plivo]
	B -->|Webhook| C[FastAPI IVR Server]
	C --> D[calls.db (aiosqlite)]
	C --> E[Plivo XML Response]
	E -->|Playback / Capture DTMF| A
	C -->|Transfer| F[Live Associate Number]
```

## Call flow sequence
```mermaid
sequenceDiagram
		participant P as Plivo
		participant S as Server
		participant C as Caller

		P->>S: POST /ivr/answer
		S-->>P: <Speak>Welcome...</Speak>
		P->>C: Play prompt
		P->>S: POST /ivr/otp (GetDigits result)
		S-->>P: <Speak>OTP verified / try again</Speak>
		P->>S: POST /ivr/language
		S-->>P: <Speak>Press 1 for English, 2 for Español</Speak>
		P->>S: POST /ivr/action
		S-->>P: <Dial>+918031274121</Dial>
```

## Files of interest
- `main.py` — IVR routes and call initiation
- `static/index.html` — Simple UI and SSE monitoring client
- `requirements.txt` — Python dependencies
- `.env` — Local secrets (DO NOT COMMIT)

## Quickstart (local)
1. Create and activate a Python virtualenv (recommended).

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

2. Copy `.env.example` to `.env` and fill values (or create `.env`). Example entries:

```
PLIVO_AUTH_ID=your_auth_id
PLIVO_AUTH_TOKEN=your_auth_token
PLIVO_FROM_NUMBER=+14692463987
BASE_URL=https://your-ngrok-url.ngrok-free.dev
OTP_CODE=1503
SMS_OTP_ENABLED=false
WEBHOOK_VALIDATION=false
```

3. Expose local server with ngrok and update `BASE_URL`:

```bash
ngrok http 8000
# copy the https URL and set BASE_URL in .env
```

4. Start the API server:

```bash
uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

5. Open `http://127.0.0.1:8000` to view the static UI.

## Testing the flow
- Use the `/call` endpoint to initiate an outbound call (server will use `PLIVO_FROM_NUMBER`):

```bash
curl -X POST http://127.0.0.1:8000/call -H "Content-Type: application/json" -d '{"to":"+918031274121"}'
```

- Watch the server logs (uvicorn + `ivr.log`) and ngrok HTTP inspector to see Plivo webhook requests and XML responses.

## Troubleshooting
- If callers hear silence: ensure `BASE_URL` points to a reachable HTTPS ngrok URL and Plivo can access it.
- If DTMF is not captured: increase `GetDigits` `timeout` in `main.py` and ensure Plivo supports the configured voice/language.
- If commits accidentally include `.env`: run `git rm --cached .env` and verify `.gitignore` contains `.env`.

## Contributing
- Please do not commit your `.env` or credentials.
- Open an issue or PR on the repository for feature requests or bug reports.

## License
MIT

---
If you want, I can also add a PNG export of the diagrams or a short deploy section for Heroku/Gunicorn.
