import os
import re
import json
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta, date
import google.generativeai as genai

# 1. Gemini API 설정
genai.configure(api_key=os.environ["GEMINI_API_KEY"])
model = genai.GenerativeModel("gemini-3.5-flash-lite")

KST = timezone(timedelta(hours=9))
BACKFILL_START = date(2026, 12, 1)
BACKFILL_END = date(2026, 12, 15)

# 2. 공신력 있는 주요 언론사 RSS 목록 (당일/최신 업데이트용)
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

# 3. 12월 1일~15일 과거 날짜별 실제 기사 수집용 검색 키워드 (주요 언론사 한정)
CATEGORY_QUERIES = {
    "경제": "(한국경제 OR 매일경제 OR 연합뉴스) 경제 증시 금리 환율 수출",
    "IT/과학": "(전자신문 OR 매일경제 OR 한국경제) AI 반도체 IT 테크 과학",
    "사회": "(SBS OR 연합뉴스 OR 한국경제) 사회 정책 교육 사건 날씨",
    "글로벌": "(연합뉴스 OR 한국경제 OR SBS) 미국 중국 글로벌 국제 외교",
}

TRUSTED_PRESS = ["한국경제", "매일경제", "전자신문", "SBS", "연합뉴스", "KBS", "MBC", "YTN", "조선일보", "중앙일보", "동아일보"]
CATEGORIES = ["경제", "IT/과학", "사회", "글로벌"]


def clean_html(text: str) -> str:
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = (
        text.replace("&quot;", '"')
        .replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&#39;", "'")
    )
    return re.sub(r"\s+", " ", text).strip()


def parse_pub_date(pub_date_str: str, fallback_date: str) -> str:
    if not pub_date_str:
        return fallback_date
    raw = pub_date_str.strip()
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.astimezone(KST).strftime("%Y.%m.%d")
    except Exception:
        pass
    for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z", "%Y-%m-%d %H:%M:%S", "%Y.%m.%d"):
        try:
            dt = datetime.strptime(raw, fmt)
            if dt.tzinfo is not None:
                dt = dt.astimezone(KST)
            return dt.strftime("%Y.%m.%d")
        except Exception:
            continue
    return fallback_date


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


def fetch_daily_rss_items(today_str: str) -> list:
    """당일 최신 주요 언론사 RSS 수집"""
    collected = []
    headers = {"User-Agent": "Mozilla/5.0"}

    for category, source, url in RSS_FEEDS:
        if sum(1 for x in collected if x["category"] == category) >= 4:
            continue
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=10) as res:
                xml_data = res.read()
            root = ET.fromstring(xml_data)
            for item in root.findall(".//item")[:6]:
                if sum(1 for x in collected if x["category"] == category) >= 4:
                    break
                title = clean_html(item.findtext("title") or "")
                link = (item.findtext("link") or "").strip()
                desc = clean_html(item.findtext("description") or "")
                pub_date = parse_pub_date(item.findtext("pubDate") or "", today_str)
                if title:
                    collected.append({
                        "category": category,
                        "source": source,
                        "date": pub_date if pub_date == today_str else today_str,
                        "raw_title": title,
                        "raw_desc": desc,
                        "url": link,
                    })
        except Exception as e:
            print(f"RSS 수집 실패 ({source} - {category}): {e}")
    return collected


def fetch_historical_day_items(target_day: date) -> list:
    """특정 날짜(2026.12.01~2026.12.15)의 실제 주요 언론사 기사를 Google 뉴스 RSS로 수집"""
    day_str = target_day.strftime("%Y.%m.%d")
    after_str = target_day.strftime("%Y-%m-%d")
    before_str = (target_day + timedelta(days=1)).strftime("%Y-%m-%d")
    headers = {"User-Agent": "Mozilla/5.0"}
    collected = []

    for category, base_query in CATEGORY_QUERIES.items():
        q = f"{base_query} after:{after_str} before:{before_str}"
        rss_url = f"https://news.google.com/rss/search?q={urllib.parse.quote(q)}&hl=ko&gl=KR&ceid=KR:ko"
        try:
            req = urllib.request.Request(rss_url, headers=headers)
            with urllib.request.urlopen(req, timeout=10) as res:
                xml_data = res.read()
            root = ET.fromstring(xml_data)
            picked = 0
            for item in root.findall(".//item")[:10]:
                if picked >= 4:
                    break
                raw_title = clean_html(item.findtext("title") or "")
                link = (item.findtext("link") or "").strip()
                desc = clean_html(item.findtext("description") or "")
                source_el = item.find("source")
                source_name = clean_html(source_el.text if source_el is not None else "")

                # 제목 끝의 " - 언론사명" 분리
                if " - " in raw_title:
                    t_part, s_part = raw_title.rsplit(" - ", 1)
                    raw_title = t_part.strip()
                    if not source_name:
                        source_name = s_part.strip()

                if not any(tp in source_name for tp in TRUSTED_PRESS):
                    continue

                collected.append({
                    "category": category,
                    "source": source_name or "한국경제",
                    "date": day_str,
                    "raw_title": raw_title,
                    "raw_desc": desc,
                    "url": link,
                })
                picked += 1
        except Exception as e:
            print(f"{day_str} ({category}) 과거 뉴스 수집 실패: {e}")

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


def summarize_day_articles(raw_articles: list, fixed_date: str, per_cat: int = 2) -> list:
    if not raw_articles:
        return []

    prompt = f"""
당신은 한국경제, 매일경제, 전자신문, SBS뉴스, 연합뉴스 등 공신력 있는 언론사의 핵심 헤드라인을 선별해 쉽게 풀어주는 뉴스 에디터입니다.
아래 수집 데이터에서 각 분야({', '.join(CATEGORIES)})마다 가장 화제가 된 핵심 헤드라인 기사를 정확히 {per_cat}건씩(총 {len(CATEGORIES) * per_cat}건) 골라 순수 JSON 배열만 출력하세요.

[작성 규칙]
1. 모든 기사의 'date'는 반드시 '{fixed_date}'로 통일하세요.
2. 'source'는 공신력 있는 언론사명(한국경제, 매일경제, 전자신문, SBS뉴스, 연합뉴스 등)을 그대로 유지하세요.
3. 'summary'는 모바일 화면에서 잘리지 않도록 공백 포함 100~140자 이내의 완결된 2문장으로 핵심만 작성하세요. ('...' 말줄임표 금지)
4. 'easySummary'는 배경지식이 없어도 이해하기 쉽게 일상어와 비유로 풀어쓴 2문단 해설로 작성하세요.
5. 'structure'는 기사를 빠르게 파악할 수 있도록 서론/본론/결론을 각각 1문장씩 개조식 핵심 문장으로 작성하세요.

[JSON 출력 스키마]
[
  {{
    "category": "경제 | IT/과학 | 사회 | 글로벌 중 택1",
    "source": "언론사명",
    "date": "{fixed_date}",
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
                cat = row.get("category") if row.get("category") in CATEGORIES else "경제"
                struct = row.get("structure") if isinstance(row.get("structure"), dict) else {}
                normalized.append({
                    "category": cat,
                    "source": clean_html(row.get("source") or "한국경제"),
                    "date": fixed_date,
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
                    "url": (row.get("url") or "").strip(),
                })
            return [x for x in normalized if x["headline"]]
        except Exception as e:
            print(f"{fixed_date} Gemini 요약 시도 {attempt + 1} 실패: {e}")
            time.sleep(2)
    return []


def deduplicate_and_sort(articles: list) -> list:
    seen = set()
    unique = []
    for item in articles:
        key = (item.get("date", ""), item.get("category", ""), item.get("headline", ""))
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return sorted(unique, key=lambda x: x.get("date", "0000.00.00"), reverse=True)


def main():
    existing_data = load_existing_data()
    existing_articles = existing_data.get("articles", [])
    existing_dates = {a.get("date") for a in existing_articles if a.get("date")}

    now_kst = datetime.now(KST)
    today_str = now_kst.strftime("%Y.%m.%d")

    all_articles = list(existing_articles)

    # 1. 2026.12.01 ~ 2026.12.15 중 비어 있는 날짜만 실제 해당 날짜 기사로 채우기 (최초 1회)
    cur = BACKFILL_START
    while cur <= BACKFILL_END:
        d_str = cur.strftime("%Y.%m.%d")
        day_count = sum(1 for a in all_articles if a.get("date") == d_str)
        if day_count < 8:
            print(f"{d_str} 기사 수집 및 요약 중...")
            hist_raw = fetch_historical_day_items(cur)
            if not hist_raw:
                hist_raw = fetch_daily_rss_items(d_str)
            day_items = summarize_day_articles(hist_raw, fixed_date=d_str, per_cat=2)
            print(f" -> {d_str}: {len(day_items)}건 추가")
            all_articles = day_items + all_articles
            time.sleep(1.5)
        cur += timedelta(days=1)

    # 2. 당일(오늘) 최신 기사 업데이트 (기존 기사 유지 + 최신 기사가 상단 노출)
    today_raw = fetch_daily_rss_items(today_str)
    if today_raw:
        today_items = summarize_day_articles(today_raw, fixed_date=today_str, per_cat=2)
        all_articles = today_items + all_articles

    final_articles = deduplicate_and_sort(all_articles)

    result = {
        "updatedAt": f"{today_str} 업데이트",
        "articles": final_articles,
    }

    with open("news.json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print(f"총 {len(final_articles)}건 저장 완료 (최신 기준일: {today_str})")


if __name__ == "__main__":
    main()
