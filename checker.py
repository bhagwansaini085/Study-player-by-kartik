import os
import json
import random
from datetime import datetime, timedelta, time
from zoneinfo import ZoneInfo

from telethon.sync import TelegramClient
from telethon.sessions import StringSession

import firebase_admin
from firebase_admin import credentials, firestore

# ---------- CONFIG ----------
PROFILE_ID = "G0GRAy5GsOUSfWZnmMM8"   # Kartik ki profile ID (Firestore)
CHANNEL = "abhayclass102027"           # t.me/abhayclass102027
TZ = ZoneInfo("Asia/Kolkata")
MIN_GAP_MIN = 6
MAX_GAP_MIN = 12
# ----------------------------

API_ID = int(os.environ["TELEGRAM_API_ID"])
API_HASH = os.environ["TELEGRAM_API_HASH"]
SESSION = os.environ["TELEGRAM_SESSION"]
FIREBASE_JSON = os.environ["FIREBASE_SERVICE_ACCOUNT"]

# ---------- Firebase init ----------
cred = credentials.Certificate(json.loads(FIREBASE_JSON))
firebase_admin.initialize_app(cred)
db = firestore.client()

state_ref = (
    db.collection("profiles")
    .document(PROFILE_ID)
    .collection("state")
    .document("checker")
)


def get_state():
    doc = state_ref.get()
    return doc.to_dict() if doc.exists else {}


def set_state(data):
    state_ref.set(data, merge=True)


# ---------- Subject guessing (fixed weekly schedule) ----------
# Mon-Thu: 7:30-7:45pm slot1, 10:45-11:00pm slot2
# Fri-Sat: 7:30-7:45pm slot1, 10:45-11:00pm slot2 (different subjects)
SCHEDULE = {
    "Monday":    {"slot1": "SST", "slot2": "Maths"},
    "Tuesday":   {"slot1": "SST", "slot2": "Maths"},
    "Wednesday": {"slot1": "SST", "slot2": "Science"},
    "Thursday":  {"slot1": "SST", "slot2": "Science"},
    "Friday":    {"slot1": "Maths", "slot2": "Science"},
    "Saturday":  {"slot1": "Maths", "slot2": "Science"},
}

# thoda buffer (+/- 15 min) rakha hai taaki video thodi der se aaye to bhi pakdi jaye
SLOT1 = (time(19, 15), time(20, 0))   # ~7:15 - 8:00 PM
SLOT2 = (time(22, 30), time(23, 15))  # ~10:30 - 11:15 PM


def guess_subject(dt_local):
    day = dt_local.strftime("%A")
    t = dt_local.time()
    if day not in SCHEDULE:
        return "Unsorted"
    if SLOT1[0] <= t <= SLOT1[1]:
        return SCHEDULE[day]["slot1"]
    if SLOT2[0] <= t <= SLOT2[1]:
        return SCHEDULE[day]["slot2"]
    return "Unsorted"


def is_video_message(msg):
    if msg.video:
        return True
    if msg.document and msg.file and msg.file.mime_type:
        return "video" in msg.file.mime_type
    return False


def schedule_next_check(state):
    gap_minutes = random.uniform(MIN_GAP_MIN, MAX_GAP_MIN)
    next_check = datetime.now(TZ) + timedelta(minutes=gap_minutes)
    state["nextCheckAt"] = next_check.isoformat()
    set_state(state)
    print(f"Next real check scheduled around {next_check.isoformat()}")


def main():
    state = get_state()
    now = datetime.now(TZ)

    next_check_at_str = state.get("nextCheckAt")
    if next_check_at_str:
        next_check_at = datetime.fromisoformat(next_check_at_str)
        if now < next_check_at:
            print("Not time yet, skipping this run (no Telegram call made).")
            return

    last_id = state.get("lastMessageId", 0)

    with TelegramClient(StringSession(SESSION), API_ID, API_HASH) as client:
        messages = list(client.get_messages(CHANNEL, min_id=last_id, limit=50))
        messages.sort(key=lambda m: m.id)

        new_last_id = last_id
        added = 0

        for msg in messages:
            if msg.id > new_last_id:
                new_last_id = msg.id

            if not is_video_message(msg):
                continue

            dt_local = msg.date.astimezone(TZ)
            subject = guess_subject(dt_local)
            title = (msg.message or "").strip()
            if not title:
                title = dt_local.strftime("%d %b, %I:%M %p")

            video_doc = {
                "title": title,
                "folder": subject,
                "telegramMsgId": msg.id,
                "createdAt": firestore.SERVER_TIMESTAMP,
                "watched": False,
            }

            db.collection("profiles").document(PROFILE_ID).collection(
                "videos"
            ).document(str(msg.id)).set(video_doc)
            added += 1

        state["lastMessageId"] = new_last_id
        state["lastCheckedAt"] = now.isoformat()
        schedule_next_check(state)

        print(f"Checked Telegram. Added {added} new video(s). last_id={new_last_id}")


if __name__ == "__main__":
    main()
