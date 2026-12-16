import os
import json
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
import google.generativeai as genai

# 1. Gemini API 설정
genai.configure(api_key=os.environ["GEMINI_API_KEY"])
model = genai.GenerativeModel("gemini-3.5-flash-lite")

# 2. 카테고리별 주요 언론사 RSS 목록
RSS_FEEDS = [
    ("경제", "한국경제", "https://www.hankyung.com/feed/economy"),
    ("IT/과학", "전자신문", "https://rss.etnews.com/Section901.xml"),
    ("사회", "SBS뉴스", "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=02"),
    ("글로벌", "연합뉴스", "https://www.yna.co.kr/rss/international.xml"),
]

def fetch_rss_items():
    collected = []
    headers = {"User-Agent": "Mozilla/5.0"}
    for category, source, url in RSS_FEEDS:
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=10) as res:
                xml_data = res.read()
            root = ET.fromstring(xml_data)
            items = root.findall(".//item")[:2]  # 카테고리당 최신 2개씩 총 8개 수집
            for item in items:
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                desc = (item.findtext("description") or "").strip()
                if title:
                    collected.append({
                        "category": category,
                        "source": source,
                        "raw_title": title,
                        "raw_desc": desc,
                        "url": link
                    })
        except Exception as e:
            print(f"RSS 수집 실패 ({source}): {e}")
    return collected

def generate_news_json(raw_articles):
    kst = timezone(timedelta(hours=9))
    now_str = datetime.now(kst).strftime("%Y.%m.%d 06:00 업데이트")

    prompt = f"""
다음은 오늘 수집된 주요 뉴스 목록입니다. 각 기사를 분석하여 반드시 아래 JSON 배열 스키마로만 출력하세요. (마크다운 코드블록 없이 순수 JSON만 출력)

[출력 형식]
[
  {{
    "category": "입력된 category 그대로 유지",
    "source": "입력된 source 그대로 유지",
    "time": "06:00",
    "headline": "핵심이 잘 드러나는 깔끔한 헤드라인",
    "subtitle": "헤드라인을 보충하는 1줄 소제목",
    "keywords": ["키워드1", "키워드2", "키워드3"],
    "summary": "2~3줄 분량의 핵심 요약문",
    "easySummary": "배경지식이 없는 사람도 단번에 이해할 수 있도록 비유와 쉬운 일상어로 풀어쓴 2문단 해설",
    "originalText": "수집된 본문/요지 내용을 읽기 좋게 문단으로 정리한 원문 텍스트",
    "url": "입력된 url 그대로 유지"
  }}
]

[수집된 기사 데이터]
{json.dumps(raw_articles, ensure_ascii=False)}
"""
    response = model.generate_content(prompt)
    text = response.text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0].strip()

    articles = json.loads(text)
    result = {
        "updatedAt": now_str,
        "articles": articles
    }
    with open("news.json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"총 {len(articles)}건 업데이트 완료")

if __name__ == "__main__":
    items = fetch_rss_items()
    if items:
        generate_news_json(items)
