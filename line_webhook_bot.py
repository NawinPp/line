"""
LINE Webhook Bot -> พิมพ์คำสั่งใน LINE OA เพื่อสั่งเช็คเว็บ/API เฉพาะกลุ่มได้ทันที
=================================================================

รันบน Render:
  Build Command : pip install -r requirements.txt
  Start Command : gunicorn line_webhook_bot:app --bind 0.0.0.0:$PORT --timeout 120
  Env Vars      : LINE_CHANNEL_ACCESS_TOKEN, LINE_CHANNEL_SECRET, PYTHON_VERSION=3.11.9

รันบนเครื่องตัวเอง:
  export LINE_CHANNEL_ACCESS_TOKEN="xxxx"
  export LINE_CHANNEL_SECRET="xxxx"
  python3 line_webhook_bot.py
  (แล้วใช้ ngrok http 5000 เปิด URL สาธารณะ)

LINE Developers -> Messaging API settings -> Webhook URL
  = https://xxx.onrender.com/callback  แล้วกด Verify + เปิด Use webhook

manager.line.biz -> Settings -> Response settings
  -> Response mode = "Bot", ปิด Auto-response + Greeting messages
"""

import os
import hmac
import hashlib
import base64
import logging
from concurrent.futures import ThreadPoolExecutor

from flask import Flask, request, abort
import requests

from website_monitor import check_target

# ============================================================
# ⚙️ ค่าตั้งค่า
# ============================================================

LINE_CHANNEL_ACCESS_TOKEN = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")
LINE_CHANNEL_SECRET = os.environ.get("LINE_CHANNEL_SECRET", "")

# แต่ละ "คำสั่ง" (key) ผูกกับกลุ่มเว็บ/API ที่จะเช็ค (value เป็น list)
KEYWORD_TARGETS = {
    "stormwatch": [
        {"name": "StormWatch เว็บหน้าบ้าน", "url": "https://nkp-stormwatch.com/home", "timeout": 10},
        {"name": "StormWatch API (TMD)", "url": "https://api.nkp-stormwatch.com/api/v1/extreme/public/weather-dashboard?source=tmd", "timeout": 10},
        {"name": "StormWatch API (Open-Meteo)", "url": "https://api.nkp-stormwatch.com/api/v1/extreme/public/weather-dashboard?source=open_meteo", "timeout": 10},
        {"name": "StormWatch API (MET Norway)", "url": "https://api.nkp-stormwatch.com/api/v1/extreme/public/weather-dashboard?source=met_no", "timeout": 10},
    ],
    "research": [
        {"name": "Research Portal", "url": "https://myresearch-rdi.npu.ac.th/dashboard", "timeout": 10},
        {"name": "Research API", "url": "https://api-myresearch-rdi.npu.ac.th/api/v1/extreme/public/dashboard/get-data", "timeout": 10},
    ],
    "mooc": [
        {"name": "Energy MOOC เว็บหน้าบ้าน", "url": "https://mooc.extremesofts.com", "timeout": 10},
        {"name": "Energy MOOC API", "url": "https://mooc-api.extremesofts.com", "timeout": 10},
    ],
}

# พิมพ์คำนี้ในแชท -> เช็คทุกกลุ่มรวมกันทีเดียว
CHECK_ALL_KEYWORD = "เช็คทั้งหมด"

app = Flask(__name__)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()],
)

# ใช้ส่งงานเช็คเว็บไปทำเบื้องหลัง เพื่อให้ /callback ตอบ LINE กลับได้ภายในไม่กี่วินาที
executor = ThreadPoolExecutor(max_workers=4)


# ============================================================
# 🔧 ฟังก์ชันหลัก
# ============================================================


def verify_signature(body: bytes, signature: str) -> bool:
    """ตรวจสอบว่า request นี้มาจาก LINE จริง โดยเทียบลายเซ็นที่เข้ารหัสด้วย Channel Secret"""
    if not LINE_CHANNEL_SECRET:
        return False
    digest = hmac.new(LINE_CHANNEL_SECRET.encode("utf-8"), body, hashlib.sha256).digest()
    expected_signature = base64.b64encode(digest).decode("utf-8")
    return hmac.compare_digest(expected_signature, signature)


def reply_message(reply_token: str, text: str) -> None:
    """ตอบกลับทันทีโดยใช้ reply token (ใช้ได้ครั้งเดียว ภายในเวลาสั้นๆ)"""
    url = "https://api.line.me/v2/bot/message/reply"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}",
    }
    payload = {"replyToken": reply_token, "messages": [{"type": "text", "text": text[:5000]}]}
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=10)
        if resp.status_code != 200:
            logging.error(f"reply LINE ไม่สำเร็จ ({resp.status_code}): {resp.text}")
    except requests.RequestException as e:
        logging.error(f"เชื่อมต่อ LINE API ไม่ได้ (reply): {e}")


def push_message(target_id: str, text: str) -> None:
    """ส่งข้อความไปหาคนเดิม (ใช้ตอนผลเช็คเสร็จช้ากว่า reply token ที่หมดอายุแล้ว)"""
    url = "https://api.line.me/v2/bot/message/push"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}",
    }
    payload = {"to": target_id, "messages": [{"type": "text", "text": text[:5000]}]}
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=10)
        if resp.status_code != 200:
            logging.error(f"push LINE ไม่สำเร็จ ({resp.status_code}): {resp.text}")
    except requests.RequestException as e:
        logging.error(f"เชื่อมต่อ LINE API ไม่ได้ (push): {e}")


def run_manual_check(targets: list, group_label: str) -> str:
    """เช็คทุก target ในกลุ่มที่ระบุ คืนข้อความสรุปผลพร้อมส่ง"""
    if not targets:
        return f"⚠️ กลุ่ม '{group_label}' ยังไม่ได้ตั้งค่า URL ที่จะเช็คเลย (แก้ไขใน KEYWORD_TARGETS ของโค้ด)"

    error_lines = []
    ok_count = 0

    for target in targets:
        is_error, detail = check_target(target)
        if is_error:
            error_lines.append(f"🚨 {target['name']}\n   {detail}")
        else:
            ok_count += 1

    total = len(targets)
    error_count = total - ok_count

    if error_count == 0:
        return f"✅ [{group_label}] เช็คแล้ว {total} รายการ ปกติทั้งหมด ไม่พบปัญหา"

    header = f"🔎 [{group_label}] พบปัญหา {error_count} จาก {total} รายการ:\n\n"
    return header + "\n\n".join(error_lines)


def check_and_push(targets: list, group_label: str, target_id: str) -> None:
    """เช็คเว็บเบื้องหลัง แล้ว push ผลกลับไปหาผู้ใช้"""
    try:
        result_text = run_manual_check(targets, group_label)
        if target_id:
            push_message(target_id, result_text)
    except Exception as e:
        logging.exception(f"เช็คกลุ่ม '{group_label}' ล้มเหลว: {e}")
        if target_id:
            push_message(target_id, f"❌ เช็คกลุ่ม '{group_label}' ไม่สำเร็จ: {e}")


# ============================================================
# 🌐 Routes
# ============================================================


@app.route("/", methods=["GET"])
def health():
    """หน้า health check (ใช้กด ping กัน Render free plan หลับ ได้ด้วย)"""
    return "LINE webhook bot is running", 200


@app.route("/callback", methods=["POST"])
def callback():
    signature = request.headers.get("X-Line-Signature", "")
    body = request.get_data()

    if not verify_signature(body, signature):
        logging.warning("Signature ไม่ถูกต้อง (ไม่ใช่ request จาก LINE) -> ปฏิเสธ")
        abort(400)

    events = request.get_json(silent=True) or {}
    for event in events.get("events", []):
        if event.get("type") != "message" or event.get("message", {}).get("type") != "text":
            continue

        text = event["message"]["text"].strip()
        text_lower = text.lower()
        reply_token = event.get("replyToken")
        source = event.get("source", {})
        target_id = source.get("userId") or source.get("groupId") or source.get("roomId")

        if text_lower == CHECK_ALL_KEYWORD.lower():
            if reply_token:
                reply_message(reply_token, "🔍 กำลังเช็คทุกกลุ่มเว็บ รอสักครู่นะ...")
            all_targets = [t for group in KEYWORD_TARGETS.values() for t in group]
            executor.submit(check_and_push, all_targets, "ทั้งหมด", target_id)

        elif text_lower in KEYWORD_TARGETS:
            if reply_token:
                reply_message(reply_token, f"🔍 กำลังเช็คกลุ่ม '{text}' รอสักครู่นะ...")
            executor.submit(check_and_push, KEYWORD_TARGETS[text_lower], text, target_id)

        elif reply_token:
            keyword_list = ", ".join(list(KEYWORD_TARGETS.keys()) + [CHECK_ALL_KEYWORD])
            reply_message(reply_token, f"พิมพ์คำสั่งนี้เพื่อเช็คเว็บ: {keyword_list}")

    return "OK"


if __name__ == "__main__":
    if not LINE_CHANNEL_ACCESS_TOKEN or not LINE_CHANNEL_SECRET:
        logging.warning(
            "⚠️  ยังไม่ได้ตั้งค่า LINE_CHANNEL_ACCESS_TOKEN หรือ LINE_CHANNEL_SECRET "
            "(export ทั้งสองตัวก่อนรัน ไม่งั้น callback จะปฏิเสธ request ทุกครั้ง)"
        )
    port = int(os.environ.get("PORT", 5000))
    logging.info(f"เปิด webhook server ที่ port {port} -> /callback")
    app.run(host="0.0.0.0", port=port)