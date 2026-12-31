import json
import os
import random
import time
from pathlib import Path

import requests

WEBHOOK_URL = os.environ["DISCORD_WEBHOOK_URL"]
COUNTRY = os.getenv("STEAM_COUNTRY", "kz")
LANGUAGE = os.getenv("STEAM_LANGUAGE", "russian")
GAMES_PER_POST = int(os.getenv("GAMES_PER_POST", "5"))
SEEN_FILE = Path("seen.json")

SEARCH_TERMS = [
    "co-op", "cooperative", "кооператив", "multiplayer",
    "survival", "horror", "party", "puzzle", "adventure",
]

session = requests.Session()
session.headers.update({
    "User-Agent": "SteamCoopDiscordBot/1.0 (community game discovery)"
})


def get_json(url, params=None):
    for attempt in range(3):
        try:
            response = session.get(url, params=params, timeout=25)
            if response.status_code == 429:
                time.sleep(3 * (attempt + 1))
                continue
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as exc:
            if attempt == 2:
                print(f"Request failed: {url}: {exc}")
                return None
            time.sleep(2 * (attempt + 1))
    return None


def load_seen():
    if not SEEN_FILE.exists():
        return set()
    try:
        data = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
        return set(str(x) for x in data)
    except (json.JSONDecodeError, OSError):
        return set()


def save_seen(seen):
    # Keep the history bounded so the repository file does not grow forever.
    items = sorted(seen, key=lambda x: int(x) if x.isdigit() else 0)[-5000:]
    SEEN_FILE.write_text(
        json.dumps(items, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8"
    )


def search_app_ids():
    found = {}
    for term in SEARCH_TERMS:
        data = get_json(
            "https://store.steampowered.com/api/storesearch/",
            {"term": term, "cc": COUNTRY, "l": LANGUAGE}
        )
        if not data:
            continue
        for item in data.get("items", []):
            app_id = item.get("id")
            if app_id:
                found[str(app_id)] = item.get("name", "Unknown game")
        time.sleep(0.35)
    return found


def get_game_details(app_id):
    result = get_json(
        "https://store.steampowered.com/api/appdetails",
        {"appids": app_id, "cc": COUNTRY, "l": LANGUAGE}
    )
    if not result:
        return None
    app = result.get(str(app_id), {})
    if not app.get("success"):
        return None

    data = app.get("data", {})
    categories = data.get("categories", [])
    category_names = [c.get("description", "").lower() for c in categories]

    # Steam category IDs: 9 Co-op, 38 Online Co-op, 39 Shared/Split Screen Co-op.
    category_ids = {int(c["id"]) for c in categories if str(c.get("id", "")).isdigit()}
    has_coop = bool(category_ids.intersection({9, 38, 39}))
    if not has_coop:
        has_coop = any(
            name in {"co-op", "online co-op", "shared/split screen co-op"}
            for name in category_names
        )
    if not has_coop:
        return None

    price = data.get("price_overview")
    if data.get("is_free"):
        price_text = "Бесплатно"
    elif price:
        price_text = price.get("final_formatted", "Цена не указана")
    else:
        price_text = "Цена не указана / недоступна в регионе"

    genres = ", ".join(g.get("description", "") for g in data.get("genres", []))
    recommendations = data.get("recommendations", {}).get("total", 0)
    release = data.get("release_date", {}).get("date", "Не указана")
    players = []
    if 9 in category_ids:
        players.append("Co-op")
    if 38 in category_ids:
        players.append("Online Co-op")
    if 39 in category_ids:
        players.append("Shared/Split Screen Co-op")

    return {
        "id": str(app_id),
        "name": data.get("name", "Unknown game"),
        "url": f"https://store.steampowered.com/app/{app_id}/",
        "image": data.get("header_image"),
        "description": data.get("short_description", "Описание отсутствует."),
        "price": price_text,
        "genres": genres or "Жанр не указан",
        "release": release,
        "recommendations": recommendations,
        "coop_types": ", ".join(players) or "Co-op",
    }


def send_to_discord(games):
    embeds = []
    for game in games:
        description = game["description"].strip()
        if len(description) > 700:
            description = description[:697] + "..."
        embed = {
            "title": game["name"][:256],
            "url": game["url"],
            "description": description,
            "color": 0x5865F2,
            "fields": [
                {"name": "Цена", "value": game["price"][:100], "inline": True},
                {"name": "Кооператив", "value": game["coop_types"][:100], "inline": True},
                {"name": "Жанры", "value": game["genres"][:200], "inline": False},
                {"name": "Дата выхода", "value": game["release"][:100], "inline": True},
            ],
            "footer": {"text": "Steam Co-op Bot • Игры из Steam"},
        }
        if game.get("image"):
            embed["thumbnail"] = {"url": game["image"]}
        embeds.append(embed)

    payload = {
        "username": "Steam Co-op Bot",
        "content": "🎮 **Подборка кооперативных игр Steam**\nНашёл для вашей компании:",
        "embeds": embeds,
        "allowed_mentions": {"parse": []},
    }
    response = session.post(WEBHOOK_URL, json=payload, timeout=30)
    if response.status_code not in (200, 204):
        raise RuntimeError(
            f"Discord webhook error {response.status_code}: {response.text[:500]}"
        )


def main():
    seen = load_seen()
    candidates = search_app_ids()
    print(f"Search returned {len(candidates)} unique app IDs.")

    games = []
    # Limit API calls per run to be polite to Steam's public store endpoints.
    ids = list(candidates.keys())
    random.shuffle(ids)
    for app_id in ids[:45]:
        if app_id in seen:
            continue
        game = get_game_details(app_id)
        if game:
            games.append(game)
        time.sleep(0.8)

    # Prefer games with more Steam user recommendations; shuffle ties.
    games.sort(key=lambda g: g["recommendations"], reverse=True)
    selected = games[:GAMES_PER_POST]

    if not selected:
        print("No new co-op games found this run. Nothing was posted.")
        return

    send_to_discord(selected)
    for game in selected:
        seen.add(game["id"])
        print(f"Posted: {game['name']} ({game['id']})")
    save_seen(seen)


if __name__ == "__main__":
    main()
