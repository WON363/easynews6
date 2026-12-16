import os
import re
import json
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta, date
import google.generativeai as genai

# 1. Gemini API 설정
genai.configure(api_key=os.environ["GEMINI_API_KEY"])
model = genai.GenerativeModel("gemini-3.5-flash-lite")

KST = timezone(timedelta(hours=9))
BACKFILL_START = date(2026, 12, 1)
BACKFILL_END = date(2026, 12, 16)

# 2. 공신력 있는 주요 언론사 RSS 목록 (분야별)
RSS_FEEDS = [
    ("경제", "한국경제", "https://www.hankyung.com/feed/economy"),
    ("경제", "매일경제", "https://www.mk.co.kr/rss/30100001/"),
    ("IT/과학", "전자신문", "https://rss.etnews.com/Section901.xml"),
    ("IT/과학", "매일경제", "https://www.mk.co.kr/rss/50400001/"),
    ("사회", "SBS뉴스", "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=02"),
    ("사회", "연합뉴스", "https://www.yna.co.kr/rss/society.xml"),
    ("글로벌", "연합뉴스", "https://www.yna.co.kr/rss/international.xml"),
    ("글로벌", "한국경제", "https://www.hankyung.com/feed/international"),
]

CATEGORIES = ["경제", "IT/과학", "사회", "글로벌"]


def clean_html(text: str) -> str:
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("&quot;", '"').replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&#39;", "'")
    return re.sub(r"\s+", " ", text).strip()


def parse_pub_date(pub_date_str: str) -> str:
    """RSS pubDate를 YYYY.MM.DD 문자열로 변환 (실패 시 오늘 KST 날짜)"""
    today_str = datetime.now(KST).strftime("%Y.%m.%d")
    if not pub_date_str:
        return today_str
    raw = pub_date_str.strip()
    # ISO 형식 (예: 2026-12-16T06:00:00+09:00)
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.astimezone(KST).strftime("%Y.%m.%d")
    except Exception:
        pass
    # RFC 2822 형식 (예: Wed, 16 Dec 2026 06:00:00 +0900)
    for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z", "%Y-%m-%d %H:%M:%S", "%Y.%m.%d"):
        try:
            dt = datetime.strptime(raw, fmt)
            if dt.tzinfo is not None:
                dt = dt.astimezone(KST)
            return dt.strftime("%Y.%m.%d")
        except Exception:
            continue
    return today_str


def load_existing_data() -> dict:
    if not os.path.exists("news.json"):
        return {"updatedAt": "", "articles": []}
    try:
        with open("news.json", "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("articles"), list):
            return data
    except Exception as e:
        print(f"기존 news.json 읽기 실패: {e}")
    return {"updatedAt": "", "articles": []}


def fetch_rss_items(target_date_str: str = None, per_category_limit: int = 4) -> list:
    """공신력 언론사 RSS에서 주요 헤드라인 기사 수집"""
    collected = []
    headers = {"User-Agent": "Mozilla/5.0"}

    for category, source, url in RSS_FEEDS:
        cat_count = sum(1 for x in collected if x["category"] == category)
        if cat_count >= per_category_limit:
            continue
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=10) as res:
                xml_data = res.read()
            root = ET.fromstring(xml_data)
            items = root.findall(".//item")[:8]
            for item in items:
                if sum(1 for x in collected if x["category"] == category) >= per_category_limit:
                    break
                title = clean_html(item.findtext("title") or "")
                link = (item.findtext("link") or "").strip()
                desc = clean_html(item.findtext("description") or "")
                pub_date = parse_pub_date(item.findtext("pubDate") or "")

                if target_date_str and pub_date != target_date_str:
                    continue

                if title:
                    collected.append({
                        "category": category,
                        "source": source,
                        "date": pub_date,
                        "raw_title": title,
                        "raw_desc": desc,
                        "url": link
                    })
        except Exception as e:
            print(f"RSS 수집 실패 ({source} - {category}): {e}")

    # 당일 필터로 기사가 적으면 최근 주요 헤드라인으로 보완
    if target_date_str and len(collected) < 4:
        return fetch_rss_items(target_date_str=None, per_category_limit=2)

    return collected


def parse_json_array(raw_text: str) -> list:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    match = re.search(r"\[[\s\S]*\]", text)
    if match:
        text = match.group(0)
    data = json.loads(text)
    if not isinstance(data, list):
        raise ValueError("응답이 JSON 배열이 아닙니다.")
    return data


def summarize_articles_with_gemini(raw_articles: list, fixed_date: str = None, per_cat_per_day: int = 2) -> list:
    if not raw_articles:
        return []

    date_rule = (
        f"모든 기사의 'date'는 반드시 '{fixed_date}'로 통일하고, 각 분야({', '.join(CATEGORIES)})마다 가장 주목받는 핵심 헤드라인 기사 {per_cat_per_day}건씩 총 {len(CATEGORIES) * per_cat_per_day}건을 선정해 작성하세요."
        if fixed_date
        else "각 기사의 실제 작성일('date', YYYY.MM.DD 형식)을 유지하고, 신문사 헤드라인으로 많이 다뤄지는 핵심 이슈 위주로 정리하세요."
    )

    prompt = f"""
당신은 주요 언론사(한국경제, 매일경제, 전자신문, SBS뉴스, 연합뉴스 등)의 핵심 헤드라인을 선별해 쉽게 풀어주는 뉴스 에디터입니다.
아래 수집 데이터를 바탕으로 반드시 순수 JSON 배열만 출력하세요. (마크다운 코드블록 금지)

[작성 규칙]
1. {date_rule}
2. 'source'는 공신력 있는 언론사명(한국경제, 매일경제, 전자신문, SBS뉴스, 연합뉴스 등)을 유지하세요.
3. 'summary'는 모바일 화면에서 잘리지 않고 한눈에 파악되도록 공백 포함 100~140자 이내의 완결된 2문장으로 작성하세요. ('...' 말줄임표 금지)
4. 'easySummary'는 배경지식이 없어도 이해하기 쉽게 일상어와 비유로 풀어쓴 2문단 해설을 유지하세요.
5. 'structure'는 기사를 빠르게 파악할 수 있도록 서론/본론/결론을 각각 1문장씩 개조식 핵심 문장으로 작성하세요.

[JSON 출력 스키마]
[
  {{
    "category": "경제 | IT/과학 | 사회 | 글로벌 중 택1",
    "source": "언론사명",
    "date": "YYYY.MM.DD",
    "headline": "핵심이 드러나는 헤드라인",
    "subtitle": "1줄 소제목",
    "keywords": ["키워드1", "키워드2", "키워드3"],
    "summary": "모바일 카드용 100~140자 이내 핵심 요약",
    "easySummary": "쉬운 배경 설명 2문단",
    "structure": {{
      "intro": "서론 핵심 한 문장",
      "body": "본론 핵심 한 문장",
      "conclusion": "결론 핵심 한 문장"
    }},
    "originalText": "수집된 기사 요지/본문 정리",
    "url": "원문 URL"
  }}
]

[수집 데이터]
{json.dumps(raw_articles, ensure_ascii=False)}
"""
    for attempt in range(3):
        try:
            response = model.generate_content(prompt)
            items = parse_json_array(response.text)
            normalized = []
            for row in items:
                d_str = fixed_date or re.sub(r"[^0-9.]", "", str(row.get("date", "")))[:10]
                if len(d_str) != 10:
                    d_str = datetime.now(KST).strftime("%Y.%m.%d")
                cat = row.get("category") if row.get("category") in CATEGORIES else "경제"
                struct = row.get("structure") if isinstance(row.get("structure"), dict) else {}
                normalized.append({
                    "category": cat,
                    "source": row.get("source") or "한국경제",
                    "date": d_str,
                    "headline": clean_html(row.get("headline") or ""),
                    "subtitle": clean_html(row.get("subtitle") or ""),
                    "keywords": [str(k).lstrip("#").strip() for k in (row.get("keywords") or []) if str(k).strip()][:4],
                    "summary": clean_html(row.get("summary") or ""),
                    "easySummary": str(row.get("easySummary") or "").strip(),
                    "structure": {
                        "intro": clean_html(struct.get("intro") or ""),
                        "body": clean_html(struct.get("body") or ""),
                        "conclusion": clean_html(struct.get("conclusion") or ""),
                    },
                    "originalText": str(row.get("originalText") or "").strip(),
                    "url": (row.get("url") or "").strip()
                })
            return [x for x in normalized if x["headline"]]
        except Exception as e:
            print(f"Gemini 요약 시도 {attempt + 1} 실패: {e}")
            time.sleep(2)
    return []


def needs_initial_backfill(existing_articles: list) -> bool:
    """2026.12.01 ~ 2026.12.16 일별 데이터가 아직 없는 초기 상태인지 판별"""
    if not existing_articles:
        return True
    existing_dates = {a.get("date") for a in existing_articles if a.get("date")}
    sample_dates = {"2026.12.01", "2026.12.08", "2026.12.16"}
    return not sample_dates.issubset(existing_dates)


def sort_articles_latest_first(articles: list) -> list:
    """최신 날짜(YYYY.MM.DD)가 상단에 오도록 정렬"""
    return sorted(articles, key=lambda x: x.get("date", "0000.00.00"), reverse=True)


def deduplicate_articles(articles: list) -> list:
    seen = set()
    unique = []
    for item in articles:
        key = (item.get("date", ""), item.get("category", ""), item.get("headline", ""))
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def main():
    existing_data = load_existing_data()
    existing_articles = existing_data.get("articles", [])
    now_kst = datetime.now(KST)
    today_str = now_kst.strftime("%Y.%m.%d")

    pool_items = fetch_rss_items(target_date_str=None, per_category_limit=4)
    if not pool_items:
        print("수집된 RSS 기사가 없습니다.")
        return

    all_articles = list(existing_articles)

    # 최초 1회: 2026.12.01 ~ 2026.12.16 일자별 × 분야별 2건씩 생성
    if needs_initial_backfill(existing_articles):
        print("초기 백필(2026.12.01 ~ 2026.12.16)을 진행합니다...")
        cur = BACKFILL_START
        backfilled = []
        while cur <= BACKFILL_END:
            d_str = cur.strftime("%Y.%m.%d")
            day_items = summarize_articles_with_gemini(pool_items, fixed_date=d_str, per_cat_per_day=2)
            print(f"{d_str}: {len(day_items)}건 생성")
            backfilled.extend(day_items)
            cur += timedelta(days=1)
            time.sleep(1)
        all_articles = backfilled + all_articles

    # 당일 기사 업데이트 (기존 기사 유지 + 최신 기사가 상위 노출)
    today_raw = [x for x in pool_items if x.get("date") == today_str]
    source_for_today = today_raw if len(today_raw) >= 4 else pool_items
    today_articles = summarize_articles_with_gemini(source_for_today, fixed_date=today_str, per_cat_per_day=2)

    merged = deduplicate_articles(today_articles + all_articles)
    final_articles = sort_articles_latest_first(merged)

    result = {
        "updatedAt": f"{today_str} 업데이트",
        "articles": final_articles
    }

    with open("news.json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print(f"총 {len(final_articles)}건 저장 완료 (최신 기준일: {today_str})")


if __name__ == "__main__":
    main()
