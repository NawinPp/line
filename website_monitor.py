"""
Website / API Error Monitor -> แจ้งเตือนผ่าน LINE Messaging API
=================================================================

วิธีตั้งค่าก่อนใช้งาน (ทำครั้งเดียว):
1. สร้าง LINE Official Account (ฟรี) ที่ https://manager.line.biz/
2. เปิดใช้งาน Messaging API ในหน้า Settings ของ OA นั้น
   -> จะได้ "Channel access token" (กดสร้างในหน้า Messaging API settings)
3. แอดเพื่อน LINE OA ของตัวเอง (สแกน QR code ในหน้า Messaging API settings) ครั้งเดียว
4. ตั้ง environment variable:
       export LINE_CHANNEL_ACCESS_TOKEN="xxxx"

ติดตั้ง library:
    pip install requests

รันโปรแกรม:
    python website_monitor.py
"""

import os
import re
import time
import logging
from datetime import datetime
from urllib.parse import urljoin, urlparse
import xml.etree.ElementTree as ET

import requests

# ============================================================
# ⚙️  ค่าตั้งค่า
# ============================================================

# อ่านจาก environment variable เท่านั้น (ห้าม hardcode token ในไฟล์)
LINE_CHANNEL_ACCESS_TOKEN = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")

# รายการเว็บไซต์/API ที่ต้องการเช็ค
TARGETS = [
    {
        "name": "StormWatch เว็บหน้าบ้าน",
        "url": "https://nkp-stormwatch.com/home",
        "timeout": 10,
    },
    {
        "name": "StormWatch API (TMD)",
        "url": "https://api.nkp-stormwatch.com/api/v1/extreme/public/weather-dashboard?source=tmd",
        "timeout": 10,
    },
    {
        "name": "StormWatch API (Open-Meteo)",
        "url": "https://api.nkp-stormwatch.com/api/v1/extreme/public/weather-dashboard?source=open_meteo",
        "timeout": 10,
    },
    {
        "name": "StormWatch API (MET Norway)",
        "url": "https://api.nkp-stormwatch.com/api/v1/extreme/public/weather-dashboard?source=met_no",
        "timeout": 10,
    },
]

# เช็คทุกๆ กี่นาที
CHECK_INTERVAL_MINUTES = 5

# ============================================================
# 🕸️  เช็คทั้งเว็บอัตโนมัติ (ใช้เฉพาะตอนรัน main() เท่านั้น)
# ============================================================
ENABLE_FULL_SITE_CRAWL = True
SITE_BASE_URL = "https://nkp-stormwatch.com"
MAX_PAGES_TO_CRAWL = 50
CRAWL_TIMEOUT = 10

# คำที่ถ้าเจอใน response body แล้วถือว่าเป็น error
ERROR_KEYWORDS = [
    "error",
    "exception",
    "traceback",
    "internal server error",
    "service unavailable",
    "fatal error",
    "\"success\": false",
    "\"status\": \"error\"",
]

# ============================================================
# 🔧 ส่วนโปรแกรม
# ============================================================

# บน Render / cloud filesystem เป็น ephemeral -> log ออก stdout อย่างเดียว
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()],
)

# เก็บสถานะล่าสุดของแต่ละ target ไว้ เพื่อแจ้งเตือนเฉพาะตอนสถานะเปลี่ยน
last_status = {}


def send_line_message(text: str) -> None:
    """ส่งข้อความแจ้งเตือนผ่าน LINE Messaging API (broadcast ถึงทุกคนที่แอด OA นี้ไว้)"""
    if not LINE_CHANNEL_ACCESS_TOKEN.strip():
        logging.warning("ข้ามการส่ง LINE เพราะยังไม่ได้ตั้งค่า LINE_CHANNEL_ACCESS_TOKEN")
        return

    url = "https://api.line.me/v2/bot/message/broadcast"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}",
    }
    payload = {
        "messages": [{"type": "text", "text": text[:5000]}],
    }
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=10)
        if resp.status_code != 200:
            logging.error(f"ส่ง LINE ไม่สำเร็จ ({resp.status_code}): {resp.text}")
        else:
            logging.info("ส่งข้อความแจ้งเตือน LINE สำเร็จ")
    except requests.RequestException as e:
        logging.error(f"เชื่อมต่อ LINE API ไม่ได้: {e}")


def get_urls_from_sitemap(base_url: str) -> list:
    """ลองอ่าน sitemap.xml ของเว็บ คืนรายการ URL ทั้งหมด (ว่างถ้าไม่มี sitemap)"""
    sitemap_url = base_url.rstrip("/") + "/sitemap.xml"
    try:
        resp = requests.get(sitemap_url, timeout=CRAWL_TIMEOUT)
        if resp.status_code != 200:
            return []
        root = ET.fromstring(resp.content)
        urls = [elem.text.strip() for elem in root.iter() if elem.tag.endswith("loc") and elem.text]
        if urls:
            logging.info(f"เจอ sitemap.xml -> พบ {len(urls)} หน้า")
        return urls
    except (requests.RequestException, ET.ParseError):
        return []


def crawl_site(base_url: str, max_pages: int) -> list:
    """ไล่ตามลิงก์ภายในโดเมนเดียวกัน เริ่มจากหน้าแรก (ใช้ตอนไม่มี sitemap.xml)"""
    domain = urlparse(base_url).netloc
    visited = set()
    to_visit = [base_url]
    found = []

    while to_visit and len(visited) < max_pages:
        url = to_visit.pop(0)
        if url in visited:
            continue
        visited.add(url)

        try:
            resp = requests.get(url, timeout=CRAWL_TIMEOUT)
        except requests.RequestException:
            continue

        found.append(url)

        content_type = resp.headers.get("Content-Type", "")
        if "text/html" not in content_type:
            continue

        for link in re.findall(r'href=["\']([^"\']+)["\']', resp.text):
            abs_url = urljoin(url, link).split("#")[0]
            parsed = urlparse(abs_url)
            if parsed.netloc == domain and parsed.scheme in ("http", "https"):
                if abs_url not in visited and abs_url not in to_visit:
                    to_visit.append(abs_url)

    logging.info(f"Crawl เว็บ {base_url} -> เจอ {len(found)} หน้า")
    return found


def build_targets() -> list:
    """รวม TARGETS ที่กำหนดเอง + หน้าเว็บทั้งหมดที่หาเจอ (ถ้าเปิด ENABLE_FULL_SITE_CRAWL)"""
    all_targets = list(TARGETS)

    if ENABLE_FULL_SITE_CRAWL:
        urls = get_urls_from_sitemap(SITE_BASE_URL)
        if not urls:
            logging.info("ไม่มี sitemap.xml -> เริ่ม crawl เว็บแทน")
            urls = crawl_site(SITE_BASE_URL, MAX_PAGES_TO_CRAWL)

        existing_urls = {t["url"] for t in all_targets}
        for u in urls:
            if u not in existing_urls:
                all_targets.append({"name": f"หน้าเว็บ: {u}", "url": u, "timeout": 10})
                existing_urls.add(u)

    return all_targets


def check_target(target: dict) -> tuple:
    """
    เช็ค target หนึ่งรายการ
    คืนค่า (is_error: bool, detail: str)
    """
    url = target["url"]
    timeout = target.get("timeout", 10)

    try:
        resp = requests.get(url, timeout=timeout)
    except requests.exceptions.Timeout:
        return True, f"⏱ Timeout: เรียก {url} เกิน {timeout} วินาที"
    except requests.exceptions.ConnectionError:
        return True, f"🔌 เชื่อมต่อไม่ได้: {url}"
    except requests.RequestException as e:
        return True, f"❌ เกิดข้อผิดพลาดขณะเรียก {url}: {e}"

    # 1) เช็ค HTTP status code
    if not (200 <= resp.status_code < 300):
        return True, f"HTTP {resp.status_code} จาก {url}"

    # 2) เช็คคำที่บ่งชี้ error ใน response body
    body_lower = resp.text.lower()
    for keyword in ERROR_KEYWORDS:
        keyword_lower = keyword.lower()
        idx = body_lower.find(keyword_lower)
        if idx == -1:
            continue

        # กัน false positive แบบ "error":null หรือ "error": false
        tail = body_lower[idx + len(keyword_lower): idx + len(keyword_lower) + 15]
        if re.match(r'^"?\s*:\s*(null|false)', tail):
            continue

        snippet = resp.text[max(0, idx - 40): idx + 60].strip()
        return True, f"พบคำว่า '{keyword}' ใน response ของ {url}\nบริเวณ: ...{snippet}..."

    return False, "OK"


def run_check_cycle(targets: list) -> None:
    """เช็คทุก target หนึ่งรอบ แล้วแจ้งเตือนเฉพาะตอนสถานะเปลี่ยน"""
    for target in targets:
        name = target["name"]
        is_error, detail = check_target(target)
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        previous_state = last_status.get(name)

        if is_error:
            logging.warning(f"[{name}] พบปัญหา: {detail}")
            if previous_state is not True:
                send_line_message(
                    f"🚨 แจ้งเตือน: {name} มีปัญหา!\n"
                    f"เวลา: {now_str}\n"
                    f"รายละเอียด: {detail}"
                )
        else:
            logging.info(f"[{name}] สถานะปกติ")
            if previous_state is True:
                send_line_message(
                    f"✅ {name} กลับมาใช้งานได้ปกติแล้ว\n"
                    f"เวลา: {now_str}"
                )

        last_status[name] = is_error


def main() -> None:
    logging.info("เริ่มการทำงาน Website Monitor")

    targets = build_targets()
    logging.info(f"เช็คทุก {CHECK_INTERVAL_MINUTES} นาที | จำนวนเป้าหมายทั้งหมด: {len(targets)}")

    if not LINE_CHANNEL_ACCESS_TOKEN:
        logging.warning(
            "⚠️  ยังไม่ได้ตั้งค่า LINE_CHANNEL_ACCESS_TOKEN "
            "โปรแกรมจะยังเช็คเว็บได้ปกติ แต่จะแจ้งเตือนผ่าน LINE ไม่ได้"
        )

    try:
        while True:
            run_check_cycle(targets)
            time.sleep(CHECK_INTERVAL_MINUTES * 60)
    except KeyboardInterrupt:
        logging.info("หยุดการทำงานโดยผู้ใช้ (Ctrl+C)")


if __name__ == "__main__":
    main()