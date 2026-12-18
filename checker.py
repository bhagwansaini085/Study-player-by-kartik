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
PROFILE_ID = "72VR8kRSZHtrLk4vvryl"   # Kartik ki profile ID (Firestore)
CHANNEL = "AbhayBatchlive"               # t.me/AbhayBatchlive
TZ = ZoneInfo("Asia/Kolkata")
MIN_GAP_MIN = 6
MAX_GAP_MIN = 12
PDF_LOOKBACK = 3   # PDF se pehle ke itne messages tak video dhoondhna
BATCH_LIMIT = 300  # ek run mein itne messages padho (purani history dheere-dheere aayegi)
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

profile_ref = db.collection("profiles").document(PROFILE_ID)

videos_col = (
    db.collection("profiles")
    .document(PROFILE_ID)
    .collection("videos")
)


def migrate_to_new_channel(state):
    """Channel badla hai: purani videos hatao, counter 0 karo, profile mein naya channel likho."""
    print(f"Channel badla -> {CHANNEL}. Purani videos hata raha hoon.")
    deleted = 0
    for d in videos_col.stream():
        d.reference.delete()
        deleted += 1
    state["lastMessageId"] = 0
    state["channel"] = CHANNEL
    set_state(state)
    profile_ref.set({"channel": CHANNEL}, merge=True)
    print(f"{deleted} purani video(s) hata di gayi.")


def get_state():
    doc = state_ref.get()
    return doc.to_dict() if doc.exists else {}


def set_state(data):
    state_ref.set(data, merge=True)


# ---------- Subject guessing (fixed weekly schedule) ----------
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



# ---------- Title (caption) se subject pehchanna ----------
KEYWORDS = {
    "Maths": [
        "maths", "mathematics", "गणित", "real number", "polynomial", "linear equation",
        "pair of linear", "quadratic", "arithmetic progression", "triangle", "coordinate geometry",
        "trigo", "trigno", "circle", "surface area", "volume", "statistics", "probability",
        "mensuration", "euclid", "similar triangles",
    ],
    "Science": [
        "science", "विज्ञान", "chemical reaction", "acid", "bases", "metal", "carbon and its",
        "periodic classification", "life process", "control and coordination", "reproduce",
        "reproduction", "heredity", "evolution", "reflection", "refraction", "human eye",
        "colourful world", "electricity", "magnetic effect", "sources of energy",
        "our environment", "natural resources", "physics", "chemistry", "biology",
    ],
    "SST": [
        "sst", "सामाजिक", "history", "nationalism", "global world", "industrialisation",
        "print culture", "geography", "resources and development", "forest and wildlife",
        "water resources", "agriculture", "minerals and energy", "manufacturing industries",
        "lifelines", "civics", "political science", "power sharing", "federalism",
        "political parties", "democracy", "economics", "sectors of the indian economy",
        "money and credit", "globalisation", "consumer rights",
    ],
    "Hindi": [
        "hindi", "हिंदी", "हिन्दी", "vyakaran", "व्याकरण", "kshitij", "क्षितिज",
        "kritika", "कृतिका", "sparsh", "स्पर्श", "sanchayan", "संचयन", "पत्र लेखन",
    ],
    "English": [
        "english", "grammar", "first flight", "footprints without feet", "letter to god",
        "tenses", "writing skill", "letter writing", "reported speech", "modals", "determiners",
    ],
    "Sanskrit": [
        "sanskrit", "संस्कृत", "shemushi", "शेमुषी", "shabd roop", "dhatu roop", "श्लोक",
    ],
}


def subject_from_title(text):
    """Caption mein se subject dhundho. Pakka na mile to None (phir time wala guess chalega)."""
    t = (text or "").lower()
    if not t:
        return None
    t = t.replace("social science", "sst")
    scores = {}
    for subject, words in KEYWORDS.items():
        n = sum(1 for w in words if w in t)
        if n:
            scores[subject] = n
    if not scores:
        return None
    best = max(scores.values())
    winners = [k for k, v in scores.items() if v == best]
    return winners[0] if len(winners) == 1 else None


def is_video_message(msg):
    if msg.video:
        return True
    if msg.document and msg.file and msg.file.mime_type:
        return "video" in msg.file.mime_type
    return False


def is_pdf_message(msg):
    if not msg.document or not msg.file:
        return False
    mime = (msg.file.mime_type or "").lower()
    name = (msg.file.name or "").lower()
    return mime == "application/pdf" or name.endswith(".pdf")


def attach_pdf_to_video(pdf_msg):
    """PDF ke just upar wali video dhoondh ke uske saath PDF ka msg id jodta hai."""
    for offset in range(1, PDF_LOOKBACK + 1):
        vid_id = pdf_msg.id - offset
        if vid_id <= 0:
            break
        ref = videos_col.document(str(vid_id))
        snap = ref.get()
        if snap.exists:
            data = snap.to_dict() or {}
            if data.get("pdfMsgId"):
                return False  # is video ko pehle se PDF mil chuki hai
            ref.set({"pdfMsgId": pdf_msg.id}, merge=True)
            return True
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

    # Ek baar: sab videos ko "nahi dekhi" (watched=False) kar do
    if not state.get("watchedResetDone"):
        n = 0
        for d in videos_col.stream():
            if (d.to_dict() or {}).get("watched"):
                d.reference.update({"watched": False})
                n += 1
        state["watchedResetDone"] = True
        set_state(state)
        print(f"{n} video(s) ko dobara 'nahi dekhi' kar diya.")

    next_check_at_str = state.get("nextCheckAt")
    if next_check_at_str:
        next_check_at = datetime.fromisoformat(next_check_at_str)
        if now < next_check_at:
            print("Not time yet, skipping this run (no Telegram call made).")
            return

    if state.get("channel") != CHANNEL:
        migrate_to_new_channel(state)

    last_id = state.get("lastMessageId", 0)

    # Safety: agar is profile mein koi video hi nahi hai, to history shuru se padho
    if last_id and not any(True for _ in videos_col.limit(1).stream()):
        print("Is profile mein koi video nahi hai, history shuru se padh raha hoon.")
        last_id = 0

    with TelegramClient(StringSession(SESSION), API_ID, API_HASH) as client:
        # Sabse purane message se shuru (starting se), aage badhte hue
        messages = list(
            client.iter_messages(CHANNEL, min_id=last_id, reverse=True, limit=BATCH_LIMIT)
        )
        messages.sort(key=lambda m: m.id)

        new_last_id = last_id
        added = 0
        pdfs_linked = 0

        for msg in messages:
            if msg.id > new_last_id:
                new_last_id = msg.id

            if is_pdf_message(msg):
                if attach_pdf_to_video(msg):
                    pdfs_linked += 1
                continue

            if not is_video_message(msg):
                continue

            dt_local = msg.date.astimezone(TZ)
            caption = (msg.message or "").strip()
            subject = subject_from_title(caption) or guess_subject(dt_local)
            title = caption or dt_local.strftime("%d %b, %I:%M %p")

            video_doc = {
                "title": title,
                "folder": subject,
                "telegramMsgId": msg.id,
                "createdAt": msg.date,
                "watched": False,
            }

            videos_col.document(str(msg.id)).set(video_doc)
            added += 1

        state["lastMessageId"] = new_last_id
        state["lastCheckedAt"] = now.isoformat()
        if len(messages) >= BATCH_LIMIT:
            # abhi aur purani history baaki hai: agla run turant chalega
            state["nextCheckAt"] = now.isoformat()
            set_state(state)
            print("History baaki hai, agla run turant aage padhega.")
        else:
            schedule_next_check(state)

        print(
            f"Checked Telegram. Added {added} new video(s), "
            f"linked {pdfs_linked} PDF(s). last_id={new_last_id}"
        )


if __name__ == "__main__":
    main()
