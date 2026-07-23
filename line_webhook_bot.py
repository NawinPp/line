"""
LINE Webhook Bot -> พิมพ์คำสั่งใน LINE OA เพื่อสั่งเช็คเว็บ/API เฉพาะกลุ่มได้ทันที
=================================================================

หลักการ: ต่างจาก website_monitor.py (ที่ "ส่ง" แจ้งเตือนออกไปทางเดียวเป็นรอบๆ)
ไฟล์นี้เปิดเป็น web server รอ "รับ" ข้อความจาก LINE (เรียกว่า webhook)
เวลาคุณพิมพ์คำสั่งในแชท LINE OA -> LINE จะยิง request มาที่ server นี้
-> โปรแกรมเช็คเว็บ/API เฉพาะกลุ่มที่ตรงกับคำที่พิมพ์ -> ตอบผลกลับไปในแชท

ตัวอย่างการใช้: พิมพ์ "stormwatch" ในแชท -> เช็คเฉพาะกลุ่มเว็บ StormWatch
พิมพ์ "research" -> เช็คเฉพาะกลุ่ม research (ต้องตั้ง URL เองก่อนในตัวแปร
KEYWORD_TARGETS ด้านล่าง) พิมพ์ "เช็คทั้งหมด" -> เช็คทุกกลุ่มพร้อมกัน

============================================================
วิธีตั้งค่า (ทำครั้งเดียว)
============================================================
1. ติดตั้ง library ที่ต้องใช้เพิ่ม:
       pip install flask requests

2. หา Channel Secret (คนละอันกับ Channel access token):
   LINE Developers Console -> Channel ของคุณ -> แท็บ Basic settings
   -> "Channel secret" (อันเดียวกับที่เคยเห็นตอนสร้าง OA ครั้งแรก)
   ใช้อันนี้ตรวจสอบว่า request ที่เข้ามาเป็นของ LINE จริง ไม่ใช่คนปลอม

3. ตั้ง environment variable ทั้ง 2 ตัว (ใน Terminal เดียวกับที่จะรันไฟล์นี้):
       export LINE_CHANNEL_ACCESS_TOKEN="xxxx"
       export LINE_CHANNEL_SECRET="xxxx"

4. เติม URL เว็บ/API ที่ต้องการให้ครบในตัวแปร KEYWORD_TARGETS ด้านล่าง
   (ตอนนี้มีแค่กลุ่ม "stormwatch" ที่ใส่ URL ไว้แล้ว กลุ่ม "research"/"mooc"
   ยังว่าง ต้องเติมเองก่อนใช้งานได้จริง)

5. รันโปรแกรมนี้:
       python3 line_webhook_bot.py
   จะเปิด server ไว้ที่ http://localhost:5000

6. เปิด Terminal อีกหน้าต่าง ติดตั้ง+รัน ngrok เพื่อเปิด URL สาธารณะชี้มาที่เครื่องเรา:
       (ติดตั้งครั้งแรก: https://ngrok.com/download)
       ngrok http 5000
   จะได้ URL แบบ https://xxxx-xx-xx.ngrok-free.app มา (จำไว้)

7. เอา URL จากข้อ 6 + "/callback" ต่อท้าย ไปใส่ในหน้า
   LINE Developers -> Messaging API settings -> "Webhook URL"
   เช่น https://xxxx-xx-xx.ngrok-free.app/callback
   แล้วกด "Verify" (ต้องขึ้นสำเร็จ ถ้า error ให้เช็คว่าทั้ง 2 โปรแกรม (ไฟล์นี้ + ngrok) รันอยู่จริง)

8. เปิดสวิตช์ "Use webhook" ให้เป็น ON

9. สำคัญมาก: ไปที่ LINE Official Account Manager (manager.line.biz) -> Settings ->
   Response settings -> เปลี่ยน "Response mode" จาก "Chat" เป็น "Bot" และปิด
   "Auto-response messages" กับ "Greeting messages" ให้เป็น OFF ทั้งคู่
   (ถ้าไม่ทำขั้นนี้ ข้อความจะโดนข้อความอัตโนมัติเดิมสกัดไว้ก่อนถึง webhook)

10. ทดสอบ: เปิดแชท LINE OA แล้วพิมพ์ "stormwatch" ส่งไป รอสักครู่จะได้ผลตอบกลับ
"""

import os
import hmac
import hashlib
import base64
import logging

from flask import Flask, request, abort
import requests

from website_monitor import check_target

# ============================================================
# ⚙️ ค่าตั้งค่า
# ============================================================

LINE_CHANNEL_ACCESS_TOKEN = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")
LINE_CHANNEL_SECRET = os.environ.get("LINE_CHANNEL_SECRET", "")

# แต่ละ "คำสั่ง" (key) ผูกกับกลุ่มเว็บ/API ที่จะเช็ค (value เป็น list)
# พิมพ์คำสั่งนี้ในแชท LINE OA -> จะเช็คเฉพาะเว็บในกลุ่มนั้น
# เพิ่ม/แก้กลุ่มใหม่ได้ตามต้องการ
KEYWORD_TARGETS = {
    "stormwatch": [
        {"name": "StormWatch เว็บหน้าบ้าน", "url": "https://nkp-stormwatch.com/home", "timeout": 10},
        {"name": "StormWatch API (TMD)", "url": "https://api.nkp-stormwatch.com/api/v1/extreme/public/weather-dashboard?source=tmd", "timeout": 10},
        {"name": "StormWatch API (Open-Meteo)", "url": "https://api.nkp-stormwatch.com/api/v1/extreme/public/weather-dashboard?source=open_meteo", "timeout": 10},
        {"name": "StormWatch API (MET Norway)", "url": "https://api.nkp-stormwatch.com/api/v1/extreme/public/weather-dashboard?source=met_no", "timeout": 10},
    ],
    "research": [
        # ⚠️ ใส่ URL เว็บ/API ของกลุ่ม research ตรงนี้ เช่น:
        {"name": "Research Portal", "url": "https://myresearch-rdi.npu.ac.th/dashboard", "timeout": 10},
        {"name": "Research API", "url": "https://api-myresearch-rdi.npu.ac.th/api/v1/extreme/public/dashboard/get-data", "timeout": 10},
    ],
    "mooc": [
        # ⚠️ ใส่ URL เว็บ/API ของ Chula MOOC (หรือ MOOC ที่ต้องการ) ตรงนี้ เช่น:
        # {"name": "Energy MOOC", "url": "https://mooc.chula.ac.th", "timeout": 10},
       # {"name": "StormWatch API (MET Norway)", "url": "https://api.nkp-stormwatch.com/api/v1/extreme/public/weather-dashboard?source=met_no", "timeout": 10},
    ],
}

# พิมพ์คำนี้ในแชท -> เช็คทุกกลุ่มรวมกันทีเดียว
CHECK_ALL_KEYWORD = "เช็คทั้งหมด"

app = Flask(__name__)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)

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
    resp = requests.post(url, headers=headers, json=payload, timeout=10)
    if resp.status_code != 200:
        logging.error(f"reply LINE ไม่สำเร็จ ({resp.status_code}): {resp.text}")


def push_message(target_id: str, text: str) -> None:
    """ส่งข้อความไปหาคนเดิม (ใช้ตอนผลเช็คเสร็จช้ากว่า reply token ที่หมดอายุแล้ว)"""
    url = "https://api.line.me/v2/bot/message/push"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}",
    }
    payload = {"to": target_id, "messages": [{"type": "text", "text": text[:5000]}]}
    resp = requests.post(url, headers=headers, json=payload, timeout=10)
    if resp.status_code != 200:
        logging.error(f"push LINE ไม่สำเร็จ ({resp.status_code}): {resp.text}")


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
            result_text = run_manual_check(all_targets, "ทั้งหมด")
            if target_id:
                push_message(target_id, result_text)

        elif text_lower in KEYWORD_TARGETS:
            if reply_token:
                reply_message(reply_token, f"🔍 กำลังเช็คกลุ่ม '{text}' รอสักครู่นะ...")
            result_text = run_manual_check(KEYWORD_TARGETS[text_lower], text)
            if target_id:
                push_message(target_id, result_text)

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
    logging.info("เปิด webhook server ที่ http://localhost:5000/callback")
    app.run(host="0.0.0.0", port=5000)
