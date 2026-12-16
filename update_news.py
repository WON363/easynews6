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

# 2. 신문 5대 섹션(종합, 경제, IT/과학, 정치, 글로벌) 주요 헤드라인 RSS
RSS_FEEDS = [
    ("종합", "연합뉴스", "https://www.yna.co.kr/rss/news.xml"),
    ("종합", "SBS뉴스", "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=01"),
    ("경제", "한국경제", "https://www.hankyung.com/feed/economy"),
    ("경제", "매일경제", "https://www.mk.co.kr/rss/30100001/"),
    ("IT/과학", "전자신문", "https://rss.etnews.com/Section901.xml"),
    ("IT/과학", "매일경제", "https://www.mk.co.kr/rss/50400001/"),
    ("정치", "연합뉴스", "https://www.yna.co.kr/rss/politics.xml"),
    ("정치", "SBS뉴스", "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=01"),
    ("글로벌", "연합뉴스", "https://www.yna.co.kr/rss/international.xml"),
    ("글로벌", "한국경제", "https://www.hankyung.com/feed/international"),
]

# 3. 12월 1일~15일 과거 날짜별 실제 톱뉴스 수집용 검색 쿼리
CATEGORY_QUERIES = {
    "종합": "(연합뉴스 OR SBS OR KBS OR 한국경제) 주요뉴스 종합 사회 정부 발표",
    "경제": "(한국경제 OR 매일경제 OR 연합뉴스) 경제 증시 금리 환율 수출 물가 부동산",
    "IT/과학": "(전자신문 OR 매일경제 OR 한국경제) AI 반도체 IT 테크 과학 통신",
    "정치": "(연합뉴스 OR SBS OR KBS) 대통령 국회 정부 여야 정책 외교안보",
    "글로벌": "(연합뉴스 OR 한국경제 OR SBS) 미국 트럼프 중국 일본 글로벌 세계 경제",
}

TRUSTED_PRESS = ["한국경제", "매일경제", "전자신문", "SBS", "연합뉴스", "KBS", "MBC", "YTN", "조선일보", "중앙일보", "동아일보"]
CATEGORIES = ["종합", "경제", "IT/과학", "정치", "글로벌"]

# 회원전용 / 유료 콘텐츠 / 비주요 단신 필터 키워드
BLOCKED_KEYWORDS = [
    "회원전용", "회원 전용", "유료전용", "유료 전용", "구독자 전용", "로그인 후",
    "한경에이셀", "에이셀", "aicel", "매경프리미엄", "프리미엄 콘텐츠", "멤버십 전용",
    "[인사]", "[부고]", "[동정]", "[포토]", "[게시판]", "운세", "날씨예보"
]

BLOCKED_URL_PATTERNS = [
    "/plus/", "/premium/", "/member/", "/members/", "aicel", "login", "subscribe"
]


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


def is_blocked_article(title: str, desc: str, url: str) -> bool:
    combined = f"{title} {desc}".lower()
    url_lower = (url or "").lower()
    if any(kw.lower() in combined for kw in BLOCKED_KEYWORDS):
        return True
    if any(pat in url_lower for pat in BLOCKED_URL_PATTERNS):
        return True
    return False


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
        return {"updatedAt": "", "articles": [], "promptVersion": ""}
    try:
        with open("news.json", "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("articles"), list):
            return data
    except Exception as e:
        print(f"기존 news.json 읽기 실패: {e}")
    return {"updatedAt": "", "articles": [], "promptVersion": ""}


def fetch_daily_rss_items(today_str: str) -> list:
    """당일 최신 주요 언론사 RSS 수집 (회원용/단신 제외)"""
    collected = []
    headers = {"User-Agent": "Mozilla/5.0"}

    for category, source, url in RSS_FEEDS:
        if sum(1 for x in collected if x["category"] == category) >= 5:
            continue
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=10) as res:
                xml_data = res.read()
            root = ET.fromstring(xml_data)
            for item in root.findall(".//item")[:10]:
                if sum(1 for x in collected if x["category"] == category) >= 5:
                    break
                title = clean_html(item.findtext("title") or "")
                link = (item.findtext("link") or "").strip()
                desc = clean_html(item.findtext("description") or "")
                pub_date = parse_pub_date(item.findtext("pubDate") or "", today_str)

                if not title or is_blocked_article(title, desc, link):
                    continue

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
    """특정 날짜(2026.12.01~2026.12.15)의 실제 주요 언론사 톱뉴스 수집"""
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
            for item in root.findall(".//item")[:12]:
                if picked >= 5:
                    break
                raw_title = clean_html(item.findtext("title") or "")
                link = (item.findtext("link") or "").strip()
                desc = clean_html(item.findtext("description") or "")
                source_el = item.find("source")
                source_name = clean_html(source_el.text if source_el is not None else "")

                if " - " in raw_title:
                    t_part, s_part = raw_title.rsplit(" - ", 1)
                    raw_title = t_part.strip()
                    if not source_name:
                        source_name = s_part.strip()

                if not any(tp in source_name for tp in TRUSTED_PRESS):
                    continue
                if is_blocked_article(raw_title, desc, link):
                    continue

                collected.append({
                    "category": category,
                    "source": source_name or "연합뉴스",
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
당신은 종합일간지·경제지의 1면~15면 지면을 편집하는 수석 뉴스 에디터입니다.
아래 수집 데이터에서 각 섹션({', '.join(CATEGORIES)})마다 신문 1~15면에 실릴 만한 굵직한 톱뉴스·핵심 헤드라인 기사를 정확히 {per_cat}건씩(총 {len(CATEGORIES) * per_cat}건) 엄선해 순수 JSON 배열만 출력하세요.

[선별 및 작성 규칙 - 반드시 준수]
1. 기사 선별 기준:
   - 회원가입·로그인·유료 구독이 필요한 콘텐츠(예: 한경에이셀, 프리미엄, 회원전용 등)는 절대 제외하세요.
   - 지역 단신, 연예/가십, 단순 기업 홍보, 인사/부고 기사는 제외하고 국가 정책·거시경제·핵심 산업·대형 정치/국제 이슈 등 큼지막한 헤드라인 기사만 고르세요.
2. 눈높이:
   - 중학생도 막힘없이 이해할 수 있도록 어려운 전문 용어 대신 쉬운 일상어로 풀어쓰고, 꼭 필요한 용어는 괄호 안에 뜻을 짧게 덧붙이세요.
3. 메타 정보:
   - 'date'는 반드시 '{fixed_date}'로 통일하고, 'source'는 한국경제, 매일경제, 전자신문, SBS뉴스, 연합뉴스 등 공신력 있는 언론사명을 유지하세요.
4. 'summary' (메인 피드 카드용):
   - 기사를 안 읽어도 핵심 사건과 결과가 바로 그려지도록 공백 포함 110~145자 이내의 완결된 2문장으로 작성하세요. ('...' 말줄임표 금지)
5. 'easySummary' (쉬운 요약 박스):
   - 배경지식이 없는 중학생도 단번에 이해할 수 있도록 생활 속 비유와 쉬운 예시를 들어 2문단으로 설명하세요.
6. 'structure' (핵심 요약 - 서론/본론/결론):
   - 기사 원문을 직접 읽지 않아도 전체 줄거리와 요지가 머릿속에 그려지도록 작성하세요.
   - 'intro' (서론): 무슨 일이 왜 시작되었는지 배경과 핵심 사건을 1~2문장으로 명확히 정리
   - 'body' (본론): 구체적인 이유, 변화, 핵심 수치나 쟁점을 빠짐없이 짚어 기사의 알맹이를 1~2문장으로 정리
   - 'conclusion' (결론): "앞으로 지켜봐야 한다" 같은 뻔한 말 대신, 이 기사가 궁극적으로 말하고자 하는 핵심 메시지와 우리 생활·사회에 미치는 실질적 의미를 정확히 짚어 1~2문장으로 작성

[JSON 출력 스키마]
[
  {{
    "category": "종합 | 경제 | IT/과학 | 정치 | 글로벌 중 택1",
    "source": "언론사명",
    "date": "{fixed_date}",
    "headline": "신문 1~15면 톱기사급 명확한 헤드라인",
    "subtitle": "핵심을 보충하는 1줄 소제목",
    "keywords": ["키워드1", "키워드2", "키워드3"],
    "summary": "기사를 안 읽어도 내용이 그려지는 110~145자 이내 2문장 요약",
    "easySummary": "중학생 눈높이에 맞춘 쉬운 배경 설명 2문단",
    "structure": {{
      "intro": "서론: 사건의 배경과 핵심 이슈",
      "body": "본론: 구체적인 원인과 핵심 내용",
      "conclusion": "결론: 기사가 말하고자 하는 핵심 요지와 시사점"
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
                cat = row.get("category") if row.get("category") in CATEGORIES else "종합"
                struct = row.get("structure") if isinstance(row.get("structure"), dict) else {}
                headline = clean_html(row.get("headline") or "")
                url = (row.get("url") or "").strip()
                if not headline or is_blocked_article(headline, row.get("summary") or "", url):
                    continue
                normalized.append({
                    "category": cat,
                    "source": clean_html(row.get("source") or "연합뉴스"),
                    "date": fixed_date,
                    "headline": headline,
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
                    "url": url,
                })
            return normalized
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
    PROMPT_VERSION = "v3_newspaper_5sections_no_paywall"
    existing_data = load_existing_data()
    is_version_upgraded = existing_data.get("promptVersion") != PROMPT_VERSION
    existing_articles = [] if is_version_upgraded else existing_data.get("articles", [])

    now_kst = datetime.now(KST)
    today_str = now_kst.strftime("%Y.%m.%d")

    all_articles = list(existing_articles)

    # 1. 2026.12.01 ~ 2026.12.15 중 비어 있는 날짜 기사를 실제 해당 날짜 기사로 채우기 (일 10건: 5개 섹션 × 2건)
    cur = BACKFILL_START
    while cur <= BACKFILL_END:
        d_str = cur.strftime("%Y.%m.%d")
        day_count = sum(1 for a in all_articles if a.get("date") == d_str)
        if day_count < 10:
            print(f"{d_str} 톱뉴스 수집 및 요약 중...")
            hist_raw = fetch_historical_day_items(cur)
            if not hist_raw:
                hist_raw = fetch_daily_rss_items(d_str)
            day_items = summarize_day_articles(hist_raw, fixed_date=d_str, per_cat=2)
            print(f" -> {d_str}: {len(day_items)}건 추가")
            all_articles = day_items + all_articles
            time.sleep(1.5)
        cur += timedelta(days=1)

    # 2. 당일(오늘) 최신 톱뉴스 업데이트 (기존 기사 유지 + 최신 기사가 상단 노출)
    today_raw = fetch_daily_rss_items(today_str)
    if today_raw:
        today_items = summarize_day_articles(today_raw, fixed_date=today_str, per_cat=2)
        all_articles = today_items + all_articles

    final_articles = deduplicate_and_sort(all_articles)

    result = {
        "promptVersion": PROMPT_VERSION,
        "updatedAt": f"{today_str} 업데이트",
        "articles": final_articles,
    }

    with open("news.json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print(f"총 {len(final_articles)}건 저장 완료 (최신 기준일: {today_str})")


if __name__ == "__main__":
    main()
