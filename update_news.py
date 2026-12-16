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
# 현재 사용 중인 언론사와 RSS 주소를 그대로 유지합니다.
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
            items = root.findall(".//item")[:2]  # 카테고리당 최신 2개씩

            for item in items:
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                desc = (item.findtext("description") or "").strip()

                if title and link:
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
    today = datetime.now(kst).strftime("%Y.%m.%d")

    prompt = f"""
다음은 오늘 수집된 주요 언론사 RSS 기사 목록입니다.
각 기사를 분석하여 반드시 아래 JSON 배열 스키마로만 출력하세요.
마크다운 코드블록이나 설명 문장은 출력하지 말고 순수 JSON만 출력하세요.

[중요한 작성 원칙]
1. 입력된 기사 데이터에 있는 사실만 사용하세요. 기사에 없는 수치, 인물 발언, 전망, 원인을 만들어내지 마세요.
2. category와 source는 입력값을 그대로 유지하세요.
3. url은 입력된 주소를 글자 하나도 바꾸지 말고 그대로 유지하세요.
4. summary는 카드에서 전체 문장이 보이도록 공백 포함 110~140자 이내의 완결된 2~3문장으로 작성하세요. 말줄임표는 사용하지 마세요.
5. easySummary는 기존처럼 배경지식이 없는 사람도 이해할 수 있도록 쉬운 일상어와 필요한 비유를 사용해 설명하세요. 입력에 없는 사실을 보충하지 마세요.
6. structure는 기사의 흐름을 파악할 수 있도록 서론, 본론, 결론을 각각 한 문장으로 작성하세요.
   - intro: 서론. 기사에서 다루는 배경이나 문제
   - body: 본론. 기사에 나온 핵심 사실이나 변화
   - conclusion: 결론. 기사에서 확인할 수 있는 결과나 의미
   기사에 향후 전망이 없다면 임의로 전망을 만들지 말고 확인 가능한 의미를 정리하세요.
7. originalText는 RSS에 제공된 기사 제목과 요약(description)을 읽기 좋게 정리하세요.
   RSS 요약만 제공된 경우 전체 기사 원문인 것처럼 내용을 추가하거나 표현하지 마세요.

[출력 형식]
[
  {{
    "category": "입력된 category 그대로 유지",
    "source": "입력된 source 그대로 유지",
    "headline": "핵심이 잘 드러나는 깔끔한 헤드라인",
    "subtitle": "헤드라인을 보충하는 한 줄 소제목",
    "keywords": ["키워드1", "키워드2", "키워드3"],
    "summary": "공백 포함 110~140자 이내의 완결된 2~3문장 요약",
    "easySummary": "쉬운 배경 설명",
    "structure": {{
      "intro": "서론 핵심 한 문장",
      "body": "본론 핵심 한 문장",
      "conclusion": "결론 핵심 한 문장"
    }},
    "originalText": "RSS에 제공된 기사 제목과 요지를 바탕으로 정리한 내용",
    "url": "입력된 url 그대로 유지"
  }}
]

[수집된 기사 데이터]
{json.dumps(raw_articles, ensure_ascii=False)}
"""

    response = model.generate_content(prompt)
    response_text = response.text.strip()

    # Gemini가 JSON 코드블록으로 응답한 경우 제거
    if response_text.startswith("```"):
        response_text = response_text.split("\n", 1)[1].rsplit("```", 1)[0].strip()

    articles = json.loads(response_text)

    if not isinstance(articles, list):
        raise ValueError("Gemini 응답이 JSON 배열 형식이 아닙니다.")

    # 원본 RSS의 출처와 URL은 모델 응답 대신 수집 데이터 기준으로 다시 고정
    original_by_url = {item["url"]: item for item in raw_articles}
    for article in articles:
        original = original_by_url.get(article.get("url"))
        if original:
            article["category"] = original["category"]
            article["source"] = original["source"]
            article["url"] = original["url"]

    result = {
        "updatedAt": today,
        "articles": articles
    }

    with open("news.json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print(f"총 {len(articles)}건 업데이트 완료 ({today})")


if __name__ == "__main__":
    items = fetch_rss_items()
    if items:
        generate_news_json(items)
    else:
        print("수집된 기사가 없어 news.json을 갱신하지 않았습니다.")
