import os
import json
import time
import re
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
- Location: Very close to Aristotle University of Thessaloniki (AUTh) - e.g., Kamara, Rotonda, Saranta Ekklisies, Evaggelistria, Agias Sofias, Center, or lower Ano Poli.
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
    r = requests.post(url, json=payload, timeout=15)
    print(f"Telegram status: {r.status_code}")

def fetch_candidates():
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9"
    }
    candidates = []

    # Source A: Direct crawl of Thessaloniki Erasmus/Student flatshare portals
    direct_pages = [
        ("ErasmusPlay Thessaloniki Flatshare", "https://erasmusplay.com/en/thessaloniki/flatshare-in-thessaloniki.html"),
        ("DDEV Erasmus Flats Thessaloniki", "https://ddev.gr/"),
        ("Rooms Thessaloniki", "https://www.roomsthessaloniki.gr/"),
        ("Oikotrust Student Rooms", "https://www.oikotrust.gr/en/index.html"),
    ]

    for source_name, page_url in direct_pages:
        try:
            res = requests.get(page_url, headers=headers, timeout=15)
            if res.status_code != 200:
                print(f"{source_name} returned status {res.status_code}")
                continue
            soup = BeautifulSoup(res.text, "html.parser")
            
            # Extract individual listing links if present, otherwise evaluate the page's current listings
            found_sub_links = 0
            for a in soup.find_all("a", href=True):
                href = urllib.parse.urljoin(page_url, a["href"])
                text = a.get_text(" ", strip=True)
                if any(k in href.lower() for k in ["/room", "/apartment", "/property", "/flat", "thessaloniki/"]) and len(text) > 15:
                    if href not in seen_urls and href != page_url:
                        candidates.append({
                            "title": f"[{source_name}] {text[:120]}",
                            "snippet": text[:300],
                            "url": href
                        })
                        found_sub_links += 1
            
            # Always include the main catalog snapshot if new items appear on it
            page_text = soup.get_text(" ", strip=True)
            snapshot_id = f"{page_url}#hash_{hash(page_text[:2000])}"
            if found_sub_links == 0 and snapshot_id not in seen_urls:
                candidates.append({
                    "title": source_name,
                    "snippet": page_text[:600],
                    "url": page_url,
                    "track_id": snapshot_id
                })
        except Exception as e:
            print(f"Error fetching {source_name}: {e}")

    # Source B: Bing RSS feed (never blocks GitHub Actions like HTML search pages do)
    rss_queries = [
        'site:housinganywhere.com "Thessaloniki" room',
        'site:spotahome.com "Thessaloniki" room',
        'site:uniplaces.com "Thessaloniki" bedroom',
        '"Thessaloniki" "room" "bills included" rent euro'
    ]
    for q in rss_queries:
        try:
            rss_url = f"https://www.bing.com/search?q={urllib.parse.quote(q)}&format=rss"
            res = requests.get(rss_url, headers=headers, timeout=15)
            soup = BeautifulSoup(res.text, "xml")
            for item in soup.find_all("item"):
                link = item.link.get_text(strip=True) if item.link else ""
                title = item.title.get_text(strip=True) if item.title else ""
                desc = item.description.get_text(strip=True) if item.description else ""
                if link.startswith("http") and link not in seen_urls:
                    candidates.append({
                        "title": title,
                        "snippet": desc,
                        "url": link
                    })
        except Exception as e:
            print(f"RSS error for {q}: {e}")

    return candidates

def evaluate_listing(item):
    page_text = ""
    try:
        r = requests.get(item["url"], headers={"User-Agent": "Mozilla/5.0"}, timeout=12)
        if r.status_code == 200:
            soup = BeautifulSoup(r.text, "html.parser")
            page_text = soup.get_text(" ", strip=True)[:4000]
    except Exception:
        pass

    prompt = f"""
    You are an expert student housing assistant in Thessaloniki, Greece.
    Evaluate whether this rental listing or portal snapshot contains rooms matching the student's requirements.

    STUDENT REQUIREMENTS:
    {USER_CRITERIA}

    LISTING DATA:
    Title: {item['title']}
    Snippet: {item['snippet']}
    URL: {item['url']}
    Page Extract: {page_text}

    INSTRUCTIONS:
    - Decide if this has a valid matching room (price <= €450/month, near AUTh, furnished room in a shared flat, bills included or likely included). Note: Many listings won't explicitly state March 2027 yet, so accept semester/flexible/monthly rooms that fit the budget, location, and room type.
    - Respond ONLY in valid JSON with this exact format:
      {{"match": true, "price": "€XXX/mo", "location": "Neighborhood / street near AUTh", "pros": "Short summary of bills, A/C, furniture, and room details", "deal_score": "1-10"}}
    - If it clearly exceeds €450/month, is an unfurnished whole apartment, or is far from AUTh, set "match": false.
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
    first_run = len(seen_urls) == 0
    candidates = fetch_candidates()
    print(f"Found {len(candidates)} new URLs to check.")
    matches_found = 0

    for item in candidates[:15]:
        track_key = item.get("track_id", item["url"])
        seen_urls.add(track_key)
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

    if first_run:
        send_telegram(
            f"✅ <b>Thessaloniki Housing Agent is LIVE!</b>\n"
            f"Scanned {len(candidates)} sources and sent {matches_found} matching rooms near AUTh. "
            f"I will automatically check every 6 hours for new March 2027 rooms."
        )

    with open(SEEN_FILE, "w") as f:
        json.dump(list(seen_urls), f, indent=2)

    print(f"Done. Sent {matches_found} alerts.")

if __name__ == "__main__":
    main()
