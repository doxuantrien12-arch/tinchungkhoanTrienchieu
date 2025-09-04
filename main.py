"""
Telegram bot thu thập tin tức chứng khoán
-------------------------------------------------
Bot này được viết bằng thư viện `python-telegram-bot` phiên bản 20.* và
thực hiện các nhiệm vụ chính:

1. Đọc các nguồn tin tức (RSS hoặc cào trang) từ các trang Vietstock,
   Fili, Người quan sát, CafeF và F247.
2. Lọc tin theo từ khoá liên quan tới đầu tư chứng khoán, cổ phiếu
   và các chỉ số quan trọng (VN‑Index, HNX‑Index…).
3. Khi người dùng gửi lệnh `/morning`, bot sẽ tổng hợp những tin
   quan trọng kể từ đầu ngày và gửi tóm tắt cùng đường dẫn gốc.
4. Khi người dùng gửi lệnh `/subscribe`, bot sẽ đăng ký nhận các tin
   mới tự động (realtime). Người dùng có thể hủy bằng `/unsubscribe`.
5. Sử dụng `JobQueue` để lên lịch gửi bản tin sáng (ví dụ 07:00)
   theo múi giờ Asia/Bangkok.

Chú ý: Mã này chỉ là bản tham khảo đơn giản. Bạn cần kiểm tra lại
định dạng HTML của từng trang, cập nhật bộ lọc từ khóa và xử lý lỗi
về mạng, tiếng Việt… trước khi triển khai thực tế.

Để sử dụng bot:
    1. Đặt token API của bot vào biến môi trường TELEGRAM_TOKEN.
    2. Cài đặt yêu cầu trong requirements.txt bằng pip.
    3. Chạy `python main.py`.

"""

import os
import logging
import asyncio
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import feedparser
import requests
from bs4 import BeautifulSoup

from telegram import Update
from telegram.ext import (ApplicationBuilder, CommandHandler,
                          ContextTypes, JobQueue, CallbackContext)


logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

TIMEZONE = ZoneInfo("Asia/Bangkok")

##############################
# CẤU HÌNH NGUỒN TIN
##############################

# Ví dụ một số feed Vietstock (cổ phiếu, chứng khoán phái sinh…)
VIETSTOCK_RSS = [
    # Thay thế bằng link RSS phù hợp từ trang Vietstock
    # Ví dụ: "https://vietstock.vn/rss/chung-khoan.rss"
]

# Từ khóa lọc tin
KEYWORDS = [
    "VN-Index", "HNX-Index", "cổ phiếu", "chứng khoán", "khối ngoại",
    "thị trường", "Fed", "lãi suất", "FTSE", "thanh khoản"
]

# Lưu trữ các đường dẫn đã gửi để tránh gửi trùng lặp
sent_links: set[str] = set()


async def fetch_rss() -> list[dict]:
    """Đọc các kênh RSS Vietstock và trả về danh sách bài viết"""
    articles: list[dict] = []
    for url in VIETSTOCK_RSS:
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries:
                title = entry.get("title", "")
                link = entry.get("link", "")
                summary = entry.get("summary", "")
                published = entry.get("published", "")
                articles.append({
                    "title": title,
                    "link": link,
                    "summary": summary,
                    "published": published,
                })
        except Exception as e:
            logger.error("Không đọc được RSS %s: %s", url, e)
    return articles


def fetch_fili() -> list[dict]:
    """Cào trang Fili mục Đầu tư chứng khoán và trả về danh sách bài"""
    articles: list[dict] = []
    base_url = "https://fili.vn/chung-khoan.htm"
    try:
        resp = requests.get(base_url, timeout=10)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.content, "html.parser")
        items = soup.select(".news-item, .box-main-left")
        for item in items:
            a_tag = item.find("a")
            if not a_tag:
                continue
            link = a_tag.get("href")
            if not link.startswith("http"):
                link = f"https://fili.vn{link}"  # bù đường dẫn tương đối
            title = a_tag.get_text(strip=True)
            # Một số bài có đoạn mô tả ngắn bên dưới
            desc_tag = item.find("p")
            desc = desc_tag.get_text(strip=True) if desc_tag else ""
            articles.append({"title": title, "link": link, "summary": desc})
    except Exception as e:
        logger.error("Lỗi khi cào Fili: %s", e)
    return articles


def fetch_nguoi_quan_sat() -> list[dict]:
    """Cào mục Chứng khoán của nguoiquansat.vn"""
    url = "https://nguoiquansat.vn/chung-khoan"
    articles: list[dict] = []
    try:
        resp = requests.get(url, timeout=10)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.content, "html.parser")
        for item in soup.select("article"):
            a_tag = item.find("a")
            if not a_tag:
                continue
            link = a_tag.get("href")
            if link and not link.startswith("http"):
                link = f"https://nguoiquansat.vn{link}"
            title = a_tag.get_text(strip=True)
            desc_tag = item.find("p")
            desc = desc_tag.get_text(strip=True) if desc_tag else ""
            articles.append({"title": title, "link": link, "summary": desc})
    except Exception as e:
        logger.error("Lỗi khi cào nguoiquansat.vn: %s", e)
    return articles


def fetch_cafef() -> list[dict]:
    """Cào mục Chứng khoán trên CafeF"""
    url = "https://cafef.vn/chung-khoan.chn"
    articles: list[dict] = []
    try:
        resp = requests.get(url, timeout=10)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.content, "html.parser")
        for item in soup.select(".tlitem"):
            a_tag = item.find("a")
            if not a_tag:
                continue
            link = a_tag.get("href")
            if link and not link.startswith("http"):
                link = f"https://cafef.vn{link}"
            title = a_tag.get_text(strip=True)
            desc_tag = item.find("p")
            desc = desc_tag.get_text(strip=True) if desc_tag else ""
            articles.append({"title": title, "link": link, "summary": desc})
    except Exception as e:
        logger.error("Lỗi khi cào CafeF: %s", e)
    return articles


def fetch_f247() -> list[dict]:
    """Cào một số chuyên mục trên F247 (diễn đàn)"""
    # F247 sử dụng diễn đàn discourse, có API JSON định dạng thân thiện
    url = "https://f247.com/latest.json"
    articles: list[dict] = []
    try:
        resp = requests.get(url, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        for topic in data.get("topic_list", {}).get("topics", [])[:20]:
            title = topic.get("title", "")
            topic_id = topic.get("id")
            link = f"https://f247.com/t/{topic_id}"
            articles.append({"title": title, "link": link, "summary": ""})
    except Exception as e:
        logger.error("Lỗi khi cào F247: %s", e)
    return articles


def filter_articles(articles: list[dict]) -> list[dict]:
    """Lọc các bài viết chứa từ khóa quan trọng và chưa gửi"""
    filtered = []
    for art in articles:
        title = art.get("title", "").lower()
        summary = art.get("summary", "").lower()
        if any(kw.lower() in title or kw.lower() in summary for kw in KEYWORDS):
            if art["link"] not in sent_links:
                filtered.append(art)
                sent_links.add(art["link"])
    return filtered


async def gather_news() -> list[dict]:
    """Thu thập tin tức từ tất cả nguồn và lọc"""
    rss_articles = await fetch_rss()
    fili_articles = fetch_fili()
    nguoi_articles = fetch_nguoi_quan_sat()
    cafef_articles = fetch_cafef()
    f247_articles = fetch_f247()
    all_articles = rss_articles + fili_articles + nguoi_articles + cafef_articles + f247_articles
    return filter_articles(all_articles)


async def send_news(update: Update, context: ContextTypes.DEFAULT_TYPE, articles: list[dict]) -> None:
    """Gửi danh sách bài viết tới người dùng"""
    if not articles:
        await update.message.reply_text("Không tìm thấy tin tức phù hợp thời điểm này.")
        return
    messages = []
    for art in articles:
        msg = f"🔹 <b>{art['title']}</b>\n{art['summary']}\n{art['link']}"
        messages.append(msg)
    # Gửi thành một tin nhắn, mỗi bài trên một dòng
    text = "\n\n".join(messages)
    await update.message.reply_html(text)


##############################
# HANDLER LỆNH
##############################

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "Chào mừng bạn đến với bot tin chứng khoán!\n"
        "Gõ /morning để nhận bản tin sáng, /subscribe để nhận tin tự động."
    )


async def morning(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    articles = await gather_news()
    await send_news(update, context, articles)


async def subscribe(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    # Lưu danh sách subscriber vào context.bot_data
    subs: set[int] = context.bot_data.setdefault("subscribers", set())
    subs.add(chat_id)
    await update.message.reply_text("Bạn đã đăng ký nhận tin tự động.")


async def unsubscribe(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    subs: set[int] = context.bot_data.get("subscribers", set())
    if chat_id in subs:
        subs.remove(chat_id)
        await update.message.reply_text("Bạn đã hủy đăng ký nhận tin tự động.")
    else:
        await update.message.reply_text("Bạn chưa đăng ký.")


##############################
# CÔNG VIỆC ĐỊNH KỲ
##############################

async def scheduled_morning(context: CallbackContext) -> None:
    """Tác vụ gửi bản tin sáng tới tất cả subscriber"""
    articles = await gather_news()
    subs: set[int] = context.bot_data.get("subscribers", set())
    for chat_id in subs:
        if articles:
            messages = []
            for art in articles:
                msg = f"🔹 <b>{art['title']}</b>\n{art['summary']}\n{art['link']}"
                messages.append(msg)
            text = "\n\n".join(messages)
            await context.bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")


async def scheduled_realtime(context: CallbackContext) -> None:
    """Tác vụ kiểm tra tin mới và gửi ngay nếu có"""
    articles = await gather_news()
    if not articles:
        return
    subs: set[int] = context.bot_data.get("subscribers", set())
    for chat_id in subs:
        for art in articles:
            # Gửi từng tin riêng lẻ cho realtime
            msg = f"🔹 <b>{art['title']}</b>\n{art['summary']}\n{art['link']}"
            await context.bot.send_message(chat_id=chat_id, text=msg, parse_mode="HTML")


async def main() -> None:
    token = os.getenv("TELEGRAM_TOKEN")
    if not token:
        raise RuntimeError("Vui lòng đặt TELEGRAM_TOKEN trong biến môi trường.")
    app = ApplicationBuilder().token(token).build()

    # Đăng ký các lệnh
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("morning", morning))
    app.add_handler(CommandHandler("subscribe", subscribe))
    app.add_handler(CommandHandler("unsubscribe", unsubscribe))

    # Đăng ký công việc định kỳ
    job_queue: JobQueue = app.job_queue
    # Bản tin sáng vào 07:00 hàng ngày (theo Asia/Bangkok)
    morning_time = time(7, 0, tzinfo=TIMEZONE)
    job_queue.run_daily(scheduled_morning, time=morning_time, name="morning-job")
    # Kiểm tra tin mới mỗi 10 phút
    job_queue.run_repeating(scheduled_realtime, interval=600, first=10, name="realtime-job")

    # Khởi động bot
    await app.initialize()
    await app.start()
    logger.info("Bot đã chạy...")
    await app.updater.start_polling()
    await app.updater.idle()


if __name__ == "__main__":
    asyncio.run(main())