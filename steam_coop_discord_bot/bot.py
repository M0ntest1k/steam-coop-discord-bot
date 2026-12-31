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
session.headers.update({"User-Agent": "SteamCoopDiscordBot/1.1"})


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
        return set(str(x) for x in json.loads(SEEN_FILE.read_text(encoding="utf-8")))
    except (json.JSONDecodeError, OSError):
        return set()


def save_seen(seen):
    items = sorted(seen, key=lambda x: int(x) if x.isdigit() else 0)[-5000:]
    SEEN_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def search_app_ids():
    found = {}
    for term in SEARCH_TERMS:
        data = get_json(
            "https://store.steampowered.com/api/storesearch/",
            {"term": term, "cc": COUNTRY, "l": LANGUAGE},
        )
        if data:
            for item in data.get("items", []):
                app_id = item.get("id")
                if app_id:
                    found[str(app_id)] = item.get("name", "Unknown game")
        time.sleep(0.35)
    return found


def get_review_summary(app_id):
    data = get_json(
        f"https://store.steampowered.com/appreviews/{app_id}",
        {
            "json": 1,
            "language": "all",
            "num_per_page": 0,
            "review_type": "all",
            "purchase_type": "all",
        },
    )
    if not data:
        return None
    summary = data.get("query_summary", {})
    total = summary.get("total_reviews", 0)
    positive = summary.get("total_positive", 0)
    if not total:
        return {"label": "Пока нет отзывов", "percent": None, "total": 0}
    percent = round(positive * 100 / total)
    desc = summary.get("review_score_desc", "Нет оценки")
    return {"label": f"{desc} ({percent}%)", "percent": percent, "total": total}


def get_game_details(app_id):
    result = get_json(
        "https://store.steampowered.com/api/appdetails",
        {"appids": app_id, "cc": COUNTRY, "l": LANGUAGE},
    )
    if not result:
        return None
    app = result.get(str(app_id), {})
    if not app.get("success"):
        return None

    data = app.get("data", {})
    categories = data.get("categories", [])
    category_ids = {
        int(c["id"]) for c in categories
        if str(c.get("id", "")).isdigit()
    }
    coop_modes = []
    if 9 in category_ids:
        coop_modes.append("Co-op")
    if 38 in category_ids:
        coop_modes.append("Online Co-op")
    if 39 in category_ids:
        coop_modes.append("Shared/Split Screen Co-op")
    if not coop_modes:
        return None

    price = data.get("price_overview")
    if data.get("is_free"):
        price_text = "Бесплатно"
        discount_text = None
    elif price:
        price_text = price.get("final_formatted", "Цена не указана")
        discount = int(price.get("discount_percent", 0) or 0)
        discount_text = None
        if discount > 0:
            old_price = price.get("initial_formatted", "")
            discount_text = f"-{discount}%"
            if old_price:
                discount_text += f" • было {old_price}"
    else:
        price_text = "Цена не указана / недоступна в регионе"
        discount_text = None

    genres = ", ".join(g.get("description", "") for g in data.get("genres", []))
    release = data.get("release_date", {}).get("date", "Не указана")
    return {
        "id": str(app_id),
        "name": data.get("name", "Unknown game"),
        "url": f"https://store.steampowered.com/app/{app_id}/",
        "image": data.get("header_image"),
        "description": data.get("short_description", "Описание отсутствует."),
        "price": price_text,
        "discount": discount_text,
        "genres": genres or "Жанр не указан",
        "release": release,
        "coop_modes": ", ".join(coop_modes),
        "reviews": get_review_summary(app_id),
    }


def send_to_discord(games):
    embeds = []
    for game in games:
        description = game["description"].strip()
        if len(description) > 650:
            description = description[:647] + "..."

        reviews = game.get("reviews")
        review_text = reviews["label"] if reviews else "Нет данных"
        if reviews and reviews.get("total"):
            review_text += f" • {reviews['total']:,} отзывов".replace(",", " ")

        fields = [
            {"name": "Цена", "value": game["price"][:100], "inline": True},
            {"name": "Кооператив", "value": game["coop_modes"][:100], "inline": True},
            {"name": "Отзывы Steam", "value": review_text[:100], "inline": True},
            {"name": "Жанры", "value": game["genres"][:200], "inline": False},
            {"name": "Дата выхода", "value": game["release"][:100], "inline": True},
        ]
        if game.get("discount"):
            fields.insert(1, {"name": "Скидка", "value": game["discount"][:100], "inline": True})

        embed = {
            "title": game["name"][:256],
            "url": game["url"],
            "description": description,
            "color": 0x57F287 if game.get("discount") else 0x5865F2,
            "fields": fields,
            "footer": {"text": "Steam Co-op Bot • Цена и отзывы могут изменяться"},
        }
        if game.get("image"):
            embed["thumbnail"] = {"url": game["image"]}
        embeds.append(embed)

    payload = {
        "username": "Steam Co-op Bot",
        "content": "🎮 **Подборка кооперативных игр Steam**\nРейтинг, скидки и режимы кооператива:",
        "embeds": embeds,
        "allowed_mentions": {"parse": []},
    }
    response = session.post(WEBHOOK_URL, json=payload, timeout=30)
    if response.status_code not in (200, 204):
        raise RuntimeError(f"Discord webhook error {response.status_code}: {response.text[:500]}")


def main():
    seen = load_seen()
    candidates = search_app_ids()
    print(f"Search returned {len(candidates)} unique app IDs.")

    games = []
    ids = list(candidates.keys())
    random.shuffle(ids)
    for app_id in ids[:45]:
        if app_id in seen:
            continue
        game = get_game_details(app_id)
        if game:
            games.append(game)
        time.sleep(0.8)

    # Prioritize positive review percentage, then total review volume.
    games.sort(
        key=lambda g: (
            g["reviews"]["percent"] if g.get("reviews") and g["reviews"].get("percent") is not None else -1,
            g["reviews"]["total"] if g.get("reviews") else 0,
        ),
        reverse=True,
    )
    selected = games[:GAMES_PER_POST]

    if not selected:
        print("No new co-op games found. Nothing was posted.")
        return

    send_to_discord(selected)
    for game in selected:
        seen.add(game["id"])
        print(f"Posted: {game['name']} ({game['id']})")
    save_seen(seen)


if __name__ == "__main__":
    main()
