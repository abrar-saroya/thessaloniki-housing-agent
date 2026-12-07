import os
import json
import time
import urllib.parse
import requests
from bs4 import BeautifulSoup
from google import genai

# 1. Load your secret keys from GitHub
GEMINI_KEY = os.environ["GEMINI_API_KEY"]
TG_TOKEN = os.environ["TELEGRAM_TOKEN"]
TG_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

client = genai.Client(api_key=GEMINI_KEY)

# 2. Track seen listings so you never get duplicate alerts
SEEN_FILE = "seen_listings.json"
if os.path.exists(SEEN_FILE):
    with open(SEEN_FILE, "r") as f:
        seen_urls = set(json.load(f))
else:
    seen_urls = set()

# 3. Your exact housing criteria
USER_CRITERIA = """
- Location: Very close to Aristotle University of Thessaloniki (AUTh) - e.g., Kamara, Rotonda, Saranta Ekklisies, Evaggelistria, Agias Sofias, or lower Ano Poli.
- Property Type: Private room in a shared flat (furnished).
- Budget: Ideally €200-€300/month, absolute maximum €450/month INCLUDING all bills (electricity, water, Wi-Fi, heating/common charges). Reject anything over €450 total.
- Dates: Available starting around March 1, 2027 for 4 to 5 months (March through June 30 or July 31, 2027).
- Preferences: Must be furnished. Air conditioning (A/C) is strongly preferred.
"""

def send_telegram(message):
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    payload = {
        "chat_id": TG_CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": False
    }
    requests.post(url, json=payload, timeout=15)

def fetch_candidates():
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    candidates = []
    
    # Search across student-focused portals & aggregators for Thessaloniki rooms
    queries = [
        'site:housinganywhere.com/room/ "Thessaloniki" "bills included"',
        'site:spotahome.com/thessaloniki/for-rent:rooms',
        'site:erasmusplay.com/en/thessaloniki/ "room"',
        'site:uniplaces.com/accommodation/thessaloniki "bedroom"',
        'site:roomsthessaloniki.gr'
    ]
    
    for q in queries:
        try:
            search_url = f"https://html.duckduckgo.com/html/?q={urllib.parse.quote(q)}"
            res = requests.get(search_url, headers=headers, timeout=15)
            soup = BeautifulSoup(res.text, "html.parser")
            for result in soup.select(".result"):
                title_el = result.select_one(".result__a")
                snippet_el = result.select_one(".result__snippet")
                if not title_el:
                    continue
                link = title_el.get("href", "")
                if "uddg=" in link:
                    link = urllib.parse.unquote(link.split("uddg=")[1].split("&")[0])
                if link.startswith("http") and link not in seen_urls:
                    candidates.append({
                        "title": title_el.get_text(strip=True),
                        "snippet": snippet_el.get_text(strip=True) if snippet_el else "",
                        "url": link
                    })
            time.sleep(2)
        except Exception as e:
            print(f"Search error for {q}: {e}")
    return candidates

def evaluate_listing(item):
    # Fetch page text if accessible for deeper inspection
    page_text = ""
    try:
        r = requests.get(item["url"], headers={"User-Agent": "Mozilla/5.0"}, timeout=12)
        if r.status_code == 200:
            soup = BeautifulSoup(r.text, "html.parser")
            page_text = soup.get_text(" ", strip=True)[:3500]
    except Exception:
        pass

    prompt = f"""
    You are an expert student housing assistant in Thessaloniki, Greece.
    Evaluate whether this rental listing matches the student's requirements.

    STUDENT REQUIREMENTS:
    {USER_CRITERIA}

    LISTING DATA:
    Title: {item['title']}
    Snippet: {item['snippet']}
    URL: {item['url']}
    Page Extract: {page_text}

    INSTRUCTIONS:
    - Decide if this is a valid match (or strong potential match if exact March 2027 dates aren't listed yet, as long as price <= €450, near AUTh, furnished shared room, and bills included).
    - Respond ONLY in valid JSON with this exact format:
      {{"match": true, "price": "€XXX/mo", "location": "Neighborhood / distance to AUTh", "pros": "Short summary of bills, A/C, furniture", "deal_score": "1-10"}}
    - If it violates the budget (> €450), is an entire expensive studio/apartment, or is far from AUTh, set "match": false.
    """

    try:
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
        )
        raw = response.text.strip().removeprefix("```json").removesuffix("```").strip()
        return json.loads(raw)
    except Exception as e:
        print(f"AI evaluation error: {e}")
        return {"match": False}

def main():
    candidates = fetch_candidates()
    print(f"Found {len(candidates)} new URLs to check.")
    matches_found = 0

    for item in candidates[:15]:  # Check up to 15 new listings per run to stay well within free limits
        seen_urls.add(item["url"])
        verdict = evaluate_listing(item)
        if verdict.get("match"):
            matches_found += 1
            msg = (
                f"🏠 <b>New AUTh Room Match!</b> (Score: {verdict.get('deal_score', '?')}/10)\n\n"
                f"💶 <b>Price:</b> {verdict.get('price', 'Check link')}\n"
                f"📍 <b>Location:</b> {verdict.get('location', 'Near AUTh')}\n"
                f"✨ <b>Details:</b> {verdict.get('pros', item['snippet'])}\n\n"
                f"🔗 <a href='{item['url']}'>View Listing</a>"
            )
            send_telegram(msg)
            time.sleep(1)

    # Save updated history
    with open(SEEN_FILE, "w") as f:
        json.dump(list(seen_urls), f, indent=2)

    print(f"Done. Sent {matches_found} alerts.")

if __name__ == "__main__":
    main()
