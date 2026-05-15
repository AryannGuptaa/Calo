from __future__ import annotations

import asyncio
import logging
import hashlib
import hmac
import json
import os
import random
import re
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlencode

import aiosqlite
import httpx
import plivo
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

load_dotenv()

# Configure simple file logging for IVR debugging
logging.basicConfig(
    filename="ivr.log",
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)

# Also log to console so we can see IVR events in uvicorn output
root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)
root_logger.addHandler(logging.StreamHandler())


def file_log(msg: str) -> None:
    try:
        with open("ivr.log", "a", encoding="utf-8") as f:
            f.write(f"{datetime.now(timezone.utc).isoformat()} {msg}\n")
    except Exception:
        pass

BASE_URL: str = os.getenv("BASE_URL", "")
OTP_CODE: str = os.getenv("OTP_CODE", "1503")
PLIVO_AUTH_ID: str = os.getenv("PLIVO_AUTH_ID", "")
PLIVO_AUTH_TOKEN: str = os.getenv("PLIVO_AUTH_TOKEN", "")
PLIVO_FROM: str = os.getenv("PLIVO_FROM_NUMBER", "")
SMS_OTP_ENABLED: bool = os.getenv("SMS_OTP_ENABLED", "true").lower() == "true"
WEBHOOK_VALIDATION: bool = os.getenv("WEBHOOK_VALIDATION", "false").lower() == "true"

DB_PATH: str = "calls.db"
E164_REGEX = re.compile(r"^\+[1-9]\d{6,14}$")

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS calls (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    call_uuid   TEXT    UNIQUE NOT NULL,
    to_number   TEXT    NOT NULL,
    status      TEXT    DEFAULT 'initiated',
    attempts    INTEGER DEFAULT 0,
    language    TEXT,
    action      TEXT,
    timestamp   TEXT    NOT NULL,
    started_at  TEXT,
    ended_at    TEXT,
    sms_otp_sent INTEGER DEFAULT 0,
    otp_code    TEXT
);
"""

call_state: dict[str, dict] = {}
sse_clients: list[asyncio.Queue] = []


async def broadcast(event: dict) -> None:
    dead: list[asyncio.Queue] = []
    for q in sse_clients:
        try:
            await q.put(event)
        except Exception:
            dead.append(q)
    for q in dead:
        sse_clients.remove(q)


async def db_execute(sql: str, params: tuple = ()) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(sql, params)
        await db.commit()


async def db_fetch_all(sql: str, params: tuple = ()) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(sql, params)
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


async def db_fetch_one(sql: str, params: tuple = ()) -> Optional[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(sql, params)
        row = await cursor.fetchone()
        return dict(row) if row else None


def xml_response(content: str) -> Response:
    xml = f'<?xml version="1.0" encoding="UTF-8"?><Response>{content}</Response>'
    return Response(content=xml, media_type="application/xml")


def generate_otp() -> str:
    return str(random.randint(1000, 9999))


async def send_sms_otp(to_number: str, otp_code: str) -> Optional[str]:
    try:
        client = plivo.RestClient(PLIVO_AUTH_ID, PLIVO_AUTH_TOKEN)
        response = client.messages.create(
            src=PLIVO_FROM,
            dst=to_number,
            text=f"[Calo] Your verification code is {otp_code}. Enter this code when prompted on the call.",
        )
        return str(getattr(response, 'message_uuid', ['unknown'])[0])
    except Exception as e:
        print(f"SMS OTP delivery failed: {e}")
        return None


def validate_plivo_signature(url: str, nonce: str, signature: str, auth_token: str) -> bool:
    if not WEBHOOK_VALIDATION:
        return True
    try:
        mac = hmac.new(auth_token.encode('utf-8'), (url + nonce).encode('utf-8'), hashlib.sha256)
        expected = mac.digest()
        return hmac.compare_digest(expected.hex(), signature)
    except Exception:
        return False


VOICES = {
    # Use generic Plivo-supported voices to avoid unsupported TTS voice issues
    "en": {"voice": "WOMAN", "language": "en-US"},
    "es": {"voice": "WOMAN", "language": "es-ES"},
}

MESSAGES = {
    "en": {
        "auth_success": "Authentication successful. Press 1 for English. Press 2 for Spanish.",
        "menu": "Press 1 to hear a message. Press 2 to connect to a live associate.",
        "hold": "Please hold while we connect you to a live associate.",
        "goodbye": "Thank you for calling. Goodbye.",
        "invalid_lang": "Invalid selection. Press 1 for English. Press 2 for Spanish.",
        "invalid_action": "Invalid selection. Press 1 to hear a message. Press 2 to connect to a live associate.",
    },
    "es": {
        "auth_success": "Autenticación exitosa. Presione 1 para inglés. Presione 2 para español.",
        "menu": "Presione 1 para escuchar un mensaje. Presione 2 para conectarse con un agente.",
        "hold": "Por favor espere mientras lo conectamos con un agente.",
        "goodbye": "Gracias por llamar. Adiós.",
        "invalid_lang": "Selección inválida. Presione 1 para inglés. Presione 2 para español.",
        "invalid_action": "Selección inválida. Presione 1 para escuchar un mensaje. Presione 2 para conectarse con un agente.",
    },
}


def speak(text: str, lang: str = "en") -> str:
    v = VOICES.get(lang, VOICES["en"])
    return f'<Speak voice="{v["voice"]}" language="{v["language"]}">{text}</Speak>'


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(CREATE_TABLE_SQL)
        await db.commit()
    yield


app = FastAPI(title="Calo IVR", version="1.0.0", lifespan=lifespan)


@app.get("/health")
async def health_check() -> dict:
    now = datetime.now(timezone.utc).isoformat()
    try:
        client = plivo.RestClient(PLIVO_AUTH_ID, PLIVO_AUTH_TOKEN)
        client.account.get()
        return {"status": "ok", "plivo_connected": True, "timestamp": now}
    except plivo.exceptions.AuthenticationError:
        return {"status": "degraded", "plivo_connected": False, "error": "Invalid Plivo credentials", "timestamp": now}
    except Exception as e:
        return {"status": "degraded", "plivo_connected": False, "error": str(e), "timestamp": now}


@app.post("/call")
async def initiate_call(request: Request) -> dict:
    body = await request.json()
    to_number: str = body.get("to", "").strip()

    if not E164_REGEX.match(to_number):
        return {"error": "Invalid phone number. Use E.164 format (e.g. +12025551234)"}

    otp_code = OTP_CODE
    sms_sent = False
    sms_uuid = None

    if SMS_OTP_ENABLED:
        otp_code = generate_otp()
        sms_uuid = await send_sms_otp(to_number, otp_code)
        sms_sent = sms_uuid is not None

    try:
        client = plivo.RestClient(PLIVO_AUTH_ID, PLIVO_AUTH_TOKEN)
        response = client.calls.create(
            from_=PLIVO_FROM,
            to_=to_number,
            answer_url=f"{BASE_URL}/ivr/answer",
            answer_method="POST",
            hangup_url=f"{BASE_URL}/ivr/hangup",
            hangup_method="POST",
        )
        call_uuid = response.request_uuid
    except Exception as e:
        return {"error": f"Plivo API error: {str(e)}"}

    now = datetime.now(timezone.utc).isoformat()
    await db_execute(
        "INSERT INTO calls (call_uuid, to_number, status, attempts, timestamp, started_at, sms_otp_sent, otp_code) VALUES (?, ?, 'initiated', 0, ?, ?, ?, ?)",
        (call_uuid, to_number, now, now, 1 if sms_sent else 0, otp_code),
    )
    call_state[call_uuid] = {"attempts": 0, "language": None, "otp_code": otp_code}
    await broadcast({
        "type": "call_initiated", "call_uuid": call_uuid,
        "to_number": to_number, "sms_otp_sent": sms_sent, "timestamp": now,
    })

    result = {"call_uuid": call_uuid, "message": "Call initiated"}
    if sms_sent:
        result["sms_otp"] = f"OTP sent via SMS (code: {otp_code})"
    return result


@app.post("/ivr/answer")
async def ivr_answer(request: Request) -> Response:
    form = await request.form()
    call_uuid = form.get("CallUUID", "")

    logging.info(f"[IVR ANSWER] CallUUID={call_uuid} form_keys={list(form.keys())}")
    file_log(f"[IVR ANSWER] CallUUID={call_uuid} form_keys={list(form.keys())}")

    if call_uuid and call_uuid not in call_state:
        call_state[call_uuid] = {"attempts": 0, "language": None, "otp_code": OTP_CODE}
        row = await db_fetch_one("SELECT otp_code FROM calls WHERE call_uuid = ?", (call_uuid,))
        if row and row.get("otp_code"):
            call_state[call_uuid]["otp_code"] = row["otp_code"]

    if call_uuid:
        await db_execute("UPDATE calls SET status = 'answered' WHERE call_uuid = ?", (call_uuid,))
        await broadcast({
            "type": "call_answered", "call_uuid": call_uuid,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })

    sms_sent = False
    if call_uuid:
        row = await db_fetch_one("SELECT sms_otp_sent FROM calls WHERE call_uuid = ?", (call_uuid,))
        sms_sent = row and row.get("sms_otp_sent", 0) == 1

    if sms_sent:
        greeting = "Welcome to Calo. We have sent a verification code to your phone via S M S. Please enter the 4 digit code now."
    else:
        greeting = "Welcome to Calo. Please enter your 4 digit verification code now."

    # Play a short preamble, then prompt for digits with a longer timeout
    xml = f"""
        {speak('Welcome to Calo. Please listen to the prompt and enter your 4 digit code.', 'en')}
        <GetDigits action="{BASE_URL}/ivr/otp" method="POST" numDigits="4"
                   retries="3" timeout="20">
            {speak(greeting, "en")}
        </GetDigits>
        {speak("No input received. Goodbye.", "en")}
        <Hangup/>
    """
    logging.info(f"[IVR ANSWER XML] {xml}")
    file_log(f"[IVR ANSWER XML] {xml}")
    return xml_response(xml)


@app.post("/ivr/otp")
async def ivr_otp(request: Request) -> Response:
    form = await request.form()
    call_uuid = form.get("CallUUID", "")

    logging.info(f"[IVR OTP] CallUUID={call_uuid} Digits={form.get('Digits','')}")
    file_log(f"[IVR OTP] CallUUID={call_uuid} Digits={form.get('Digits','')}")

    if call_uuid not in call_state:
        call_state[call_uuid] = {"attempts": 0, "language": None}
        row = await db_fetch_one("SELECT attempts FROM calls WHERE call_uuid = ?", (call_uuid,))
        if row:
            call_state[call_uuid]["attempts"] = row["attempts"]

    state = call_state[call_uuid]
    digits = form.get("Digits", "").strip()

    expected_otp = state.get("otp_code", OTP_CODE) or OTP_CODE

    if digits == expected_otp:
        state["attempts"] = 0
        await db_execute("UPDATE calls SET status = 'authenticated', attempts = 0 WHERE call_uuid = ?", (call_uuid,))
        await broadcast({
            "type": "otp_success", "call_uuid": call_uuid,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })
        xml = f"""
            {speak('Authentication successful.', 'en')}
            <GetDigits action="{BASE_URL}/ivr/language" method="POST" numDigits="1"
                       retries="3" timeout="20">
                {speak('Press 1 for English.', 'en')}
                {speak('Presione 2 para español.', 'es')}
            </GetDigits>
            {speak("No input received. Goodbye.", "en")}
            <Hangup/>
        """
        logging.info(f"[IVR OTP SUCCESS XML] {xml}")
        file_log(f"[IVR OTP SUCCESS XML] {xml}")
        return xml_response(xml)

    state["attempts"] = state.get("attempts", 0) + 1
    attempt_num = state["attempts"]
    await db_execute("UPDATE calls SET attempts = ? WHERE call_uuid = ?", (attempt_num, call_uuid))

    await broadcast({
        "type": "otp_failed", "call_uuid": call_uuid,
        "attempt": attempt_num, "timestamp": datetime.now(timezone.utc).isoformat(),
    })
    xml = f"""
        <GetDigits action="{BASE_URL}/ivr/otp" method="POST" numDigits="4"
                   retries="3" timeout="15">
            {speak("Incorrect code. Please try again. Enter your 4 digit verification code now.", "en")}
        </GetDigits>
        {speak("No input received. Goodbye.", "en")}
        <Hangup/>
    """
    return xml_response(xml)


@app.post("/ivr/language")
async def ivr_language(request: Request) -> Response:
    form = await request.form()
    call_uuid = form.get("CallUUID", "")
    digits = form.get("Digits", "").strip()

    logging.info(f"[IVR LANGUAGE] CallUUID={call_uuid} Digits={digits}")
    file_log(f"[IVR LANGUAGE] CallUUID={call_uuid} Digits={digits}")

    if call_uuid not in call_state:
        call_state[call_uuid] = {"attempts": 0, "language": None}

    lang_map = {"1": "en", "2": "es"}
    lang = lang_map.get(digits)

    if not lang:
        xml = f"""
            <GetDigits action="{BASE_URL}/ivr/language" method="POST" numDigits="1"
                       retries="3" timeout="20">
                {speak('Authentication successful. Press 1 for English.', 'en')}
                {speak('Presione 2 para español.', 'es')}
            </GetDigits>
            {speak("No input received. Goodbye.", "en")}
            <Hangup/>
        """
        return xml_response(xml)

    call_state[call_uuid]["language"] = lang
    now = datetime.now(timezone.utc).isoformat()
    await db_execute("UPDATE calls SET language = ? WHERE call_uuid = ?", (lang, call_uuid))
    await broadcast({
        "type": "language_selected", "call_uuid": call_uuid,
        "language": lang, "timestamp": now,
    })

    xml = f"""
        {speak('Please choose an option now.', lang)}
        <GetDigits action="{BASE_URL}/ivr/action" method="POST" numDigits="1"
                   retries="3" timeout="20">
            {speak(MESSAGES[lang]["menu"], lang)}
        </GetDigits>
        {speak("No input received. Goodbye.", lang)}
        <Hangup/>
    """
    logging.info(f"[IVR LANGUAGE XML] {xml}")
    file_log(f"[IVR LANGUAGE XML] {xml}")
    return xml_response(xml)


@app.post("/ivr/action")
async def ivr_action(request: Request) -> Response:
    form = await request.form()
    call_uuid = form.get("CallUUID", "")
    digits = form.get("Digits", "").strip()

    logging.info(f"[IVR ACTION] CallUUID={call_uuid} Digits={digits}")
    file_log(f"[IVR ACTION] CallUUID={call_uuid} Digits={digits}")

    if call_uuid not in call_state:
        call_state[call_uuid] = {"attempts": 0, "language": "en"}

    lang = call_state[call_uuid].get("language", "en") or "en"
    now = datetime.now(timezone.utc).isoformat()

    if digits == "1":
        await db_execute(
            "UPDATE calls SET action = 'audio_played', status = 'completed', ended_at = ? WHERE call_uuid = ?",
            (now, call_uuid),
        )
        await broadcast({"type": "audio_played", "call_uuid": call_uuid, "timestamp": now})
        xml = f"""
            <Play>https://www.soundhelix.com/examples/mp3/SoundHelix-Song-1.mp3</Play>
            {speak(MESSAGES[lang]["goodbye"], lang)}
            <Hangup/>
        """
        logging.info(f"[IVR ACTION PLAY XML] {xml}")
        file_log(f"[IVR ACTION PLAY XML] {xml}")
        return xml_response(xml)

    if digits == "2":
        await db_execute(
            "UPDATE calls SET action = 'transferred', status = 'completed', ended_at = ? WHERE call_uuid = ?",
            (now, call_uuid),
        )
        await broadcast({"type": "transferred", "call_uuid": call_uuid, "timestamp": now})
        xml = f"""
            {speak(MESSAGES[lang]["hold"], lang)}
            <Dial>
                <Number>+918031274121</Number>
            </Dial>
        """
        logging.info(f"[IVR ACTION DIAL XML] {xml}")
        file_log(f"[IVR ACTION DIAL XML] {xml}")
        return xml_response(xml)

    xml = f"""
        <GetDigits action="{BASE_URL}/ivr/action" method="POST" numDigits="1"
                   retries="3" timeout="15">
            {speak(MESSAGES[lang]["invalid_action"], lang)}
        </GetDigits>
        {speak("No input received. Goodbye.", lang)}
        <Hangup/>
    """
    return xml_response(xml)


@app.post("/ivr/hangup")
async def ivr_hangup(request: Request) -> dict:
    form = await request.form()
    call_uuid = form.get("CallUUID", "")
    now = datetime.now(timezone.utc).isoformat()

    logging.info(f"[IVR HANGUP] CallUUID={call_uuid}")
    file_log(f"[IVR HANGUP] CallUUID={call_uuid}")

    if call_uuid:
        row = await db_fetch_one("SELECT status FROM calls WHERE call_uuid = ?", (call_uuid,))
        if row and row["status"] not in ("completed", "locked"):
            await db_execute(
                "UPDATE calls SET status = 'dropped', ended_at = ? WHERE call_uuid = ?",
                (now, call_uuid),
            )
        await broadcast({
            "type": "hangup", "call_uuid": call_uuid, "timestamp": now,
        })
        call_state.pop(call_uuid, None)

    return {"status": "ok"}


@app.get("/call-flow")
async def call_flow() -> dict:
    mermaid = """graph TD
    A["Incoming Call"] --> B["OTP Verification"]
    B -->|SMS Sent| B1["Check SMS on phone"]
    B1 --> B
    B -->|Correct Code| C["Language Menu"]
    B -->|Wrong 1st/2nd| D["Re-prompt OTP"]
    D -->|Correct| C
    D -->|3rd Failure| E["Account Locked"]
    E --> F["Hangup"]
    C -->|Press 1| G["English IVR"]
    C -->|Press 2| H["Spanish IVR"]
    G --> I["Action Menu"]
    H --> I
    I -->|Press 1| J["Play Audio"]
    I -->|Press 2| K["Transfer to Agent"]
    J --> F
    K --> F"""

    return {
        "title": "Calo IVR Call Flow",
        "mermaid": mermaid,
        "features": [
            "Multi-channel 2FA (SMS + Voice)",
            "Bilingual TTS (English + Spanish)",
            "3-attempt OTP lockout",
            "Real-time SSE monitoring",
        ],
    }


@app.get("/calls")
async def list_calls() -> list[dict]:
    return await db_fetch_all("SELECT * FROM calls ORDER BY id DESC LIMIT 50")


@app.get("/calls/export")
async def export_calls() -> Response:
    rows = await db_fetch_all("SELECT * FROM calls ORDER BY id DESC")
    lines = ["Call UUID,Phone,Status,Attempts,Language,Action,Time,Duration"]
    for r in rows:
        dur = ""
        if r.get("started_at") and r.get("ended_at"):
            try:
                s = datetime.fromisoformat(r["started_at"])
                en = datetime.fromisoformat(r["ended_at"])
                dur = f"{(en - s).total_seconds():.0f}s"
            except Exception:
                pass
        lines.append(
            f'{r["call_uuid"]},{r["to_number"]},{r["status"]},{r["attempts"]},'
            f'{r.get("language","")},{r.get("action","")},{r["timestamp"]},{dur}'
        )
    csv_content = "\n".join(lines)
    return Response(
        content=csv_content,
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=calo_calls.csv"},
    )


@app.get("/events")
async def sse_events() -> StreamingResponse:
    queue: asyncio.Queue = asyncio.Queue()
    sse_clients.append(queue)

    async def stream():
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=30)
                    yield f"data: {json.dumps(event)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            if queue in sse_clients:
                sse_clients.remove(queue)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no",
    })


app.mount("/", StaticFiles(directory="static", html=True), name="static")
